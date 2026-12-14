import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple
from fastembed import TextEmbedding

from app.config import settings
from app.support.models import EscalationPayload, TicketCluster, TicketStatus


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class TicketClusterManager:
    """Deduplicates incoming support escalations into semantic clusters with ticket_count tracking."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        dense_model: Optional[TextEmbedding] = None,
        similarity_threshold: float = 0.84,
    ):
        default_db = settings.PARENT_DB_PATH.parent / "support_ops.db"
        self.db_path = db_path or getattr(settings, "SUPPORT_DB_PATH", default_db)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.dense_model = dense_model or TextEmbedding(model_name=settings.DENSE_MODEL_NAME)
        self.similarity_threshold = similarity_threshold
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ticket_clusters (
                    cluster_id TEXT PRIMARY KEY,
                    canonical_title TEXT NOT NULL,
                    issue_summary TEXT NOT NULL,
                    category TEXT NOT NULL,
                    status TEXT NOT NULL,
                    ticket_count INTEGER NOT NULL DEFAULT 1,
                    centroid_json TEXT NOT NULL,
                    sample_queries_json TEXT NOT NULL,
                    session_ids_json TEXT NOT NULL,
                    page_urls_json TEXT NOT NULL,
                    staff_resolution TEXT,
                    kb_point_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def _embed_text(self, text: str) -> List[float]:
        return next(self.dense_model.embed([text])).tolist()

    def record_escalation(self, payload: EscalationPayload) -> Tuple[TicketCluster, bool]:
        """
        Matches the escalation against existing open/in-progress clusters.
        Returns (TicketCluster, is_new_cluster).
        """
        text_to_embed = f"{payload.category}: {payload.issue_summary} | {payload.user_query}"
        incoming_vec = self._embed_text(text_to_embed)
        now = _utc_now()

        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT cluster_id, canonical_title, issue_summary, category, status,
                       ticket_count, centroid_json, sample_queries_json, session_ids_json,
                       page_urls_json, staff_resolution, kb_point_id, created_at, updated_at
                FROM ticket_clusters
                WHERE status IN (?, ?)
                """,
                (TicketStatus.OPEN.value, TicketStatus.IN_PROGRESS.value),
            ).fetchall()

            best_row = None
            best_sim = -1.0

            for row in rows:
                centroid = json.loads(row[6])
                sim = _cosine_similarity(incoming_vec, centroid)
                if sim > best_sim:
                    best_sim = sim
                    best_row = row

            if best_row is not None and best_sim >= self.similarity_threshold:
                cluster_id = best_row[0]
                old_count = int(best_row[5])
                new_count = old_count + 1
                old_centroid = json.loads(best_row[6])

                # Running weighted centroid update
                updated_centroid = [
                    ((c * old_count) + n) / new_count for c, n in zip(old_centroid, incoming_vec)
                ]

                samples: List[str] = json.loads(best_row[7])
                if payload.user_query not in samples and len(samples) < 10:
                    samples.append(payload.user_query)

                sessions: List[str] = json.loads(best_row[8])
                if payload.session_id not in sessions:
                    sessions.append(payload.session_id)

                urls: List[str] = json.loads(best_row[9])
                if payload.current_url and payload.current_url not in urls:
                    urls.append(payload.current_url)

                conn.execute(
                    """
                    UPDATE ticket_clusters
                    SET ticket_count = ?,
                        centroid_json = ?,
                        sample_queries_json = ?,
                        session_ids_json = ?,
                        page_urls_json = ?,
                        updated_at = ?
                    WHERE cluster_id = ?
                    """,
                    (
                        new_count,
                        json.dumps(updated_centroid),
                        json.dumps(samples),
                        json.dumps(sessions),
                        json.dumps(urls),
                        now,
                        cluster_id,
                    ),
                )

                return (
                    TicketCluster(
                        cluster_id=cluster_id,
                        canonical_title=best_row[1],
                        issue_summary=best_row[2],
                        category=best_row[3],
                        status=TicketStatus(best_row[4]),
                        ticket_count=new_count,
                        sample_queries=samples,
                        session_ids=sessions,
                        page_urls=urls,
                        staff_resolution=best_row[10],
                        kb_point_id=best_row[11],
                        created_at=best_row[12],
                        updated_at=now,
                    ),
                    False,
                )

            # Create a brand-new cluster
            cluster_id = f"TKT-{uuid.uuid4().hex[:8].upper()}"
            samples = [payload.user_query]
            sessions = [payload.session_id]
            urls = [payload.current_url] if payload.current_url else []

            conn.execute(
                """
                INSERT INTO ticket_clusters (
                    cluster_id, canonical_title, issue_summary, category, status,
                    ticket_count, centroid_json, sample_queries_json, session_ids_json,
                    page_urls_json, staff_resolution, kb_point_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cluster_id,
                    payload.issue_summary[:120],
                    payload.issue_summary,
                    payload.category,
                    TicketStatus.OPEN.value,
                    1,
                    json.dumps(incoming_vec),
                    json.dumps(samples),
                    json.dumps(sessions),
                    json.dumps(urls),
                    None,
                    None,
                    now,
                    now,
                ),
            )

            return (
                TicketCluster(
                    cluster_id=cluster_id,
                    canonical_title=payload.issue_summary[:120],
                    issue_summary=payload.issue_summary,
                    category=payload.category,
                    status=TicketStatus.OPEN,
                    ticket_count=1,
                    sample_queries=samples,
                    session_ids=sessions,
                    page_urls=urls,
                    created_at=now,
                    updated_at=now,
                ),
                True,
            )

    def list_clusters(self, status: Optional[TicketStatus] = None) -> List[TicketCluster]:
        with sqlite3.connect(self.db_path) as conn:
            if status:
                rows = conn.execute(
                    """
                    SELECT cluster_id, canonical_title, issue_summary, category, status,
                           ticket_count, sample_queries_json, session_ids_json, page_urls_json,
                           staff_resolution, kb_point_id, created_at, updated_at
                    FROM ticket_clusters
                    WHERE status = ?
                    ORDER BY ticket_count DESC, updated_at DESC
                    """,
                    (status.value,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT cluster_id, canonical_title, issue_summary, category, status,
                           ticket_count, sample_queries_json, session_ids_json, page_urls_json,
                           staff_resolution, kb_point_id, created_at, updated_at
                    FROM ticket_clusters
                    ORDER BY ticket_count DESC, updated_at DESC
                    """
                ).fetchall()

        return [
            TicketCluster(
                cluster_id=r[0],
                canonical_title=r[1],
                issue_summary=r[2],
                category=r[3],
                status=TicketStatus(r[4]),
                ticket_count=int(r[5]),
                sample_queries=json.loads(r[6]),
                session_ids=json.loads(r[7]),
                page_urls=json.loads(r[8]),
                staff_resolution=r[9],
                kb_point_id=r[10],
                created_at=r[11],
                updated_at=r[12],
            )
            for r in rows
        ]