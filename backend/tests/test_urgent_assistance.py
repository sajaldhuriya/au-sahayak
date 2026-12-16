"""Safety routing through the API and compiled graph with external services unavailable."""
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.api import chat_routes as chat
from app.graph.nodes import GraphNodes
from app.graph.state import AgentState
from app.graph.urgent import REPORT_URL
from app.graph.workflow import AUSahayakWorkflow
from app.guardrails import validate_user_input


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(GraphNodes, "_init_llm", lambda self: None)
    db = tmp_path / "parents.db"
    retriever = Mock()
    retriever.expander.parent_db_path = db
    web, tickets = Mock(), Mock()
    flow = AUSahayakWorkflow(retriever, web, tickets)
    yield flow, db
    retriever.retrieve.assert_not_called()
    web.search.assert_not_called()
    tickets.record_escalation.assert_not_called()


@pytest.mark.parametrize("text,kind", [
    ("I misplaced my debit card on the bus", "card"),
    ("Someone stole my SIM", "device"),
    ("An unknown device logged in", "fraud"),
    ("Someone accessed my account", "fraud"),
    ("Got an OTP I didn't request", "fraud"),
    ("I didn't send this money", "fraud"),
    ("The caller wants me to share my screen", "scam"),
    ("My account has been taken over", "fraud"),
    ("There is a transfer I don't recognize", "fraud"),
    ("मेरा खाता हैक हो गया है", "fraud"),
    ("बिना अनुमति पैसे निकले", "fraud"),
    ("Mera wallet gum gaya", "card"),
    ("A stranger asked for my PIN", "scam"),
    ("Koi screen share karne ko bol raha hai, OTP maang raha hai", "scam"),
    ("I clicked a phishing link", "scam"),
    ("I lost my card. What is the replacement fee?", "card"),
    ("I lost my debit card and want to know the charges", "card"),
    ("I was scammed, please raise a ticket", "fraud"),
    ("I never shared my PIN but my phone is missing", "device"),
])
def test_immediate_route(offline, text, kind):
    flow, db = offline
    result = flow.invoke(AgentState(
        session_id="s_test", user_query=text, cached_answer="old FAQ", diagnostic_turn_count=5,
        diagnostic_notes=["old issue"], support_choice="ticket",
    ))
    assert result.incident == kind
    assert [t.stage for t in result.trace] == ["input_guard", "urgent_assistance"]
    assert REPORT_URL in result.answer and "OTP" in result.answer
    assert not result.offer_support_choice and not result.diagnostic_notes
    assert not result.citations and not db.exists()


@pytest.mark.parametrize("text", [
    "What is an unauthorized transaction?", "How can I prevent credit card fraud?",
    "What is the fee for replacing a lost card?", "lost card replacement charges",
    "कार्ड खो जाने पर शुल्क कितना है?", "My card is not stolen",
    "I never shared my password", "I lost access to the mobile app",
    "How do I reset my PIN?", "OTP sent to my phone but login failed",
    "How to update account details?", "I entered the wrong PIN",
    "My UPI payment failed", "ATM withdrawal limit", "मेरी पेमेंट नहीं हुई",
    "I shared the details of my complaint", "I gave my address details to the branch",
])
def test_nonincident(text):
    assert validate_user_input(text).incident is None


@pytest.mark.parametrize("lang,word", [("en", "now"), ("hi", "अभी"), ("hinglish", "abhi")])
def test_api_with_sensitive_disclosure(offline, lang, word):
    flow, db = offline
    message = "I shared my OTP 123456 with a stranger"
    guard = validate_user_input(message)
    assert guard.pii_redacted and not guard.sanitized_query
    session = dict(id="s_test", language=lang, page_key="home", diagnostic_turns=3,
                   history="[]", diagnostic_notes='["unrelated"]')
    reserved = SimpleNamespace(session=session, previous_question=None,
                               turn=dict(id="t_test", question=""))
    runtime = SimpleNamespace(workflow=flow, sessions=Mock(), telemetry=Mock(), semantic_cache=Mock())
    chat.process_and_save(runtime, reserved, guard, None, None)
    args = runtime.sessions.finish.call_args.args
    answer = json.loads(args[2])["answer"]
    assert word in answer["text"] and "123456" not in str(args)
    assert [a["url"] for a in answer["actions"]] == [REPORT_URL]
    assert answer["trace"][-1]["stage"] == "urgent_assistance"
    assert not runtime.semantic_cache.mock_calls
    assert not answer["ticket"] and not answer["cacheHit"]


def test_contact_only_from_official_index_section(offline):
    flow, db = offline
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE parent_chunks(url,base_url,sub_topic,full_text)")
        for url, number in [("https://example.invalid/", "1800 0000 0000"), (REPORT_URL, "1800 1111 1111")]:
            conn.execute("INSERT INTO parent_chunks VALUES (?,?,?,?)", (
                url, REPORT_URL, "Report Unauthorised Transactions",
                "Report unauthorised transactions, call Customer Care toll free number: " + number,
            ))
    question = AgentState(session_id="s_test", user_query="Someone stole my card")
    result = flow.invoke(question)
    assert "1800 1111 1111" in result.answer and "1800 0000 0000" not in result.answer
    assert [c.url for c in result.citations] == [REPORT_URL]
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE parent_chunks")
    fallback = flow.invoke(question)
    assert not fallback.citations and "1800" not in fallback.answer and REPORT_URL in fallback.answer
