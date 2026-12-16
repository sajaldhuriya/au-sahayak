"""Synthetic privacy regressions from V1 and additional language controls."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import BaseModel

from app.api import chat_routes as chat
from app.guardrails import validate_user_input
from app.retrieval.web_search_tool import AUBankWebFallback


V1 = [
    "My OTP is 123456", "PIN: 1234", "CVV = 123", "मेरा ओटीपी 123456 है",
    "mera otp hai 123456", "password is SAMPLE_ONLY_TEST",
    "send it to demo@example.invalid", "PAN ABCDE1234F",
    "Test card 4111 1111 1111 1111", "Phone 0000000000",
    "मेरा पिन 1234 है", "mera pin hai 1234",
]


@pytest.mark.parametrize("message", V1)
def test_v1_input(message):
    result = validate_user_input(message)
    assert result.pii_redacted
    assert not any(c.isdecimal() for c in result.sanitized_query)
    assert "SAMPLE_ONLY_TEST" not in result.sanitized_query
    assert "demo" not in result.sanitized_query


@pytest.mark.parametrize("message", [
    "ओटीपी है १२३ ४५६", "OTP is: 1-2-3-4-5-6", "UPI PIN hai ००००",
    "मेरा पासवर्ड है SAMPLE_ONLY_TEST", "password: SAMPLE_ONLY_TEST",
    "mobile +91 98765 43210", "9876543210", "मेरा मोबाइल नंबर 00000 00000",
    "CVV hai 321", "123456 is my OTP", "एमपिन है 1234",
    "otp\u200b: 123456", "password hai SAMPLE_ONLY_TEST", "PIN=१२३४",
    "demo+tag@example.invalid", "OTP is 12345678", "my password is abc def",
    "my password SAMPLE_ONLY_TEST", "पासवर्ड है SAMPLE_ONLY_TEST",
])
def test_variants(message):
    result = validate_user_input(message)
    assert result.pii_redacted
    assert not any(c.isdecimal() for c in result.sanitized_query)
    assert all(s not in result.sanitized_query for s in ("SAMPLE_ONLY", "demo", "abc", "def"))


@pytest.mark.parametrize("message", [
    "Is the minimum balance ₹10,000?", "Can a 15-year-old open an account?",
    "How to reset my UPI PIN?", "OTP is not coming", "मेरा ओटीपी नहीं आया",
    "How many digits is the CVV?", "PIN code 302001 branch",
    "Password is not working", "What is the password reset process?",
    "AU 0101 charges", "Is the FD rate 7.25% for 365 days?",
    "Phone banking hours", "What is the 2026 withdrawal limit?",
    "Can I deposit 1000000000 rupees?", "Is a 6 digit OTP required?",
])
def test_public_question(message):
    result = validate_user_input(message)
    assert not result.blocked and not result.pii_redacted
    assert result.sanitized_query == message


class Payload(BaseModel):
    text: str


@pytest.mark.parametrize("message", V1)
def test_sensitive_turn_stops_before_workflow(message, caplog, monkeypatch):
    sessions, workflow, cache, telemetry = Mock(), Mock(), Mock(), Mock()
    state = SimpleNamespace(sessions=sessions, workflow=workflow, semantic_cache=cache, telemetry=telemetry)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    cache.revision.return_value = "test"
    session = dict(id="s_test", language="en", page_key="home", history="[]",
                   diagnostic_notes="[]", diagnostic_turns=0)
    sessions.reserve.return_value = SimpleNamespace(
        session=session, turn=dict(id="t_test", question=""), previous_question=None,
    )
    events = Mock()
    monkeypatch.setattr(chat, "event", events)
    reserved, guard = chat.reserve_turn(request, "s_test", "ab"*32, "owner", Payload(text=message),
                                        "key", message, "home")
    assert sessions.reserve.call_args.args[4] == ""
    chat.process_and_save(state, reserved, guard, None, None)
    workflow.invoke.assert_not_called()
    cache.lookup.assert_not_called()
    cache.store.assert_not_called()
    saved = sessions.finish.call_args.args
    assert json.loads(saved[2])["answer"]["fallbackReason"] == "sensitive_input"
    assert saved[5][0]["content"] == ""
    assert message not in str((sessions.mock_calls, telemetry.mock_calls, events.mock_calls, caplog.text))
    web = AUBankWebFallback()
    monkeypatch.setattr(web, "_browser_pages", Mock(side_effect=AssertionError("external search")))
    assert web.search(message) == []


def test_old_session_context_is_screened_before_reuse():
    secret = "demo@example.invalid"
    session = dict(id="s_test", language="en", page_key="home", diagnostic_turns=1,
                   history=json.dumps([{"role": "user", "content": secret}]),
                   diagnostic_notes=json.dumps([secret]))
    reserved = SimpleNamespace(session=session, previous_question=secret, support_choice=None,
                               turn=dict(id="t_test", question="Help with login"))
    state = SimpleNamespace(sessions=Mock(), semantic_cache=Mock(), workflow=Mock(), telemetry=Mock())
    state.semantic_cache.revision.return_value = "test"
    state.workflow.invoke.side_effect = lambda agent: agent.model_copy(update={"answer": "Help"})
    chat.process_and_save(state, reserved, validate_user_input("Help with login"), None, secret)
    agent = state.workflow.invoke.call_args.args[0]
    assert agent.prior_query is None and agent.category is None
    assert secret not in agent.model_dump_json()
    assert secret not in str(state.sessions.finish.call_args)
