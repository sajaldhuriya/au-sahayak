import sqlite3
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.cache.semantic_cache import SemanticCache
from app.graph.workflow import AUSahayakWorkflow
from app.ingestion.pipeline import run_ingestion_pipeline
from app.schemas import IngestionStats
from app.support.known_issues_kb import ClusterNotFoundError, KnownIssuesKBPromoter
from app.support.models import PromoteKBRequest, TicketCluster, TicketStatus

router = APIRouter(prefix="/api/admin", tags=["Staff Operations & Admin"])


class UpdateClusterStatusRequest(BaseModel):
    status: TicketStatus


@router.get("/clusters", response_model=List[TicketCluster])
def list_ticket_clusters(request: Request, status: Optional[TicketStatus] = None):
    workflow: AUSahayakWorkflow = request.app.state.workflow
    return workflow.nodes.cluster_manager.list_clusters(status=status)


@router.patch("/clusters/{cluster_id}/status")
def update_cluster_status(cluster_id: str, body: UpdateClusterStatusRequest, request: Request):
    workflow: AUSahayakWorkflow = request.app.state.workflow
    db_path = workflow.nodes.cluster_manager.db_path
    now = datetime.now(timezone.utc).isoformat()

    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE ticket_clusters SET status = ?, updated_at = ? WHERE cluster_id = ?",
            (body.status.value, now, cluster_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail=f"Cluster '{cluster_id}' not found.")

    return {"cluster_id": cluster_id, "status": body.status.value, "updated_at": now}


@router.post("/promote-kb", response_model=TicketCluster)
def promote_cluster_to_kb(req: PromoteKBRequest, request: Request):
    promoter: KnownIssuesKBPromoter = request.app.state.kb_promoter
    cache: SemanticCache = request.app.state.semantic_cache
    try:
        updated = promoter.promote_cluster_to_kb(req)
        cache.clear()
        return updated
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/ingest", response_model=IngestionStats)
def trigger_delta_ingestion(request: Request, full_rebuild: bool = False):
    if full_rebuild:
        raise HTTPException(status_code=400, detail="This endpoint supports incremental ingestion only.")
    cache: SemanticCache = request.app.state.semantic_cache
    stats = run_ingestion_pipeline()
    if stats.processed_records > 0 or stats.deleted_records > 0:
        cache.clear()
    return stats


@router.post("/cache/clear")
def clear_semantic_cache(request: Request):
    cache: SemanticCache = request.app.state.semantic_cache
    removed = cache.clear()
    return {"cleared_entries": removed}
