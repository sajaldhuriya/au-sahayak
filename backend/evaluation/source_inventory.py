"""Read-only local snapshot comparison. No crawling, ingestion or model calls."""
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"


def canonical(url):
    return url.split("#", 1)[0].rstrip("/")


def run():
    now = datetime.now(timezone.utc)
    raw = DATA / "raw"
    paths = [raw / f for f in ("au_sitemap_complete.json", "au_bank_rag_clean.json", "official_source_documents.json")]
    sitemap, corpus, manifest = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    listed = {canonical(x if isinstance(x, str) else x["url"]) for x in sitemap}
    scraped = {canonical(x["url"]) for x in corpus}
    configured = {canonical(x["url"]) for x in manifest}
    db_path = DATA / "sqlite" / "parent_chunks.db"
    with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True) as db:
        parents = db.execute("SELECT parent_id,url,full_text FROM parent_chunks ORDER BY parent_id").fetchall()
    indexed = {canonical(url) for _, url, _ in parents}
    report = dict(started=now.isoformat(), scope="Saved AU sitemap vs raw records and SQLite parents. No live coverage or vector check.",
                  sha256={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
                  parents_sha256=hashlib.sha256(json.dumps(parents).encode()).hexdigest(),
                  sitemap_urls=len(listed), raw_records=len(corpus), raw_urls=len(scraped),
                  total_parents=len(parents), parent_urls=len(indexed), configured_pdf_urls=len(configured),
                  configured_pdf_urls_with_parent=len(configured & indexed),
                  sitemap_urls_with_raw=len(listed & scraped), sitemap_urls_with_parent=len(listed & indexed),
                  raw_urls_without_parent=len(scraped - indexed), sitemap_urls_without_raw=len(listed - scraped))
    folder = DATA / "evaluation" / "01_source_coverage" / "runs" / now.strftime("%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True)
    (folder / "summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    with (folder / "inventory.jsonl").open("w", encoding="utf-8") as out:
        for url in sorted(listed | scraped | indexed | configured):
            out.write(json.dumps(dict(url=url, sitemap=url in listed, raw=url in scraped,
                                      configured_pdf=url in configured, parent=url in indexed)) + "\n")
    print(folder)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    run()
