"""Phase 3.7. Replay saved child rankings through the first local writer context."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
import sqlite3
from time import perf_counter

import httpx

from app.config import settings
from app.graph.nodes import GraphNodes, sanitize_retrieved_parents
from app.retrieval.calibration import select_evidence
from app.retrieval.parent_expander import AUBankRetriever, ParentExpander
from app.schemas import RetrievedChild
from ingestion import COLLECTION, INDEX
from metrics import contains, normalize, percentile, rate, track
from retrieval import ENDPOINT, anchor_targets, verify_index


class Replay(AUBankRetriever):
    """Only replace search and scoring. Keep production parent ordering and priority sources."""
    enabled = True

    def __init__(self, path, points):
        self.expander = ParentExpander(path)
        self.searcher = self.reranker = self
        self.points = points

    def search(self, **kwargs):
        return [self.points[k] for k in self.row["rrf_ids"]]

    def rerank(self, query, candidates):
        return [self.points[k].model_copy(update={"rerank_score": score})
                for k, score in zip(self.row["reranked_ids"], self.row["cross_scores"], strict=True)]


def load_combined(directory, report, fingerprint, eligible, groups):
    for path in sorted(directory.glob("retrieval_combined_*.json"), reverse=True):
        data = json.loads(path.read_text(encoding="utf8"))
        if (data["workbook_sha256"] != fingerprint or data["ingestion_run"] != report["run_id"]
                or data["collection"] != COLLECTION or data["candidate_depth"] != settings.RRF_TOP_K
                or data["prefetch_per_branch"] != settings.RRF_PREFETCH_LIMIT
                or data["reranker"] != settings.RERANKER_MODEL_NAME
                or data["model"] != dict(dense=settings.DENSE_MODEL_NAME, bm25=settings.SPARSE_MODEL_NAME)):
            continue
        rows = {r["case"]: r for r in data["rows"]}
        if any(c not in rows or rows[c]["targets"] != anchor_targets(refs)
               or rows[c]["question"] != groups[c][0]["message"]
               or rows[c]["approved"] != refs[0]["approved"] for c, refs in eligible.items()):
            continue
        return path.name, {c: rows[c] for c in eligible}
    raise ValueError("Run combined first. No matching Phase 3.6 report covers this selection.")


def load_points(client, rows):
    ids = set()
    for row in rows.values():
        ranked, scores = row["reranked_ids"], row["cross_scores"]
        if (sorted(row["rrf_ids"]) != sorted(ranked) or len(set(ranked)) != len(ranked)
                or len(scores) != len(ranked) or not all(map(math.isfinite, scores))
                or scores != sorted(scores, reverse=True)
                or ranked[:10] != [h["id"] for h in row["top10"]]
                or bool(ranked) != bool(row["rewritten_query"])):
            raise ValueError(f"Invalid replay for {row['case']}")
        ids.update(ranked)
    points = {}
    keys = sorted(ids)
    for i in range(0, len(keys), 100):
        payload = dict(ids=keys[i:i+100], with_payload=True, with_vector=False)
        for p in client.post(ENDPOINT + "/points", json=payload).raise_for_status().json()["result"]:
            key = str(p["id"])
            # RRF order is replayed directly. All parent scores use saved cross-encoder logits.
            points[key] = RetrievedChild(**p["payload"], point_id=key, rrf_score=0, is_page_match=False)
    if set(points) != ids or any(points[h["id"]].record_id != h["record"]
                                for row in rows.values() for h in row["top10"]):
        raise ValueError("V2 candidates changed. Rebuild the combined report.")
    return points


def writer_context(replay, row):
    query = row["rewritten_query"]
    replay.row = row
    start = perf_counter()
    parents = replay.retrieve(query, top_n=settings.FINAL_PARENT_TOP_N).results if query else []
    clean = sanitize_retrieved_parents(parents, query)
    selected = select_evidence(query, clean, settings.RETRIEVAL_CONFIDENCE_THRESHOLD)
    # Preserve record provenance through local_evidence filtering and writer deduplication.
    sources = {}
    for p in selected[:6]:
        for item, text in GraphNodes.local_evidence([p]):
            sources.setdefault((item.url, item.title, text), p.record_id)
    elapsed = round((perf_counter()-start)*1000, 3)
    return parents, clean, selected, sources, elapsed


def score(replay, row, refs):
    parents, clean, selected, sources, elapsed = writer_context(replay, row)
    query = row["rewritten_query"]

    def texts(items, child=True):
        return [(p.record_id, normalize(p.full_text), normalize(p.matched_child_text) if child else "")
                for p in items]
    stages = dict(parent=texts(parents, False), sanitized=texts(clean), selected=texts(selected),
                  final=[(rid, normalize(text), "") for (_, _, text), rid in sources.items()])
    details = []
    for ref in refs:
        def matches(body):
            return contains(body, ref["anchor"])
        checks = {name: any(rid in ref["records"] and (matches(body) or matches(extra))
                            for rid, body, extra in items) for name, items in stages.items()}
        hits = [i for i, pid in enumerate(row["reranked_ids"], 1) if pid in ref["points"]]
        checks.update(child10=bool(hits and hits[0] <= 10), child_pool=bool(hits))
        failure = None
        if not checks["final"]:
            if not query:
                failure = row["rewrite_status"]
            elif not checks["parent"]:
                failure = "parent_selection" if hits else "candidate_miss"
            elif not checks["sanitized"]:
                failure = "sanitization"
            elif not checks["selected"]:
                failure = "confidence"
            else:
                failure = "writer_format"
        details.append(dict(evidence=ref["evidence"], number=ref["anchor_number"], **checks,
                            text_any_source=any(matches(body) for _, body, _ in stages["final"]),
                            failure=failure))
    return dict(case=row["case"], language=row["language"], approved=row["approved"],
                format=row["format"], rewrite_status=row["rewrite_status"], anchors=details,
                parents=[p.parent_id for p in parents], selected=[p.parent_id for p in selected],
                source_records=list(sources.values()), context_chars=sum(len(k[2]) for k in sources),
                context_ms=elapsed, duplicates_removed=len(GraphNodes.local_evidence(selected[:6]))-len(sources))

STAGES = ("child10", "child_pool", "parent", "sanitized", "selected", "final", "text_any_source")


def summary(rows):
    anchors = [a for r in rows for a in r["anchors"]]
    return dict(cases=len(rows), stages={k: rate([a[k] for a in anchors]) for k in STAGES},
                complete=rate([all(a["final"] for a in r["anchors"]) for r in rows]),
                empty=sum(not r["source_records"] for r in rows),
                recovered=sum(a["final"] and not a["child10"] for a in anchors),
                lost=sum(not a["final"] and a["child10"] for a in anchors),
                failures=dict(Counter(a["failure"] for a in anchors if a["failure"])),
                timings_ms={str(p): percentile([r["context_ms"] for r in rows if r["rewrite_status"] == "ready"], p)
                            for p in (50, 95)})


def evaluate_context(directory, book, groups, fingerprint, args, eligible, report, excluded, unavailable):
    source, saved = load_combined(directory, report, fingerprint, eligible, groups)
    path = INDEX / "parent_chunks.db"
    if not path.is_file():
        raise ValueError("Missing V2 parent database")
    started = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    with httpx.Client(trust_env=False, timeout=30) as client:
        verify_index(client, report, eligible, "combined")
        points = load_points(client, saved)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        mapping = dict(db.execute("SELECT parent_id, record_id FROM parent_chunks"))
    links = rate([mapping.get(p.parent_id) == p.record_id for p in points.values()])
    print(source, "unique child links", links)
    replay = Replay(path, points)
    rows = [score(replay, saved[c], refs) for c, refs in eligible.items()]
    if hashlib.sha256(book.read_bytes()).hexdigest() != fingerprint:
        raise ValueError("Workbook changed during evaluation")
    cohorts = {}
    for name, flag in (("approved", True), ("diagnostic", False)):
        sub = [r for r in rows if r["approved"] == flag]
        if not sub:
            continue
        stats = cohorts[name] = summary(sub)
        for key in ("language", "format"):
            stats[key] = {v: summary([r for r in sub if r[key] == v]) for v in sorted({r[key] for r in sub})}
        print(name, stats["stages"], stats["failures"], "empty", stats["empty"])
    dest = directory / f"retrieval_context_{started}.json"
    result = dict(method="context", run_id=started, workbook_sha256=fingerprint,
                  ingestion_run=report["run_id"], collection=COLLECTION, source=source,
                  parent_limit=settings.FINAL_PARENT_TOP_N, threshold=settings.RETRIEVAL_CONFIDENCE_THRESHOLD,
                  excluded=dict(excluded), unavailable=unavailable, links=links, cohorts=cohorts, rows=rows)
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    print(dest)
    if args.langfuse:
        items = [({"id": r["case"], "approved": r["approved"], "format": r["format"]},
                  {"context_" + k: rate([a[k] for a in r["anchors"]])["rate"] for k in STAGES}) for r in rows]
        track("au-v2-context", started, fingerprint, items)
