from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from qdrant_client.http.exceptions import ApiException

from app.api import admin_router, chat_router, telemetry_router
from app.api.chat_routes import SessionStore
from app.api.telemetry_routes import TelemetryStore
from app.cache.semantic_cache import SemanticCache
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
    configure_tracing()
    live_client = LiveSettings().client()
    try:
        _initialize_services(app, live_client)
        from app.ingestion.refresh import RefreshManager
        app.state.refresh = RefreshManager(app.state.semantic_cache.db_path)
        app.state.refresh.start_scheduler()
        yield
    finally:
        if hasattr(app.state, "refresh"):
            app.state.refresh.close()
        from app.retrieval.official_browser import close_reader
        close_reader()
        if live_client is not None:
            live_client.close()


def _initialize_services(app: FastAPI, live_client):
    retriever = AUBankRetriever()
    dense_model = retriever.searcher.dense_model

    cluster_manager = TicketClusterManager(dense_model=dense_model)
    workflow = AUSahayakWorkflow(retriever=retriever, cluster_manager=cluster_manager, live_client=live_client)
    # Keep the browser out of standalone graphs and evaluation runs.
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


app = FastAPI(
    title="AU Sahayak Enterprise RAG & Support Ops API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CHAT_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat_router)
app.include_router(admin_router)
app.include_router(telemetry_router)


@app.get("/health", tags=["System"], responses={503: {"description": "Qdrant collection unavailable"}})
def health_check(request: Request, response: Response):
    nodes = request.app.state.workflow.nodes
    searcher = nodes.retriever.searcher
    try:
        qdrant_available = searcher.client.collection_exists(searcher.collection_name)
    except ApiException:
        qdrant_available = False
    if not qdrant_available:
        response.status_code = 503

    ranker = getattr(getattr(nodes, "web_fallback", None), "ranker", None)
    return {
        "sitemap_index": getattr(ranker, "status", "disabled"),
        "sitemap_pages": getattr(ranker, "count", 0),
        "status": "ok" if qdrant_available else "unavailable",
        "collection": searcher.collection_name,
        "parent_store": settings.PARENT_DB_PATH.parent.name,
        "cache_store": settings.CACHE_DB_PATH.parent.name,
        "qdrant_available": qdrant_available,
        "llm_provider": getattr(nodes, "provider", "groq"),
        "llm_configured": bool(getattr(nodes, "llm", None)),
        "answer_cache_enabled": settings.ANSWER_CACHE_ENABLED,
        "fallback_configured": bool(nodes._backup),
        "fallback_provider": "groq" if nodes._backup else None,
        "llm_route": nodes.model_route() if hasattr(nodes, "model_route") else "unknown",
        "web_search_configured": DDGS is not None or bool(getattr(getattr(nodes, "web_fallback", None), "page_selector", None)),
    }
