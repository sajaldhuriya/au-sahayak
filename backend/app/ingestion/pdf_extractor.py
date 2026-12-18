"""Extract linked source PDFs without losing the account columns in wide schedules."""
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
import pymupdf

from app.retrieval.web_search_tool import is_au_bank_url
from app.schemas import RawWebRecord

logger = logging.getLogger(__name__)
MAX_BYTES = 15_000_000
MAX_AGE = 24 * 60 * 60


def clean(text: str) -> str:
    return " ".join(text.replace("\u001f", "ffi").split())


def cell(page, left, top, right, bottom):
    return clean(page.get_text(clip=pymupdf.Rect(left, top, right, bottom), sort=True))


def schedule_columns(page):
    drawings = page.get_drawings()
    rects = [d["rect"] for d in drawings]
    edges = sorted({round(x) for rect in rects if rect.height >= 0.85 * page.rect.height
                    and 65 < rect.width < 0.4 * page.rect.width for x in (rect.x0, rect.x1)})
    # Some background panels overlap by a few points. Use a single edge for each boundary.
    boundaries = []
    for edge in edges:
        if not boundaries or edge - boundaries[-1] > 7:
            boundaries.append(edge)
    columns = [(left, right) for left, right in zip(boundaries, boundaries[1:]) if right - left > 65]
    headings = [cell(page, left + 3, 0, right - 3, page.rect.height * 0.07) for left, right in columns]
    label_index = next((i for i, name in enumerate(headings) if "account variants" in name.lower()), None)
    if label_index is None:
        return []
    label_left, label_right = columns[label_index]
    width = label_right - label_left
    rules = {round(rect.y0, 1) for rect in rects
             if label_left - 2 < rect.x0 < label_left + width * 0.25 and rect.x1 >= label_right - 8
             and rect.height < 2 and width * 0.65 < rect.width < width * 1.05}
    if len(rules) < 8:
        return []
    first = min(rules)
    # Section banners span the label and account columns, and separate otherwise adjacent rows.
    for rect in rects:
        if (label_left - 2 < rect.x0 < label_left + width * 0.20 and rect.x1 > label_right + width * 1.5
                and 8 <= rect.height <= 40 and rect.y0 > first):
            rules.update((round(rect.y0, 1), round(rect.y1, 1)))
    rules = sorted([*rules, min(page.rect.height - 3, max(rules) + 42)])
    boundaries_y = []
    for y in rules:
        if not boundaries_y or y - boundaries_y[-1] >= 4:
            boundaries_y.append(y)
    labels = [(lo, hi, cell(page, label_left + 3, lo + 0.5, label_right - 3, hi - 0.5))
              for lo, hi in zip(boundaries_y, boundaries_y[1:])]
    result = []
    for (left, right), heading in zip(columns[label_index + 1:], headings[label_index + 1:]):
        if not heading:
            continue
        rows = []
        for lo, hi, field in labels:
            if not field:
                continue
            value = cell(page, left + 3, lo + 0.5, right - 3, hi - 0.5)
            if value:
                rows.append(f"## {field}\n{value}")
        if rows:
            result.append((heading, "\n\n".join(rows)))
    return result


class PDFRecords(list):
    """Page audit stays attached even when no record could be extracted."""
    def __init__(self):
        super().__init__()
        self.audit = []


def scan_text(page):
    tessdata = os.getenv("TESSDATA_PREFIX") or str(Path(__file__).resolve().parents[3] / "data/tessdata")
    if not tessdata or not (Path(tessdata) / "eng.traineddata").is_file():
        return ""
    if page.rect.get_area() * (180 / 72) ** 2 > 12_000_000:
        return ""
    try:
        layer = page.get_textpage_ocr(language="eng", dpi=180, full=True, tessdata=tessdata)
        return page.get_text(textpage=layer, sort=True)
    except (RuntimeError, ValueError, TypeError, OSError):
        return ""


def reading_order(page, original):
    """Only reflow sustained prose either side of a clear central gutter."""
    blocks = [b for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]
    mid = page.rect.width / 2
    left = [b for b in blocks if b[2] <= mid]
    right = [b for b in blocks if b[0] >= mid]
    wide = [b for b in blocks if b[0] < mid < b[2]]
    if (any(sum(len(b[4].split()) for b in col) < 40 for col in (left, right))
            or re.search(r"schedule of charges|description of charges", original, re.I)
            or any(page.rect.height*.14 < b[1] < page.rect.height*.85 for b in wide)
            or max(b[2] for b in left) + 8 > min(b[0] for b in right)):
        return original, []
    groups = [[b for b in wide if b[1] <= page.rect.height*.14], left, right,
              [b for b in wide if b[1] > page.rect.height*.14]]
    order = []
    parts = []
    for col, group in enumerate(groups):
        if not group:
            continue
        group.sort(key=lambda b: (b[1], b[0]))
        parts.append(re.sub(r"➢\s*", "➢ ", "\n".join(b[4].strip() for b in group)))
        order.extend(dict(block=b[5], column=col, box=list(b[:4]),
                          lines=len(b[4].splitlines())) for b in group)
    return "\n\n---\n\n".join(parts), order


def edition(data, pages):
    from app.guardrails.grounding import _calendar_dates
    normalized = [" ".join(page.split()).casefold() for page in pages]
    dates = sorted({d.isoformat() for page in pages for line in page.splitlines()
                    if re.search(r"effective|with effect|\bwef\b", line, re.I)
                    for d in _calendar_dates(line) if d})
    key = dict(sha256=hashlib.sha256(data).hexdigest(), effective_dates=dates,
               sections=[hashlib.sha256(t.encode()).hexdigest() for t in normalized])
    key["edition"] = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    return key


def extract_pdf(data: bytes, url: str, title: str, category: str) -> list[RawWebRecord]:
    records = PDFRecords()
    pages = []
    scans = 0
    with pymupdf.open(stream=data, filetype="pdf") as document:
        if not document.is_pdf or document.needs_pass or not 0 < len(document) <= 500:
            raise ValueError("Unsupported, locked or oversized PDF")
        for page in document:
            text = page.get_text(sort=True)
            columns = schedule_columns(page)
            text, blocks = (text, []) if columns else reading_order(page, text)
            method = "columns" if columns else "prose_columns" if blocks else "text"
            if not columns and (len(clean(text)) < 40 or text.count("\ufffd") > len(text) * .02):
                draft = scan_text(page) if scans < 20 else ""
                scans += 1
                if len(clean(draft)) >= 40:
                    method, text = "ocr_review", draft
                else:
                    method = "unreadable"
            records.audit.append(dict(page=page.number + 1, method=method, blocks=blocks, chars=len(clean(text))))
            pages.append((page.number + 1, columns, text))
    if records.audit:
        records.audit[0]["canonical"] = edition(data, [text for _, _, text in pages])
    # PDF-wide notes belong to the same source, including effective dates and taxes.
    dates = {m.group() for _, _, text in pages for m in re.finditer(
        r"effective from \d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\s+\d{4}", text, re.I)}
    document_notes = next(iter(dates)) if len(dates) == 1 else ""
    for page_number, columns, text in pages:
        audit = records.audit[page_number - 1]
        audit["records"] = 0
        if audit["method"] == "unreadable":
            continue
        page_url = f"{url}#page={page_number}"
        for index, (heading, table) in enumerate(columns or [(f"Page {page_number}", text)]):
            if len(clean(table)) < 40:
                audit["method"] = "incomplete"
                continue
            audit["records"] += 1
            body = f"# {heading}\n\n{table.strip()}"
            if document_notes and columns:
                body += f"\n\n## Schedule notes\n{document_notes}"
            if columns:
                for line in text.splitlines():
                    if re.match(r"(?i)^\s*(?:notes?\s*[:\-]|[*†]|all (?:fees|charges))", line) and re.search(
                        r"(?i)\b(?:gst|taxes|applicable|except|exclu\w+|inclu\w+)\b", line
                    ):
                        body += "\n\nNote: " + clean(line)
            records.append(RawWebRecord(
                record_id=f"{page_url}&section={index}", url=page_url, category=category,
                sub_topic=heading, title=f"{heading} | {title}", content_markdown=body,
            ))
    return records


def staged_or_download(folder, client, url, *, fallback=None):
    if not is_au_bank_url(url):
        raise ValueError("Unofficial document")
    path = folder / "pdf_cache" / "browser" / (hashlib.sha256(url.encode()).hexdigest() + ".pdf")
    if path.is_file():
        info = path.stat()
        if 0 <= time.time() - info.st_mtime < MAX_AGE and info.st_size <= MAX_BYTES:
            data = path.read_bytes()
            if data.startswith(b"%PDF-") and b"%%EOF" in data[-4096:]:
                return data
    return (fallback or download)(client, url)


def download(client: httpx.Client, url: str) -> bytes:
    for _ in range(4):
        if not is_au_bank_url(url):
            raise ValueError("Source document must be on an official AU HTTPS origin")
        with client.stream("GET", url) as response:
            if response.is_redirect and response.headers.get("location"):
                url = urljoin(url, response.headers["location"])
                continue
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    raise ValueError("Source document exceeds the size limit")
            if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-4096:]:
                raise ValueError("The official document did not return a PDF")
            return bytes(data)
    raise ValueError("Too many redirects when fetching the official document")


def requires_review(records):
    return not records or any(page["method"] not in {"text", "columns", "prose_columns"} or not page["records"]
                              for page in getattr(records, "audit", []))


def load_source_documents(corpus_path: Path, *, progress=None) -> list[RawWebRecord]:
    from app.ingestion.pdf_queue import prepared_records

    manifest = corpus_path.with_name("official_source_documents.json")
    entries = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else []
    output = list(prepared_records(manifest.parent, {e["url"] for e in entries}, progress=progress))
    if not entries:
        return output
    cache_dir = manifest.parent / "pdf_cache"
    cache_dir.mkdir(exist_ok=True)
    with httpx.Client(timeout=20, follow_redirects=False) as client:
        for entry in entries:
            url = entry["url"]
            if not is_au_bank_url(url):
                raise ValueError("Unofficial URL in document manifest")
            name = Path(urlsplit(url).path).name
            cached = cache_dir / name
            if not cached.exists() or time.time() - cached.stat().st_mtime >= MAX_AGE:
                try:
                    fresh = staged_or_download(manifest.parent, client, url)
                    parsed = extract_pdf(fresh, url, entry["title"], entry["category"])
                    if requires_review(parsed):
                        raise ValueError("No searchable text in the refreshed document")
                    temp = cached.with_suffix(".tmp")
                    temp.write_bytes(fresh)
                    temp.replace(cached)
                    output.extend(parsed)
                    continue
                except (httpx.HTTPError, ValueError, RuntimeError) as exc:
                    if not cached.exists():
                        raise
                    logger.warning("Keeping the last verified AU document snapshot (%s)", type(exc).__name__)
            parsed = extract_pdf(cached.read_bytes(), url, entry["title"], entry["category"])
            if requires_review(parsed):
                raise ValueError("Pinned PDF requires page review")
            output.extend(parsed)
    return output
