"""Read-only V2 evidence audit. No embedding, chatbot, or LLM calls."""
from collections import defaultdict, Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import uuid
from zipfile import ZipFile

import httpx

from metrics import anchors, contains, normalize, scores, nearby_terms, vector_errors, crosses_boundary, reference_quality

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "data/indexes/v2_cpu"
RAW = INDEX / "raw"
COLLECTION = "au_bank_rag_v3"


def read_db(name, sql):
    path = (INDEX / name).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {row["record_id"]: dict(row) for row in db.execute(sql)}


def metadata_errors(pid, payload, rid, index, parents, state):
    if rid is None:
        return ["unexpected_id"]
    parent = parents.get(rid)
    if not parent:
        return ["missing_parent"]
    expected = {k: parent[k] for k in ("parent_id", "url", "base_url", "title", "category", "sub_topic")}
    expected.update(record_id=rid, chunk_index=index)
    errors = [k for k, val in expected.items() if payload.get(k) != val]
    if parent["url"] != state[rid]["url"] or parent["base_url"] != parent["url"].split("#")[0]:
        errors.append("source_mapping")
    if str(uuid.uuid5(uuid.NAMESPACE_URL, f"{rid}::{index}")) != pid:
        errors.append("point_mapping")
    text = payload.get("text") or ""
    if not text.strip() or payload.get("content_hash") != hashlib.sha256(text.encode()).hexdigest()[:16]:
        errors.append("text_hash")
    body = text.partition("\n")[2]
    # Normalizing each side of a split combining sequence can change valid text.
    if not body.strip() or (body not in parent["full_text"] and normalize(body) not in parent["body"]):
        errors.append("parent_text")
    return errors


def index_chunks(state, parents):
    endpoint = "http://127.0.0.1:6339/collections/" + COLLECTION
    expected = {pid: (rid, i) for rid, rec in state.items() for i, pid in enumerate(rec["ids"])}
    if len(expected) != sum(len(rec["ids"]) for rec in state.values()):
        raise ValueError("Duplicate point IDs in ingestion state")
    chunks, seen, issues = defaultdict(list), set(), []
    vectors_ok = metadata_ok = 0
    with httpx.Client(trust_env=False, timeout=60) as client:
        config = client.get(endpoint).raise_for_status().json()["result"]["config"]["params"]
        dimension = config["vectors"]["dense"]["size"]
        if "sparse" not in config.get("sparse_vectors", {}):
            raise ValueError("Missing sparse vector configuration")
        offset = None
        while True:
            body = {"limit": 128, "with_payload": True, "with_vector": True}
            if offset is not None:
                body["offset"] = offset
            result = client.post(endpoint + "/points/scroll", json=body).raise_for_status().json()["result"]
            for point in result["points"]:
                payload, pid = point.get("payload") or {}, str(point["id"])
                if pid in seen:
                    raise ValueError("Inconsistent scroll. Check for a running refresh.")
                seen.add(pid)
                rid, i = expected.get(pid, (None, None))
                bad_vector = vector_errors(point.get("vector") or {}, dimension)
                bad_meta = metadata_errors(pid, payload, rid, i, parents, state)
                vectors_ok += not bad_vector
                metadata_ok += not bad_meta
                if bad_meta or bad_vector:
                    issues.append({"id": pid, "errors": bad_meta + bad_vector})
                if rid is not None:
                    text = payload.get("text") or ""
                    chunks[rid].append((i, pid, normalize(text.partition("\n")[2]), not bad_vector and not bad_meta))
            offset = result.get("next_page_offset")
            if offset is None:
                break
    for group in chunks.values():
        group.sort()
    missing = sorted(expected.keys() - seen)
    return chunks, dict(expected=len(expected), live=len(seen), matched=len(expected)-len(missing),
                        missing_ids=missing, unexpected=len(seen-expected.keys()), dimension=dimension,
                        valid_vectors=vectors_ok, valid_metadata=metadata_ok, issues=issues)


def references(book_path, groups, evidence, read_rows):
    approved = {cid for cid, turns in groups.items() if all(t["ready"] for t in turns)}
    for key, e in evidence.items():
        yield (key, e["Case ID"], e["Case ID"] in approved, e["Source URL"], e["Format"],
               e["Record ID or PDF SHA-256"], e["Question or page"], e.get("Anchors") or e["Local excerpt"],
               e.get("Reference text", ""))
    with ZipFile(book_path) as book:
        for row in read_rows(book, "Website"):
            if row["Customer question"] and row["Evidence"] and row["Official URL"]:
                url = row["Official URL"]
                kind = "PDF" if ".pdf" in url.lower() else "HTML"
                yield (row["ID"], row["ID"], row["ID"] in approved, url.split("#")[0], kind, "",
                       row["Section or PDF page"], row.get("Anchors") or row["Evidence"],
                       row.get("Reference text") or row["Evidence"])


def extract_sources():
    records = defaultdict(dict)
    for row in json.loads((RAW / "au_bank_rag_clean.json").read_text("utf8")):
        records[row["url"].split("#")[0].rstrip("/")][row["record_id"]] = row["content_markdown"]
    manifest = json.loads((RAW / "pdf_selection.json").read_text("utf8"))
    canonical = {}
    for url, item in sorted(manifest.items()):
        if item["status"] == "ready":
            canonical.setdefault(item["sha256"], url)
    return records, manifest, canonical


def pdf_text(url, ref, locator, manifest, canonical, cache):
    from app.ingestion.pdf_extractor import extract_pdf
    item = manifest.get(url, {})
    digest = item.get("sha256")
    if not digest or digest not in canonical or item.get("status") != "ready":
        return {}, "PDF not ready"
    if ref and digest != ref:
        return {}, "PDF revision mismatch"
    path = RAW / "pdf_cache/discovered" / (digest + ".pdf")
    if not path.is_file():
        return {}, "PDF missing"
    if digest not in cache:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            return {}, "PDF hash mismatch"
        primary = canonical[digest]
        meta = manifest[primary]
        try:
            parsed = extract_pdf(data, primary, meta["title"], meta["category"])
        except (ValueError, RuntimeError, OSError) as exc:
            return {}, "PDF extraction error: " + type(exc).__name__
        cache[digest] = {r.record_id: r.content_markdown for r in parsed}
    page = re.search(r"\b(?:page|p)\.?\s*[:=#]?\s*(\d+)\b", locator, re.I)
    if not page:
        return {}, "PDF page locator required"
    marker = f"#page={int(page[1])}&"
    return {k: v for k, v in cache[digest].items() if marker in k}, ""


def evaluate(entries, indexed):
    sys.path.insert(0, str(ROOT / "backend"))
    from app.ingestion.chunker import StructureChunker

    html, manifest, canonical = extract_sources()
    parents = read_db("parent_chunks.db", "SELECT * FROM parent_chunks")
    for parent in parents.values():
        parent["body"] = normalize(parent["full_text"].partition("\n")[2])
    state = read_db("ingestion_state.db", "SELECT record_id, url, point_ids_json FROM ingestion_state")
    for row in state.values():
        row["ids"] = json.loads(row["point_ids_json"])
    stats = dict(records=len(state), parents=len(parents), no_points=sum(not r["ids"] for r in state.values()),
                 points_without_parent=sum(bool(r["ids"]) and k not in parents for k, r in state.items()))
    chunks = {}
    if indexed:
        chunks, stats["qdrant"] = index_chunks(state, parents)
    report, cache = [], {}
    for key, cid, ready, url, kind, ref, locator, text, transcript in entries:
        if kind == "PDF":
            records, error = pdf_text(url, ref, locator, manifest, canonical, cache)
            available = error in ("", "PDF page locator required") or error.startswith("PDF extraction error")
        elif kind == "HTML":
            records = html.get(url.split("#")[0].rstrip("/"), {})
            available = bool(records)
            if ref:
                records = {ref: records[ref]} if ref in records else {}
            error = "" if records else "HTML record missing"
        else:
            raise ValueError(f"{key}: expected HTML or PDF")
        cleaned = {k: normalize(StructureChunker.strip_boilerplate(body)) for k, body in records.items()}
        ned, numeric = reference_quality(transcript, records.values()) if ready else (None, None)
        for i, anchor in enumerate(anchors(text), 1):
            raw = [k for k, body in records.items() if contains(normalize(body), anchor)]
            kept = [k for k in raw if contains(cleaned[k], anchor)]
            retained = [k for k in kept if k in parents and contains(parents[k]["body"], anchor)]
            registered = [k for k in retained if k in state and state[k]["ids"]]
            matches = [point for k in registered for point in chunks.get(k, []) if contains(point[2], anchor)]
            # Do not attribute a missing point to the splitter.
            complete = indexed and bool(registered) and all(len(chunks[k]) == len(state[k]["ids"]) for k in registered)
            child = bool(matches) if indexed and (matches or complete) else None
            boundary = None
            if child is not None:
                boundary = not child and any(crosses_boundary(anchor, parents[k]["body"],
                                                              [c[2] for c in chunks[k]]) for k in registered)
            stage = dict(source=available, extracted=bool(raw), cleaned=bool(kept), parent=bool(retained),
                         registered=bool(registered), child=child, boundary=boundary,
                         indexed=bool(matches) if indexed else None,
                         end_to_end=any(c[3] for c in matches) if indexed else None)
            failure = error or next((s for s in ("extracted", "cleaned", "parent", "registered")
                                     if not stage[s]), "")
            if failure == "extracted" and any(nearby_terms(normalize(body), anchor) for body in records.values()):
                failure = "review spacing or reading order"
            if not failure and indexed and not stage["end_to_end"]:
                if matches:
                    failure = "vector or metadata"
                elif not complete:
                    failure = "missing point"
                else:
                    failure = "boundary" if boundary else "child text"
            report.append(dict(evidence=key, case=cid, approved=ready, format=kind, anchor_number=i,
                               anchor=anchor, url=url, records=raw, points=[c[1] for c in matches],
                               ned=ned if i == 1 else None, numeric=numeric if i == 1 else None,
                               **stage, failure=failure))
    return report, stats, collection_scores(stats, len(state.keys() & parents.keys()))


def collection_scores(stats, common):
    def ratio(n, d):
        return {"hits": n, "total": d, "rate": n/d if d else None}
    q = stats.get("qdrant", {})
    return {
        "parent_coverage": ratio(common, stats["records"]),
        "vector_integrity": ratio(q.get("valid_vectors", 0), q.get("live", 0)),
        "index_completeness": ratio(q.get("matched", 0), q.get("expected", 0)),
        "metadata_integrity": ratio(q.get("valid_metadata", 0), q.get("live", 0)),
    }


def display(metrics):
    for label, metric in metrics.items():
        fraction = f"{metric['hits']}/{metric['total']}" if "hits" in metric else f"n={metric['total']}"
        value = f"{metric['rate']:.3%} ({fraction})" if metric["rate"] is not None else "unmeasured"
        print(f"  {label}: {value}")


def experiment(report, export=False):
    """Send only IDs, cohort, format, snapshot fingerprints and numeric outcomes."""
    from metrics import track
    items = []
    for row in report["anchors"]:
        key = f"{row['evidence']}-{row['anchor_number']}"
        inputs = dict(id=key, approved=row["approved"], format=row["format"])
        values = {k: int(row[k]) for k in ("source", "extracted", "parent", "registered", "indexed")
                  if row[k] is not None}
        items.append((inputs, values))
    if export:
        track("au-v2-ingestion", report["run_id"], report["workbook_sha256"], items)
        if "collection_metrics" in report:
            summary = []
            sections = {"collection": report["collection_metrics"]}
            sections.update({key: data["overall"] for key, data in report["cohorts"].items()})
            for group, measures in sections.items():
                for label, metric in measures.items():
                    if metric["rate"] is not None:
                        name = group + "_" + label
                        summary.append(({"id": name}, {name: metric["rate"], "total": metric["total"]}))
            track("au-v2-ingestion-summary", report["run_id"] + "-summary", report["workbook_sha256"], summary)
    return items


def audit(book, groups, evidence, read_rows, fingerprint, args):
    entries = list(references(book, groups, evidence, read_rows))
    if args.approved_only:
        entries = [r for r in entries if r[2]]
    if not entries:
        raise ValueError("No matching evidence. Nothing evaluated.")
    details, stats, inventory_scores = evaluate(entries, args.index)
    if hashlib.sha256(book.read_bytes()).hexdigest() != fingerprint:
        raise ValueError("Workbook changed. Save and retry.")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    report = dict(run_id=run_id, workbook_sha256=fingerprint, collection=COLLECTION,
                  inventory=stats, collection_metrics=inventory_scores, cohorts={}, anchors=details)
    print("Collection (all V2 records)")
    display(inventory_scores)
    for name, approved in [("diagnostic", False), ("approved", True)]:
        rows = [r for r in details if r["approved"] == approved]
        if not rows:
            continue
        summary = scores(rows)
        report["cohorts"][name] = dict(overall=summary, by_format={
            kind: scores([r for r in rows if r["format"] == kind]) for kind in sorted({r["format"] for r in rows})})
        print(name, len(rows), "anchors")
        display(summary)
        print("First failures", dict(Counter(r["failure"] for r in rows if r["failure"])))
    dest = book.parent / "results" / f"ingestion_{run_id}.json"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(dest)
    if args.langfuse:
        experiment(report, export=True)
