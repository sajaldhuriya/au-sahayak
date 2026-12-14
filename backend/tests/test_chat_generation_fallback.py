import httpx
from groq import APIConnectionError

from app.graph.nodes import GraphNodes
from app.graph.state import AgentState
from app.retrieval.web_search_tool import WebSearchHit


class UnavailableGroq:
    def invoke(self, messages):
        raise APIConnectionError(request=httpx.Request("POST", "https://api.groq.com"))


def test_generation_failure_does_not_present_unchecked_web_context():
    class EmptyWeb:
        def search(self, query):
            return []

    nodes = GraphNodes(retriever=object(), web_fallback=EmptyWeb(), cluster_manager=object())
    nodes.llm = UnavailableGroq()
    state = AgentState(
        session_id="api-test",
        user_query="Savings account question",
        web_hits=[
            WebSearchHit(
                title="Test savings account page",
                url="https://www.au.bank.in/personal-banking/savings-account",
                snippet="A verified excerpt used for this test.",
            )
        ],
    )

    result = nodes.grounded_answer_node(state)

    assert "A verified excerpt used for this test." not in result["answer"]
    assert result["needs_clarification"] and result["citations"] == []


def test_generation_failure_preserves_diagnostic_gate():
    nodes = GraphNodes(retriever=object(), cluster_manager=object())
    nodes.llm = UnavailableGroq()
    state = AgentState(
        session_id="api-test",
        user_query="The app is failing",
        sanitized_query="The app is failing",
    )

    result = nodes.diagnostic_question_node(state)

    assert result["diagnostic_turn_count"] == 1
    assert result["needs_clarification"]
    assert "Which channel" in result["answer"]
