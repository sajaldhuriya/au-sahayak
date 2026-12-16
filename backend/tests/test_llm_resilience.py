from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from groq import APIConnectionError, APIStatusError

from app import llm_resilience as resilience
from app import observability
from app.config import settings
from app.graph.nodes import GraphNodes, AgentState, CitationItem
from app.graph.workflow import AUSahayakWorkflow
from app.retrieval.web_search_tool import AUBankWebFallback


def error(code, delay="864"):
    response = httpx.Response(code, request=httpx.Request("POST", "https://example.invalid"),
                              headers={"retry-after": delay})
    return APIStatusError("provider unavailable", response=response, body=None)


@pytest.fixture
def nodes(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    g = GraphNodes(retriever=object(), web_fallback=AUBankWebFallback(), cluster_manager=Mock())
    g._primary_name, g._backup_name = "main", "backup"
    g.llm = Mock()
    g._intent_router, g._evidence_writer, g._claim_reviewer = Mock(), Mock(), Mock()
    g._backup = {k: Mock() for k in ("generate", "classify_rewrite", "grounded", "verify_claims")}
    g._backup["generate"].invoke.return_value = SimpleNamespace(content="fallback response")
    yield g
    g.cluster_manager.record_escalation.assert_not_called()


@pytest.mark.parametrize("code", [408, 429, 500, 502, 503, 504])
def test_failover_and_automatic_recovery(nodes, code, monkeypatch):
    clock = Mock(return_value=100)
    monkeypatch.setattr(resilience, "time", SimpleNamespace(monotonic=clock))
    nodes.llm.invoke.side_effect = [error(code), SimpleNamespace(content="primary response")]
    assert nodes.model_route() == "primary"
    assert nodes._generate("system", "hello") == "fallback response"
    assert nodes.model_route() == "fallback"
    clock.return_value = 963
    assert nodes._generate("system", "hello") == "fallback response"
    nodes.llm.invoke.assert_called_once()
    clock.return_value = 964
    assert nodes.model_route() == "primary"
    assert nodes._generate("system", "hello") == "primary response"
    assert nodes._backup["generate"].invoke.call_count == 2


@pytest.mark.parametrize("code", [400, 401, 403, 422])
def test_rejected_request_is_not_replayed(nodes, code):
    nodes.llm.invoke.side_effect = error(code)
    assert nodes._generate("system", "hello") is None
    nodes._backup["generate"].invoke.assert_not_called()
    if code == 401:
        assert nodes.model_route() == "local"
        assert nodes._generate("system", "hello") is None
        nodes.llm.invoke.assert_called_once()
        nodes._backup["generate"].invoke.assert_not_called()


def test_two_failures_stop_calls_and_keep_local_diagnostics(nodes):
    nodes.llm.invoke.side_effect = APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))
    nodes._backup["generate"].invoke.side_effect = TimeoutError()
    state = AgentState(session_id="s", user_query="App login failed", sanitized_query="App login failed")
    assert nodes._generate("system", "hello") is None
    assert nodes.model_route() == "local"
    assert nodes.classify_turn_node(state)["classifier"] == "classifier_fallback"
    assert nodes.diagnostic_question_node(state)["answer_source"] == "local_prompt"
    nodes.llm.invoke.assert_called_once()
    nodes._backup["generate"].invoke.assert_called_once()
    nodes._intent_router.invoke.assert_not_called()


def test_classifier_fallback_and_trace_attribution(nodes, tmp_path, monkeypatch):
    monkeypatch.setenv("AU_TRACE_MODE", "evaluation")
    monkeypatch.setenv("AU_TRACE_EXPORT", "off")
    nodes._intent_router.invoke.side_effect = error(429)
    nodes._backup["classify_rewrite"].invoke.return_value = dict(
        intent="banking", search_query="AU account eligibility", clarification=None, conversation_kind=None)
    state = AgentState(session_id="s", user_query="Account eligibility?", sanitized_query="Account eligibility?")
    with observability.turn_trace("t_test", folder=tmp_path) as trace:
        result = nodes.classify_turn_node(state)
    assert result["search_query"] == "AU account eligibility"
    attempts = [e.details["model"] for e in trace.events if e.stage == "llm.classify_rewrite"]
    assert attempts == ["main", "backup"]
    assert any(e.details.get("retry_after_s") == 864 for e in trace.events)
    assert "provider unavailable" not in trace.model_dump_json()


def draft(nodes):
    s = AgentState(session_id="s", user_query="What is the term?", sanitized_query="What is the term?")
    item = CitationItem(title="Example", url="https://www.au.bank.in/example")
    return nodes.draft_grounded(s, [(item, "Example term is 12 months.")])


def test_backup_writer_must_also_pass_claim_review(nodes):
    nodes._evidence_writer.invoke.side_effect = error(503)
    nodes._backup["grounded"].invoke.return_value = dict(claims=[dict(text="Example term is 12 months.", quote="Example term is 12 months.", source_number=1)])
    nodes._backup["verify_claims"].invoke.return_value = dict(verdict="incomplete", supported_ids=[])
    assert draft(nodes) is None
    nodes._backup["verify_claims"].invoke.assert_called_once()
    nodes._claim_reviewer.invoke.assert_not_called()


def test_failed_review_never_releases_the_draft(nodes):
    nodes._evidence_writer.invoke.return_value = dict(claims=[dict(text="Example term is 12 months.", quote="Example term is 12 months.", source_number=1)])
    nodes._claim_reviewer.invoke.side_effect = error(429)
    nodes._backup["verify_claims"].invoke.side_effect = error(429)
    assert draft(nodes) is None
    assert nodes.model_route() == "local"
    nodes._backup["grounded"].invoke.assert_not_called()


def test_reviewer_veto_is_final(nodes):
    nodes._evidence_writer.invoke.return_value = dict(claims=[dict(text="Example term is 12 months.", quote="Example term is 12 months.", source_number=1)])
    nodes._claim_reviewer.invoke.return_value = dict(verdict="conflict", supported_ids=[])
    assert draft(nodes) is None
    nodes._backup["verify_claims"].invoke.assert_not_called()


def test_browser_shares_cooldown_with_chat(nodes, monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-placeholder")
    monkeypatch.setattr(settings, "WEB_SEARCH_MODEL_NAME", nodes._backup_name)
    post = Mock(return_value=error(429).response)
    monkeypatch.setattr(httpx, "post", post)
    assert nodes.web_fallback._browser_pages("query") == []
    assert nodes.web_fallback._browser_pages("query") == []
    post.assert_called_once()
    nodes.llm.invoke.side_effect = error(429)
    assert nodes._generate("system", "hello") is None
    nodes._backup["generate"].invoke.assert_not_called()


@pytest.mark.parametrize("backup", ["", "main"])
def test_duplicate_or_disabled_model_is_not_retried(monkeypatch, backup):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-placeholder")
    monkeypatch.setattr(settings, "LLM_MODEL_NAME", "main")
    monkeypatch.setattr(settings, "LLM_FALLBACK_MODEL_NAME", backup)
    init = Mock(return_value=Mock())
    monkeypatch.setattr(GraphNodes, "_make_client", init)
    graph = AUSahayakWorkflow(retriever=object(), web_fallback=object(), cluster_manager=object())
    init.assert_called_once()
    assert not graph.nodes._backup


@pytest.mark.parametrize("raw,seconds", [(None, 30), ("bad", 30), ("inf", 30), ("0", 1), ("3.5", 3.5)])
def test_delays(raw, seconds):
    assert resilience.retry_delay(raw) == seconds


def test_backup_only_initialization(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-placeholder")
    monkeypatch.setattr(settings, "LLM_MODEL_NAME", "main")
    monkeypatch.setattr(settings, "LLM_FALLBACK_MODEL_NAME", "backup")
    client = Mock()
    client.invoke.return_value = SimpleNamespace(content="available")
    monkeypatch.setattr(GraphNodes, "_make_client", staticmethod(lambda name: client if name == "backup" else None))
    graph = GraphNodes(retriever=object(), web_fallback=object(), cluster_manager=object())
    assert graph.model_route() == "fallback"
    assert graph._generate("system", "hello") == "available"
    assert set(graph._backup) == {"classify_rewrite", "generate", "grounded", "verify_claims",
                                  "verify_requests", "safety"}


def test_late_failure_cannot_shorten_provider_cooldown(monkeypatch):
    clock = Mock(return_value=100)
    monkeypatch.setattr(resilience, "time", SimpleNamespace(monotonic=clock))
    health = resilience.GroqHealth()
    health.failure("main", error(429, "864"))
    health.failure("main", error(503, "5"))
    clock.return_value = 110
    assert not health.ready("main")
    assert health.ready("backup")
