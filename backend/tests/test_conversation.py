import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import chat_router
from app.api.chat_session_store import SessionStore
from app.api.telemetry_routes import TelemetryStore
from app.cache.semantic_cache import SemanticCache
from app.config import settings
from app.graph.state import AgentState
from app.graph.workflow import AUSahayakWorkflow
from app.retrieval.web_search_tool import WebSearchHit
from app.schemas import HydratedParent, RetrievalResponse


class RecordingRetriever:
    def __init__(self):
        self.queries = []

    def retrieve(self, query, **kwargs):
        self.queries.append(query)
        return RetrievalResponse(query=query)


class NoWebSearch:
    def search(self, query):
        return []


def test_model_classifies_ambiguous_messages_without_search(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    workflow = AUSahayakWorkflow(retriever=object(), web_fallback=object(), cluster_manager=object())

    class FakeClassifier:
        def invoke(self, messages):
            assert json.loads(messages[-1][1])["message"] == "It is lovely to meet you."
            return {"intent": "conversation", "conversation_kind": "greeting",
                    "search_query": None, "clarification": None}

    workflow.nodes._intent_router = FakeClassifier()
    reply = workflow.invoke(AgentState(session_id="test", user_query="It is lovely to meet you."))
    assert reply.intent == "conversation"
    assert next(step for step in reply.trace if step.stage == "classify_turn").outcome == "groq"


def test_model_classifies_and_answers_recognizable_conversation(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    workflow = AUSahayakWorkflow(retriever=object(), web_fallback=object(), cluster_manager=object())

    class FakeModel:
        def __init__(self):
            self.calls = []

        def invoke(self, messages):
            message = messages[-1][1]
            self.calls.append(message)
            if message.startswith("{"):
                query = json.loads(message)["message"]
                return {"intent": "conversation" if query == "from where are you" else "banking",
                        "conversation_kind": "identity" if query == "from where are you" else None,
                        "search_query": None, "clarification": None}
            assert "from where are you" in message
            return SimpleNamespace(content="I’m AU Sahayak, a virtual assistant for AU Bank.")

    model = FakeModel()
    workflow.nodes.llm = workflow.nodes._intent_router = model
    reply = workflow.invoke(AgentState(session_id="test", user_query="from where are you"))
    assert reply.intent == "conversation" and reply.answer_source == "groq"
    assert "virtual assistant" in reply.answer and not reply.citations
    assert len(model.calls) == 2
    scoped = workflow.invoke(AgentState(session_id="test", user_query="what is llm"))
    assert scoped.intent == "out_of_scope" and "AU Bank products and services" in scoped.answer
    assert not scoped.citations and not scoped.retrieved_parents and len(model.calls) == 3


def test_standalone_followup_and_web_fallback_verify_source(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    query = "AU Bank savings accounts for minors under 18 years"
    retriever = RecordingRetriever()

    class Web:
        def search(self, text):
            assert text == query
            return [WebSearchHit(title="AU Kids Savings", url="https://www.au.bank.in/kids",
                                 snippet="AU Kids Savings Account is available to eligible children under 18.")]

    workflow = AUSahayakWorkflow(retriever=retriever, web_fallback=Web(), cluster_manager=object())

    class Classifier:
        def invoke(self, messages):
            context = json.loads(messages[-1][1])
            assert context["recent_conversation"][0]["content"] == "types of accounts in au bank"
            assert context["message"] == "is there any acciunt for less than 18"
            return {"intent": "banking", "conversation_kind": None, "search_query": query, "clarification": None}

    class Writer:
        def invoke(self, messages):
            sources = json.loads(messages[-1][1])["sources"]
            assert "under 18" in sources[0]["text"]
            return {"claims": [{"text": "Yes. See AU Kids Savings Account for eligible children under 18.",
                                "source_number": 1, "quote": sources[0]["text"]}]}

    workflow.nodes._intent_router = Classifier()
    workflow.nodes._evidence_writer = Writer()
    class Reviewer:
        def invoke(self, messages):
            payload = json.loads(messages[-1][1])
            assert payload["claims"][0]["id"] == 1
            return {"verdict": "supported", "supported_ids": [1]}

    workflow.nodes._claim_reviewer = Reviewer()
    reply = workflow.invoke(AgentState(session_id="test", user_query="is there any acciunt for less than 18",
        chat_history=[{"role": "user", "content": "types of accounts in au bank"}]))
    assert retriever.queries == [query]
    assert reply.used_web_fallback and len(reply.citations) == 1
    assert "Kids Savings Account" in reply.answer


def test_low_relevance_sources_do_not_become_an_answer(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)

    class WeakRetriever:
        def retrieve(self, query, **kwargs):
            return RetrievalResponse(query=query, results=[HydratedParent(
                parent_id="test-parent", record_id="test-record", url="https://www.au.bank.in/",
                base_url="https://www.au.bank.in/", category="personal-banking", sub_topic="Example",
                title="Unrelated result", full_text="Unrelated text", matched_child_text="Do not quote this", score=-7.3,
            )])

    workflow = AUSahayakWorkflow(retriever=WeakRetriever(), web_fallback=NoWebSearch(), cluster_manager=object())
    reply = workflow.invoke(AgentState(session_id="test", user_query="Something unclear about AU Bank accounts"))
    assert reply.needs_clarification
    assert not reply.citations
    assert "Do not quote" not in reply.answer
    assert next(step for step in reply.trace if step.stage == "grounded_answer").outcome == "no_evidence"


def test_conversation_preserves_and_can_end_troubleshooting(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    workflow = AUSahayakWorkflow(retriever=object(), web_fallback=object(), cluster_manager=object())
    state = AgentState(session_id="test", user_query="Thanks!", diagnostic_turn_count=2,
                       diagnostic_notes=["App login failed"])

    reply = workflow.invoke(state)
    assert reply.intent == "conversation"
    assert reply.diagnostic_turn_count == 2
    assert not reply.escalated_cluster
    assert not reply.citations

    resolved = workflow.invoke(state.model_copy(update={"user_query": "It works now, thanks!"}))
    assert resolved.intent == "conversation"
    assert resolved.diagnostic_turn_count == 0
    assert resolved.diagnostic_notes == []
    assert not resolved.escalated_cluster


def test_public_bank_questions_never_bypass_retrieval(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    retriever = RecordingRetriever()
    workflow = AUSahayakWorkflow(retriever=retriever, web_fallback=NoWebSearch(), cluster_manager=object())
    questions = ("what is au bank", "how many types of cards does AU Bank provide",
                 "Minimum balance for AU Women Savings Account", "What documents do I need for AU Digital Savings?")
    for question in questions:
        reply = workflow.invoke(AgentState(session_id="test", user_query=question))
        assert reply.needs_clarification and reply.citations == []
        assert reply.trace[-1].stage == "grounded_answer"
    assert retriever.queries == list(questions)


def test_api_conversation_and_followup_use_different_graph_branches(tmp_path, monkeypatch):
    origin = "http://127.0.0.1:8001"
    monkeypatch.setattr(settings, "CHAT_ALLOWED_ORIGINS", [origin])
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    retriever = RecordingRetriever()
    app = FastAPI()
    app.include_router(chat_router)
    from app.support.models import TicketStatus

    class TicketManager:
        def __init__(self):
            self.reports = []

        def record_escalation(self, payload):
            self.reports.append(payload)
            from app.support.models import TicketCluster
            return TicketCluster(cluster_id="TKT-test", canonical_title="Login", issue_summary="Login fails",
                                 category="digital", status=TicketStatus.OPEN, ticket_count=1,
                                 created_at="2026-01-01", updated_at="2026-01-01"), True

    tickets = TicketManager()
    app.state.workflow = AUSahayakWorkflow(retriever=retriever, web_fallback=NoWebSearch(), cluster_manager=tickets)
    app.state.sessions = SessionStore(tmp_path / "sessions.db")
    app.state.telemetry = TelemetryStore(tmp_path / "telemetry.db")
    app.state.semantic_cache = SemanticCache(tmp_path / "cache.db", dense_model=object())

    with TestClient(app, base_url=origin, headers={"Origin": origin}) as client:
        page = {"pageKey": "digital-savings"}
        created = client.post("/v1/chat/sessions", json={"language": "en", "pageContext": page})
        assert created.status_code == 201
        turns_url = created.headers["Location"] + "/turns"

        last_turn = None

        def turn(text):
            nonlocal last_turn
            submitted = client.post(
                turns_url,
                headers={"X-CSRF-Token": created.headers["X-CSRF-Token"], "Idempotency-Key": uuid4().hex},
                json={"pageContext": page, "input": {"type": "text", "text": text}},
            )
            assert submitted.status_code == 202, submitted.text
            completed = client.get(submitted.headers["Location"]).json()
            assert completed["status"] == "complete"
            last_turn = completed["id"]
            return completed["answer"]

        assert turn("Hi, how are you?")["kind"] == "conversation"
        greeting = turn("hy")
        assert greeting["kind"] == "conversation"
        assert [step["stage"] for step in greeting["trace"]] == [
            "request_policy", "cache", "input_guard", "classify_turn", "conversation",
        ]
        assert turn("heyyy 👋")["kind"] == "conversation"
        assert turn("from where are you")["kind"] == "conversation"
        assert "digital banking" in turn("tum kya kya kar skte ho")["text"]
        scope = turn("what is llm")
        assert scope["kind"] == "safe_fallback" and scope["whyThisAnswer"]["intent"] == "out_of_scope"
        assert not scope["citations"]
        assert retriever.queries == []

        faq = "Hi, what is an AU Digital Savings Account?"
        assert turn(faq)["whyThisAnswer"]["intent"] == "faq_inquiry"
        assert turn("Thanks!")["kind"] == "conversation"
        followup = "What about the documents?"
        documents = turn(followup)
        assert documents["whyThisAnswer"]["intent"] == "faq_inquiry"
        assert documents["citations"] == []
        assert retriever.queries[-1] == f"{faq} | {followup}"
        fees = turn("What charges apply to this savings account?")
        assert not fees["citations"]
        assert fees["trace"][-1]["stage"] == "grounded_answer"

        assert turn("The app is not working")["diagnosticTurnCount"] == 1
        assert turn("Thanks")["diagnosticTurnCount"] == 1
        product = "How do I open a savings account?"
        assert turn(product)["whyThisAnswer"]["intent"] == "faq_inquiry"
        assert retriever.queries[-1] == product
        resolved = turn("I fixed it")
        assert resolved["kind"] == "conversation" and resolved["diagnosticTurnCount"] == 0
        assert not tickets.reports

        def choose(choice, parent, key=None):
            return client.post(turns_url, headers={"X-CSRF-Token": created.headers["X-CSRF-Token"],
                                                   "Idempotency-Key": key or uuid4().hex},
                               json={"pageContext": page, "replyToTurnId": parent,
                                     "input": {"type": "support_choice", "choice": choice}})

        turn("Login shows an error")
        assert choose("ticket", last_turn).status_code == 409
        turn("The AU 0101 app is still failing")
        offer = turn("It still fails after restarting")
        assert {item["choice"] for item in offer["actions"]} == {"continue", "ticket"}
        assert not tickets.reports
        first_offer = last_turn
        continued = choose("continue", first_offer)
        assert continued.status_code == 202
        assert not client.get(continued.headers["Location"]).json()["answer"]["actions"]
        assert not tickets.reports and choose("ticket", first_offer).status_code == 409
        turn("Login still fails after trying mobile data")
        key = uuid4().hex
        booked = choose("ticket", last_turn, key)
        assert booked.status_code == 202
        assert client.get(booked.headers["Location"]).json()["answer"]["ticket"]["cluster_id"] == "TKT-test"
        assert choose("ticket", last_turn, key).headers["Location"] == booked.headers["Location"]
        assert len(tickets.reports) == 1
