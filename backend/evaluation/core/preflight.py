"""Step 3. From backend run python -m evaluation.core.preflight with the local stack up.
Uses a synthetic chat session, configured LLM and public search providers.
No quality scoring or ingestion. Only test cache writes go to a temporary DB.
"""
import json
import logging
import re
import math
import secrets
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .storage import DEFAULT_ROOT, write_json
from app.config import settings

ORIGIN = "http://localhost:5173"
API = "http://127.0.0.1:8001"
VECTOR = "http://127.0.0.1:6333"
QUERY = "What is the minimum balance for AU Women Savings Account?"
PAGE = {"pageKey": "home"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def get(client, path):
    return client.get(path).raise_for_status()


def public_turn(client):
    created = client.post("/v1/chat/sessions", json={"language": "en", "pageContext": PAGE})
    created.raise_for_status()
    path = created.headers["Location"]
    headers = {"X-CSRF-Token": created.headers["X-CSRF-Token"]}
    try:
        submitted = client.post(path + "/turns",
                                json={"pageContext": PAGE, "input": {"type": "text", "text": QUERY}},
                                headers={**headers, "Idempotency-Key": secrets.token_hex(16)})
        submitted.raise_for_status()
        deadline = time.monotonic() + 95
        while time.monotonic() < deadline:
            turn = get(client, submitted.headers["Location"]).json()
            if turn["status"] == "complete":
                return turn["answer"]
            require(turn["status"] != "failed", "Turn failed")
            time.sleep(0.6)
        raise TimeoutError()
    finally:
        client.delete(path, headers=headers).raise_for_status()


def web_check():
    from app.retrieval.web_search_tool import AUBankWebFallback, is_au_bank_url
    failures = []
    providers = []

    class ProviderLog(logging.Handler):
        def emit(self, record):
            if record.msg == "Search provider %s unavailable (%s)." and record.args:
                failures.append(list(record.args))
            elif record.msg == "AU web evidence from %s":
                providers.append(record.args[0])

    log = logging.getLogger("app.retrieval.web_search_tool")
    old = log.level
    handler = ProviderLog()
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        hits = AUBankWebFallback().search("AU Small Finance Bank savings account")
    finally:
        log.removeHandler(handler)
        log.setLevel(old)
    valid = sum(bool(h.snippet) and is_au_bank_url(h.url) for h in hits)
    return ("pass" if valid else "degraded"), dict(verified_pages=valid, provider_errors=failures,
                                                    providers=providers, urls=[hit.url for hit in hits])


def main():
    started = datetime.now(timezone.utc)
    folder = DEFAULT_ROOT / "00_observability/runs" / started.strftime("preflight_%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True)
    print(folder, flush=True)
    checks = {}
    baseline = DEFAULT_ROOT / "baselines/v1"
    report = dict(started=started.isoformat(), scope="Operational readiness only", checks=checks,
                  baseline="baseline-v1", probe=QUERY)
    shared = {}

    def check(name, fn):
        start = time.monotonic()
        try:
            status, details = fn()
        except Exception as exc:
            status, details = "fail", {"error_type": type(exc).__name__}
            if isinstance(exc, httpx.HTTPStatusError):
                details["http_status"] = exc.response.status_code
            if type(exc) is ValueError and exc.args and exc.args[0] in (
                    "Turn failed", "No cache hit", "Unexpected vectors", "Invalid parent"):
                details["reason"] = exc.args[0]
        checks[name] = dict(status=status, elapsed_ms=round((time.monotonic()-start)*1000), **details)
        write_json(folder / "summary.json", report)
        print(name, checks[name], flush=True)

    def configuration():
        saved = json.loads((baseline / "settings.json").read_text())
        manifest = json.loads((baseline / "manifest.json").read_text())
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        different = [k for k, v in saved.items() if getattr(settings, k, None) != v]
        same = manifest["git_commit"] == head
        return ("pass" if same and not different else "degraded"), dict(
            checkout=head, baseline_commit_matches=same, settings_differences=different)

    def portal():
        with httpx.Client(base_url=ORIGIN, trust_env=False) as client:
            html = get(client, "/").text
            require("AU Sahayak" in html and 'id="root"' in html, "Unexpected portal")
            entry = re.search(r'<script[^>]+src="(/(?:src/main|assets/)[^"]+)"', html)
            require(entry and "javascript" in get(client, entry[1]).headers["content-type"], "Missing bundle")
            require(get(client, "/health").json()["status"] == "ok", "Proxy unavailable")
            return "pass", dict(html=True, javascript=True, proxy=True)

    def backend():
        with httpx.Client(base_url=API, trust_env=False) as client:
            status = get(client, "/health").json()
            require(status["status"] == "ok" and status["collection"] == settings.QDRANT_COLLECTION, "Unexpected API")
            return "pass", dict(collection=status["collection"])

    def qdrant():
        with httpx.Client(base_url=VECTOR, trust_env=False) as client:
            info = get(client, "/collections/au_bank_rag").json()["result"]
            size = info["config"]["params"]["vectors"]["dense"]["size"]
            shared["dim"] = size
            expected = json.loads((baseline / "manifest.json").read_text())["points"]
            ok = info["status"] == "green" and info["points_count"] == expected
            return ("pass" if ok else "degraded"), dict(points=info["points_count"], expected=expected,
                                                        dimension=size, state=info["status"])

    def sqlite():
        counts = {}
        for path, table in [(settings.PARENT_DB_PATH, "parent_chunks"), (settings.STATE_DB_PATH, "ingestion_state")]:
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
                require(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", "Integrity check failed")
                counts[table] = db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]
                require(counts[table] > 0, "No records")
        return "pass", counts

    def graph():
        with httpx.Client(base_url=ORIGIN, headers={"Origin": ORIGIN}, timeout=15, trust_env=False) as client:
            answer = public_turn(client)
        events = answer["trace"]
        shared["outcomes"] = {step["stage"]:step["outcome"] for step in events}
        required = {"input_guard", "classify_turn", "hybrid_search", "rerank", "hydrate", "grounded_answer"}
        ok = required.issubset(shared["outcomes"]) and bool(answer["text"]) and not answer["cacheHit"]
        return ("pass" if ok else "degraded"), dict(kind=answer["kind"], citations=len(answer["citations"]),
                latency_ms=answer["latencyMs"], cache_hit=answer["cacheHit"], trace=events)

    def groq():
        outcomes = shared.get("outcomes", {})
        if outcomes.get("classify_turn") == "groq" and outcomes.get("grounded_answer") == "groq":
            return "pass", dict(evidence="portal trace", classifier="groq", writer="groq")
        from langchain_groq import ChatGroq
        require(bool(settings.GROQ_API_KEY), "Model unavailable")
        llm = ChatGroq(api_key=settings.GROQ_API_KEY, model=settings.LLM_MODEL_NAME, timeout=10, max_retries=0, max_tokens=128)
        reply = llm.invoke([("human", "Reply with the single word READY.")])
        require(bool(reply.content), "Empty model reply")
        return "degraded", dict(direct_call=True, classifier=outcomes.get("classify_turn"),
                                writer=outcomes.get("grounded_answer"))

    def dense():
        from fastembed import TextEmbedding
        model = TextEmbedding(model_name=settings.DENSE_MODEL_NAME)
        vec = next(model.embed([QUERY]))
        require(len(vec) == shared.get("dim", 768) and all(map(math.isfinite, vec)) and any(vec), "Unexpected vectors")
        shared["dense"] = model
        return "pass", dict(model=settings.DENSE_MODEL_NAME, dimension=len(vec))

    def sparse():
        from fastembed import SparseTextEmbedding
        model = SparseTextEmbedding(model_name=settings.SPARSE_MODEL_NAME)
        vec = next(model.embed([QUERY]))
        require(len(vec.indices) == len(vec.values) > 0 and all(map(math.isfinite, vec.values)), "Unexpected vectors")
        return "pass", dict(model=settings.SPARSE_MODEL_NAME, terms=len(vec.indices))

    def rerank():
        from app.retrieval.reranker import CrossEncoderReranker
        ranker = CrossEncoderReranker()
        if not ranker.enabled:
            return "degraded", dict(reason="Disabled or failed to load")
        scores = list(ranker.model.rerank(QUERY, ["Savings account balance", "Card application"]))
        require(len(scores)==2 and all(map(math.isfinite, scores)), "Unexpected vectors")
        active = shared.get("outcomes", {}).get("rerank") == "complete"
        return ("pass" if active else "degraded"), dict(model=settings.RERANKER_MODEL_NAME,
                                                        scores=len(scores), active_in_turn=active)

    def cache():
        from app.cache.semantic_cache import SemanticCache
        with tempfile.TemporaryDirectory() as temp:
            cache = SemanticCache(Path(temp)/"probe.db", dense_model=shared["dense"])
            rev = cache.revision()
            q = "AU Bank savings account documents"
            require(cache.lookup(q, scope="probe") is None, "Not empty")
            cache.store(q, "Synthetic cache test", [], scope="probe", revision=rev)
            require(cache.lookup(q, scope="probe", revision=rev) is not None, "No cache hit")
            semantic = cache.lookup(q+".", scope="probe", revision=rev)
            require(cache.lookup(q, scope="other") is None, "Scope mismatch")
            cache.clear()
            require(cache.revision()!=rev and cache.lookup(q, scope="probe") is None, "Invalidation")
            return ("pass" if semantic else "degraded"), dict(temporary_db=True, exact_hit=True,
                semantic_hit=semantic is not None, scope_isolated=True, invalidation=True)

    for name, fn in [("configuration", configuration), ("frontend", portal), ("backend", backend),
                     ("qdrant", qdrant), ("sqlite", sqlite), ("langgraph", graph), ("groq", groq),
                     ("dense", dense), ("sparse", sparse), ("reranker", rerank), ("cache", cache),
                     ("web_fallback", web_check)]:
        check(name, fn)
    report["counts"] = dict(Counter(x["status"] for x in checks.values()))
    report["finished"] = datetime.now(timezone.utc).isoformat()
    write_json(folder/"summary.json", report)
    print(report["counts"])
    return 1 if "fail" in report["counts"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
