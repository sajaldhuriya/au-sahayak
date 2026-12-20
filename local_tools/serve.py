"""V3 website. Only an explicit server invocation loads the project's chat keys."""
import os
import sys
from copy import copy
from pathlib import Path
from threading import Lock

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT / "backend")
sys.path.insert(0, str(ROOT / "backend"))
LIVE = __name__ == "__main__" and "--offline" not in sys.argv
if __name__ == "__main__":
    os.environ.update(AU_ENV="local", HF_HUB_OFFLINE="1", FASTEMBED_CACHE_PATH=str(ROOT / "data/models"),
                      AU_TRACE_EXPORT=os.getenv("AU_TRACE_EXPORT", "off"), AU_TRACE_MODE="development", AU_QUERY_DEBUG="false",
                      AU_WEB_INTERACTIVE="false",
                      LANGCHAIN_TRACING="false", LANGCHAIN_TRACING_V2="false", LANGSMITH_TRACING="false",
                      LANGCHAIN_API_KEY="", LANGSMITH_API_KEY="", LOGFIRE_TOKEN="")
    if LIVE:
        from dotenv import dotenv_values
        source = Path(os.environ.get("AU_PROVIDER_FILE") or ROOT / ".env")
        if not source.is_file():
            raise SystemExit(f"Missing project provider configuration: {source}")
        credentials = dotenv_values(source, interpolate=False, encoding="utf-8-sig")
        # Only inherit provider limits and keys. Never inherit another checkout's index or database.
        for key in ("DEEPSEEK_DAILY_CENTS","DEEPSEEK_RPM","DEEPSEEK_DAILY_REQUESTS",
                    "GROQ_RPM","GROQ_DAILY_REQUESTS","GROQ_TPM","GROQ_DAILY_TOKENS"):
            if credentials.get(key):
                os.environ[key] = credentials[key]
        primary = (credentials.get("DEEPSEEK_API_KEY") or "").strip()
        backup = (credentials.get("GROQ_API_KEY") or "").strip()
        if not primary:
            raise SystemExit("Missing DEEPSEEK_API_KEY in V3 .env. Live startup cancelled.")
        os.environ.update(LIVE_CHAT_PROVIDER="deepseek", DEEPSEEK_API_KEY=primary,
                          GROQ_API_KEY=backup, GROQ_FAILOVER_ENABLED="true" if backup else "false",
                          AU_LOCAL_EXCERPTS="false", AU_SINGLE_PASS="false")
        del credentials, primary, backup
    else:
        os.environ.update(WEB_FALLBACK_ENABLED="false", LIVE_CHAT_PROVIDER="groq", DEEPSEEK_API_KEY="", GROQ_API_KEY="",
                          GROQ_FAILOVER_ENABLED="false", AU_LOCAL_EXCERPTS="true", ANSWER_CACHE_ENABLED="false")

import uvicorn
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from app.main import app, settings
from app.guardrails.context_sanitizer import sanitize_retrieved_parents
from app.retrieval.calibration import select_evidence
from app.graph.nodes import GraphNodes

if settings.AU_ENV != "local" or settings.QDRANT_COLLECTION != "au_bank_rag_v3" or (
        str(settings.QDRANT_URL).rstrip("/") != "http://127.0.0.1:6339"):
    raise RuntimeError("Expected the isolated local V3 index.")
if LIVE and (settings.AU_LOCAL_EXCERPTS or settings.AU_SINGLE_PASS):
    raise RuntimeError("Live chat cannot run in preview or evaluation mode.")

lock = Lock()
hosts = {"127.0.0.1:8003", "localhost:8003"}


def local(request):
    if request.headers.get("host") not in hosts or request.client.host != "127.0.0.1":
        raise HTTPException(403)


@app.get("/inspect", include_in_schema=False)
def inspect_page(request: Request):
    local(request)
    return FileResponse(ROOT / "local_tools/inspect.html", headers={
        "Cache-Control": "no-store", "X-Frame-Options": "DENY",
        "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    })


class Query(BaseModel):
    page: str = Field(default="", max_length=80)
    question: str = Field(min_length=1, max_length=600)
    previous: str = Field(default="", max_length=600)


class Capture:
    def __init__(self, ranker):
        self.ranker = ranker
        self.enabled = ranker.enabled

    def rerank(self, query, candidates):
        self.before = {c.point_id: i for i, c in enumerate(candidates, 1)}
        self.after = self.ranker.rerank(query, candidates)
        return self.after


@app.post("/inspect/search", include_in_schema=False)
def search(request: Request, body: Query):
    local(request)
    if (request.headers.get("origin") != "http://" + request.headers["host"]
            or request.headers.get("x-local-search") != "1"):
        raise HTTPException(403)
    question = body.question.strip()
    if not question:
        raise HTTPException(422)
    if not lock.acquire(blocking=False):
        raise HTTPException(429, "Search in progress")
    try:
        # Copy only the wrapper. Reuse the original models, database and ranking logic.
        ret = copy(app.state.workflow.nodes.retriever)
        capture = ret.reranker = Capture(ret.reranker)
        from app.api.chat_routes import page
        url = page(body.page)[1] if body.page else None
        result = ret.retrieve(question, previous_query=body.previous.strip(), current_url=url)
        clean = sanitize_retrieved_parents(result.results, result.query)
        selected = select_evidence(result.query, clean, settings.RETRIEVAL_CONFIDENCE_THRESHOLD)
        kept = {p.parent_id for p in selected}
        evidence = [dict(title=item.title, url=item.url, text=body_text)
                    for item,body_text in GraphNodes.local_evidence(selected)]
        children = [dict(before=capture.before[c.point_id], after=i, title=c.title,
                         score=c.rerank_score, fusion=c.rrf_score, url=c.url,
                         text=c.text, parent=c.parent_id, point=c.point_id)
                    for i, c in enumerate(capture.after, 1)]
        parents = [dict(title=p.title, url=p.url, text=c.matched_child_text, kept=p.parent_id in kept,
                        context=p.full_text, parent=p.parent_id, score=p.score)
                   for p,c in zip(result.results,clean)]
        return JSONResponse(dict(timings=result.timings.model_dump(), children=children,
                                 parents=parents, reranker=capture.enabled, evidence=evidence,
                                 query=result.query, retry=result.retry_query, dual=result.used_alternate,
                                 linked=result.linked_turn),
                            headers={"Cache-Control": "no-store"})
    finally:
        lock.release()


from studio_api import attach
attach(app)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8003, proxy_headers=False, access_log=False)
