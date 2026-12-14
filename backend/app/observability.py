"""Local, opt-in per-turn diagnostics. Never serialize graph state or exception messages."""
import logging
import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from pydantic import BaseModel, Field

from app.config import settings


class Event(BaseModel):
    stage: str
    offset_ms: float = Field(ge=0)
    duration_ms: float | None = Field(default=None, ge=0)
    outcome: str = "complete"
    details: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class TurnTrace(BaseModel):
    turn_id: str
    started: datetime
    events: list[Event] = Field(default_factory=list)


_active = ContextVar("active_trace", default=None)
_write_lock = threading.Lock()
logger = logging.getLogger(__name__)


def event(stage, outcome="complete", duration_ms=None, **details):
    active = _active.get()
    if active is None:
        return
    trace, start = active
    try:
        trace.events.append(Event(stage=stage, offset_ms=round((perf_counter()-start)*1000, 2),
                                  duration_ms=duration_ms, outcome=outcome, details=details))
    except Exception:
        logger.warning("Diagnostic event omitted")


@contextmanager
def turn_trace(turn_id):
    if os.getenv("AU_TRACE") != "1":
        yield
        return
    trace = TurnTrace(turn_id=turn_id, started=datetime.now(timezone.utc))
    token = _active.set((trace, perf_counter()))
    try:
        yield
    except Exception as exc:
        event("turn", "failed", error=type(exc).__name__)
        raise
    finally:
        _active.reset(token)
        try:
            folder = settings.PROJECT_ROOT / "run-logs" / "traces"
            folder.mkdir(parents=True, exist_ok=True)
            with _write_lock, (folder / f"{trace.started.date()}.jsonl").open("a", encoding="utf-8") as out:
                out.write(trace.model_dump_json(exclude_none=True) + "\n")
        except Exception:
            logger.warning("Could not persist local diagnostics")


def measured(stage, fn, *args, **details):
    if _active.get() is None:
        return fn(*args)
    start = perf_counter()
    try:
        result = fn(*args)
    except Exception as exc:
        event(stage, "failed", round((perf_counter()-start)*1000, 2), error=type(exc).__name__, **details)
        raise
    event(stage, duration_ms=round((perf_counter()-start)*1000, 2), **details)
    return result


def model_call(role, runnable, messages):
    return measured("llm." + role, runnable.invoke, messages, model=settings.LLM_MODEL_NAME)


def ranked(stage, rows):
    if _active.get() is None:
        return
    for rank, row in enumerate(rows, 1):
        event(stage, rank=rank, point=getattr(row, "point_id", None), parent=row.parent_id,
              fusion=getattr(row, "rrf_score", None), rerank=getattr(row, "rerank_score", None),
              score=getattr(row, "score", None), page=row.is_page_match)


def evidence(sources):
    if _active.get() is None:
        return
    for number, (item, content) in enumerate(sources, 1):
        event("writer.source", number=number, chars=len(content),
              source=sha256(item.url.encode()).hexdigest()[:16],
              digest=sha256(content.encode()).hexdigest()[:16])
