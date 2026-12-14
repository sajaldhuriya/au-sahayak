from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from qdrant_client.http.exceptions import ApiException

from app.api import admin_router, chat_router, telemetry_router
from app.api.chat_routes import SessionStore
from app.api.telemetry_routes import TelemetryStore
from app.cache.semantic_cache import SemanticCache
from app.config import settings
from app.graph.workflow import AUSahayakWorkflow
from app.ingestion.embedder import HybridEmbedder
from app.ingestion.qdrant_sync import QdrantSync
from app.retrieval.parent_expander import AUBankRetriever
from app.retrieval.web_search_tool import DDGS
from app.support.clustering import TicketClusterManager
from app.support.known_issues_kb import KnownIssuesKBPromoter


@asynccontextmanager
async def lifespan(app: FastAPI):
    retriever = AUBankRetriever()
    dense_model = retriever.searcher.dense_model

    cluster_manager = TicketClusterManager(dense_model=dense_model)
    workflow = AUSahayakWorkflow(retriever=retriever, cluster_manager=cluster_manager)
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
    yield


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
    searcher = request.app.state.workflow.nodes.retriever.searcher
    try:
        qdrant_available = searcher.client.collection_exists(searcher.collection_name)
    except ApiException:
        qdrant_available = False
    if not qdrant_available:
        response.status_code = 503

    return {
        "status": "ok" if qdrant_available else "unavailable",
        "collection": searcher.collection_name,
        "qdrant_available": qdrant_available,
        "llm_configured": bool(getattr(settings, "GROQ_API_KEY", None)),
        "web_search_configured": DDGS is not None,
    }
