import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional
from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.config import settings

router = APIRouter(prefix="/api/telemetry", tags=["Telemetry & Observability"])


class TelemetryEvent(BaseModel):
    session_id: str
    intent: str
    latency_ms: float
    cache_hit: bool = False
    used_web_fallback: bool = False
    top_confidence: float = 0.0
    escalated: bool = False
    guardrail_blocked: bool = False


class TelemetrySummary(BaseModel):
    total_queries: int
    cache_hit_rate_pct: float
    containment_rate_pct: float
    escalation_count: int
    web_fallback_rate_pct: float
    guardrail_blocks: int
    avg_latency_ms: float
    p95_latency_ms: float
    intent_breakdown: Dict[str, int]
    cache_stats: Dict[str, int]


class TelemetryStore:
    def __init__(self, db_path: Optional[Path] = None):
        default_path = settings.PARENT_DB_PATH.parent / "telemetry.db"
        self.db_path = db_path or getattr(settings, "TELEMETRY_DB_PATH", default_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telemetry_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    latency_ms REAL NOT NULL,
                    cache_hit INTEGER NOT NULL DEFAULT 0,
                    used_web_fallback INTEGER NOT NULL DEFAULT 0,
                    top_confidence REAL NOT NULL DEFAULT 0.0,
                    escalated INTEGER NOT NULL DEFAULT 0,
                    guardrail_blocked INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )

    def record(self, event: TelemetryEvent) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                INSERT INTO telemetry_events (
                    session_id, intent, latency_ms, cache_hit, used_web_fallback,
                    top_confidence, escalated, guardrail_blocked, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.session_id,
                    event.intent,
                    round(event.latency_ms, 2),
                    int(event.cache_hit),
                    int(event.used_web_fallback),
                    round(event.top_confidence, 4),
                    int(event.escalated),
                    int(event.guardrail_blocked),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def summarize(self, cache_stats: Dict[str, int]) -> TelemetrySummary:
        with closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute(
                """
                SELECT intent, latency_ms, cache_hit, used_web_fallback, escalated, guardrail_blocked
                FROM telemetry_events
                """
            ).fetchall()

        total = len(rows)
        if total == 0:
            return TelemetrySummary(
                total_queries=0,
                cache_hit_rate_pct=0.0,
                containment_rate_pct=100.0,
                escalation_count=0,
                web_fallback_rate_pct=0.0,
                guardrail_blocks=0,
                avg_latency_ms=0.0,
                p95_latency_ms=0.0,
                intent_breakdown={},
                cache_stats=cache_stats,
            )

        latencies: List[float] = sorted(float(r[1]) for r in rows)
        cache_hits = sum(int(r[2]) for r in rows)
        web_fallbacks = sum(int(r[3]) for r in rows)
        escalations = sum(int(r[4]) for r in rows)
        blocks = sum(int(r[5]) for r in rows)

        intent_counts: Dict[str, int] = {}
        for r in rows:
            intent_counts[r[0]] = intent_counts.get(r[0], 0) + 1

        p95_idx = min(total - 1, int(0.95 * total))
        return TelemetrySummary(
            total_queries=total,
            cache_hit_rate_pct=round((cache_hits / total) * 100, 1),
            containment_rate_pct=round(((total - escalations) / total) * 100, 1),
            escalation_count=escalations,
            web_fallback_rate_pct=round((web_fallbacks / total) * 100, 1),
            guardrail_blocks=blocks,
            avg_latency_ms=round(sum(latencies) / total, 1),
            p95_latency_ms=round(latencies[p95_idx], 1),
            intent_breakdown=intent_counts,
            cache_stats=cache_stats,
        )


@router.get("/summary", response_model=TelemetrySummary)
def get_telemetry_summary(request: Request):
    telemetry: TelemetryStore = request.app.state.telemetry
    cache = request.app.state.semantic_cache
    return telemetry.summarize(cache_stats=cache.stats())
