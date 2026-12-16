from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from app import observability as obs
from evaluation.observability.analysis import analyze, attach, report
from evaluation.core.run_manager import Run
from evaluation.core.schemas import Case
from evaluation.core.storage import Workspace
from evaluation.dataset_builder.datasets import publish


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    monkeypatch.setenv("AU_TRACE_MODE", "evaluation")
    monkeypatch.setenv("AU_TRACE_EXPORT", "off")


@pytest.mark.parametrize("mode", ["production", "development", "evaluation"])
def test_api_context_cannot_capture_content(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("AU_TRACE_MODE", mode)
    with obs.turn_trace("t_public", folder=tmp_path) as trace:
        obs.capture("request", question="private customer text")
        obs.event("rank", raw="private customer text", parent="a", _content={"url":"private customer text"})
        obs.diagnostic_search(None, None, None, None, None, None)
    assert "private customer" not in trace.model_dump_json()
    assert [e.stage for e in trace.events] == ["rank", "turn"]


def test_isolated_nested_requests(tmp_path):
    def run(i):
        with obs.turn_trace(f"t_{i}", synthetic_case=f"q_{i}", folder=tmp_path) as trace:
            with obs.span("nested"):
                obs.event("mark", count=i)
        return trace

    with ThreadPoolExecutor(max_workers=5) as pool:
        traces = list(pool.map(run, range(16)))
    assert len({t.trace_id for t in traces}) == 16
    for i, t in enumerate(traces):
        mark, nested, root = t.events
        assert mark.details["count"] == i
        assert mark.parent_span_id == nested.span_id and nested.parent_span_id == root.span_id


def test_redact_and_escape(tmp_path, monkeypatch):
    monkeypatch.setattr(obs.settings, "GROQ_API_KEY", "fake-key-for-tests")
    with obs.turn_trace("t_demo", synthetic_case="case", folder=tmp_path):
        obs.capture("query", question="OTP is 123456 a@example.net fake-key-for-tests <script>bad()</script>")
    report(tmp_path.glob("*.jsonl"), tmp_path/"view")
    html = (tmp_path/"view/timeline.html").read_text(encoding="utf-8")
    assert "123456" not in html and "example.net" not in html and "fake-key" not in html
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_failed_call_and_incomplete_usage(tmp_path):
    def fail(*args):
        raise TimeoutError("Never serialize the exception body")

    with pytest.raises(TimeoutError):
        with obs.turn_trace("t_error", folder=tmp_path) as trace:
            obs.model_call("writer", SimpleNamespace(invoke=fail), [("system", "sample")])
    summary = analyze(trace)
    assert summary["estimated_token_usd"] is None
    assert summary["usage_unknown"] == 1
    assert "Never serialize" not in trace.model_dump_json()
    assert trace.events[-1].outcome == "failed"


def test_prices_and_attachment(tmp_path):
    ws = Workspace(tmp_path)
    stage = "00_observability"
    manifest = publish(ws, stage, "example", [Case(case_id="a", group_id="g", inputs={"q":1}, expected={"a":2})])
    split = next(s for s,n in manifest.counts.items() if n)
    with Run(ws, stage, "example", split) as run:
        with obs.turn_trace("t_test", synthetic_case="a", folder=tmp_path) as trace:
            with obs.span("llm.sample"):
                obs.usage("openai/gpt-oss-120b", {"input_tokens":100, "output_tokens":20,
                                                 "input_token_details":{"cache_read":40}})
            obs.capture("query", question="synthetic-only")
        attach(run, trace)
        run.record({"case_id":"a", "status":"pass", "trace_id":trace.trace_id})
    assert analyze(trace)["estimated_token_usd"] == pytest.approx(0.0000408)
    assert "synthetic-only" not in (run.path/"traces.jsonl").read_text()


def test_diagnostic_failure_is_nonfatal(tmp_path):
    with obs.turn_trace("t_diagnostic", synthetic_case="demo", folder=tmp_path) as trace:
        obs.diagnostic_search(None, "collection", [], [], None, 3)
    assert sum(e.outcome == "failed" for e in trace.events) == 2


def test_exporter_and_disk_failure_do_not_change_result(tmp_path, monkeypatch):
    from app import trace_export
    monkeypatch.setenv("AU_TRACE_EXPORT", "otel")
    monkeypatch.setattr(trace_export, "export", lambda trace: 1/0)
    bad_folder = tmp_path/"file"
    bad_folder.touch()
    with obs.turn_trace("test", folder=bad_folder):
        assert obs.measured("test", lambda: 5) == 5


def test_external_export_contains_no_content(tmp_path, monkeypatch):
    from app import trace_export
    pytest.importorskip("opentelemetry.trace")
    from opentelemetry.trace import NonRecordingSpan, INVALID_SPAN_CONTEXT
    sent = []
    def start_span(name, **kwargs):
        sent.append((name, kwargs["attributes"]))
        return NonRecordingSpan(INVALID_SPAN_CONTEXT)
    monkeypatch.setattr(trace_export, "tracer", lambda kind: SimpleNamespace(start_span=start_span))
    monkeypatch.setenv("AU_TRACE_EXPORT", "otel")
    with obs.turn_trace("test", synthetic_case="demo", folder=tmp_path):
        with obs.span("llm.sample"):
            obs.capture("text", question="Read me locally")
    assert len(sent) == 2 and "Read me" not in str(sent)


def test_logfire_first_token_can_be_added_live(tmp_path, monkeypatch):
    import sys
    from app import trace_export as exporter
    monkeypatch.setattr(exporter.settings, "PROJECT_ROOT", tmp_path)
    for key in ("AU_TRACE_EXPORT", "AU_TRACE_MODE", "LOGFIRE_TOKEN"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)
    path = tmp_path / ".env"
    path.write_text("AU_TRACE_EXPORT=logfire\nAU_TRACE_MODE=production\n")
    exporter.configure_tracing()
    calls = []
    def configure(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(config=SimpleNamespace(get_tracer_provider=lambda: SimpleNamespace(get_tracer=lambda name: name)))
    monkeypatch.setitem(sys.modules, "logfire", SimpleNamespace(configure=configure))
    exporter._logfire_tracer.cache_clear()
    try:
        with pytest.raises(ValueError):
            exporter._logfire_tracer()
        path.write_text("LOGFIRE_TOKEN=synthetic\n")
        assert exporter._logfire_tracer() == "au-sahayak"
        assert calls[0]["token"] == "synthetic" and calls[0]["local"]
    finally:
        exporter._logfire_tracer.cache_clear()
