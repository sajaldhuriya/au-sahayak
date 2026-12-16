"""Fetch public AU PDFs in the scraper's existing tab. No cookies leave Chrome."""
import asyncio
import base64
import hashlib
import json
import time
from pathlib import Path
from urllib.parse import urlsplit

MAX_BYTES = 15_000_000
FETCH = """
(async () => {
  if (location.origin !== "https://www.au.bank.in") return "origin";
  const response = await fetch(URL_VALUE, {mode:"same-origin", redirect:"error",
     cache:"no-store", signal:AbortSignal.timeout(30000)});
  if (!response.ok) return "http_" + response.status;
  if (!response.body || Number(response.headers.get("content-length")) > 15000000) return "size";
  const reader = response.body.getReader();
  let size = 0, parts = [];
  while (true) {
    const {done,value} = await reader.read();
    if (done) break;
    size += value.length;
    if (size > 15000000) { await reader.cancel(); return "size"; }
    for(let i=0;i<value.length;i+=8192)
       parts.push(String.fromCharCode(...value.subarray(i,i+8192)));
  }
  const data = parts.join("");
  return data.startsWith("%PDF-") ? "pdf:" + btoa(data) : "invalid";
})().catch(() => "fetch_failed")
"""


def eligible(url):
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.netloc == "www.au.bank.in"
                and p.path.lower().endswith(".pdf") and not p.query and not p.fragment)
    except ValueError:
        return False


def read(folder, name, default):
    path = folder / name
    return json.loads(path.read_text(encoding="utf8")) if path.is_file() else default


async def stage(tab, folder, limit=10):
    folder = Path(folder)
    pinned = [d["url"] for d in read(folder, "official_source_documents.json", [])]
    rows = read(folder, "pdf_candidates.json", {}).get("documents", [])
    state = read(folder, "pdf_selection.json", {})
    pending = sorted({d["url"] for d in rows if d["action"] == "select"} - set(pinned),
                     key=lambda u: (state.get(u, {}).get("checked", 0), u))
    batch = [u for u in pending if state.get(u, {}).get("status") == "removed"
             or time.time() - state.get(u, {}).get("checked", 0) >= 86400][:limit]
    inbox = folder / "pdf_cache" / "browser"
    inbox.mkdir(parents=True, exist_ok=True)
    results = {}
    for url in dict.fromkeys(pinned + batch):
        if not eligible(url):
            continue
        try:
            value = await asyncio.wait_for(tab.evaluate(
                FETCH.replace("URL_VALUE", json.dumps(url)), await_promise=True, return_by_value=True), 40)
            if not isinstance(value, str) or not value.startswith("pdf:"):
                results[url] = value if isinstance(value, str) and len(value) < 25 else "invalid"
                if value in ("origin", "http_403", "http_429"):
                    break
                continue
            data = base64.b64decode(value[4:], validate=True)
            if len(data) > MAX_BYTES or not data.startswith(b"%PDF-") or b"%%EOF" not in data[-4096:]:
                results[url] = "invalid"
                continue
            path = inbox / (hashlib.sha256(url.encode()).hexdigest() + ".pdf")
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
            results[url] = "staged"
        except (OSError, ValueError, asyncio.TimeoutError):
            results[url] = "failed"
        await asyncio.sleep(.35)
    (folder / "pdf_browser_results.json").write_text(json.dumps(results, indent=2), encoding="utf8")
    return results
