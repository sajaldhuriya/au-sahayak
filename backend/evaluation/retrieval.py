"""Evaluate dense, BM25 native Qdrant RRF and cross-encoder reranking with the same first-turn labels."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from time import perf_counter

import httpx

from ingestion import COLLECTION
from metrics import contains, normalize, rank_scores, retrieval_summary, track

ENDPOINT = "http://127.0.0.1:6337/collections/" + COLLECTION


def load_labels(directory, fingerprint, groups, evidence, args):
    """Only use a full ingestion report from this workbook and V2 collection."""
    labels = defaultdict(list)
    excluded = Counter()
    for cid, turns in groups.items():
        first = turns[0]
        if args.case and cid != args.case:
            continue
        if first["batch"] == "Website" and args.batch != "Website":
            continue
        if args.batch and first["batch"] != args.batch:
            continue
        ready = all(t["ready"] for t in turns)
        if (args.approved_only or first["batch"] == "Website") and not ready:
            excluded["unapproved"] += 1
            continue
        excluded["history_required"] += len(turns) - 1
        if first["action"].casefold() != "answer" or not first["urls"]:
            excluded["no_retrieval_target"] += 1
            continue
        labels[cid] = []
    if not labels:
        raise ValueError("No eligible first-turn questions in this selection")
    for path in sorted(directory.glob("ingestion_*.json"), reverse=True):
        report = json.loads(path.read_text(encoding="utf8"))
        if (report["workbook_sha256"] == fingerprint and report["collection"] == COLLECTION
                and "qdrant" in report["inventory"] and "collection_metrics" in report):
            break
    else:
        raise ValueError("Run ingestion --index on the current workbook first")
    for row in report["anchors"]:
        cid = row["case"]
        if cid not in labels:
            continue
        ref = evidence.get(row["evidence"])
        if ref and int(ref["Turn"]) != 1:
            continue
        labels[cid].append(row)
    missing = [cid for cid, rows in labels.items() if not rows]
    if missing:
        raise ValueError(f"Missing labels for {missing[:5]}. Run ingestion --index without filters.")
    return labels, excluded, report


def verify_index(client, report, labels, method):
    """Check label targets before scoring. Never pass them into the search request."""
    params = client.get(ENDPOINT).raise_for_status().json()["result"]["config"]["params"]
    dimension = params["vectors"]["dense"]["size"]
    if method in {"bm25", "rrf", "rerank", "rewrite", "combined"} and str(params.get("sparse_vectors", {}).get("sparse", {}).get("modifier")).lower() != "idf":
        raise ValueError("V2 sparse index needs the IDF modifier for BM25")
    count = client.post(ENDPOINT + "/points/count", json={"exact": True}).raise_for_status().json()["result"]["count"]
    if count != report["inventory"]["qdrant"]["live"] or not count:
        raise ValueError("V2 inventory changed. Run ingestion --index again.")
    targets = defaultdict(list)
    for rows in labels.values():
        for row in rows:
            for pid in row["points"]:
                targets[pid].append(row)
    ids = sorted(targets)
    for start in range(0, len(ids), 128):
        batch = ids[start:start+128]
        body = {"ids": batch, "with_payload": ["record_id", "text"], "with_vector": False}
        points = client.post(ENDPOINT + "/points", json=body).raise_for_status().json()["result"]
        if {str(p["id"]) for p in points} != set(batch):
            raise ValueError("Missing label targets. Run ingestion --index again.")
        for point in points:
            payload = point["payload"]
            text = normalize(payload["text"].partition("\n")[2])
            for row in targets[str(point["id"])]:
                if payload["record_id"] not in row["records"] or not contains(text, row["anchor"]):
                    raise ValueError("Stale label targets. Run ingestion --index again.")
    return dimension


def query(client, encoders, question, dimension, method, prefetch_limit, reranker=None, depth=10):
    """Mirror the app's global RRF pass. Only the first ten results are scored."""
    start = perf_counter()
    branches = []
    for using, encoder in encoders.items():
        raw = next(encoder.embed([question]))
        if using == "sparse":
            vector = {"indices": raw.indices.tolist(), "values": raw.values.tolist()}
            if not vector["indices"]:
                continue
        else:
            vector = raw.tolist()
            if len(vector) != dimension:
                raise ValueError("Query vector dimension differs from V2")
        branches.append({"query": vector, "using": using})
    encoded = perf_counter()
    if not branches:
        return [], dict(embedding_ms=round((encoded-start)*1000, 3), search_ms=0,
                        latency_ms=round((encoded-start)*1000, 3), empty_query=True)
    if method in {"rrf", "rerank", "rewrite", "combined"} and len(branches) == 2:
        body = {"prefetch": [dict(b, limit=prefetch_limit) for b in branches], "query": {"fusion": "rrf"}}
    else:
        body = branches[0]
    body.update(limit=depth, with_vector=False,
                with_payload=True if reranker else ["record_id", "base_url", "sub_topic"])
    result = client.post(ENDPOINT + "/points/query", json=body).raise_for_status().json()["result"]["points"]
    searched = perf_counter()
    details = {}
    if reranker is not None:
        import math
        from app.schemas import RetrievedChild
        by_id = {str(p["id"]): p for p in result}
        children = [RetrievedChild(**p["payload"], point_id=pid, rrf_score=p["score"],
                                   is_page_match=False) for pid, p in by_id.items()]
        rank_start = perf_counter()
        ranked = reranker.rerank(question, children)
        rank_ms = (perf_counter() - rank_start)*1000
        if (len(result) != len(ranked) or set(by_id) != {c.point_id for c in ranked}
                or any(c.rerank_score is None or not math.isfinite(c.rerank_score) for c in ranked)):
            raise ValueError("Incomplete cross-encoder scores. Refusing to report RRF fallback.")
        details = dict(rrf_ids=list(by_id), rerank_ms=round(rank_ms, 3),
                       reranked_ids=[c.point_id for c in ranked],
                       cross_scores=[c.rerank_score for c in ranked])
        result = [dict(by_id[c.point_id], score=c.rerank_score) for c in ranked[:10]]
    elapsed = perf_counter()
    hits = [dict(id=str(p["id"]), score=p["score"], record=p["payload"]["record_id"],
                 url=p["payload"]["base_url"], section=p["payload"]["sub_topic"]) for p in result]
    return hits, dict(**details, branches=len(branches), embedding_ms=round((encoded-start)*1000, 3),
                      search_ms=round((searched-encoded)*1000, 3), latency_ms=round((elapsed-start)*1000, 3))


def summarize(rows):
    result = {"overall": retrieval_summary(rows)}
    for field in ("language", "format", "batch", "wording"):
        result[field] = {k: retrieval_summary([r for r in rows if r[field] == k])
                         for k in sorted({r[field] for r in rows})}
    return result


def compare_baseline(directory, current, method):
    """Pair only identical evaluation inputs and labels, irrespective of row order."""
    rows = current["rows"]
    candidate = current["method"]
    for file in sorted(directory.glob(f"retrieval_{method}_*.json"), reverse=True):
        base = json.loads(file.read_text(encoding="utf8"))
        if method == "rewrite" and file.name != current["rewrite_source"]:
            continue
        if method == "rerank" and candidate == "combined" and any(
                base[k] != current[k] for k in ("candidate_depth", "reranker")):
            continue
        if candidate in {"rrf", "rerank", "rewrite", "combined"}:
            expected = current["model"] if method in {"rrf", "rerank", "rewrite"} else current["model"][method]
            if expected != base["model"]:
                continue
            if method in {"rrf", "rerank", "rewrite"} and current["prefetch_per_branch"] != base["prefetch_per_branch"]:
                continue
        if any(base[k] != current[k] for k in ("workbook_sha256", "collection", "ingestion_run")):
            continue
        prior = {r["case"]: r for r in base["rows"]}
        if len(prior) != len(rows) or any(r["case"] not in prior or
                any(prior[r["case"]][k] != r[k] for k in ("question", "targets", "approved")) for r in rows):
            continue
        comparison = {"baseline": file.name, "cohorts": {}}
        for group, summary in current["cohorts"].items():
            cohort = [r for r in rows if r["approved"] == (group == "approved")]
            overlap = {k: [] for k in ("both", method + "_only", candidate + "_only", "neither")}
            for row in cohort:
                previous = prior[row["case"]]
                a, b = previous["first_rank"], row["first_rank"]
                key = ("both" if b else method + "_only") if a else (candidate + "_only" if b else "neither")
                overlap[key].append(row["case"])
                row[method + "_rank"] = a
            baseline = base["cohorts"][group]["overall"]
            delta = {k: round(summary["overall"][k] - baseline[k], 6)
                     for k in ("hit_at_1", "hit_at_5", "recall_at_5", "recall_at_10", "mrr_at_10")}
            comparison["cohorts"][group] = {method: baseline, "delta": delta, "overlap_at_10": overlap}
            print(group, candidate, "minus", method, delta, "top 10", {k: len(v) for k, v in overlap.items()})
        print("Compared with", file.name)
        return comparison
    print(f"No matching {method} baseline. Run {method} then {candidate} with identical flags.")
    return None


def rewrite_queries(directory, groups, eligible, fingerprint):
    """Use production routing and translation without page, answer or evidence inputs."""
    from concurrent.futures import ThreadPoolExecutor
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    from app.deepseek_live import DeepSeekLive, LiveSettings
    from app.graph.nodes import AgentState, GraphNodes, rag_prompts, validate_user_input
    from app.observability import turn_metrics, turn_trace

    key = LiveSettings().DEEPSEEK_API_KEY
    if not key.get_secret_value().strip():
        raise ValueError("Set DEEPSEEK_API_KEY in the root .env")
    os.environ.update(AU_TRACE_MODE="development", AU_TRACE_EXPORT="off")
    client = DeepSeekLive(key)
    nodes = GraphNodes(retriever=object(), web_fallback=SimpleNamespace(),
                       cluster_manager=object(), live_client=client)
    version = hashlib.sha256((rag_prompts.ROUTER + rag_prompts.TRANSLATE +
                              client.model + fingerprint).encode()).hexdigest()
    cache = directory / ("rewrite_" + version[:20] + ".json")
    results = json.loads(cache.read_text(encoding="utf8")) if cache.exists() else {}

    def one(cid):
        first = groups[cid][0]
        checked = validate_user_input(first["message"])
        question = checked.sanitized_query
        if checked.blocked or checked.pii_redacted or not question:
            return dict(rewrite_status="input_guard", rewritten_query="", router_query=None,
                        rewrite_ms=0, llm_calls=0, input_tokens=0, cached_tokens=0,
                        output_tokens=0, missing_usage=0)
        state = AgentState(session_id=cid, user_query=question, sanitized_query=question,
                           language=first["language"])
        with turn_trace(cid, synthetic_case=cid, folder=folder) as trace:
            start = perf_counter()
            route = nodes.classify_turn_node(state)
            state = state.model_copy(update=route)
            if state.classifier != "deepseek":
                codes = [e.details.get("status_code") for e in trace.events if e.stage == "deepseek.timing"]
                raise ValueError(f"{cid}: DeepSeek routing unavailable. HTTP {codes}. Check quota or output.")
            status = "clarification" if state.needs_clarification else state.intent
            text = ""
            if status == "faq_inquiry":
                text = nodes.english_search(state, state.search_query or question)
                status = "ready" if text else "no_english_query"
            elapsed = round((perf_counter()-start)*1000, 3)
            metrics = turn_metrics()
            return dict(rewrite_status=status, rewritten_query=text, router_query=state.search_query,
                        rewrite_ms=elapsed, **{k: metrics[k] for k in
                        ("llm_calls", "input_tokens", "output_tokens", "cached_tokens", "missing_usage")})

    tmp = cache.with_suffix(".tmp")
    if tmp.exists():
        try:
            saved = json.loads(tmp.read_text(encoding="utf8"))
            if all(saved.get(k) == v for k, v in results.items()):
                tmp.replace(cache)
                results = saved
        except json.JSONDecodeError:
            pass
    pending = [cid for cid in eligible if cid not in results]
    print("DeepSeek rewrites needed", len(pending), "of", len(eligible))
    try:
        with TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=4) as pool:
            for i in range(0, len(pending), 4):
                batch = pending[i:i+4]
                jobs = {cid: pool.submit(one, cid) for cid in batch}
                failed = []
                for cid, job in jobs.items():
                    if job.exception():
                        failed.append(job.exception())
                        continue
                    results[cid] = job.result()
                tmp.write_text(json.dumps(results, ensure_ascii=False), encoding="utf8")
                for attempt in range(6):
                    try:
                        tmp.replace(cache)
                        break
                    except PermissionError:
                        if attempt == 5:
                            raise
                        from time import sleep
                        sleep(0.1 * 2**attempt)
                if failed:
                    raise failed[0]
                if i % 20 == 0:
                    print("Rewritten", i+len(batch), "/", len(pending))
    finally:
        client.close()
    return results, dict(model=client.model, cache=cache.name, fingerprint=version)


def saved_rewrites(directory, fingerprint, ingestion, eligible, groups, models, prefetch):
    """Replay Phase 3.5 verbatim. Never issue new provider requests here."""
    fields = ("rewrite_status", "rewritten_query", "router_query", "rewrite_ms",
              "llm_calls", "input_tokens", "cached_tokens", "output_tokens", "missing_usage")
    for path in sorted(directory.glob("retrieval_rewrite_*.json"), reverse=True):
        data = json.loads(path.read_text(encoding="utf8"))
        if (data["workbook_sha256"] != fingerprint or data["collection"] != COLLECTION
                or data["ingestion_run"] != ingestion or data["model"] != models
                or data["prefetch_per_branch"] != prefetch):
            continue
        rows = {r["case"]: r for r in data["rows"]}
        if rows.keys() != eligible.keys() or any(
                rows[c]["question"] != groups[c][0]["message"] or
                rows[c]["language"] != groups[c][0]["language"] or
                rows[c]["approved"] != refs[0]["approved"] or
                rows[c]["targets"] != anchor_targets(refs) for c, refs in eligible.items()):
            continue
        print("Replaying", path.name, "without provider calls")
        return ({c: {k: r[k] for k in fields} for c, r in rows.items()}, data["rewriter"], path.name)
    raise ValueError("Run rewrite with identical flags and index before combined")


def anchor_targets(refs):
    return {r["evidence"] + "-" + str(r["anchor_number"]): r["points"] for r in refs}


def selective_replay(directory, fingerprint, ingestion, eligible):
    """Compare rankings from a single frozen pool. No model or database calls."""
    import math

    for path in sorted(directory.glob("retrieval_combined_*.json"), reverse=True):
        source = json.loads(path.read_text(encoding="utf8"))
        if (source["workbook_sha256"] != fingerprint or source["collection"] != COLLECTION
                or source["ingestion_run"] != ingestion):
            continue
        saved = {r["case"]: r for r in source["rows"]}
        if len(saved) == len(source["rows"]) and eligible.keys() <= saved.keys():
            break
    else:
        raise ValueError("No matching combined retrieval report covers this selection")

    # The older combined format stored record metadata for the final ten only.
    # Join metadata by point ID, never borrow order or scores from another run.
    rewrite = json.loads((directory / Path(source["rewrite_source"]).name).read_text(encoding="utf8"))
    for key in ("collection", "ingestion_run", "workbook_sha256", "model", "prefetch_per_branch"):
        if rewrite[key] != source[key]:
            raise ValueError(f"Incompatible rewrite snapshot: {key}")
    records = {}
    for report in (source, rewrite):
        for row in report["rows"]:
            for hit in row["top10"]:
                if records.setdefault(hit["id"], hit["record"]) != hit["record"]:
                    raise ValueError("Conflicting record metadata")

    pairs = []
    for cid, refs in eligible.items():
        row = saved[cid]
        pool, ranked = row["rrf_ids"], row["reranked_ids"]
        ms = row["rerank_ms"]
        if (row["targets"] != anchor_targets(refs) or row["approved"] != refs[0]["approved"]
                or len(set(pool)) != len(pool) or Counter(pool) != Counter(ranked)
                or [h["id"] for h in row["top10"]] != ranked[:10]
                or bool(pool) != bool(row["rewritten_query"])
                or (pool and (ms is None or not math.isfinite(ms) or ms < 0))):
            raise ValueError(f"Invalid paired evidence for {cid}")
        if any(not records.get(pid) for pid in pool[:2]):
            raise ValueError(f"Cannot identify leading records for {cid}")
        selective = len(pool) >= 2 and records[pool[0]] != records[pool[1]]
        pair = {key: row[key] for key in ("case", "approved", "language", "format", "rewrite_status")}
        pair["candidates"] = len(pool)
        for policy, apply in (("rrf", False), ("selective", selective), ("always", bool(pool))):
            cost = ms if apply else 0
            pair[policy] = dict(**rank_scores(ranked if apply else pool, row["targets"]),
                                reranked=apply, rerank_ms=cost, embedding_ms=row["embedding_ms"],
                                search_ms=row["search_ms"],
                                latency_ms=row["latency_ms"] - (ms or 0) + cost)
        pairs.append(pair)

    def summary(rows):
        result = {}
        for policy in ("rrf", "selective", "always"):
            arm = [p[policy] for p in rows]
            diffs = [p[policy]["rr_at_10"] - p["rrf"]["rr_at_10"] for p in rows]
            result[policy] = dict(**retrieval_summary(arm), calls=sum(r["reranked"] for r in arm),
                                  rerank_seconds=round(sum(r["rerank_ms"] for r in arm)/1000, 3),
                                  improved=sum(d > 0 for d in diffs), worsened=sum(d < 0 for d in diffs))
        return result

    cohorts = {}
    for flag, label in ((False, "diagnostic"), (True, "approved")):
        rows = [p for p in pairs if p["approved"] == flag]
        if not rows:
            continue
        cohorts[label] = {"overall": summary(rows)}
        for field in ("language", "format"):
            cohorts[label][field] = {key: summary([p for p in rows if p[field] == key])
                                     for key in sorted({p[field] for p in rows})}
        for policy, stats in cohorts[label]["overall"].items():
            print(label, policy, stats)

    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = dict(method="selective", run_id=run, source=path.name, workbook_sha256=fingerprint,
                  ingestion_run=ingestion, collection=COLLECTION, reranker=source["reranker"],
                  candidate_depth=source["candidate_depth"], new_llm_calls=0,
                  rule="Rerank when the first two RRF points have distinct record IDs",
                  latency="Estimated from shared combined timings minus skipped reranking",
                  cohorts=cohorts, rows=pairs)
    dest = directory / f"retrieval_selective_{run}.json"
    dest.write_text(json.dumps(output, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf8")
    print(dest)


def evaluate(book, groups, evidence, fingerprint, args):
    directory = book.parent / "results"
    labels, excluded, report = load_labels(directory, fingerprint, groups, evidence, args)
    if args.limit is not None:
        if args.limit <= 0:
            raise ValueError("Use a positive limit")
        labels = dict(list(labels.items())[:args.limit])
    eligible = {}
    unavailable = {}
    for cid, refs in labels.items():
        failures = [r["evidence"] for r in refs if not r["end_to_end"] or not r["points"]]
        if failures:
            unavailable[cid] = failures
        else:
            eligible[cid] = refs
    print("Excluded", dict(excluded), "unavailable strict targets", unavailable)
    if not eligible:
        raise ValueError("No complete indexed evidence for the selected cases")
    if args.command == "selective":
        return selective_replay(directory, fingerprint, report["run_id"], eligible)
    os.environ["HF_HUB_OFFLINE"] = "1"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.config import settings
    if args.command == "generation":
        from generation import evaluate_generation
        return evaluate_generation(directory, book, groups, evidence, fingerprint, args, eligible, report)
    if args.command == "context":
        from context_eval import evaluate_context
        return evaluate_context(directory, book, groups, fingerprint, args, eligible, report, excluded, unavailable)
    from fastembed import TextEmbedding, SparseTextEmbedding
    method = args.command
    models = {"dense": settings.DENSE_MODEL_NAME, "bm25": settings.SPARSE_MODEL_NAME}
    if method != "dense" and models["bm25"].lower() != "qdrant/bm25":
        raise ValueError("Expected Qdrant/bm25 for this experiment")
    model = models if method in {"rrf", "rerank", "rewrite", "combined"} else models[method]
    reranker, depth = None, 10
    if method in {"rerank", "combined"}:
        from app.retrieval.reranker import CrossEncoderReranker
        reranker = CrossEncoderReranker()
        if not reranker.enabled or reranker.model is None:
            raise ValueError("Enable and cache the configured cross-encoder first")
        depth = settings.RRF_TOP_K
        if depth < 10:
            raise ValueError("RRF_TOP_K must support the top-ten evaluation")
    prefetch = settings.RRF_PREFETCH_LIMIT
    if method == "combined":
        rewrites, meta, source = saved_rewrites(directory, fingerprint, report["run_id"],
                                                eligible, groups, models, prefetch)
    started = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    rows = []
    with httpx.Client(trust_env=False, timeout=30) as client:
        dimension = verify_index(client, report, eligible, method)
        encoders = {}
        if method in {"dense", "rrf", "rerank", "rewrite", "combined"}:
            encoders["dense"] = TextEmbedding(model_name=models["dense"], local_files_only=True)
        if method in {"bm25", "rrf", "rerank", "rewrite", "combined"}:
            encoders["sparse"] = SparseTextEmbedding(model_name=models["bm25"], local_files_only=True)
        query(client, encoders, "warm up", dimension, method, prefetch, reranker, depth)
        if method == "rewrite":
            rewrites, meta = rewrite_queries(directory, groups, eligible, fingerprint)
        for cid, refs in eligible.items():
            first = groups[cid][0]
            question = first["message"]
            extra = rewrites[cid] if method in {"rewrite", "combined"} else {}
            search = extra.get("rewritten_query", question)
            if search:
                hits, timings = query(client, encoders, search, dimension, method, prefetch, reranker, depth)
            else:
                hits, timings = [], dict(embedding_ms=0, search_ms=0, latency_ms=0, branches=0)
                if reranker:
                    timings.update(rrf_ids=[], reranked_ids=[], cross_scores=[], rerank_ms=None)
            if extra:
                timings.update(extra, retrieval_ms=timings["latency_ms"])
                timings["latency_ms"] += extra["rewrite_ms"]
            targets = anchor_targets(refs)
            scored = rank_scores([h["id"] for h in hits], targets)
            urls = {r["url"].split("#")[0].rstrip("/") for r in refs}
            same_source = next((i for i, h in enumerate(hits, 1) if h["url"].rstrip("/") in urls), None)
            copied = any(normalize(evidence.get(r["evidence"], {}).get("Question or page", "")) ==
                         normalize(question) for r in refs)
            rows.append(dict(case=cid, question=question, language=first["language"], batch=first["batch"],
                             approved=refs[0]["approved"], wording="verbatim" if copied else "other",
                             format=refs[0]["format"], targets=targets, top10=hits,
                             first_url_rank=same_source, **scored, **timings))
            if len(rows) % 25 == 0:
                print("Scored", len(rows), "/", len(eligible))
    if hashlib.sha256(book.read_bytes()).hexdigest() != fingerprint:
        raise ValueError("Workbook changed during evaluation")
    cohorts = {}
    for cohort, flag in (("approved", True), ("diagnostic", False)):
        subset = [r for r in rows if r["approved"] == flag]
        if subset:
            cohorts[cohort] = summarize(subset)
            print(cohort, cohorts[cohort]["overall"])
    output = dict(method=method, model=model, dimension=dimension if method != "bm25" else None, collection=COLLECTION,
                  run_id=started, ingestion_run=report["run_id"], workbook_sha256=fingerprint,
                  excluded=dict(excluded), unavailable=unavailable, cohorts=cohorts, rows=rows)
    if method in {"rewrite", "combined"}:
        from metrics import percentile
        output.update(prefetch_per_branch=prefetch, rewriter=meta)
        if method == "combined":
            output.update(rewrite_source=source, new_llm_calls=0, candidate_depth=depth,
                          reranker=settings.RERANKER_MODEL_NAME)
        baselines = ["dense", "bm25", "rrf", "rerank"]
        if method == "combined":
            baselines.append("rewrite")
        output["comparison"] = {m: compare_baseline(directory, output, m) for m in baselines}
        for group, summary in cohorts.items():
            subset = [r for r in rows if r["approved"] == (group == "approved")]
            summary["routes"] = dict(Counter(r["rewrite_status"] for r in subset))
            summary["usage"] = {k: sum(r[k] for r in subset) for k in
                                ("input_tokens", "cached_tokens", "output_tokens", "llm_calls", "missing_usage")}
            if method == "combined":
                summary["replayed_usage"] = summary.pop("usage")
                summary["retrieval_ms"] = {f"p{p}": percentile([r["retrieval_ms"] for r in subset], p)
                                           for p in (50, 95)}
            summary["rewrite_ms"] = {f"p{p}": percentile([r["rewrite_ms"] for r in subset], p)
                                     for p in (50, 95)}
            print(group, summary["routes"], summary.get("usage", "replay"), summary["rewrite_ms"])
    if method == "bm25":
        output["comparison"] = compare_baseline(directory, output, "dense")
    if method == "rrf":
        output["prefetch_per_branch"] = prefetch
        output["comparison"] = {m: compare_baseline(directory, output, m) for m in ("dense", "bm25")}
        if all(output["comparison"].values()):
            for summary_name, summary in cohorts.items():
                subset = [r for r in rows if r["approved"] == (summary_name == "approved")]
                summary["gained_vs_union"] = [r["case"] for r in subset if r["first_rank"]
                                              and not (r["dense_rank"] or r["bm25_rank"])]
                summary["lost_vs_union"] = [r["case"] for r in subset if not r["first_rank"]
                                            and (r["dense_rank"] or r["bm25_rank"])]
    if method in {"rerank", "combined"}:
        from metrics import percentile
        output.update(prefetch_per_branch=prefetch, candidate_depth=depth, reranker=settings.RERANKER_MODEL_NAME)
        if method == "rerank":
            output["comparison"] = {m: compare_baseline(directory, output, m) for m in ("dense", "bm25", "rrf")}
        for row in rows:
            row["before"] = rank_scores(row["rrf_ids"], row["targets"])
        for group, summary in cohorts.items():
            subset = [r for r in rows if r["approved"] == (group == "approved")]
            times = [r["rerank_ms"] for r in subset if r["rerank_ms"] is not None]
            summary["reranked_count"] = len(times)
            summary["rerank_ms"] = {f"p{p}": percentile(times, p) if times else None
                                    for p in (50, 95)}
            summary["paired_rrf"] = {}
            for k in (1, 5, 10):
                changes = defaultdict(list)
                for r in subset:
                    before = (r["before"]["first_rank"] or 11) <= k
                    after = (r["first_rank"] or 11) <= k
                    change = ("retained" if after else "lost") if before else ("gained" if after else "missed")
                    changes[change].append(r["case"])
                summary["paired_rrf"][k] = changes
                print(group, "paired at", k, {key: len(ids) for key, ids in changes.items()})
            print("Cross-encoder ms", summary["rerank_ms"])
    dest = directory / f"retrieval_{method}_{started}.json"
    dest.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf8")
    print(dest)
    if args.langfuse:
        items = [({"id": r["case"], "approved": r["approved"], "format": r["format"]},
                  {k: r[k] for k in ("hit_at_1", "hit_at_5", "recall_at_5", "recall_at_10",
                                     "rr_at_10", "latency_ms")}) for r in rows]
        track(f"au-v2-{method}", started, fingerprint, items)
