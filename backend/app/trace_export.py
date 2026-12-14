"""Optional post-turn span export. Never forward prompts, text or raw exceptions."""
import os
from functools import lru_cache


@lru_cache
def tracer(kind):
    from opentelemetry import trace
    if kind == "logfire":
        import logfire
        logfire.configure(service_name="au-sahayak", send_to_logfire=True, console=False)
    return trace.get_tracer("au-sahayak")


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
        attrs = {"au.trace_id": turn.trace_id, "au.outcome": e.outcome}
        for child in turn.events:
            if child.parent_span_id == e.span_id and child.stage == "usage":
                attrs.update({"au."+k: v for k,v in child.details.items() if type(v) in (float,int)})
        obj = engine.start_span(e.stage, context=ctx, attributes=attrs,
                                start_time=epoch+max(0,int((e.offset_ms-e.duration_ms)*1e6)))
        if e.outcome == "failed":
            obj.set_status(trace.StatusCode.ERROR)
        parents[e.span_id] = obj
    for e in spans:
        parents[e.span_id].end(end_time=epoch+int(e.offset_ms*1e6))
