import pytest

from app.graph.nodes import GraphNodes
from app.graph.state import AgentState


@pytest.mark.parametrize(
    "choice, notes, blocked, route",
    [
        (None, ["issue"], False, "proceed"),
        ("continue", ["issue"], False, "proceed"),
        ("ticket", [], False, "proceed"),
        ("ticket", ["issue"], True, "blocked"),
        ("ticket", ["issue"], False, "confirmed_ticket"),
    ],
)
def test_ticket_requires_consent_and_issue_after_guard(choice, notes, blocked, route):
    state = AgentState(
        session_id="test", user_query="Follow-up", support_choice=choice,
        diagnostic_notes=notes, guardrail_blocked=blocked,
    )
    assert GraphNodes.route_after_guard(state) == route
