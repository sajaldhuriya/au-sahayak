import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import nodriver as uc
from bs4 import BeautifulSoup
from markdownify import markdownify as md

if __package__:
    from .browser_pdf import stage
    from .pdf_discovery import Catalog, official, pdf_url
else:
    from browser_pdf import stage
    from pdf_discovery import Catalog, official, pdf_url

_orig_unraisablehook = sys.unraisablehook


def _quiet_proactor_pipe_hook(unraisable):
    if (
        isinstance(unraisable.exc_value, ValueError)
        and "I/O operation on closed pipe" in str(unraisable.exc_value)
    ):
        return
    _orig_unraisablehook(unraisable)


sys.unraisablehook = _quiet_proactor_pipe_hook

# Resolve paths relative to project root (au-sahayak/) regardless of working directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent
MANAGED = bool(os.environ.get("AU_REFRESH_DIR"))
INTERACTIVE = not MANAGED or os.environ.get("AU_REFRESH_INTERACTIVE") == "1"
DATA_RAW_DIR = Path(os.environ["AU_REFRESH_DIR"]) if MANAGED else PROJECT_ROOT / "data" / "staging" / "raw"
DATA_RAW_DIR.mkdir(parents=True, exist_ok=True)

BASE_URL = "https://www.au.bank.in"
SITEMAP_URL = "https://www.au.bank.in/sitemap.xml"
LOCAL_SITEMAP_FALLBACK = str(DATA_RAW_DIR / "au_sitemap_complete.json")
OUTPUT_FILE = str(DATA_RAW_DIR / "au_bank_rag_clean.json")

CONCURRENCY = 6
MAX_PAGES = None
ALLOWED_LANGUAGES = {"en"}
LANG_PREFIXES = {"hi", "gu", "mr", "ta", "te", "kn", "ml", "bn", "pa", "as", "or"}

EXCLUDED_URL_PATTERNS = re.compile(
    r"/(?:blogs?|events|media-centre|press-release|consent-for-|fincare-products|"
    r"gst-registration-numbers|sustainability-disclosures|careers|investors|tender)(?:/|$)",
    re.IGNORECASE,
)

BOILERPLATE_SECTIONS = {
    "not sure which product is right for you",
    "great things are best enjoyed together",
    "bank anywhere anytime on the au 0101 mobile app",
    "bank anywhere anytime on the au 0101 business app",
    "simplify business banking with au 0101 business app",
    "our range of cards for your range of needs",
    "why au",
    "au blogs",
    "customer support",
    "stay informed stay safe",
    "fixed deposit fd calculator",
    "home loan emi calculator",
    "personal loan emi calculator",
}

NOISE_LINES = {
    "cancel", "top searches", "apply now", "learn more", "know more",
    "try saying something", "pci dss security compliant", "registered with dicgc",
    "skip to main content", "read more", "view all", "download", "share",
    "get started", "login", "netbanking", "video banking", "see all", "see more",
    "clear all", "apply", "personal assistance", "no spam", "24x7 help", "get support",
}

TEMPLATE_ARTIFACT_RE = re.compile(r"\{%.*?%\}")
UNRENDERED_COUNTER_RE = re.compile(r"^(Customers|Employees|Branches|Touchpoints)\s*\n\s*0$", re.MULTILINE)
SIDEBAR_NOISE_RE = re.compile(
    r"(?:Category\s+List\s+Showing results for[\s\S]*$|Download AU 0101 - Digital Banking app[\s\S]*$)",
    re.IGNORECASE,
)


def normalize_url(url: str) -> str:
    return url.split("#")[0].rstrip("/")


def detect_language(url: str) -> str:
    path_parts = [p.lower() for p in urlparse(url).path.split("/") if p]
    if path_parts and path_parts[0] in LANG_PREFIXES:
        return path_parts[0]
    return "en"


def reviewed_blog(url):
    path = os.getenv("AU_BLOG_REVIEWS")
    if not path or not url.startswith(BASE_URL + "/"):
        return None
    try:
        item = json.loads(Path(path).read_text(encoding="utf8"))[url]
        today = datetime.now(timezone.utc).date().isoformat()
        if (item["topic"] in ("education", "safety") and item["reviewer"].strip()
                and datetime.strptime(item["reviewed"], "%Y-%m-%d").date().isoformat() <= today
                < datetime.strptime(item["expires"], "%Y-%m-%d").date().isoformat()
                and re.fullmatch("[a-f0-9]{64}", item["sha256"])):
            return item
    except (OSError, KeyError, AttributeError, TypeError, ValueError):
        pass
    return None


def trace_drop(row):
    if path := os.getenv("AU_EXTRACTION_TRACE"):
        with open(path, "a", encoding="utf8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")


def is_rag_relevant_url(url: str) -> bool:
    if re.fullmatch(r"https://www\.au\.bank\.in/blogs/[a-z0-9-]+/?", url):
        return bool(reviewed_blog(url)) or bool(re.search(r"-(?:banking|bank|account|insurance|kyc|deposits?|loan|cards?|fraud|frauds|scam|upi|payments?|atm|credit|debit|imps|neft|rtgs|emi|fastag|locker|fd|rd|mpin)-",
                              "-" + url.split("/blogs/")[1].strip("/") + "-"))
    if url.lower().endswith((".pdf", ".jpg", ".jpeg", ".png", ".mp3", ".mp4", ".zip")):
        return False
    if detect_language(url) not in ALLOWED_LANGUAGES:
        return False
    if re.search(r"/blogs?(?:/|$)", urlparse(url).path, re.I):
        if reviewed_blog(url):
            return True
        trace_drop(dict(url=url, reason="blog_unreviewed_or_expired"))
        return False
    if EXCLUDED_URL_PATTERNS.search(urlparse(url).path):
        trace_drop(dict(url=url, reason="excluded_path"))
        return False
    return True


def is_boilerplate_heading(heading: str) -> bool:
    norm = re.sub(r"[^a-z0-9\s]", "", heading.lower()).strip()
    if norm in BOILERPLATE_SECTIONS:
        return True
    if norm.startswith((
        "more from the world of au",
        "more credit cards",
        "more debit cards",
        "more plans",
        "get more with",
        "hear from other",
    )):
        return True
    return False


async def wait_for_cloudflare(tab, timeout: int = 20) -> bool:
    for _ in range(timeout * 2):
        try:
            title = await tab.evaluate("document.title") or ""
            if "Just a moment" not in title and "Attention Required" not in title:
                body_len = await tab.evaluate("(document.body && document.body.innerText.length) || 0")
                if body_len and body_len > 50:
                    return True
        except Exception:
            pass
        await asyncio.sleep(0.5)
    return False


async def prepare_page_fast(tab):
    try:
        await tab.evaluate("""
            (async () => {
                for (let i = 0; i < 15; i++) {
                    if (document.querySelector('main h1, main h2, .blog-post-container .content-section, table')) break;
                    await new Promise(r => setTimeout(r, 200));
                }
                window.scrollTo(0, document.body.scrollHeight);
                await new Promise(r => setTimeout(r, 250));
                window.scrollTo(0, 0);

                document.querySelectorAll('main .faq-item button.toggle, main button.accordion-button.collapsed').forEach(el => {
                    if (el.closest('form') || el.getAttribute('aria-expanded') === 'true') return;
                    if (el.closest('.faq-item')?.querySelector('.faq-answer')?.textContent.trim()) return;
                    try { el.click(); } catch (e) {}
                });
                for (let i=0; i<10; i++) {
                    await new Promise(r => setTimeout(r, 200));
                    if (![...document.querySelectorAll('main .faq-item')].some(e =>
                        !e.querySelector('.faq-answer')?.textContent.trim())) break;
                }
            })()
        """, await_promise=True)
    except Exception:
        pass


def crawl_event(**fields):
    if MANAGED:
        print("AU_REFRESH " + json.dumps(fields), flush=True)


async def managed_sitemap(url):
    script = PROJECT_ROOT / "frontend" / "scripts" / "au-sitemap.mjs"
    proc = await asyncio.create_subprocess_exec(
        "node", str(script), url, stdout=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024
    )
    xml = ""
    try:
        async for line in proc.stdout:
            message = json.loads(line)
            if message.get("challenge"):
                crawl_event(stage="Complete AU verification in Chrome (2 minutes)" if INTERACTIVE
                            else "AU requires verification. Try a manual refresh.")
            if "xml" in message:
                xml = message["xml"]
        if await proc.wait() or not xml:
            crawl_event(crawl_error="Could not read AU sitemap in Chrome. Check verification and retry.")
        return xml
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def sitemap_xml(tab):
    # Chrome renders a formatted tree; use the original XML elements, including
    # escaped URL parameters, rather than reparsing the display text.
    waiting = False
    for _ in range(240 if INTERACTIVE else 30):
        try:
            result = await tab.evaluate("""(() => {
                const root = document.querySelector('urlset, sitemapindex');
                if (root && document.readyState !== 'loading') {
                    return new XMLSerializer().serializeToString(root);
                }
                const text = document.body?.innerText || '';
                if (/Just a moment|Attention Required|security verification|verify you are human/i.test(
                        document.title + ' ' + text.slice(0, 500))) return 'challenge';
                return /<(urlset|sitemapindex)\\b/.test(text) ? text : '';
            })()""")
            if result == "challenge":
                if not waiting:
                    crawl_event(stage="Complete AU verification in Chrome (2 minutes)" if INTERACTIVE
                                else "AU requires verification. Try a manual refresh.")
                waiting = True
            elif result:
                crawl_event(stage="Reading live sitemap")
                return result
        except Exception:
            # The document can reload during verification.
            pass
        await asyncio.sleep(0.5)
        if _ >= 29 and not waiting:
            break
    if waiting:
        crawl_event(crawl_error="AU verification did not finish. Retry manually in Chrome.")
    return ""


async def fetch_sitemap_entries(tab, sitemap_url: str, seen_sitemaps: set = None,
                                catalog=None, pdf_pages=None) -> dict[str, str]:
    if seen_sitemaps is None:
        seen_sitemaps = set()
    sitemap_url = normalize_url(sitemap_url)
    if sitemap_url in seen_sitemaps or not official(sitemap_url):
        return {}
    seen_sitemaps.add(sitemap_url)

    entries: dict[str, str] = {}
    try:
        if MANAGED:
            raw_xml = await managed_sitemap(sitemap_url)
        else:
            await tab.get(sitemap_url)
            raw_xml = await sitemap_xml(tab)
            if "<urlset" not in raw_xml and "<sitemapindex" not in raw_xml:
                raw_xml = await tab.get_content()

        clean_xml = re.sub(r'\sxmlns(?::\w+)?="[^"]+"', "", raw_xml)
        match = re.search(r"(<(?:sitemapindex|urlset)[\s\S]*</(?:sitemapindex|urlset)>)", clean_xml)
        if not match:
            return entries

        root = ET.fromstring(match.group(1))

        child_urls = [sm.findtext("loc").strip() for sm in root.findall(".//sitemap") if sm.findtext("loc")]
        for child_url in child_urls:
            entries.update(await fetch_sitemap_entries(tab, child_url, seen_sitemaps, catalog, pdf_pages))

        direct = {}
        for url_node in root.findall(".//url"):
            loc = url_node.findtext("loc")
            if not loc:
                continue
            clean_loc = normalize_url(loc.strip())
            if not official(clean_loc):
                continue
            lastmod = (url_node.findtext("lastmod") or "").strip()
            if document := pdf_url(sitemap_url, clean_loc):
                direct[document] = ""
                continue
            if pdf_pages is not None and "?" not in clean_loc and not re.search(
                r"\.(jpg|png|gif|jpeg|zip|xml|mp[34]|svg|webp|docx?|xlsx?)$", clean_loc, re.I
            ):
                pdf_pages[clean_loc] = lastmod
            if not is_rag_relevant_url(clean_loc):
                continue
            if clean_loc not in entries or lastmod > entries[clean_loc]:
                entries[clean_loc] = lastmod
        if catalog is not None and root.tag.endswith("urlset"):
            catalog.pages[sitemap_url] = {"lastmod": "", "links": direct}
    except Exception as e:
        print(f"[ERR] Sitemap {sitemap_url}: {e}")

    return entries


def clean_markdown_text(text: str) -> str:
    text = TEMPLATE_ARTIFACT_RE.sub("", text)
    text = UNRENDERED_COUNTER_RE.sub("", text)
    text = SIDEBAR_NOISE_RE.sub("", text)

    seen_blocks = set()
    clean_lines = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or set(line) <= {"-", "=", "_", "*", "#"}:
            continue
        normalized_check = re.sub(r"[^a-z0-9\s]", "", line.lower()).strip()
        if normalized_check in NOISE_LINES:
            continue
        if clean_lines and clean_lines[-1] == line:
            continue
        if len(line) > 45:
            if line in seen_blocks:
                continue
            seen_blocks.add(line)
        clean_lines.append(line)

    return "\n".join(clean_lines)


def serialize_table_nl(table_tag, context_heading: str) -> str:
    rows = []
    for tr in table_tag.find_all("tr"):
        cells = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in tr.find_all(["th", "td"])]
        if any(cells):
            rows.append(cells)
    if not rows:
        return ""

    md_table = md(str(table_tag)).strip()
    headers = rows[0] if len(rows) > 1 else []
    nl_sentences = []
    for r in (rows[1:] if headers else rows):
        if headers and len(headers) == len(r):
            pairs = [f"{h}: {v}" for h, v in zip(headers, r) if h and v]
            if pairs:
                prefix = f"[{context_heading}] " if context_heading else ""
                nl_sentences.append(prefix + " | ".join(pairs))
        else:
            joined = " | ".join([c for c in r if c])
            if joined:
                prefix = f"[{context_heading}] " if context_heading else ""
                nl_sentences.append(prefix + joined)

    out = md_table
    if nl_sentences:
        out += "\n\nRow Facts:\n" + "\n".join(nl_sentences)
    return out


def find_nearest_heading(element) -> str:
    prev_heading = element.find_previous(["h1", "h2", "h3", "h4"])
    if prev_heading:
        heading_text = re.sub(r"\s+", " ", prev_heading.get_text(" ", strip=True))
        if len(heading_text) < 120:
            return heading_text
    return ""


def coverage_ok(old, new):
    """A partial render must not overwrite a complete snapshot."""
    def size(rows):
        return sum(len(r["content_markdown"]) for r in rows)
    def faqs(rows):
        return sum("#faq-" in r.get("record_id", "") for r in rows)
    return bool(new) and size(new) >= size(old) * .55 and faqs(new) >= faqs(old) * .8


def clean_and_extract(html: str, url: str, lastmod: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")

    trace = dict(url=url, sha256=hashlib.sha256(html.encode()).hexdigest(),
                 rendered_chars=len(soup.get_text(" ", strip=True)),
                 expanded=len(soup.select('[aria-expanded="true"]')),
                 collapsed=len(soup.select('[aria-expanded="false"]')), removed=[], sections=[])
    blog = re.search(r"/blogs?(?:/|$)", urlparse(url).path, re.I)
    review = reviewed_blog(url) if blog else None
    if blog and (not review or trace["sha256"] != review["sha256"]):
        trace_drop(dict(trace, reason="blog_review_missing_expired_or_changed"))
        return []

    def suppressed(tag, reason):
        trace["removed"].append(dict(tag=tag.name, chars=len(tag.get_text()), reason=reason))
        tag.decompose()

    for tag in soup(["script", "style", "noscript", "header", "footer", "nav", "svg", "iframe", "form", "aside"]):
        suppressed(tag, "excluded_tag")
    for noisy_el in soup.select(
        '[class*="cookie"], [class*="modal"], [class*="search-overlay"], '
        '[class*="chat-widget"], [id*="footer"], [class*="calculator"], [class*="blog-list"]'
    ):
        suppressed(noisy_el, "noise_selector")

    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    main_content = soup.find("main") or soup.body or soup
    # Only reviewed, hash-matched blogs reach this point. Legacy layouts use main.
    article = soup.select_one(".blog-post-container, article") if blog else None
    if article:
        main_content = article

    documents = []
    seen_docs = set()
    for a in main_content.find_all("a", href=True):
        href = normalize_url(urljoin(url, a["href"]))
        if href.lower().endswith(".pdf") and href not in seen_docs:
            seen_docs.add(href)
            documents.append({
                "label": re.sub(r"\s+", " ", a.get_text(" ", strip=True)) or href.split("/")[-1],
                "url": href,
            })

    lang = detect_language(url)
    path_parts = [p for p in urlparse(url).path.split("/") if p and p.lower() not in LANG_PREFIXES]
    category = path_parts[0] if path_parts else "home"

    for tbl in main_content.find_all("table"):
        h_ctx = find_nearest_heading(tbl)
        enriched_tbl = serialize_table_nl(tbl, h_ctx)
        if enriched_tbl:
            tbl.replace_with(soup.new_string(f"\n\n{enriched_tbl}\n\n"))

    split_tag = "h2" if len(main_content.find_all("h2")) >= 2 else "h3"
    heading_tags = main_content.find_all(split_tag)

    records = []
    used_record_ids: dict[str, int] = {}
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def make_unique_id(base_id: str) -> str:
        count = used_record_ids.get(base_id, 0)
        used_record_ids[base_id] = count + 1
        return base_id if count == 0 else f"{base_id}-{count + 1}"

    def add_block(kind, label, body):
        content = f"Page: {title} | Section: {label}\n\n{body}"
        slug = hashlib.sha256(label.casefold().encode()).hexdigest()[:16]
        records.append(dict(record_id=make_unique_id(f"{url}#{kind}-{slug}"), url=url,
                            language=lang, category=category, sub_topic=label, title=title,
                            content_markdown=content, documents=documents, lastmod=lastmod,
                            content_hash=hashlib.sha256(content.encode()).hexdigest(), last_scraped_at=now_iso))

    if article:
        header = main_content.select_one(".blog-header, time")
        date = re.search(r"\b[A-Za-z]{3,9} \d{1,2}, \d{4}\b", header.get_text(" ", strip=True) if header else "")
        if date:
            title += " (Article published " + date[0] + ")"
        for tag in main_content.select(".rating-section, .table-of-contents-container, .related-posts"):
            tag.decompose()
        for section in main_content.select(".content-section") or [main_content]:
            h = section.find(["h2", "h3"])
            label = (h.get_text(" ", strip=True) if h else "") or title
            body = clean_markdown_text(md(str(section), strip=["a", "img"]).strip())
            if body:
                add_block("article", label, body)
        for record in records:
            record.update(source_type="blog", review=review)
        return records if sum(len(r["content_markdown"]) for r in records) >= 180 else []

    for item in main_content.select(".faq-item"):
        question = item.select_one(".faq-question")
        answer = item.select_one(".faq-answer, .faq-answer-container")
        if not question or not answer or not answer.get_text(strip=True):
            return []
        label = question.get_text(" ", strip=True)
        body = clean_markdown_text(md(str(answer), strip=["a", "img"]).strip())
        if not label or not body:
            return []
        add_block("faq", label, f"### {label}\n\n{body}")
        item.decompose()
    faq_count = len(records)
    heading_tags = main_content.find_all(split_tag)
    if len(heading_tags) >= 2:
        for h_tag in heading_tags:
            section_title = re.sub(r"\s+", " ", h_tag.get_text(" ", strip=True))
            if not section_title or is_boilerplate_heading(section_title):
                trace["sections"].append(dict(heading=section_title, reason="empty_or_boilerplate"))
                continue

            parts = []
            curr = h_tag.find_next_sibling()
            while curr and curr.name != split_tag:
                parts.append(str(curr))
                curr = curr.find_next_sibling()

            body_md = clean_markdown_text(md("".join(parts), strip=["a", "img"]))
            trace["sections"].append(dict(heading=section_title, chars=len(body_md),
                                          reason="under_50" if len(body_md)<50 else "kept"))
            if len(body_md) < 50:
                continue

            enriched_md = f"Page: {title} | Section: {section_title}\n\n{body_md}"
            section_slug = re.sub(r"[^a-z0-9]+", "-", section_title.lower()).strip("-") or "section"
            rec_id = make_unique_id(f"{url}#{section_slug}")

            records.append({
                "record_id": rec_id,
                "url": url,
                "language": lang,
                "category": category,
                "sub_topic": section_title,
                "title": title,
                "content_markdown": enriched_md,
                "documents": documents,
                "lastmod": lastmod,
                "content_hash": hashlib.sha256(enriched_md.encode("utf-8")).hexdigest(),
                "last_scraped_at": now_iso,
            })

    if len(records) == faq_count:
        content_markdown = clean_markdown_text(md(str(main_content), strip=["a", "img"]).strip())
        if len(content_markdown) < 100:
            return records
        enriched_md = f"Page: {title}\n\n{content_markdown}"
        records.append({
            "record_id": url,
            "url": url,
            "language": lang,
            "category": category,
            "sub_topic": title,
            "title": title,
            "content_markdown": enriched_md,
            "documents": documents,
            "lastmod": lastmod,
            "content_hash": hashlib.sha256(enriched_md.encode("utf-8")).hexdigest(),
            "last_scraped_at": now_iso,
        })

    if review:
        for record in records:
            record.update(source_type="blog", review=review)
    trace_drop(dict(trace, reason="saved" if records else "no_eligible_sections",
                    hashes=[r["content_hash"] for r in records]))
    return records


def load_existing_records(filepath: str) -> dict[str, list[dict]]:
    if not os.path.exists(filepath):
        return {}
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        grouped: dict[str, list[dict]] = {}
        for item in data:
            u = normalize_url(item.get("url", ""))
            if u:
                grouped.setdefault(u, []).append(item)
        return grouped
    except Exception:
        return {}


def save_records(filepath: str, records_by_url: dict[str, list[dict]]):
    all_records = [rec for recs in records_by_url.values() for rec in recs]
    tmp_path = f"{filepath}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(all_records, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, filepath)


async def scrape_worker(
    sem: asyncio.Semaphore,
    browser,
    url: str,
    lastmod: str,
    idx: int,
    total: int,
    catalog=None,
    pdf_only=False,
) -> tuple[str, list[dict] | None]:
    async with sem:
        tab = None
        try:
            tab = await browser.get(url, new_tab=True)
            if not await wait_for_cloudflare(tab, timeout=12):
                crawl_event(issue=dict(url=url, reason="Page blocked or timed out during verification"))
                print(f"[{idx}/{total}] Blocked: {url}")
                return url, None

            await prepare_page_fast(tab)
            html = await tab.get_content()
            if catalog is not None:
                final = await tab.evaluate("location.href")
                if not official(final):
                    crawl_event(issue=dict(url=url, reason="Redirect outside the approved AU site"))
                    return url, None
                catalog.observe(url, html, lastmod, final)
            if pdf_only:
                return url, None
            records = clean_and_extract(html, url, lastmod)
            if not records and "faq-item" in html:
                await prepare_page_fast(tab)
                records = clean_and_extract(await tab.get_content(), url, lastmod)
            print(f"[{idx}/{total}] OK ({len(records)} chunks): {url}")
            return url, records
        except Exception as e:
            crawl_event(issue=dict(url=url, reason="Page processing failed: " + type(e).__name__))
            print(f"[{idx}/{total}] ERR {url}: {e}")
            return url, None
        finally:
            if tab:
                try:
                    await tab.close()
                except Exception:
                    pass


async def run_scrape_cycle(force_refresh: bool = False, pdf_sweep: bool = False, pdf_batch: int = 0):
    t0 = time.perf_counter()
    existing_by_url = load_existing_records(OUTPUT_FILE)
    if MANAGED and not existing_by_url:
        raise RuntimeError("Missing source snapshot")
    print(f"Loaded {len(existing_by_url)} cached URLs from {OUTPUT_FILE}.")

    browser = None
    main_tab = None
    if not MANAGED or pdf_sweep or pdf_batch:
        browser = await uc.start(headless=not INTERACTIVE)
        main_tab = await browser.get("about:blank")

    async def download_batch():
        if pdf_batch:
            results = await stage(main_tab, DATA_RAW_DIR, pdf_batch)
            print(f"Staged {sum(v == 'staged' for v in results.values())}/{len(results)} browser PDFs")

    catalog = Catalog(DATA_RAW_DIR)
    catalog.seed(rec for group in existing_by_url.values() for rec in group)
    pdf_pages = {BASE_URL: ""}
    sitemap_entries = await fetch_sitemap_entries(main_tab, SITEMAP_URL, catalog=catalog, pdf_pages=pdf_pages)
    if MANAGED and not sitemap_entries:
        if browser:
            browser.stop()
        raise RuntimeError("No live sitemap")
    if pdf_sweep:
        sem = asyncio.Semaphore(CONCURRENCY)
        live_count = len(pdf_pages) - 1
        if not live_count and os.path.exists(LOCAL_SITEMAP_FALLBACK):
            for item in json.loads(Path(LOCAL_SITEMAP_FALLBACK).read_text(encoding="utf8")):
                u = item if isinstance(item, str) else item.get("url", "")
                if official(u) and "?" not in u and not pdf_url(BASE_URL, u):
                    pdf_pages[u.split("#")[0]] = ""
        visited = set()
        limit = 10000
        try:
            while len(visited) < limit:
                pending = sorted(pdf_pages.keys() - visited) or sorted(catalog.frontier - visited)
                if not pending:
                    break
                batch = pending[:min(24, limit - len(visited))]
                start = len(visited)
                visited.update(batch)
                await asyncio.gather(*(
                    scrape_worker(sem, browser, u, pdf_pages.get(u, ""), start+i+1, start+len(pending), catalog, True)
                    for i, u in enumerate(batch)
                ))
                catalog.save()
                if not catalog.observed:
                    break
            if catalog.observed:
                await download_batch()
        finally:
            browser.stop()
            report = dict(live_sitemap_pages=live_count, attempted=len(visited),
                          observed=len(catalog.observed), failed_or_blocked=sorted(visited - catalog.observed),
                          pending=sorted((pdf_pages.keys() | catalog.frontier) - visited))
            (Path(DATA_RAW_DIR) / "pdf_sweep.json").write_text(json.dumps(report, indent=2), encoding="utf8")
        if not catalog.observed:
            raise RuntimeError("No pages verified. Check pdf_sweep.json")
        return
    if sitemap_entries:
        hub = None
        try:
            if browser is None:
                browser = await uc.start(headless=not INTERACTIVE)
            hub = await browser.get(BASE_URL + "/blogs", new_tab=True)
            if await wait_for_cloudflare(hub) and official(await hub.evaluate("location.href")):
                for link in BeautifulSoup(await hub.get_content(), "html.parser").select('a[href*="/blogs/"]'):
                    article = normalize_url(urljoin(BASE_URL, link["href"]))
                    if "/blogs/" in article and is_rag_relevant_url(article):
                        sitemap_entries.setdefault(article, "")
        except Exception as exc:
            crawl_event(issue=dict(url=BASE_URL + "/blogs", reason=type(exc).__name__))
        finally:
            if hub:
                await hub.close()
        for url in existing_by_url:
            if "/blogs/" in url and is_rag_relevant_url(url):
                sitemap_entries.setdefault(url, "")
        # The live web catalogue may be reading this file during a refresh.
        temporary = LOCAL_SITEMAP_FALLBACK + ".tmp"
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump([{"url": u, "lastmod": lm} for u, lm in sitemap_entries.items()], f, indent=2)
        os.replace(temporary, LOCAL_SITEMAP_FALLBACK)
    elif os.path.exists(LOCAL_SITEMAP_FALLBACK):
        with open(LOCAL_SITEMAP_FALLBACK, "r", encoding="utf-8") as f:
            local_sm = json.load(f)
        for item in local_sm:
            u = normalize_url(item if isinstance(item, str) else item.get("url", ""))
            if u and is_rag_relevant_url(u):
                sitemap_entries[u] = item.get("lastmod", "") if isinstance(item, dict) else ""

    if not sitemap_entries:
        print("[ERROR] 0 relevant URLs found. Aborting.")
        browser.stop()
        return

    # Prune URLs removed from sitemap
    missing = set(existing_by_url) - set(sitemap_entries)
    if not MANAGED:
        for u in missing:
            del existing_by_url[u]
    # Absence in one sitemap is insufficient to remove verified records.
    failures = 0

    # Queue ONLY URLs that are new OR whose sitemap <lastmod> changed
    if force_refresh:
        urls_to_scrape = list(sitemap_entries.items())
    else:
        urls_to_scrape = []
        for url, sitemap_lastmod in sitemap_entries.items():
            cached_recs = existing_by_url.get(url)
            if not cached_recs:
                urls_to_scrape.append((url, sitemap_lastmod))
                continue
            saved_lastmod = (cached_recs[0].get("lastmod") or "").strip()
            if (sitemap_lastmod != saved_lastmod or (MANAGED and not sitemap_lastmod)
                    or sum(len(r["content_markdown"]) for r in cached_recs) < 900):
                urls_to_scrape.append((url, sitemap_lastmod))

    if MAX_PAGES:
        urls_to_scrape = urls_to_scrape[:MAX_PAGES]

    escaped_count = len(sitemap_entries) - len(urls_to_scrape)
    print(
        f"Filtered Sitemap: {len(sitemap_entries)} core RAG URLs | "
        f"Unchanged lastmod (escaped): {escaped_count} | "
        f"Modified/New to scrape: {len(urls_to_scrape)}"
    )

    new_pages = sum(url not in existing_by_url for url, _ in urls_to_scrape)

    def report(done):
        if MANAGED:
            state = dict(pages=len(sitemap_entries), new_pages=new_pages, queued=len(urls_to_scrape),
                         scanned=done, failed_pages=failures, missing_pages=len(missing))
            print("AU_REFRESH " + json.dumps(state), flush=True)

    report(0)
    if not urls_to_scrape:
        catalog.save()
        save_records(OUTPUT_FILE, existing_by_url)
        try:
            await download_batch()
        finally:
            if browser:
                browser.stop()
        print("No URLs modified in sitemap. Exiting cleanly.")
        return

    if not browser:
        browser = await uc.start(headless=not INTERACTIVE)
    seen_hashes = {
        rec["content_hash"]: u
        for u, recs in existing_by_url.items()
        for rec in recs
        if rec.get("content_hash")
    }

    sem = asyncio.Semaphore(CONCURRENCY)
    batch_size = 24

    for start in range(0, len(urls_to_scrape), batch_size):
        batch = urls_to_scrape[start : start + batch_size]
        tasks = [
            scrape_worker(sem, browser, u, lm, start + i + 1, len(urls_to_scrape), catalog)
            for i, (u, lm) in enumerate(batch)
        ]
        results = await asyncio.gather(*tasks)

        for url, recs in results:
            if recs is None:
                failures += 1
                # A blocked or failed fetch provides no evidence that a page was removed.
                for record in existing_by_url.get(url, []):
                    record["lastmod"] = "retry"
                continue
            if not recs or any("performing security verification" in rec["content_markdown"].casefold()
                               for rec in recs):
                crawl_event(issue=dict(url=url, reason="No usable text or verification page returned"))
                failures += 1
                for record in existing_by_url.get(url, []):
                    record["lastmod"] = "retry"
                continue
            valid = []
            for rec in recs:
                if "Performing security verification" in rec["content_markdown"]:
                    continue
                h = rec["content_hash"]
                if h in seen_hashes and seen_hashes[h] != url:
                    continue
                seen_hashes[h] = url
                valid.append(rec)

            if coverage_ok(existing_by_url.get(url, []), valid):
                existing_by_url[url] = valid
            else:
                failures += 1
                crawl_event(issue=dict(url=url, reason="Incomplete coverage, retained previous snapshot"))
                for record in existing_by_url.get(url, []):
                    record["lastmod"] = "retry"

        save_records(OUTPUT_FILE, existing_by_url)
        catalog.save()
        report(start + len(batch))

    try:
        await download_batch()
    finally:
        browser.stop()
    await asyncio.sleep(0.5)
    elapsed = time.perf_counter() - t0
    total_chunks = sum(len(v) for v in existing_by_url.values())
    print(f"Finished in {elapsed:.1f}s ({elapsed/60:.2f} min)! Saved {total_chunks} clean chunks across {len(existing_by_url)} URLs.")


async def main():
    parser = argparse.ArgumentParser(description="AU Bank Sitemap-Diff RAG Scraper")
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="Automatically check sitemap & scrape modified URLs every 24 hours",
    )
    parser.add_argument(
        "--interval-hours",
        type=float,
        default=24.0,
        help="Hours between automatic checks in --daemon mode (default: 24)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-scrape all sitemap URLs ignoring lastmod",
    )
    parser.add_argument("--pdf-sweep", action="store_true",
                        help="Refresh PDF links across all sitemap languages without changing HTML records")
    parser.add_argument("--pdf-batch", type=int, default=0, help="Stage this many selected PDFs in Chrome plus pinned files")
    args = parser.parse_args()
    if args.pdf_batch < 0:
        parser.error("--pdf-batch cannot be negative")

    if not args.daemon:
        await run_scrape_cycle(force_refresh=args.force, pdf_sweep=args.pdf_sweep, pdf_batch=args.pdf_batch)
        return

    sleep_seconds = int(args.interval_hours * 3600)
    while True:
        print(f"\n[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')}] Checking sitemap for modified URLs...")
        await run_scrape_cycle(force_refresh=args.force, pdf_sweep=args.pdf_sweep, pdf_batch=args.pdf_batch)
        print(f"Sleeping for {args.interval_hours} hours until next automatic check...")
        await asyncio.sleep(sleep_seconds)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except ValueError as e:
        if "I/O operation on closed pipe" not in str(e):
            raise
