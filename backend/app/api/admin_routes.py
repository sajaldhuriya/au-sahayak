import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.staff import staff
from app import provider_budget
from app.config import settings
from app.operations import operational
from app.guardrails.input_guard import sanitize_pii, validate_user_input
from app.ingestion.pipeline import run_ingestion_pipeline
from app.ingestion.refresh import index_lock
from app.retrieval.web_search_tool import is_au_bank_url
from app.schemas import IngestionStats
from app.support.known_issues_kb import ClusterNotFoundError
from app.support.models import PromoteKBRequest, TicketStatus


router = APIRouter(
    prefix="/api/admin",
    tags=["Staff Operations & Admin"],
    dependencies=[Depends(staff)],
)


@contextmanager
def exclusive():
    if not index_lock.acquire(False):
        raise HTTPException(409, "An index update is already running.")
    try:
        yield
    finally:
        index_lock.release()


ticket_lock = threading.Lock()


class UpdateClusterStatusRequest(BaseModel):
    status: TicketStatus
    resolution: str = Field(default="", max_length=2000)
    updated_at: str


class Schedule(BaseModel):
    enabled: bool


def clean_cluster(cluster):
    data = cluster.model_dump(exclude={"session_ids", "sample_queries", "page_urls"})
    for key in ("canonical_title", "issue_summary", "category", "staff_resolution"):
        if data[key]:
            data[key] = sanitize_pii(data[key])[0]
    return data


@router.get("/clusters")
def list_ticket_clusters(request: Request, status: Optional[TicketStatus] = None):
    manager = request.app.state.workflow.nodes.cluster_manager
    return [clean_cluster(c) for c in manager.list_clusters(status=status)]


@router.get("/health")
def service_health(request: Request):
    return request.app.state.monitor.report()


@router.get("/board")
def board(request: Request):
    app = request.app.state
    report = app.monitor.report()
    if not all(report["checks"].get(key) for key in ("operations", "ingestion")):
        raise HTTPException(503, "Dashboard storage unavailable.", headers={"Retry-After": "15"})
    searcher = app.workflow.nodes.retriever.searcher
    try:
        count = searcher.client.count(searcher.collection_name, exact=True).count
    except Exception:
        count = None
    with closing(sqlite3.connect(
        settings.STATE_DB_PATH.as_uri() + "?mode=ro", uri=True
    )) as conn:
        records, indexed = conn.execute(
            "SELECT COUNT(*), MAX(updated_at) FROM ingestion_state"
        ).fetchone()
    return dict(
        health=report,
        collection=searcher.collection_name,
        vectors=count,
        records=records,
        indexed=indexed,
        refresh=app.refresh.snapshot(),
        budgets=provider_budget.snapshot(),
        clusters=list_ticket_clusters(request),
        metrics=app.telemetry.summarize(app.semantic_cache.stats()),
    )


@router.post("/refresh", status_code=202)
def refresh(request: Request):
    if settings.AU_ENV != "local":
        raise HTTPException(403, "Crawling is disabled on this server.")
    if not request.app.state.refresh.start():
        raise HTTPException(409, "An index update is already running.")
    return request.app.state.refresh.snapshot()


@router.put("/schedule")
def schedule(body: Schedule, request: Request):
    if settings.AU_ENV != "local":
        raise HTTPException(403, "Scheduled crawling is disabled on this server.")
    request.app.state.refresh.schedule(body.enabled)
    return request.app.state.refresh.snapshot()


@router.patch("/clusters/{cluster_id}/status")
def update_cluster_status(
    cluster_id: str, body: UpdateClusterStatusRequest, request: Request
):
    db_path = request.app.state.kb_promoter.support_db_path
    now = datetime.now(timezone.utc).isoformat()
    if body.status == TicketStatus.PROMOTED_TO_KB:
        raise HTTPException(400, "Use the reviewed publication workflow.")
    note = body.resolution.strip()
    if body.status == TicketStatus.RESOLVED and (not note or sanitize_pii(note)[1]):
        raise HTTPException(400, "Add a resolution without personal information.")
    with ticket_lock, operational(db_path, write="tickets") as conn:
        cur = conn.execute(
            """UPDATE ticket_clusters SET status=?, updated_at=?, staff_resolution=?
               WHERE cluster_id=? AND updated_at=? AND status!='promoted_to_kb'""",
            (
                body.status.value,
                now,
                note if body.status == TicketStatus.RESOLVED else None,
                cluster_id,
                body.updated_at,
            ),
        )
        if cur.rowcount == 0:
            raise HTTPException(
                409, "This issue changed. Reopen it from the live queue."
            )
    return {"cluster_id": cluster_id, "status": body.status.value, "updated_at": now}


@router.post("/promote-kb")
def promote_cluster_to_kb(req: PromoteKBRequest, request: Request):
    promoter = request.app.state.kb_promoter
    if (
        not is_au_bank_url(req.reference_url)
        or urlsplit(req.reference_url).query
        or urlsplit(req.reference_url).fragment
        or "\\" in req.reference_url
        or "reference_url" not in req.model_fields_set
    ):
        raise HTTPException(
            400, "Provide a public AU HTTPS source without query parameters."
        )
    for text, limit in [(req.approved_title, 160), (req.approved_answer, 1800)]:
        checked = validate_user_input(text)
        if (
            not text.strip()
            or len(text) > limit
            or checked.blocked
            or checked.pii_redacted
        ):
            raise HTTPException(
                400, "Review the public text and remove sensitive information."
            )
    with exclusive(), ticket_lock:
        with operational(promoter.support_db_path) as db:
            row = db.execute(
                "SELECT status FROM ticket_clusters WHERE cluster_id=?",
                (req.cluster_id,),
            ).fetchone()
        if not row:
            raise HTTPException(404, "Issue not found.")
        if row[0] != "resolved":
            raise HTTPException(409, "Resolve this issue before publishing.")
        try:
            updated = promoter.promote_cluster_to_kb(
                req.model_copy(update={"category": None})
            )
            request.app.state.semantic_cache.clear()
            return clean_cluster(updated)
        except ClusterNotFoundError as exc:
            raise HTTPException(404, "Issue not found.") from exc


@router.post("/ingest", response_model=IngestionStats)
def trigger_delta_ingestion(request: Request, full_rebuild: bool = False):
    if full_rebuild:
        raise HTTPException(400, "This endpoint supports incremental ingestion only.")
    with exclusive():
        return run_ingestion_pipeline(
            cache_path=request.app.state.semantic_cache.db_path
        )


@router.post("/cache/clear")
def clear_semantic_cache(request: Request):
    return {"cleared_entries": request.app.state.semantic_cache.clear()}
