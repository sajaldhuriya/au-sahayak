"""Step 5A. Run with admin_scraper's Python for a visible, isolated public browser."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
import re
import xml.etree.ElementTree as ET

BASE = "https://www.au.bank.in"
ROOT = Path(__file__).resolve().parents[3] / "data/evaluation/01_source_coverage/runs"


def parse_map(raw):
    data = re.search(r"<(sitemapindex|urlset)\b.*?</\1>", raw, re.S)
    if not data:
        raise ValueError("No sitemap")
    root = ET.fromstring(data[0])
    return [(row.tag.split("}")[-1], row.findtext("{*}loc", "").strip(),
             row.findtext("{*}lastmod", "").strip()) for row in root if row.findtext("{*}loc")]


def public(url):
    return urlsplit(url).netloc == "www.au.bank.in" and url.startswith(BASE + "/") and "?" not in url


def hub(url):
    return (public(url) and not url.startswith(BASE + "/blogs/") and url.count("/") <= 4 and
            re.search(r"(?:forms|policies|terms-and-conditions|service-fee|schedule-of-charges|"
                      r"annual-reports|quarterly-reports|disclosures|notice-board|interest-rates)$",
                      url) is not None)


async def collect(expand=None):
    import nodriver as uc
    folder = ROOT / datetime.now(timezone.utc).strftime("website_%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True)
    print(folder, flush=True)
    browser = await uc.start(headless=False)
    tab = await browser.get(BASE)
    pages = []
    if expand:
        pages = json.loads((expand / "discovery.json").read_text(encoding="utf8"))
        (folder / "parent.txt").write_text(expand.name, encoding="utf8")

    async def visit(url, kind):
        record = dict(url=url, kind=kind, status="pending", at=datetime.now(timezone.utc).isoformat())
        pages.append(record)
        try:
            if url != BASE:
                await tab.get(url)
            for i in range(36):
                await asyncio.sleep(1)
                title = await tab.evaluate("document.title")
                if not re.search("just a moment|security verification|attention required", title or "", re.I):
                    break
                if i == 3:
                    print("Browser waiting for verification", flush=True)
            else:
                record.update(status="challenge")
                return []
            final = await tab.evaluate("location.href")
            if not public(final):
                record.update(status="unexpected_redirect")
                return []
            record["final"] = final
            raw = await tab.evaluate("document.documentElement.innerText || ''")
            if kind == "map":
                try:
                    items = parse_map(raw)
                except (ValueError, ET.ParseError):
                    items = parse_map(await tab.get_content())
            elif kind == "text":
                if not raw or "<html" in raw.lower() or len(raw) < 50:
                    raise ValueError("Empty directory")
                (folder / url.split("/")[-1]).write_text(raw, encoding="utf8")
                items = [("link", u, "") for u in re.findall(r'https://www\.au\.bank\.in/[\w./%-]*', raw)]
            else:
                await asyncio.sleep(2)
                links = json.loads(await tab.evaluate(
                    """JSON.stringify([...new Set(Array.from(document.querySelectorAll('a[href],iframe[src],embed[src],object[data]'),a=>a.href||a.src||a.data))])"""))
                items = [("link", u, "") for u in links if isinstance(u, str) and public(u)]
                record["title"] = title
            record.update(status="read" if items else "empty", items=items)
            return items
        except Exception as exc:
            record.update(status=type(exc).__name__)
            return []
        finally:
            print(url, record["status"], len(record.get("items", [])), flush=True)
            (folder / "discovery.json").write_text(json.dumps(pages, ensure_ascii=False), encoding="utf8")

    try:
        if expand:
            attempted = {p["url"] for p in pages}
            targets = sorted({u for p in pages for k,u,_ in p.get("items", [])
                              if k == "url" and hub(u)} - attempted)
            await asyncio.sleep(3)
            for url in targets:
                await visit(url, "html")
                if pages[-1]["status"] == "challenge":
                    break
            return
        await visit(BASE, "html")
        if pages[-1]["status"] == "challenge":
            return
        await visit(BASE + "/robots.txt", "text")
        maps = [u for _, u, _ in pages[-1].get("items", []) if u.endswith(".xml")]
        seen = set()
        while maps and len(seen) < 50:
            url = maps.pop(0)
            if url in seen or not public(url):
                continue
            seen.add(url)
            rows = await visit(url, "map")
            maps.extend(u for k, u, _ in rows if k == "sitemap")
        await visit(BASE + "/llms.txt", "text")
        await visit(BASE + "/service-fee", "html")
    finally:
        browser.stop()


if __name__ == "__main__":
    import nodriver as uc
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--expand", type=Path)
    uc.loop().run_until_complete(collect(parser.parse_args().expand))
