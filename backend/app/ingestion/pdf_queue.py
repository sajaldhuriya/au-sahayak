"""Stage bounded batches of selected AU documents outside the index transaction."""
import argparse
import hashlib
import json
import re
import time
from uuid import uuid4
from app.ingestion.browser_reader import PDFReadError
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.ingestion.pdf_extractor import MAX_AGE, download, extract_pdf, requires_review, staged_or_download


class NoSearchableText(ValueError):
    """A scan or an unsupported layout requires separate extraction."""


def official_pdf(url):
    p = urlsplit(url)
    return (p.scheme == "https" and p.netloc == "www.au.bank.in"
            and p.path.lower().endswith(".pdf") and not p.query and not p.fragment)


def snapshot(folder, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid PDF snapshot hash")
    return folder / "pdf_cache" / "discovered" / (digest + ".pdf")


def read(folder, name, default):
    path = folder / name
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else default


def save_atomic(path, content):
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        tmp.write_bytes(content)
        for delay in (0.05, 0.1, 0.25, 0.5, 1, None):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if delay is None:
                    raise
                time.sleep(delay)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def write(path, data):
    save_atomic(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf8"))


def reason_for(exc):
    if isinstance(exc, PDFReadError):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "Document request timed out"
    if isinstance(exc, NoSearchableText):
        return "No searchable text"
    if isinstance(exc, PermissionError):
        return "File access denied while saving PDF"
    if isinstance(exc, ValueError) and str(exc) == "Unsupported, locked or oversized PDF":
        return "Unsupported, locked or over 500 pages"
    return f"Download or extraction failed ({type(exc).__name__})"


def prepare(folder: Path, limit=10, *, preserve_verified=False, progress=None, reader=None, report=None):
    if limit < 1:
        raise ValueError("A positive batch size is required")
    catalog = read(folder, "pdf_candidates.json", None)
    if not catalog:
        return {}
    pinned = {d["url"] for d in read(folder, "official_source_documents.json", [])}
    state = read(folder, "pdf_selection.json", {})
    candidates = {r["url"]: r for r in catalog["documents"]
                  if r["action"] == "select" and official_pdf(r["url"]) and r["url"] not in pinned}
    for url, previous in state.items():
        if url not in candidates:
            if preserve_verified and previous.get("status") == "ready" and official_pdf(url):
                candidates[url] = {k: previous[k] for k in ("url", "title", "category")}
            else:
                previous["status"] = "removed"
    pending = sorted(candidates, key=lambda u: (state.get(u, {}).get("checked", 0), u))
    cutoff = time.time() - MAX_AGE

    def due(url):
        old = state.get(url, {})
        return (old.get("status") == "removed" or old.get("checked", 0) <= cutoff
                or (preserve_verified and (old.get("error") or old.get("status") == "failed")))

    pending = [url for url in pending if due(url)][:limit]
    if progress:
        progress(0, None, len(pending))
    attempted = 0
    with httpx.Client(timeout=20, follow_redirects=False) as client:
        for url in pending:
            old = state.get(url, {})
            attempted += 1
            row = {**old, **candidates[url], "checked": time.time()}
            try:
                row.pop("error", None)
                data = staged_or_download(folder, client, url, fallback=reader.fetch if reader else download)
                digest = hashlib.sha256(data).hexdigest()
                records = extract_pdf(data, url, row["title"], row["category"])
                target = snapshot(folder, digest)
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                    save_atomic(target, data)
                text = " ".join(r.content_markdown for r in records)
                dates = sorted(set(re.findall(
                    r"(?i)\b(?:effective (?:from|as of)|with effect from|w\.?e\.?f\.?)\s*[:\-]?\s*"
                    r"(\d{1,2}(?:st|nd|rd|th)?[\s./-]+(?:[a-z]+|\d{1,2})[\s,./-]+\d{4})", text)))
                if old.get("sha256") and digest != old["sha256"]:
                    row["previous_hash"] = old["sha256"]
                row.update(sha256=digest, effective_dates=dates, status="ready",
                           pages=getattr(records, "audit", []), record_count=len(records))
                row.pop("ocr_draft", None)
                ocr_pages = {p["page"] for p in row["pages"] if p["method"] == "ocr_review"}
                if ocr_pages:
                    draft = target.with_suffix(".review.json")
                    write(draft, {r.url: r.content_markdown for r in records
                                  if any(r.url.endswith(f"#page={page}") for page in ocr_pages)})
                    row["ocr_draft"] = draft.name
                row.pop("verified", None)
                if not records:
                    raise NoSearchableText()
                if len(dates) > 1 or re.search(r"(?i)\b(?:superseded by|no longer valid|withdrawn with effect)\b", text):
                    row["status"] = "review"
                elif dates:
                    stamp = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", dates[0], flags=re.I)
                    stamp = re.sub(r"[\s,./-]+", " ", stamp)
                    row["status"] = "review"
                    for fmt in ("%d %B %Y", "%d %b %Y", "%d %m %Y"):
                        try:
                            effective = datetime.strptime(stamp, fmt).date()
                        except ValueError:
                            continue
                        if effective <= datetime.now(timezone.utc).date():
                            row["status"] = "ready"
                        break
                row.pop("error", None)
                if requires_review(records):
                    row["status"] = "review"
                if row["status"] == "ready":
                    row["verified"] = row["checked"]
                if row["status"] == "review":
                    row["error"] = ("Incomplete text or OCR needs review" if requires_review(records)
                                    else "Check effective dates or withdrawal notice")
            except (httpx.HTTPError, ValueError, RuntimeError, OSError) as exc:
                # Do not replace a good snapshot with an error page.
                row["error"] = reason_for(exc)
                if isinstance(exc, NoSearchableText):
                    row["status"] = "review"
                elif old.get("status") != "ready":
                    row["status"] = "failed"
            if preserve_verified and old.get("status") == "ready" and (row.get("error") or row["status"] != "ready"):
                row = {**old, "error": row.get("error", "ReviewRequired")}
            if report and row.get("error"):
                report("PDF", url, row["error"], row.get("status") == "ready")
            state[url] = row
            if progress:
                progress(attempted, row.get("error") or row["status"], len(pending))
                if attempted % 10 == 0:
                    write(folder / "pdf_selection.json", state)
    write(folder / "pdf_selection.json", state)
    return state


def prepared_records(folder, pinned, progress=None):
    seen = set()
    rows = sorted(read(folder, "pdf_selection.json", {}).items())
    if progress:
        total = len({r["sha256"] for url, r in rows if url not in pinned
                     and r["status"] == "ready" and official_pdf(url)})
        progress(extract_total=total, extract_done=0)
    for url, row in rows:
        if url in pinned or row["status"] != "ready" or not official_pdf(url):
            continue
        digest = row["sha256"]
        if digest in seen:
            continue
        data = snapshot(folder, digest).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("PDF snapshot is corrupt")
        seen.add(digest)
        records = extract_pdf(data, url, row["title"], row["category"])
        if requires_review(records):
            raise ValueError("PDF page verification changed. Refresh the PDF queue")
        yield from records
        if progress and (len(seen) % 4 == 0 or len(seen) == total):
            progress(extract_done=len(seen))


if __name__ == "__main__":
    from collections import Counter
    from app.config import settings

    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    result = prepare(settings.RAW_JSON_PATH.parent, args.limit)
    print(dict(Counter(item["status"] for item in result.values())))
