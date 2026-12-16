"""Optional post-turn span export. Never forward prompts, text or raw exceptions."""
import os
import logging
import hashlib
from functools import lru_cache
from dotenv import dotenv_values
from app.config import settings


def _values():
    return dotenv_values(settings.PROJECT_ROOT / ".env", interpolate=False)


def configure_tracing():
    values = _values()
    for key in ("AU_TRACE_MODE", "AU_TRACE_EXPORT"):
        if values.get(key):
            os.environ.setdefault(key, values[key])
    if os.getenv("AU_TRACE_EXPORT") == "logfire" and not (
        os.getenv("LOGFIRE_TOKEN") or values.get("LOGFIRE_TOKEN")
    ):
        logging.getLogger(__name__).warning("Logfire export paused until LOGFIRE_TOKEN is set")


@lru_cache
def _logfire_tracer():
    # Failed initializations are never cached. A first token can be added live.
    token = os.getenv("LOGFIRE_TOKEN") or _values().get("LOGFIRE_TOKEN")
    if not token or not token.strip():
        raise ValueError("Missing Logfire write token")
    import logfire
    client = logfire.configure(local=True, token=token.strip(), service_name="au-sahayak",
                               send_to_logfire=True, console=False, metrics=False)
    return client.config.get_tracer_provider().get_tracer("au-sahayak")


@lru_cache
def tracer(kind):
    from opentelemetry import trace
    if kind == "logfire":
        return _logfire_tracer()
    return trace.get_tracer("au-sahayak")


def export_paint(turn_id, milliseconds):
    """Client-reported paint estimate arrives after the backend trace closes."""
    kind = os.getenv("AU_TRACE_EXPORT")
    if kind not in ("otel", "logfire") or os.getenv("AU_TRACE_MODE") not in ("production", "development"):
        return
    try:
        tracer(kind).start_span("widget.first_visible", attributes={
            "au.turn_key": hashlib.sha256(turn_id.encode()).hexdigest()[:16],
            "au.first_visible_ms": milliseconds,
        }).end()
    except Exception:
        logging.getLogger(__name__).warning("Widget timing export unavailable")


def export(turn):
    from opentelemetry import trace
    from opentelemetry.context import Context
    engine = tracer(os.environ["AU_TRACE_EXPORT"])
    parents = {}
    epoch = int(turn.started.timestamp()*1e9)
    spans = [e for e in turn.events if e.span_id]
    for e in reversed(spans):
        parent = parents.get(e.parent_span_id)
        ctx = trace.set_span_in_context(parent, Context()) if parent else Context()
        attrs = {"au.trace_id": turn.trace_id, "au.outcome": e.outcome,
                 "au.turn_key": hashlib.sha256(turn.turn_id.encode()).hexdigest()[:16]}
        for key in ("model", "provider", "prompt_version", "error"):
            if e.details.get(key):
                attrs["au."+key] = e.details[key]
        for child in turn.events:
            if child.parent_span_id == e.span_id and child.stage == "turn.summary":
                attrs.update({"au."+k: v for k,v in child.details.items() if type(v) in (float, int)})
            if child.parent_span_id == e.span_id and child.stage in ("usage", "deepseek.timing"):
                attrs.update({"au."+k: v for k,v in child.details.items() if type(v) in (float, int, bool)})
        obj = engine.start_span(e.stage, context=ctx, attributes=attrs,
                                start_time=epoch+max(0,int((e.offset_ms-e.duration_ms)*1e6)))
        if e.outcome == "failed":
            obj.set_status(trace.StatusCode.ERROR)
        parents[e.span_id] = obj
    for e in turn.events:
        if not e.span_id and e.parent_span_id in parents:
            fields = {"au."+k: v for k, v in e.details.items()
                      if type(v) in (float, int, bool) or k in (
                          "model", "provider", "error", "kind", "reason", "scope", "source",
                          "expected_ids", "returned_ids", "rejected_ids", "page_url",
                      ) and isinstance(v, str)}
            if fields or e.stage.startswith(("safety.", "guardrail.", "grounding", "web.")):
                parents[e.parent_span_id].add_event(e.stage, {"au.outcome": e.outcome, **fields},
                                                    timestamp=epoch+int(e.offset_ms*1e6))
    for e in spans:
        parents[e.span_id].end(end_time=epoch+int(e.offset_ms*1e6))
