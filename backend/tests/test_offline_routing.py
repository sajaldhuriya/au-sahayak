import pytest

from app.graph.nodes import GraphNodes
from app.graph.state import AgentState


def route(text, language="en", history=()):
    return GraphNodes.local_route(AgentState(
        session_id="test", user_query=text, sanitized_query=text, language=language,
        chat_history=[{"role": "user", "content": turn} for turn in history],
    ))


@pytest.mark.parametrize("text,lang", [
    ("Is an overdraft renewable?", "en"),
    ("छात्रों के खातों में कितने नॉमिनी जोड़ सकते हैं?", "hi"),
    ("Khaata kholne ke liye kya karna padega?", "hinglish"),
    ("क्या मैं आरडी बीच में बंद कर सकती हूँ?", "hi"),
    ("Can my FDs renew automatically?", "en"),
])
def test_domain_signals(text, lang):
    result = route(text, lang)
    assert result["intent"] == "faq_inquiry"
    assert not result.get("answer")


@pytest.mark.parametrize("text", [
    "Can it predict the weather?", "आज मौसम कैसा है?", "cricket ka score kya hai?",
    "How do I delete this Instagram account?", "What is a graphics card?",
])
def test_unrelated_topic_does_not_inherit_bank_context(text):
    assert route(text, history=["I have an AU Bank account"])["intent"] == "out_of_scope"


@pytest.mark.parametrize("text", ["What about both?", "इन दोनों में कौन सा?", "Dono me se konsa?"])
def test_context_only_from_recent_topic(text):
    history = ["Compare debit cards"]
    assert route(text, history=history)["search_query"].endswith(" | " + text)
    assert not route(text, history=history + ["Let's talk about music"]).get("search_query")


def test_ambiguous_term_clarifies_in_hindi():
    result = route("अवधि कितनी है?", "hi")
    assert result["needs_clarification"] and "बैंक" in result["answer"]


def test_greeting_with_banking_question_is_not_small_talk():
    assert route("Hi, what is an EMI?")["intent"] == "faq_inquiry"
    assert route("नमस्कार जी", "hi")["intent"] == "conversation"
