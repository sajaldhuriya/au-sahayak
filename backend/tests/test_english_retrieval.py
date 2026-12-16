from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from app.graph.nodes import AgentState, GraphNodes
from app.retrieval.calibration import select_evidence


def setup_nodes():
    nodes = GraphNodes.__new__(GraphNodes)
    nodes.llm = Mock()
    nodes._backup = {}
    nodes._generate = Mock()
    nodes.web_fallback = Mock()
    nodes.retriever = Mock()
    nodes.confidence_threshold = 0.25
    nodes.retriever.retrieve.return_value = SimpleNamespace(results=[], timings=None)
    return nodes


@pytest.mark.parametrize("lang,text,rewrite,repair", [
    ("hi", "इसकी फीस क्या है?", "savings account charges", False),
    ("hinglish", "iski fees kya hai", "account ki fees", True),
    ("hi", "इसकी फीस क्या है?", "account fees शुल्क", True),
    ("hinglish", "iski fees kya hai", None, True),
    ("en", "savings account charges", None, False),
])
def test_english_only(lang, text, rewrite, repair):
    nodes = setup_nodes()
    english = "savings account charges"
    nodes._generate.return_value = english
    state = AgentState(session_id="session", language=lang, user_query=text,
                       sanitized_query=text, classifier="groq", search_query=rewrite)
    result = nodes.retrieve_and_sanitize_node(state)
    assert result["search_query"] == english
    assert nodes._generate.call_count == int(repair)
    args = nodes.retriever.retrieve.call_args.kwargs
    assert args["query"] == args["original_query"] == english
    assert state.language == lang and state.sanitized_query == text


def test_untranslated_request_does_not_leak_into_search():
    nodes = setup_nodes()
    nodes.llm = None
    state = AgentState(session_id="s", language="hi", user_query="ब्याज", sanitized_query="ब्याज")
    result = nodes.retrieve_and_sanitize_node(state)
    reply = nodes.grounded_answer_node(state.model_copy(update=result))
    assert reply["needs_clarification"]
    nodes.retriever.retrieve.assert_not_called()
    nodes.web_fallback.search.assert_not_called()


def test_evidence_requires_support_and_keeps_strong_results():
    def item(rank, text, score=-5):
        return SimpleNamespace(score=score, hybrid_rank=rank, title="", sub_topic="", full_text=text)
    weak = item(1, "annual statement")
    matched = item(1, "annual statement charges")
    strong = item(5, "account schedule", 2)
    query = "statement charges"
    assert not select_evidence(query, [weak, item(5, query)], .25)
    assert select_evidence(query, [matched], .25) == [matched]
    assert select_evidence(query, [strong, matched], .25) == [strong]
