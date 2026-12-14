"""Evaluate scraper evidence and Qdrant hybrid first-stage retrieval for every QA row."""
import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path
from time import perf_counter

from qdrant_client import models

from faq_dataset import OUTPUT, ROOT, normalized

sys.path.insert(0, str(ROOT / "backend"))
from app.config import settings
from app.retrieval.qdrant_hybrid import HybridSearcher


def canonical(url: str) -> str:
    return url.split("#", 1)[0].rstrip("/")


def source_index():
    parents = {}
    by_url = defaultdict(list)
    with sqlite3.connect(settings.PARENT_DB_PATH.as_uri() + "?mode=ro", uri=True) as db:
        for parent_id, url, body in db.execute("SELECT parent_id, url, full_text FROM parent_chunks"):
            parents[parent_id] = normalized(body)
            by_url[canonical(url)].append(parent_id)
    return parents, by_url


def run(dataset: Path, report_path: Path, batch_size: int, limit: int | None):
    rows = [json.loads(line) for line in dataset.read_text(encoding="utf-8").splitlines() if line]
    if limit:
        rows = rows[:limit]
    begin = perf_counter()
    parents, by_url = source_index()
    searcher = HybridSearcher()
    stats = Counter()
    misses = Counter()
    source_misses = []
    for start in range(0, len(rows), batch_size):
        group = rows[start:start + batch_size]
        queries = [row["question"] for row in group]
        dense = list(searcher.dense_model.embed(queries, batch_size=batch_size))
        sparse = list(searcher.sparse_model.embed(queries, batch_size=batch_size))
        requests = [
            models.QueryRequest(
                prefetch=[
                    models.Prefetch(query=d.tolist(), using="dense", limit=settings.RRF_PREFETCH_LIMIT),
                    models.Prefetch(query=models.SparseVector(indices=s.indices.tolist(), values=s.values.tolist()),
                                    using="sparse", limit=settings.RRF_PREFETCH_LIMIT),
                ],
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=settings.RRF_TOP_K,
                with_payload=["url", "parent_id"],
            )
            for d, s in zip(dense, sparse, strict=True)
        ]
        results = searcher.client.query_batch_points(searcher.collection_name, requests)
        for row, result in zip(group, results, strict=True):
            wanted = canonical(row["source_url"])
            excerpt = normalized(row["answer"])
            stats["indexed_source"] += bool(by_url.get(wanted))
            stats["indexed_evidence"] += any(excerpt in parents[pid] for pid in by_url.get(wanted, ()))
            hits = [point.payload or {} for point in result.points]
            rank = next((index for index, hit in enumerate(hits, 1)
                         if canonical(hit.get("url", "")) == wanted), None)
            stats["source_at_5"] += bool(rank and rank <= 5)
            stats["source_at_retrieval_limit"] += rank is not None
            stats["evidence_at_retrieval_limit"] += any(
                canonical(hit.get("url", "")) == wanted
                and excerpt in parents.get(hit.get("parent_id", ""), "") for hit in hits
            )
            if rank is None:
                misses[row["category"]] += 1
                if len(source_misses) < 20:
                    source_misses.append({"id": row["id"], "question": row["question"], "source_url": row["source_url"]})
        checked = min(start + batch_size, len(rows))
        if checked == len(rows) or (start // batch_size + 1) % 10 == 0:
            print(f"Checked {checked}/{len(rows)} first-stage results", flush=True)
    report = {
        "questions_checked": len(rows),
        "collection": searcher.collection_name,
        "retrieval_limit": settings.RRF_TOP_K,
        "method": "Live dense + sparse Qdrant RRF using the dataset question. No query rewrite, reranker or answer model.",
        "counts": {key: stats[key] for key in ("indexed_source", "indexed_evidence", "source_at_5",
                                                "source_at_retrieval_limit", "evidence_at_retrieval_limit")},
        "source_misses_by_category": dict(misses.most_common()),
        "example_source_misses": source_misses,
        "seconds": round(perf_counter() - begin, 1),
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "example_source_misses"}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=OUTPUT)
    parser.add_argument("--report", type=Path, default=OUTPUT.with_name("au_qa_5000_report.json"))
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    run(args.dataset, args.report, args.batch_size, args.limit)
