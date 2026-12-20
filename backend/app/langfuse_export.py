"""Convert the graph's already-filtered events to a single OTLP trace.
No auto-instrumentation, raw HTTP headers or exception bodies are collected.
"""
import json
import logging
import os
import queue
import threading
from urllib.parse import urlsplit
import httpx
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status
from app.config import settings

log = logging.getLogger(__name__)
_pending = queue.Queue(maxsize=32)
_lock = threading.Lock()
_worker = None
_delivered = 0
_failed = 0
_dropped = 0
CONTENT = {"user", "system", "passage", "url", "result", "answer", "original",
           "rewritten_query", "query", "text", "input", "output", "message", "content"}

def config():
    url = settings.LANGFUSE_BASE_URL.rstrip("/")
    parsed = urlsplit(url)
    allowed = (parsed.scheme=="https" or settings.AU_ENV=="local" and parsed.scheme=="http"
               and parsed.hostname in ("localhost","127.0.0.1"))
    if (not allowed or not parsed.hostname or parsed.username or parsed.password or parsed.query or
            parsed.fragment or not settings.LANGFUSE_SECRET_KEY or not settings.LANGFUSE_PUBLIC_KEY):
        raise ValueError("Invalid Langfuse configuration")
    return url,(settings.LANGFUSE_PUBLIC_KEY,settings.LANGFUSE_SECRET_KEY)

def detailed():
    return (settings.AU_ENV=="local" and settings.AU_TRACE_EXCERPTS
            and settings.LANGFUSE_BASE_URL.rstrip("/") in ("http://127.0.0.1:3000","http://localhost:3000"))

def attr(k,v):
    if type(v) is bool:
        value=AnyValue(bool_value=v)
    elif type(v) is int:
        value=AnyValue(int_value=v)
    elif type(v) is float:
        value=AnyValue(double_value=v)
    else:
        value=AnyValue(string_value=v if isinstance(v,str) else json.dumps(v,ensure_ascii=False))
    return KeyValue(key=k,value=value)

def encode(turn):
    request=ExportTraceServiceRequest()
    resource=request.resource_spans.add()
    resource.resource.attributes.extend([attr("service.name","au-sahayak-v3"),attr("deployment.environment.name",settings.AU_ENV)])
    scope=resource.scope_spans.add()
    scope.scope.name="au-sahayak"
    epoch=int(turn.started.timestamp()*1e9)
    children={}
    for event in turn.events:
        if not event.span_id:
            children.setdefault(event.parent_span_id,[]).append(event)
    show=turn.mode!="production" and detailed()
    def fields(e):
        from app.observability import _META
        return {k:v for k,v in e.details.items() if v is not None and (show or k in _META)}
    for event in turn.events:
        if not event.span_id:
            continue
        name=event.stage
        start=epoch+max(0,int((event.offset_ms-(event.duration_ms or 0))*1e6))
        span=scope.spans.add(name=name,trace_id=bytes.fromhex(turn.trace_id),span_id=bytes.fromhex(event.span_id),
            parent_span_id=bytes.fromhex(event.parent_span_id) if event.parent_span_id else b"",
            kind=Span.SPAN_KIND_INTERNAL,start_time_unix_nano=start,end_time_unix_nano=epoch+int(event.offset_ms*1e6))
        failed=event.outcome=="failed"
        span.status.code=Status.STATUS_CODE_ERROR if failed else Status.STATUS_CODE_OK
        kind="span"
        if name.startswith("llm."):kind="generation"
        elif name in ("hybrid","retrieve","node.retrieve_and_sanitize","rerank","hydrate","sanitize"):kind="retriever"
        elif name in ("query_embedding","ingest.embed"):kind="embedding"
        elif name.startswith(("tool.","qdrant.","web.")):kind="tool"
        elif name=="turn":kind="chain"
        prefix="langfuse.observation."
        data={prefix+"type":kind,prefix+"level":"ERROR" if failed else "DEFAULT",
              prefix+"metadata.outcome":event.outcome,"langfuse.environment":settings.AU_ENV}
        for key,value in fields(event).items():
            data[prefix+"metadata."+key]=value
        if event.details.get("model"):
            data[prefix+"model.name"]=event.details["model"]
        if not event.parent_span_id:
            data["langfuse.trace.name"]=turn.operation
            data["langfuse.trace.metadata.turn"]=turn.turn_id
            if turn.session_key:data["session.id"]=turn.session_key
            if turn.case_id:data["langfuse.trace.metadata.case"]=turn.case_id
        grouped={}
        for child in children.get(event.span_id,[]):
            values=fields(child)
            group=grouped.setdefault(child.stage,[])
            if len(group)<40:
                group.append({"outcome":child.outcome,**values})
            if child.stage=="usage":
                if values.get("input_tokens") is not None:
                    cached=values.get("cached_tokens",0)
                    data[prefix+"usage_details"]={"input":max(0,values["input_tokens"]-cached),
                        "input_cached_tokens":cached,"output":values.get("output_tokens",0)}
                if "estimated_usd" in values:
                    data[prefix+"cost_details"]={"total":values["estimated_usd"]}
            if child.stage in ("llm.input","request","query") and show:
                data[prefix+"input"]=values
            if (child.stage=="llm.output" or child.stage=="response" and "answer" in values) and show:
                data[prefix+"output"]=values
            if child.stage=="request" and show:data["langfuse.trace.input"]=values
            if child.stage=="response" and show and "answer" in values:data["langfuse.trace.output"]=values
        for key,values in grouped.items():
            data[prefix+"metadata."+key]=values
            if key=="hybrid" and name=="rerank" and show:
                data[prefix+"input"]=values
            elif key in ("writer.source","reranked","parents","hydrated","hybrid") and show:
                data.setdefault(prefix+"output",values)
        span.attributes.extend(attr(k,v) for k,v in data.items())
    return request.SerializeToString()

def send(turn):
    url,auth=config()
    response=httpx.post(url+"/api/public/otel/v1/traces",content=encode(turn),
        headers={"Content-Type":"application/x-protobuf"},auth=auth,timeout=8,trust_env=False)
    response.raise_for_status()

def drain():
    global _delivered,_failed
    while True:
        turn=_pending.get()
        try:
            send(turn)
            with _lock:
                _delivered += 1
        except Exception as exc:
            with _lock:
                _failed += 1
            log.warning("Langfuse delivery failed (%s). Local trace retained.",type(exc).__name__)
        finally:
            _pending.task_done()

def submit(turn):
    global _worker,_dropped
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker=threading.Thread(target=drain,daemon=True,name="langfuse-delivery")
            _worker.start()
    try:
        _pending.put_nowait(turn)
    except queue.Full:
        with _lock:
            _dropped += 1
        log.warning("Langfuse queue saturated. Local trace retained.")

def status():
    with _lock:
        return dict(queued=_pending.qsize(),delivered=_delivered,failed=_failed,dropped=_dropped)

def flush(timeout=None):
    # Bound production shutdown even if the observability service is offline.
    with _pending.all_tasks_done:
        return _pending.all_tasks_done.wait_for(lambda:_pending.unfinished_tasks==0,timeout)
