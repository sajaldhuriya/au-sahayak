import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.config import settings
from app.operations import operational
from app.ingestion.embedder import HybridEmbedder
from app.ingestion.qdrant_sync import QdrantSync
from app.schemas import ChildChunk
from app.support.models import PromoteKBRequest, TicketCluster, TicketStatus


class ClusterNotFoundError(Exception):
    pass


class KnownIssuesKBPromoter:
    """Promotes staff-verified ticket resolutions directly into parent_chunks.db and Qdrant."""

    def __init__(
        self,
        support_db_path: Optional[Path] = None,
        parent_db_path: Path = settings.PARENT_DB_PATH,
        embedder: Optional[HybridEmbedder] = None,
        qdrant: Optional[QdrantSync] = None,
    ):
        default_db = settings.PARENT_DB_PATH.parent / "support_ops.db"
        self.support_db_path = support_db_path or getattr(settings, "SUPPORT_DB_PATH", default_db)
        self.parent_db_path = parent_db_path
        self.embedder = embedder or HybridEmbedder()
        self.qdrant = qdrant or QdrantSync()

    def promote_cluster_to_kb(self, req: PromoteKBRequest) -> TicketCluster:
        with operational(self.support_db_path, write="tickets") as conn:
            row = conn.execute(
                """
                SELECT cluster_id, canonical_title, issue_summary, category, status,
                       ticket_count, sample_queries_json, session_ids_json, page_urls_json,
                       staff_resolution, kb_point_id, created_at, updated_at
                FROM ticket_clusters
                WHERE cluster_id = ?
                """,
                (req.cluster_id,),
            ).fetchone()

            if not row:
                raise ClusterNotFoundError(f"Ticket cluster '{req.cluster_id}' not found.")

            category = (req.category or row[3] or "general").strip()
            record_id = f"staff_kb_{req.cluster_id.lower()}"
            parent_id = f"{record_id}_p0"
            point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{parent_id}_c0"))
            now = datetime.now(timezone.utc).isoformat()

            full_text = (
                f"Official AU Support Resolution: {req.approved_title}\n"
                # Private issue descriptions must never become retrieval evidence.
                f"Verified Resolution: {req.approved_answer}"
            )

            child = ChildChunk(
                point_id=point_id,
                parent_id=parent_id,
                record_id=record_id,
                chunk_index=0,
                url=req.reference_url,
                base_url=req.reference_url.rstrip("/"),
                category=category,
                sub_topic="Verified Support Resolution",
                title=req.approved_title,
                text=full_text,
                documents=[],
                content_hash=hashlib.sha256(full_text.encode("utf-8")).hexdigest(),
            )
            embedded = self.embedder.embed_chunks([child], batch_size=1)

            # Commit the parent after the child vector is accepted.
            with sqlite3.connect(self.parent_db_path) as p_conn:
                p_conn.execute(
                    """
                    INSERT OR REPLACE INTO parent_chunks (
                        parent_id, record_id, url, base_url, category,
                        sub_topic, title, full_text, documents_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        parent_id,
                        record_id,
                        req.reference_url,
                        req.reference_url.rstrip("/"),
                        category,
                        "Verified Support Resolution",
                        req.approved_title,
                        full_text,
                        json.dumps([]),
                    ),
                )
                self.qdrant.upsert_chunks(embedded)

            # 3. Mark cluster promoted in support_ops.db
            conn.execute(
                """
                UPDATE ticket_clusters
                SET status = ?,
                    staff_resolution = ?,
                    kb_point_id = ?,
                    updated_at = ?
                WHERE cluster_id = ?
                """,
                (
                    TicketStatus.PROMOTED_TO_KB.value,
                    req.approved_answer,
                    point_id,
                    now,
                    req.cluster_id,
                ),
            )

            return TicketCluster(
                cluster_id=row[0],
                canonical_title=row[1],
                issue_summary=row[2],
                category=category,
                status=TicketStatus.PROMOTED_TO_KB,
                ticket_count=int(row[5]),
                sample_queries=json.loads(row[6]),
                session_ids=json.loads(row[7]),
                page_urls=json.loads(row[8]),
                staff_resolution=req.approved_answer,
                kb_point_id=point_id,
                created_at=row[11],
                updated_at=now,
            )
