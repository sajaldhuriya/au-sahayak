"""Read-only Step 5B audit. Only reports under data/evaluation are written."""
import argparse
import csv
import hashlib
import json
import math
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urldefrag, urlsplit

from evaluation.core.config import DEFAULT_ROOT


def key(url):
    return urldefrag((url or "").strip()).url.rstrip("/")


def pdf(url):
    return urlsplit(key(url)).path.lower().endswith(".pdf")


def linked(documents):
    return {key(d["url"]) for d in documents or [] if d.get("url") and pdf(d["url"])}


def check_vectors(vectors, dimension):
    dense = (vectors or {}).get("dense") or []
    sparse = (vectors or {}).get("sparse")
    dense_ok = len(dense) == dimension and any(dense) and all(map(math.isfinite, dense))
    sparse_ok = bool(sparse and sparse.indices and len(sparse.indices) == len(sparse.values)
                     and len(set(sparse.indices)) == len(sparse.indices)
                     and any(sparse.values) and all(map(math.isfinite, sparse.values)))
    return dense_ok, sparse_ok


def sql(path, query):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def export(folder, name, rows):
    if rows:
        with (folder / (name+".csv")).open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def audit(snapshot):
    import pymupdf
    from qdrant_client import QdrantClient
    from app.config import settings as s
    from app.ingestion.delta_detector import DeltaDetector
    from app.ingestion.pdf_extractor import extract_pdf

    started = datetime.now(timezone.utc)
    reference = snapshot / "report/inventory.jsonl"
    discovered = {key(r["url"]) for r in map(json.loads, reference.read_text(encoding="utf8").splitlines())
                  if r["type"] == "pdf"}
    if len(discovered) != read(snapshot / "report/summary.json")["unique_pdf_links"]:
        raise ValueError("PDF reference set mismatch")
    raw_path = s.RAW_JSON_PATH if s.RAW_JSON_PATH.exists() else s.FALLBACK_JSON_PATH
    raw = read(raw_path)
    manifest = read(raw_path.with_name("official_source_documents.json"))
    records = defaultdict(Counter)
    raw_links, parent_links = set(), set()
    for row in raw:
        records[key(row["url"])]["raw_records"] += 1
        raw_links.update(linked(row.get("documents")))
    expected = {}
    state_hash = {}
    state = sql(s.STATE_DB_PATH, "SELECT record_id,url,content_hash,point_ids_json FROM ingestion_state")
    for rid, url, digest, ids in state:
        state_hash[rid] = digest
        ids = json.loads(ids)
        records[key(url)]["state_records"] += 1
        records[key(url)]["expected_points"] += len(ids)
        expected.update((i, rid) for i in ids)
    parents = {}
    for pid, rid, url, body, docs in sql(s.PARENT_DB_PATH,
            "SELECT parent_id,record_id,base_url,full_text,documents_json FROM parent_chunks"):
        u = key(url)
        parents[pid] = (rid, u)
        records[u]["parents"] += 1
        records[u]["parent_chars"] += len(body.strip())
        if body.partition("\n")[2].strip():
            records[u]["text_parents"] += 1
        parent_links.update(linked(json.loads(docs)))
    cache = raw_path.parent / "pdf_cache"
    details = []
    for entry in manifest:
        u = key(entry["url"])
        records[u]["manifest"] = 1
        path = cache / Path(urlsplit(u).path).name
        if not path.is_file():
            continue
        data = path.read_bytes()
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            pages = len(doc)
        extracted = extract_pdf(data, entry["url"], entry["title"], entry["category"])
        matched = sum(state_hash.get(r.record_id) == DeltaDetector.compute_hash(r) for r in extracted)
        records[u].update(cached=1, extracted_records=len(extracted), matching_hashes=matched)
        details.append(dict(url=u, pages=pages, pages_with_text=len({r.url for r in extracted}),
                            records=len(extracted), matching_hashes=matched,
                            sha256=hashlib.sha256(data).hexdigest()))

    collection = s.QDRANT_COLLECTION
    seen, hydrated, point_links = set(), set(), set()
    defects = Counter()
    with closing(QdrantClient(url=s.QDRANT_URL, api_key=s.QDRANT_API_KEY, timeout=60)) as q:
        dimension = q.get_collection(collection).config.params.vectors["dense"].size
        start_count = q.count(collection, exact=True).count
        offset = None
        while True:
            points, offset = q.scroll(collection, limit=128, offset=offset, with_vectors=True,
                with_payload=["base_url","url","record_id","parent_id","documents","text","content_hash"])
            for p in points:
                pid = str(p.id)
                if pid in seen:
                    raise RuntimeError("Duplicate point during scroll")
                seen.add(pid)
                item = p.payload or {}
                u = key(item.get("base_url") or item.get("url"))
                row = records[u]
                row["points"] += 1
                point_links.update(linked(item.get("documents")))
                dense, sparse = check_vectors(p.vector, dimension)
                rid, parent = item.get("record_id"), item.get("parent_id")
                valid_parent = parents.get(parent) == (rid, u)
                if valid_parent:
                    hydrated.add(parent)
                text = item.get("text") or ""
                hash_ok = hashlib.sha256(text.encode()).hexdigest()[:16] == item.get("content_hash")
                checks = dict(dense=dense, sparse=sparse, parent=valid_parent,
                              text=bool(text.strip()), payload_hash=hash_ok,
                              ingestion_id=pid in expected and expected[pid] == rid)
                for name, passed in checks.items():
                    if not passed:
                        defects[name] += 1
                row["dense"] += int(dense)
                row["sparse"] += int(sparse)
                row["hybrid"] += int(dense and sparse)
                row["linked_hybrid"] += int(dense and sparse and valid_parent and bool(text.strip()))
            if offset is None:
                break
        if start_count != len(seen) or q.count(collection, exact=True).count != start_count:
            raise RuntimeError("Collection changed during scan")
    cols = ["raw_records","manifest","cached","extracted_records","matching_hashes","state_records",
            "expected_points","parents","text_parents","parent_chars","points","dense","sparse",
            "hybrid","linked_hybrid"]
    all_urls = sorted(set(records) | discovered | raw_links | parent_links | point_links)
    rows = [dict(url=u, website_pdf=int(u in discovered), raw_link=int(u in raw_links),
                 parent_link=int(u in parent_links), vector_metadata_link=int(u in point_links),
                 **{k: records[u][k] for k in cols}) for u in all_urls]
    pdf_rows = [r for r in rows if pdf(r["url"])]
    def aggregate(group):
        counts = Counter()
        for r in group:
            for k in cols:
                counts[k] += r[k]
                counts[k+"_urls"] += int(r[k] > 0)
        return dict(counts)
    matched_rows = [r for r in pdf_rows if r["website_pdf"]]
    sections = defaultdict(list)
    for r in rows:
        if r["raw_records"] or r["parents"] or r["points"]:
            section = "PDF" if pdf(r["url"]) else urlsplit(r["url"]).path.strip("/").split("/")[0] or "home"
            sections[section].append(r)
    groups = [dict(section=k, **aggregate(v)) for k,v in sorted(sections.items(), key=lambda t:-len(t[1]))]
    summary = dict(started=started.isoformat(), ended=datetime.now(timezone.utc).isoformat(),
        reference_run=snapshot.name, reference_sha256=hashlib.sha256(reference.read_bytes()).hexdigest(),
        collection=collection, dimension=dimension, totals=aggregate(rows), website_pdfs=len(discovered),
        cached_pdf_files=len(list(cache.glob("*.pdf"))), manifest_entries=len(manifest),
        linked_pdfs=dict(raw=len(raw_links), parents=len(parent_links), points=len(point_links)),
        website_pdf_links={k:sum(r[k] for r in matched_rows) for k in ("raw_link","parent_link","vector_metadata_link")},
        pdf_totals=aggregate(pdf_rows), website_pdf_totals=aggregate(matched_rows), pdf_details=details,
        missing_expected_points=len(expected.keys()-seen), unexpected_points=len(seen-expected.keys()),
        parents_without_points=len(parents.keys()-hydrated), point_check_failures=dict(defects),
        raw_urls_without_points=sum(bool(r["raw_records"] and not r["points"]) for r in rows),
        raw_records_without_points=sum(r["raw_records"] for r in rows if not r["points"]),
        empty_state_records=sum(not json.loads(ids) for _,_,_,ids in state))
    folder = DEFAULT_ROOT/"06_knowledge_inventory/runs"/started.strftime("knowledge_%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True)
    export(folder, "sources", rows)
    export(folder, "pdf_coverage", pdf_rows)
    export(folder, "sections", groups)
    export(folder, "raw_without_points", [r for r in rows if r["raw_records"] and not r["points"]])
    (folder/"summary.json").write_text(json.dumps(summary,indent=2), encoding="utf8")
    print(folder, json.dumps({k:v for k,v in summary.items() if k!="pdf_totals"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot",type=Path)
    audit(parser.parse_args().snapshot)
