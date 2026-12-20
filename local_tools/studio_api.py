"""Read-only bridge for the local Langflow studio. Never mounted in deployment."""
import secrets
from copy import copy
import threading
from uuid import uuid4
from fastapi import HTTPException, Request
from pydantic import BaseModel,Field,ConfigDict
from app.config import settings
from app.graph.preview import search_preview
from app.observability import turn_trace,capture,turn_metrics,event
from app.api.chat_routes import page
from app.guardrails.input_guard import validate_user_input
from app.graph.dialogue import private_request

class StudioRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    question:str=Field(min_length=1,max_length=600)
    previous:str=Field(default="",max_length=400)
    page_key:str=Field(default="home",max_length=75)
    session:str=Field(default="",max_length=128)

def attach(app):
    if settings.AU_ENV!="local" or len(settings.AU_FLOW_TOKEN)<32:
        return
    lock=threading.Lock()

    @app.post("/lab/run",include_in_schema=False)
    def run(body:StudioRequest,request:Request):
        token=request.headers.get("x-au-flow","")
        if request.headers.get("origin") or not secrets.compare_digest(token.encode(),settings.AU_FLOW_TOKEN.encode()):
            raise HTTPException(403)
        for text in [body.question,body.previous]:
            if text:
                check=validate_user_input(text)
                if check.blocked or check.incident or check.pii_redacted or private_request(text):
                    raise HTTPException(422,"Public test questions only")
        url=page(body.page_key)[1] if body.page_key!="home" else None
        if not lock.acquire(False):
            raise HTTPException(429)
        try:
            sid=body.session or uuid4().hex
            with turn_trace(uuid4().hex,session=sid,operation="AU Langflow") as trace:
                if trace is None:
                    raise HTTPException(503,"Enable development tracing")
                # The studio component only inspects retrieval. Keep the website's
                # real model and provider bindings untouched on its shared graph.
                inspector=copy(app.state.workflow.nodes)
                inspector.llm=None
                inspector._backup={}
                state=search_preview(inspector,body.question,sid,url=url,previous=body.previous,studio=True)
                capture("response",answer=state.answer)
                event("turn.result",state.answer_source or "unknown",citations=len(state.citations))
                return dict(trace_id=trace.trace_id,query=state.search_query,answer=state.answer,
                    latency=turn_metrics(),sources=[s.url for s in state.citations],
                    parents=[dict(title=p.title,source=p.url,score=p.score) for p in state.retrieved_parents],
                    stages=[dict(name=e.stage,ms=e.duration_ms) for e in trace.events if e.span_id])
        finally:
            lock.release()
