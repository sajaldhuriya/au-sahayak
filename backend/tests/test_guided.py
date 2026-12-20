"""Offline regression tests. Providers, retrieval and escalation are isolated."""
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from app.config import settings
from app.graph import triage
from app.graph.conversation import RESPONSES, conversation_kind
from app.graph.nodes import CitationItem, GraphNodes, LiveDraft, VerificationBudget
from app.graph.state import AgentState
from app.graph.updates import NoEvidenceDecision, PlannedIntent
from app.graph.workflow import AUSahayakWorkflow
from app.guardrails.grounding import (
    Claim, ClaimAudit, Resolution, SingleRequestAudit, check_claims, products, valid_resolutions,
)
from app.schemas import HydratedParent

PAGE = "https://www.au.bank.in/personal-loan"
PDF = "https://www.au.bank.in/service-fees/personal-loan.pdf"
TOPIC = dict(id="parent", title="Loan documentation", url=PAGE, snippet="Documents")


def turn(text, **kwargs):
    return AgentState(session_id="offline", user_query=text, sanitized_query=text, **kwargs)


def router(**kwargs):
    return dict(dict(intent="banking", memory_action="new", search_query="loan documentation",
                     conversation_kind=None, clarification=None), **kwargs)


@pytest.fixture
def flow(monkeypatch):
    monkeypatch.setattr(settings, "WEB_FALLBACK_ENABLED", False)
    client = Mock(model="deepseek-flash", provider="deepseek", allow_fallback=False)
    instance = AUSahayakWorkflow(retriever=Mock(), web_fallback=Mock(), live_client=client, cluster_manager=Mock())
    instance.nodes._call = Mock()
    return instance


def test_strict_schema():
    for model in (SingleRequestAudit, ClaimAudit, NoEvidenceDecision, PlannedIntent, LiveDraft):
        top = model.model_json_schema()
        for obj in [top, *top.get("$defs", {}).values()]:
            assert obj["additionalProperties"] is False
            assert set(obj["required"]) == set(obj["properties"])


@pytest.mark.parametrize("message", ["Hi!", "thanks", "ok", "bye"])
def test_shortcut(message, flow):
    state = flow.invoke(turn(message, language="hi"))
    assert state.answer == RESPONSES["hi"][conversation_kind(message)]
    assert [t.stage for t in state.trace] == ["input_guard", "classify_turn"]
    flow.nodes._call.assert_not_called()
    assert conversation_kind("Hi, what is the FD rate?") is None


@pytest.mark.parametrize("kind", list(RESPONSES["en"]))
def test_pause(kind, flow):
    flow.nodes._call.return_value = router(intent="conversation", conversation_kind=kind)
    state = flow.invoke(turn("Hello", pending_requests=["my task"], diagnostic_notes=["issue"]))
    assert state.pending_requests == ["my task"] and state.memory_action == "pause"
    assert state.answer == RESPONSES["en"][kind]
    assert state.diagnostic_notes == ([] if kind == "resolved" else ["issue"])
    assert flow.nodes._call.call_count == 1


def test_low_score_selection_and_retry(flow, monkeypatch):
    monkeypatch.setattr(settings, "DUAL_SEARCH", True)
    nodes = flow.nodes
    parent = HydratedParent(parent_id="parent", record_id="r", url=PAGE, base_url=PAGE, category="loan",
                            sub_topic="documents", title=TOPIC["title"], full_text="Documents " * 80,
                            matched_child_text="Documents", score=-1)
    nodes.retriever.retrieve.return_value = NS(query=None, results=[parent], timings=None)
    nodes._call.side_effect = [router(), dict(action="clarify_from_found", offered_topic_ids=["parent", "invented"],
                                           is_general_concept_only=False, reply_text="Unsafe fee 40%"),
                               router(selected_topic_id="parent", memory_action="continue")]
    first = flow.invoke(turn("Where are the loan documents?"))
    assert first.offered_topic_ids == ["parent"] and first.gap_attempts == 1
    assert "40%" not in first.answer and TOPIC["title"] in first.answer
    assert len(first.candidate_topics[0]["snippet"]) <= 220
    assert nodes.retriever.retrieve.call_args.kwargs["original_query"] == first.user_query
    second = flow.invoke(turn("the first option", gap_attempts=1, offered_topic_ids=["parent"],
                              candidate_topics=first.candidate_topics, failure_reason=first.failure_reason,
                              pending_requests=[first.user_query]))
    assert second.selected_topic_id == "parent" and not second.offer_support_choice
    assert not second.pending_requests and not second.prior_query
    assert nodes.retriever.retrieve.call_args.kwargs["current_url"] == PAGE
    assert nodes._call.call_count == 3
    nodes.web_fallback.search.assert_not_called()
    nodes.cluster_manager.record_escalation.assert_not_called()


@pytest.mark.parametrize("text", ["no", "not that", "raise a ticket", "no ticket"])
def test_consent(text, flow):
    state = flow.invoke(turn(text, gap_attempts=1, offered_topic_ids=["parent"], candidate_topics=[TOPIC],
                             pending_requests=["original"], failure_reason="missing_evidence"))
    assert state.offer_support_choice == (text != "no ticket")
    flow.nodes._call.assert_not_called()
    flow.nodes.cluster_manager.record_escalation.assert_not_called()
    if text == "no":
        assert state.rejected_topic_ids == ["parent"]
        state.support_choice = "ticket"
        flow.nodes.cluster_manager.record_escalation.return_value = NS(cluster_id="demo"), True
        flow.nodes.escalate_ticket_node(state)
        payload = flow.nodes.cluster_manager.record_escalation.call_args.args[0]
        assert payload.original_question == "original" and payload.candidate_topics == [TOPIC]
        assert payload.rejected_topic_ids == ["parent"]


@pytest.mark.parametrize("bad", ["₹", "INR", "Rs.", "$", "१", "Ⅳ", "AU", "fees", "https://a.b", "www.a.com", "%", "OTP"])
def test_general(bad):
    decision = NoEvidenceDecision(action="general_safe", offered_topic_ids=[], is_general_concept_only=True,
                                  reply_text="NEFT is a funds transfer system.")
    state = turn("What is NEFT?")
    assert "General information" in triage.render(state, decision)["answer"]
    assert triage.render(turn("What is AU NEFT?"), decision)["evidence_gap"]
    decision.reply_text += bad
    assert triage.render(state, decision)["evidence_gap"]


def test_product():
    text = "Gold loan renewal ke liye ₹25,000 tak ke loan amount par processing fee Nil hai."
    assert products(text) == {"gold loan"}
    row = "Loan Amount Upto 25000 Nil"
    source = "Gold Loan Schedule of Charges 10th Dec 2026\nCharges in INR\n" + row
    claim = Claim(source_number=1, quote=row, text=text)
    assert check_claims([claim], {1: source}, urls={1: PDF}) == "accepted"
    assert check_claims([claim], {1: source.replace("INR", "")}, urls={1: PDF}) != "accepted"


@pytest.mark.parametrize("multi", [True, False])
def test_pruning(multi, flow):
    n = flow.nodes
    stub = "Schedule effective 10 Dec 2026."
    n._call.side_effect = [
        dict(unresolved_conflict=False, claims=[dict(text="The fee is Nil.", source_number=1, quote="unmatched"),
                                                dict(text=stub, quote=stub, source_number=1)]),
        dict(verdict="supported", resolutions=[], supported_ids=[1], **({"covered_turns":[1,2]} if multi else {}))]
    result = n.answer_with_evidence(turn("What fee?", pending_requests=["Loan"] if multi else []),
                                    [(CitationItem(title="Schedule", url=PDF), stub)])
    assert result["evidence_gap"] and not result["answer"]
    review = json.loads(n._call.call_args.args[2][1][1])
    assert review["was_pruned"] and review["dropped_claims"][0]["reason"] == "unmatched_quote"
    assert review["claims"][0]["claim_id"] == 1


def test_authority():
    heading = "Schedule of Charges for Personal Loan (wef 1 Dec 2026)"
    fee, other = "Processing fees up to 2%", "Processing fee up to 4%"
    waiver = "Minimum charges relaxed for Premium customers."
    choice = Resolution(chosen=1, alternative=2, basis="authority", chosen_quote=fee, alternative_quote=other)
    draft = LiveDraft(claims=[Claim(text=fee, quote=fee, source_number=1)], unresolved_conflict=False)

    def valid(head=heading, summary=other):
        sources = [(CitationItem(title="Schedule", url=PDF), head+"\n"+fee),
                   (CitationItem(title="Personal Loan", url=PAGE), summary)]
        return valid_resolutions(NS(resolutions=[choice]), draft, sources, prior_conflict=True,
                                 as_of="2026-12-18", question="personal loan processing fee")

    assert valid()
    assert not valid(heading.replace("2026", "2030"))
    assert not valid(heading.replace("Personal", "Business"))
    assert not valid(heading.split("(")[0])
    assert not valid(summary=other+" effective 1 Dec 2026")
    assert not valid(summary=other+". "+waiver)
    draft.claims.append(Claim(text=waiver, quote=waiver, source_number=2))
    assert valid(summary=other+". "+waiver)
    choice.basis = "effective_date"
    assert not valid()


def test_direct_repair_has_one_budget(flow):
    nodes = flow.nodes
    rule = "Applicants must be under 18."
    claim = dict(text=rule, quote=rule, source_number=1)
    decision = "Yes, the age condition is met. " + rule
    nodes._call.side_effect = [
        dict(claims=[claim], unresolved_conflict=False),
        dict(claims=[dict(claim, text=decision)], unresolved_conflict=False),
        dict(verdict="supported", supported_ids=[1], resolutions=[], missing_aspects=[])]
    result = nodes.answer_with_evidence(turn("Can a child 15 years old apply?"),
                                        [(CitationItem(title="Eligibility", url=PAGE), rule)])
    assert result["answer"] == decision
    repair = json.loads(nodes._call.call_args_list[1].args[2][1][1])["failure"]
    assert repair["check"] == "direct_decision_missing" and repair["spans"][0]["text"] == rule


def test_incomplete_no_retry(flow):
    nodes = flow.nodes
    rule = "Bring your documents."
    nodes._call.side_effect = [
        dict(claims=[dict(text=rule, quote=rule, source_number=1)], unresolved_conflict=False),
        dict(verdict="incomplete", supported_ids=[1], resolutions=[], missing_aspects=["location"])]
    out = nodes.answer_with_evidence(turn("What to bring and where?"), [(CitationItem(title="Info", url=PAGE), rule)])
    assert out["evidence_gap"] and out["failure_reason"] == "incomplete"
    assert nodes._call.call_count == 2


def test_conflict_skips_triage(flow):
    nodes = flow.nodes
    nodes._call.return_value = dict(claims=[], unresolved_conflict=True)
    result = nodes.answer_with_evidence(turn("Which terms apply?"), [(CitationItem(title="Info", url=PAGE), "Terms")])
    assert result["offer_support_choice"] and result["failure_reason"] == "conflict"
    assert nodes._call.call_count == 1


def test_lower_slab_cannot_borrow():
    slab = "Loan Amount Above 25000 300"
    text = "Gold Loan Schedule of Charges 10 Dec 2026\nCharges (INR)\nLoan Amount Upto 25000 Nil\n" + slab
    claim = Claim(text="Gold loan above INR 25000 costs INR 300", quote=slab, source_number=1)
    assert check_claims([claim], {1: text}, urls={1: PDF}) == "accepted"
    claim.text = "Gold loan above INR 25000 costs Nil"
    assert check_claims([claim], {1: text}, urls={1: PDF}) != "accepted"


@pytest.mark.parametrize("query", ["What is a support ticket?", "ye ticket kya h", "tumne bola support ticket mene nhi"])
def test_ticket_help_preserves_request(query, flow):
    state = flow.invoke(turn(query, pending_requests=["Find savings options"]))
    assert "dashboard" in state.answer and state.memory_action == "pause"
    assert not state.offer_support_choice and not state.escalated_cluster
    flow.nodes._call.assert_not_called()


def test_standalone_product_not_expanded(flow):
    n = flow.nodes
    n.retriever.retrieve.return_value = NS(query=None, results=[], timings=None)
    n._call.return_value = router(search_query="AU education loan eligibility charges repayment",
                                  subqueries=["charges and fees", "loan eligibility"])
    result = flow.invoke(turn("Education Loan"))
    n.retriever.retrieve.assert_called_once()
    assert result.search_query == "Education Loan"
    assert not result.offer_support_choice


def test_topic_selection_replaces_old_task(flow):
    n = flow.nodes
    sentence = "Applications can be made in person at a branch."
    parent = HydratedParent(parent_id="parent", record_id="r", url=PAGE, base_url=PAGE,
                            category="loan", sub_topic="documents", title=TOPIC["title"],
                            full_text=sentence, matched_child_text=sentence, score=7)
    n.retriever.retrieve.return_value = NS(query=None, results=[parent], timings=None)
    n._call.side_effect = [
        dict(claims=[dict(text=sentence, quote=sentence, source_number=1)], unresolved_conflict=False),
        dict(verdict="supported", supported_ids=[1], resolutions=[])]
    result = flow.invoke(turn(TOPIC["title"], gap_attempts=1, candidate_topics=[TOPIC],
                              offered_topic_ids=["parent"], pending_requests=["How much to invest?", "savings"]))
    assert result.answer == sentence and result.citations[0].url == PAGE
    assert [c.args[0] for c in n._call.call_args_list] == ["grounded", "verify_claims"]
    for call in n._call.call_args_list:
        data = json.loads(call.args[2][1][1])
        assert data["chosen_topic"] == TOPIC["title"] and "How much to invest" not in str(data)


def test_refinement_single_coverage():
    from app.guardrails.grounding import review_messages
    state = turn("Monthly", pending_requests=["How do I save?"], request_mode="refine")
    payload = json.loads(review_messages(state, LiveDraft(claims=[], unresolved_conflict=False),
                                        [], as_of="2026-12-18", prior_conflict=False)[1][1])
    assert payload["active_requests"] == [{"request_id": 1, "text": "How do I save?\nMonthly"}]


def test_outage_not_a_ticket(flow):
    from app.llm_resilience import ModelUnavailable
    flow.nodes._call.side_effect = ModelUnavailable("fixture")
    out = flow.nodes.answer_with_evidence(turn("What is a deposit?"), [(CitationItem(title="Savings", url=PAGE), "Savings")])
    assert out["generation_failed"] and not out["offer_support_choice"]
    assert "try again" in out["answer"]


def test_no_product_loop(flow):
    flow.nodes._call.return_value = router(intent="clarification", request_mode="explore",
                                          needs_scope=True, search_query=None, memory_action="continue")
    result = flow.invoke(turn("I don't know which product", pending_requests=["I want to save"]))
    assert "When" in result.answer and not result.offer_support_choice


def test_local_web_recovery_only_on_gap(flow, monkeypatch):
    monkeypatch.setattr(settings, "WEB_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "AU_SINGLE_PASS", False)
    nodes = flow.nodes
    state = turn("Which documents are required?", search_query="loan documents")
    nodes._generate = Mock(return_value="none")
    nodes.web_fallback.search.return_value = []
    nodes.draft_grounded = Mock(return_value={"answer": "verified"})
    assert nodes.answer_with_evidence(state, [])["answer"] == "verified"
    nodes.web_fallback.search.assert_not_called()

    def gap(state, local, *, gaps, recovery):
        gaps.append("no_sources")

    nodes.draft_grounded.side_effect = gap
    nodes.answer_with_evidence(state, [])
    nodes.web_fallback.search.assert_called_once_with("loan documents")

    def outage(state, local, *, gaps, recovery):
        recovery.last_failure = "provider_unavailable"
        gaps.append("missing_evidence")

    nodes.web_fallback.search.reset_mock()
    nodes.draft_grounded.side_effect = outage
    nodes.answer_with_evidence(state, [])
    nodes.web_fallback.search.assert_not_called()
