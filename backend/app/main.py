import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from app.health import Monitor
from app.privacy import Retention, configure_logs
from fastapi.exceptions import RequestValidationError

from app.api import admin_router, chat_router, telemetry_router
from app.api.staff import router as staff_router
from app.api.limits import RequestLimits
from app.api.chat_routes import SessionStore
from app.api.telemetry_routes import TelemetryStore
from app.cache.semantic_cache import SemanticCache
from app import provider_budget
from app.config import settings
from app.deepseek_live import LiveSettings
from app.trace_export import configure_tracing
from app.graph.workflow import AUSahayakWorkflow
from app.ingestion.embedder import HybridEmbedder
from app.ingestion.qdrant_sync import QdrantSync
from app.retrieval.parent_expander import AUBankRetriever
from app.retrieval.web_search_tool import DDGS
from app.support.clustering import TicketClusterManager
from app.support.known_issues_kb import KnownIssuesKBPromoter


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logs()
    configure_tracing()
    live_client = LiveSettings().client()
    try:
        provider_budget.start()
        _initialize_services(app, live_client)
        from app.ingestion.refresh import RefreshManager
        app.state.refresh = RefreshManager(app.state.semantic_cache.db_path)
        app.state.monitor = Monitor(app.state.workflow.nodes)
        app.state.monitor.start()
        if settings.AU_ENV == "local":
            app.state.refresh.start_scheduler()
        else:
            app.state.refresh.state.update(daily=False, due=None)
        if production:
            app.state.retention = Retention()
            app.state.retention.worker.start()
        yield
    finally:
        if hasattr(app.state, "retention"):
            app.state.retention.close()
        if hasattr(app.state, "monitor"):
            app.state.monitor.close()
        if hasattr(app.state, "refresh"):
            app.state.refresh.close()
        from app.retrieval.official_browser import close_reader
        close_reader()
        provider_budget.stop()
        if live_client is not None:
            live_client.close()
        if os.getenv("AU_TRACE_EXPORT")=="langfuse":
            from app.langfuse_export import flush
            if not flush(timeout=8):
                logging.getLogger(__name__).warning("Timed out draining observability queue")


def _initialize_services(app: FastAPI, live_client):
    retriever = AUBankRetriever()
    dense_model = retriever.searcher.dense_model

    cluster_manager = TicketClusterManager(dense_model=dense_model)
    workflow = AUSahayakWorkflow(retriever=retriever, cluster_manager=cluster_manager, live_client=live_client)
    # Keep the browser out of standalone graphs and evaluation runs.
    if settings.WEB_FALLBACK_ENABLED:
        from app.retrieval.official_browser import SitemapRanker
        workflow.nodes.web_fallback.page_selector = workflow.nodes._generate
        workflow.nodes.web_fallback.ranker = SitemapRanker(dense_model)
    semantic_cache = SemanticCache(dense_model=dense_model)
    sessions = SessionStore()
    telemetry = TelemetryStore()

    # Staff promotion reuses the models already loaded for customer retrieval.
    embedder = HybridEmbedder(
        dense_model=dense_model,
        sparse_model=retriever.searcher.sparse_model,
    )
    qdrant_sync = QdrantSync()
    kb_promoter = KnownIssuesKBPromoter(embedder=embedder, qdrant=qdrant_sync)

    app.state.workflow = workflow
    app.state.semantic_cache = semantic_cache
    app.state.sessions = sessions
    app.state.telemetry = telemetry
    app.state.kb_promoter = kb_promoter


class ProductionBoundary:
    """Check the trusted proxy's effective scheme and host before CORS or handlers."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in {"/health", "/health/live"}:
            return await self.app(scope, receive, send)

        headers = Headers(scope=scope)
        origins = headers.getlist("origin")
        sites = headers.getlist("sec-fetch-site")
        if scope["scheme"] != "https":
            response = JSONResponse({"detail": "https_required"}, status_code=403)
        elif headers.getlist("host") != [settings.FRONTEND_DOMAIN]:
            response = JSONResponse({"detail": "invalid_host"}, status_code=400)
        elif ((origins and origins != settings.CHAT_ALLOWED_ORIGINS)
              or (sites and sites != ["same-origin"])
              or (scope["method"] not in {"GET", "HEAD"} and not origins and not sites)):
            response = JSONResponse({"detail": "forbidden_origin"}, status_code=403)
        else:
            return await self.app(scope, receive, send)
        await response(scope, receive, send)


production = settings.AU_ENV != "local"
app = FastAPI(
    title="AU Sahayak Enterprise RAG & Support Ops API",
    version="1.0.0",
    lifespan=lifespan,
    openapi_url=None if production else "/openapi.json",
)

app.add_middleware(RequestLimits)
app.add_middleware(
    CORSMiddleware,
    expose_headers=["Retry-After"],
    allow_origins=settings.CHAT_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"] if production else ["*"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "Idempotency-Key"] if production else ["*"],
)
if production:
    app.add_middleware(ProductionBoundary)

@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    # Framework validation details can echo rejected input and credentials.
    return JSONResponse({"detail": "Invalid request."}, status_code=422,
                        headers={"Cache-Control": "no-store"})


app.include_router(chat_router)
app.include_router(staff_router)
app.include_router(admin_router)
app.include_router(telemetry_router)


@app.get("/health/live", tags=["System"])
async def liveness():
    return {"status": "alive"}


@app.get("/health", tags=["System"], responses={503: {"description": "Chat unavailable"}})
async def health_check(request: Request, response: Response):
    nodes = request.app.state.workflow.nodes
    searcher = nodes.retriever.searcher
    report = request.app.state.monitor.report()
    response.headers["Cache-Control"] = "no-store"
    if report["status"] == "unavailable":
        response.status_code = 503
        response.headers["Retry-After"] = "15"

    ranker = getattr(getattr(nodes, "web_fallback", None), "ranker", None)
    delivery=None
    if os.getenv("AU_TRACE_EXPORT")=="langfuse":
        from app.langfuse_export import status
        delivery=status()
    return {
        "trace_delivery": delivery,
        "sitemap_index": getattr(ranker, "status", "disabled"),
        "sitemap_pages": getattr(ranker, "count", 0),
        **report,
        "collection": searcher.collection_name,
        "parent_store": settings.PARENT_DB_PATH.parent.name,
        "operational_db_available": report["checks"].get("operations", False),
        "operational_db": settings.OPERATIONAL_DB,
        "cache_store": "postgres" if settings.OPERATIONAL_DB == "postgres" else settings.CACHE_DB_PATH.parent.name,
        "qdrant_available": report["checks"].get("vectors", False),
        "llm_provider": getattr(nodes, "provider", "groq"),
        "llm_configured": bool(getattr(nodes, "llm", None)),
        "answer_cache_enabled": settings.ANSWER_CACHE_ENABLED,
        "fallback_configured": bool(nodes._backup),
        "fallback_provider": "groq" if nodes._backup else None,
        "web_search_configured": settings.WEB_FALLBACK_ENABLED and (DDGS is not None or bool(getattr(getattr(nodes, "web_fallback", None), "page_selector", None))),
    }
