"""Offline tests for V3 boundaries and observability. No model or database service."""
import json
from types import SimpleNamespace
from pathlib import Path
import sys

import pytest
from app import observability as obs
from app import langfuse_export as export
from app.config import settings
from app.graph.source_budget import prepare
from app.ingestion.chunker import StructureChunker

def test_whole_evidence():
    allowed=SimpleNamespace(url="https://www.aubank.in/loans")
    other=SimpleNamespace(url="https://www.aubank.in.example.com/")
    items=[(other,"trap"),(allowed,"amount"),(allowed,"amount"),(allowed,"condition")]
    assert prepare(items,budget=10)==[(allowed,"amount")]
    assert prepare(items,budget=10,preserve=True)==[]
    assert len(prepare(items))==2

@pytest.mark.parametrize("production",[True,False])
def test_redaction_usage_and_trace_tree(monkeypatch,tmp_path,production):
    monkeypatch.setenv("AU_TRACE_MODE","production" if production else "development")
    monkeypatch.setenv("AU_TRACE_EXPORT","off")
    monkeypatch.setattr(settings,"AU_TRACE_EXCERPTS",True)
    monkeypatch.setattr(settings,"LANGFUSE_BASE_URL","http://127.0.0.1:3000")
    monkeypatch.setattr(settings,"AU_FLOW_TOKEN","private-test-token")
    with obs.turn_trace("a-private-id",session="original-session",folder=tmp_path) as trace:
        obs.capture("request",query="testword private-test-token")
        with obs.span("llm.grounded",model="testmodel"):
            obs.capture("llm.input",user="testword")
            obs.event("usage",input_tokens=12,cached_tokens=4,output_tokens=3)
        obs.capture("response",answer="testword")
        obs.event("response",kind="answer")
        assert obs.turn_metrics()["llm_calls"]==1
    data=export.encode(trace)
    for secret in [b"a-private-id",b"original-session",b"private-test-token"]:
        assert secret not in data
    assert (b"testword" in data) is (not production)
    spans=export.ExportTraceServiceRequest.FromString(data).resource_spans[0].scope_spans[0].spans
    child,root=spans
    assert child.parent_span_id==root.span_id and child.trace_id==root.trace_id
    assert child.start_time_unix_nano<=child.end_time_unix_nano
    fields={a.key:a.value.string_value for a in child.attributes}
    assert json.loads(fields["langfuse.observation.usage_details"])==dict(input=8,input_cached_tokens=4,output=3)
    if not production:
        assert any(a.key=="langfuse.observation.output" and "testword" in a.value.string_value for a in root.attributes)

def test_local_only(monkeypatch):
    monkeypatch.setattr(settings,"AU_ENV","production")
    monkeypatch.setattr(settings,"LANGFUSE_BASE_URL","http://127.0.0.1:3000")
    assert not export.detailed()
    with pytest.raises(ValueError):
        export.config()

def test_sections(monkeypatch,tmp_path):
    monkeypatch.setattr(settings,"AU_SECTION_CHUNKING",True)
    splitter=StructureChunker(tmp_path/"test.db",chunk_size=30,chunk_overlap=6)
    body="Account service fees.\nMinimum balance required.\nApply in branch. Last term."
    chunks=splitter.split_markdown_sections(body)
    assert chunks[0]=="Account service fees."
    assert max(map(len,chunks))<=30
    assert all(word in " ".join(chunks).split() for word in body.split())
    assert "".join(splitter.split_markdown_sections("a"*127))=="a"*127

def test_studio_requires_token_and_public_input(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"local_tools"))
    from studio_api import attach
    monkeypatch.setattr(settings,"AU_FLOW_TOKEN","x"*40)
    server=FastAPI()
    attach(server)
    client=TestClient(server)
    assert client.post("/lab/run",json={"question":"test"}).status_code==403
    headers={"x-au-flow":"x"*40}
    assert client.post("/lab/run",json={"question":"test@sample.example"},headers=headers).status_code==422
    assert client.post("/lab/run",json={"question":"test"},headers=dict(headers,origin="https://test.example")).status_code==403
    monkeypatch.setattr(settings,"AU_ENV","production")
    production=FastAPI()
    attach(production)
    assert TestClient(production).post("/lab/run",json={"question":"test"}).status_code==404
