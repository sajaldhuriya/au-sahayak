"""Local turn tracing. Synthetic capture is available only to trusted Python runners."""
import json
import logging
import os
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from app.config import SECRET_KEYS, settings
from app import provider_budget

logger = logging.getLogger(__name__)
_active = ContextVar("au_trace", default=None)
_parent = ContextVar("au_span", default=None)
_write_lock = threading.Lock()
# USD per million input, cached input and output tokens. Tool charges excluded.
RATES = {"deepseek-flash": provider_budget.FLASH_RATES, "openai/gpt-oss-120b": (0.33, 0.17, 0.71), "openai/gpt-oss-20b": (0.17, 0.09, 0.36)}
_META = set(("error intent rewritten clarification model provider source digest chars number numbers "
             "rank point parent fusion rerank score page threshold count cache_used citations reason "
             "input_tokens output_tokens cached_tokens estimated_usd prompt_version scope boost "
             "status_code tool_calls original_chars removed_chars page_match selected revision "
             "sensitive split kind retry_count retry_after_s client_init_ms connection_reused "
             "connect_ms tls_ms headers_ms ttft_ms after_send_ms stream_ms parse_ms request_ms "
             "router_chars translated expected_ids returned_ids page_url generation_ms review_ms "
             "retrieval_ms safety_ms web_ms llm_calls missing_usage total_ms first_token_ms "
             "first_visible_ms rejected_ids finish_reason missing_count").split())
_TOKEN = re.compile(r"^[\w.,:/+-]{1,160}$")
_PRIVATE = re.compile(
    r"(?i)\b(?:otp|cvv|m?pin|password|passcode|secret|api[_ -]?key|bearer)\b[\s:=]+(?:is\s+)?[^\s,;]+"
    r"|[\w.+-]+@[\w.-]+|(?:\d[ -]?){10,}|(?:gsk_|sk-|ghp_|github_pat_)[\w-]+"
    r"|\b[a-z]{5}\d{4}[a-z]\b"
)


class TurnCancelled(Exception):
    pass


_widget_turn = ContextVar("widget_turn", default=None)


@contextmanager
def track_turn(store, turn_id):
    token = _widget_turn.set((store, turn_id))
    try:
        checkpoint("understanding")
        yield
    finally:
        _widget_turn.reset(token)


def checkpoint(stage=None):
    active = _widget_turn.get()
    if active:
        store, turn_id = active
        if not store.advance(turn_id, stage):
            raise TurnCancelled()


def fingerprint(value):
    return sha256(value.encode()).hexdigest()[:16]


class Event(BaseModel):
    stage: str
    offset_ms: float = Field(ge=0)
    duration_ms: float | None = Field(default=None, ge=0)
    outcome: str = "complete"
    details: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    span_id: str | None = None
    parent_span_id: str | None = None


class TurnTrace(BaseModel):
    operation: str = "AU chat"
    session_key: str | None = None
    schema_version: int = 2
    trace_id: str = Field(default_factory=lambda: uuid4().hex)
    turn_id: str
    case_id: str | None = None
    mode: str = "development"
    started: datetime
    events: list[Event] = Field(default_factory=list)


def synthetic():
    ctx = _active.get()
    return bool(ctx and ctx[0].mode == "evaluation" and ctx[0].case_id)


def capture_allowed():
    ctx = _active.get()
    return bool(ctx and settings.AU_ENV=="local" and ctx[0].mode!="production"
                and (synthetic() or settings.AU_TRACE_EXCERPTS))


def _redact(value):
    for secret in (settings.LANGFUSE_SECRET_KEY, settings.AU_FLOW_TOKEN,settings.ADMIN_SECRET_KEY, settings.GROQ_API_KEY, settings.QDRANT_API_KEY,
                   settings.POSTGRES_APP_PASSWORD.get_secret_value(), *(os.getenv(k) for k in SECRET_KEYS)):
        if secret:
            value = value.replace(secret, "[redacted]")
    return value


def _safe(value):
    if not isinstance(value, str):
        return value
    if not _TOKEN.fullmatch(value) or _PRIVATE.search(value) or re.match(r"(?:https?://|[st]_[\w-]{20,})", value):
        return "[redacted]"
    return _redact(value)


def event(stage, outcome="complete", duration_ms=None, *, _span=None, _parent_id=None,
          _content=None, **details):
    active = _active.get()
    if active is None:
        return
    trace, start = active
    try:
        fields = {}
        for key, value in details.items():
            if key not in _META:
                continue
            if key == "page_url":
                continue
            if key in ("point", "parent") and isinstance(value, str):
                try:
                    value = str(UUID(value))
                except ValueError:
                    value = fingerprint(value)
            else:
                value = _safe(value)
            fields[key] = value
        if capture_allowed() and _content:
            for key, value in _content.items():
                if isinstance(value, str) and value:
                    from app.guardrails.input_guard import sanitize_pii
                    fields[key] = _PRIVATE.sub("[redacted]", sanitize_pii(_redact(value))[0])[:24000]
        trace.events.append(Event(stage=_safe(stage), offset_ms=round((perf_counter()-start)*1000, 3),
                                  duration_ms=duration_ms, outcome=_safe(outcome), details=fields,
                                  span_id=_span, parent_span_id=_parent_id if _span else _parent.get()))
    except Exception:
        logger.warning("Diagnostic event omitted")


def capture(stage, **content):
    if capture_allowed():
        event(stage, _content=content)


def turn_metrics():
    """Stage timings can overlap. Provider first token is distinct from browser paint."""
    active = _active.get()
    if not active:
        return {}
    trace, start = active
    events = list(trace.events)
    calls = [e for e in events if e.span_id and e.stage.startswith("llm.")]
    usage_rows = [e for e in events if e.stage == "usage"]
    def elapsed(*names):
        return round(sum(e.duration_ms or 0 for e in events if e.stage in names), 1)

    metrics = {
        "total_ms": round((perf_counter() - start) * 1000, 1),
        "llm_calls": len(calls),
        "missing_usage": sum(not any(u.parent_span_id == c.span_id and u.details.get("input_tokens")
                                     is not None for u in usage_rows) for c in calls),
        "safety_ms": elapsed("llm.safety"),
        "retrieval_ms": elapsed("node.retrieve_and_sanitize"),
        "generation_ms": elapsed("llm.grounded", "llm.generate"),
        "review_ms": elapsed("llm.verify_claims", "llm.verify_requests"),
        "web_ms": elapsed("web_search"),
    }
    for key in ("input_tokens", "output_tokens", "cached_tokens"):
        metrics[key] = sum(u.details.get(key) or 0 for u in usage_rows)
    first = next((e.details["ttft_ms"] for e in events if e.stage == "deepseek.timing"
                  and e.details.get("ttft_ms") is not None), None)
    if first is not None:
        metrics["first_token_ms"] = first
    return metrics


def _export(trace):
    if os.getenv("AU_TRACE_EXPORT")=="langfuse":
        try:
            from app.langfuse_export import submit
            submit(trace)
        except Exception:
            logger.warning("Optional Langfuse export unavailable")
        return
    if os.getenv("AU_TRACE_EXPORT") not in ("otel", "logfire"):
        return
    try:
        from app.trace_export import export
        export(trace)
    except Exception:
        logger.warning("Optional telemetry export unavailable")


@contextmanager
def turn_trace(turn_id, *, synthetic_case=None, folder=None, session=None, operation="AU chat"):
    mode = os.getenv("AU_TRACE_MODE", "development" if os.getenv("AU_TRACE") == "1" else "off")
    if mode not in ("production", "development", "evaluation"):
        yield None
        return
    if mode == "evaluation" and not synthetic_case:
        mode = "development"
    trace = TurnTrace(turn_id=fingerprint(turn_id), started=datetime.now(timezone.utc), mode=mode,
                      operation=operation, session_key=fingerprint(session) if session else None,
                      case_id=_safe(synthetic_case) if mode == "evaluation" else None)
    token = _active.set((trace, perf_counter()))
    root = _parent.set(None)
    try:
        with span("turn"):
            try:
                yield trace
            finally:
                event("turn.summary", **turn_metrics())
    finally:
        _active.reset(token)
        _parent.reset(root)
        try:
            folder = Path(folder) if folder else settings.PROJECT_ROOT / "run-logs" / "traces"
            folder.mkdir(parents=True, exist_ok=True)
            with _write_lock, (folder / f"{trace.started.date()}.jsonl").open("a", encoding="utf-8") as out:
                out.write(trace.model_dump_json(exclude_none=True) + "\n")
        except Exception:
            logger.warning("Could not persist local diagnostics")
        _export(trace)


@contextmanager
def span(stage, **details):
    if not _active.get():
        yield
        return
    start = perf_counter()
    parent = _parent.get()
    current = uuid4().hex[:16]
    token = _parent.set(current)
    outcome = "complete"
    try:
        yield
    except TurnCancelled:
        outcome = "cancelled"
        raise
    except BaseException as exc:
        outcome = "failed"
        details["error"] = type(exc).__name__
        raise
    finally:
        _parent.reset(token)
        event(stage, outcome, round((perf_counter()-start)*1000, 3), _span=current,
              _parent_id=parent, **details)


def measured(stage, fn, *args, **details):
    with span(stage, **details):
        return fn(*args)


def usage(model, data):
    try:
        data = data or {}
        inp = data.get("input_tokens", data.get("prompt_tokens"))
        out = data.get("output_tokens", data.get("completion_tokens"))
        cached = (data.get("prompt_cache_hit_tokens")
                  or (data.get("input_token_details") or {}).get("cache_read")
                  or (data.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        if not all(type(x) is int and x >= 0 for x in (inp, out, cached)) or cached > inp:
            raise ValueError()
        provider_budget.record_usage(inp, out, cached)
        if not _active.get():
            return
        price = None
        if model in RATES:
            a, b, c = RATES[model]
            price = round(((inp-cached)*a + cached*b + out*c)/1_000_000, 10)
        event("usage", model=model, input_tokens=inp, output_tokens=out,
              cached_tokens=cached, estimated_usd=price)
    except Exception:
        event("usage", "unknown", model=model)


def model_call(role, runnable, messages, *, model_name=None):
    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.runnables import Runnable

    class Meter(BaseCallbackHandler):
        run_inline = True
        tokens = None

        def on_llm_end(self, response, **kwargs):
            msg = response.generations[0][0].message
            self.tokens = getattr(msg, "usage_metadata", None) or msg.response_metadata.get("token_usage")

    meter = Meter()
    model = model_name or settings.LLM_MODEL_NAME
    provider = getattr(runnable, "provider", "groq")
    with span("llm." + role, model=model, provider=provider,
              prompt_version=fingerprint(messages[0][1])):
        if role != "safety":
            capture("llm.input", system=messages[0][1], user=messages[-1][1])
        try:
            if provider == "deepseek":
                result = runnable.invoke(messages)
            else:
                # Approximate message tokens plus structured-output schema overhead.
                inputs = len(json.dumps(messages, ensure_ascii=False, default=str).encode()) // 3 + 1024
                with provider_budget.admission("groq", inputs, 1500):
                    try:
                        if isinstance(runnable, Runnable):
                            result = runnable.invoke(messages, config={"callbacks": [meter]})
                        else:
                            result = runnable.invoke(messages)
                    finally:
                        usage(model, meter.tokens)
        except provider_budget.BudgetBlocked as exc:
            event("provider.limit", "blocked", provider=provider, reason=str(exc))
            raise
        if capture_allowed():
            try:
                output = result.model_dump() if isinstance(result, BaseModel) else result
                if isinstance(output, dict):
                    output = {k: v for k, v in output.items() if k in (
                        "answer", "intent", "clarification", "search_query", "conversation_kind", "source_numbers",
                        "claims","unresolved_conflict","subqueries","needs_scope","memory_action",
                        "supported_ids","covered_turns","resolutions","verdict")}
                capture("llm.output", result=getattr(result, "content", None) or json.dumps(output, ensure_ascii=False))
            except Exception:
                event("llm.output", "unavailable")
        return result


def ranked(stage, rows):
    if not _active.get():
        return
    for rank, row in enumerate(rows, 1):
        event(stage, rank=rank, point=getattr(row, "point_id", None), parent=row.parent_id,
              fusion=getattr(row, "rrf_score", None), rerank=getattr(row, "rerank_score", None),
              score=getattr(row, "score", None), page=row.is_page_match,
              _content={"passage": (getattr(row, "text", None) or getattr(row,"full_text",""))[:1800], "url": getattr(row, "url", None)})


def evidence(sources):
    if not _active.get():
        return
    for number, (item, content) in enumerate(sources, 1):
        event("writer.source", number=number, chars=len(content),
              source=fingerprint(item.url), digest=fingerprint(content),
              _content={"url": item.url, "passage": content})


def diagnostic_search(client, collection, dense, sparse, filters, limit):
    if not synthetic():
        return
    for name, vector in (("dense", dense), ("sparse", sparse)):
        try:
            with span("diagnostic." + name, scope="filtered" if filters else "global"):
                points = client.query_points(collection_name=collection, query=vector, using=name,
                                             query_filter=filters, limit=limit, with_payload=False).points
                for i, point in enumerate(points, 1):
                    event(name, rank=i, point=str(point.id), score=point.score)
        except Exception:
            logger.warning("Diagnostic search failed")
