import json
from unittest.mock import Mock

import httpx
import pytest
from groq import APIConnectionError

from app.graph.nodes import AgentState, CitationItem, GraphNodes
from app.guardrails.grounding import ClaimAudit, Review, check_review


def claim(text, quote, source=1):
    return {"text": text, "source_number": source, "quote": quote}


def review(*claims):
    return Review(verdict="supported", claims=list(claims))


@pytest.mark.parametrize("text,quote", [
    ("Annual charge is ₹२,५००.", "INR 2,500 per year."),
    ("वार्षिक शुल्क २०० रुपये है।", "INR 200 per annum."),
    ("Har mahine ₹500 lagte hain.", "Monthly fee is Rs. 500."),
    ("Limit is ₹1 lakh.", "INR 100,000 is the limit."),
    ("The return is 7.25 percent.", "Rate: 7.25%"),
    ("Children under 18 can apply.", "Available to minors below 18."),
])
def test_translation_and_number_formats(text, quote):
    assert check_review(review(claim(text, quote)), text, {1: quote}) == "accepted"


@pytest.mark.parametrize("text,quote", [
    ("Annual cost INR 500", "Annual cost INR 200"),
    ("Monthly cost INR 200", "Annual cost INR 200"),
    ("USD 200 per year", "INR 200 per year"),
    ("₹200 charge", "200 free transactions"),
    ("Rate is 7.25%", "Rate is 7.2%"),
    ("Limit is ₹100000", "Limit is ₹10,000"),
    ("₹200 every month", "INR 200 per year"),
])
def test_wrong_values_rejected_even_if_reviewer_approves(text, quote):
    assert check_review(review(claim(text, quote)), text, {1: quote}) != "accepted"


A = "Alpha costs INR 200 per year."
B = "Beta costs INR 500 per month."


def test_two_sources_do_not_pool_amounts_or_allow_unused_citations():
    source = {1: A, 2: B}
    good = review(claim(A, A), claim(B, B, 2))
    assert check_review(good, A + " " + B, source) == "accepted"
    bad = A.replace("200", "500")
    assert check_review(review(claim(bad, A), claim(B, B, 2)), bad+" "+B, source) == "amount_mismatch"
    assert check_review(review(claim(A, A)), A, source) == "citation_mismatch"
    assert check_review(review(claim(A, A, 2)), A, {2: B}) == "unmatched_quote"


def test_unsupported_suffix_and_invented_quote():
    assert check_review(review(claim(A, A)), A + " Plus free insurance.", {1: A}) == "incomplete_coverage"
    assert check_review(review(claim(A, "free insurance")), A, {1: A}) == "unmatched_quote"
    assert check_review(review(claim("200", "200")), "200", {1: "1200"}) == "partial_word"


@pytest.fixture
def graph(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    g = GraphNodes(retriever=object(), web_fallback=object(), cluster_manager=object())
    g._evidence_writer = Mock()
    g._claim_reviewer = Mock()
    g._evidence_writer.invoke.return_value = {"claims": [claim(A, A)]}
    return g


def run(g):
    s = AgentState(session_id="test", user_query="Fees?", sanitized_query="Fees?")
    sources = [(CitationItem(title="Fees", url="https://www.au.bank.in/fees"), text) for text in (A, B)]
    return g.draft_grounded(s, sources)


@pytest.mark.parametrize("verdict", ["unsupported", "conflict", "incomplete", "invalid"])
def test_reviewer_veto_or_malformed_output(graph, verdict):
    graph._claim_reviewer.invoke.return_value = {"verdict": verdict, "supported_ids": []}
    assert run(graph) is None
    graph._claim_reviewer.invoke.assert_called_once()


def audit(*ids):
    return {"verdict": "supported", "supported_ids": list(ids)}


def test_retry_preserves_evidence_and_draft(graph):
    graph._claim_reviewer.invoke.side_effect = [audit(2), audit(1)]
    assert run(graph)["citations"][0].excerpt == A
    first, second = graph._claim_reviewer.invoke.call_args_list
    assert first.args[0][1:] == second.args[0][1:]
    graph._evidence_writer.invoke.assert_called_once()


def test_bad_quote_cannot_reach_reviewer(graph):
    graph._evidence_writer.invoke.return_value = {"claims": [claim(A, "invented quote")]}
    assert run(graph) is None
    graph._claim_reviewer.invoke.assert_not_called()


@pytest.mark.parametrize("ids", [[], [1, 1], [0], [2]])
def test_invalid_ids_do_not_authorize_answer(graph, ids):
    graph._claim_reviewer.invoke.return_value = audit(*ids)
    assert run(graph) is None
    assert graph._claim_reviewer.invoke.call_count == 2


def test_all_turns_and_claims_must_be_reviewed():
    result = ClaimAudit.model_validate({**audit(2, 1), "covered_turns": [1]})
    assert result.result(2, 2) == "invalid_turn_ids"
    assert result.result(2, 1) == "accepted"
    assert result.result(3, 1) == "invalid_claim_ids"


def test_prior_context_is_not_an_active_request(graph):
    graph._claim_reviewer.invoke.return_value = audit(1)
    state = AgentState(session_id="test", user_query="Cost?", sanitized_query="Cost?", prior_query="Alpha")
    source = CitationItem(title="Fees", url="https://www.au.bank.in/fees")
    assert graph.draft_grounded(state, [(source, A)])["answer"] == A
    payload = json.loads(graph._claim_reviewer.invoke.call_args.args[0][-1][1])
    assert payload["active_requests"] == [{"request_id": 1, "text": "Cost?"}]
    assert payload["prior_context"] == "Alpha"
    graph._claim_reviewer.invoke.assert_called_once()


@pytest.mark.parametrize("ids,accepted", [([2, 1], True), ([1], False), ([1, 1], False), ([1, 3], False)])
def test_pending_requests_require_exact_coverage(graph, ids, accepted):
    graph._multi_reviewer = Mock()
    graph._multi_reviewer.invoke.return_value = {**audit(1), "covered_turns": ids}
    state = AgentState(session_id="test", user_query="Alpha", sanitized_query="Alpha",
                       pending_requests=["Cost?"])
    source = CitationItem(title="Fees", url="https://www.au.bank.in/fees")
    assert bool(graph.draft_grounded(state, [(source, A)])) == accepted
    payload = json.loads(graph._multi_reviewer.invoke.call_args.args[0][-1][1])
    assert payload["active_requests"] == [{"request_id": 1, "text": "Cost?"},
                                         {"request_id": 2, "text": "Alpha"}]
    graph._claim_reviewer.invoke.assert_not_called()


def test_reviewer_outage_cannot_expose_draft(graph):
    graph._claim_reviewer.invoke.side_effect = APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))
    assert run(graph) is None
    assert not graph.health.ready(graph._primary_name)
    assert run(graph) is None
    graph._evidence_writer.invoke.assert_called_once()


def test_impossible_amount_skips_review(graph):
    graph._evidence_writer.invoke.return_value = {"claims": [claim("USD 200", A)]}
    assert run(graph) is None
    graph._claim_reviewer.invoke.assert_not_called()


def test_cannot_split_number_between_sources():
    pieces = review(claim("10", "10"), claim("000", "000", 2))
    assert check_review(pieces, "10000", {1: "10", 2: "000"}) == "incomplete_coverage"


def test_reviewer_sees_conflicting_uncited_context(graph):
    graph._claim_reviewer.invoke.return_value = audit(1)
    result = run(graph)
    data = json.loads(graph._claim_reviewer.invoke.call_args.args[0][-1][1])
    assert data["cited"] == [1] and len(data["passages"]) == 2
    assert result["citations"][0].excerpt == A


def test_multiple_passages_same_url(graph):
    graph._evidence_writer.invoke.return_value = {"claims": [claim(A, A), claim(B, B, 2)]}
    graph._claim_reviewer.invoke.return_value = audit(1, 2)
    result = run(graph)
    assert result["answer"] == A + "\n" + B
    assert len(result["citations"]) == 1
    assert result["citations"][0].excerpt == A + " … " + B


def test_bad_ids_never_trigger_network_search(graph):
    graph.web_fallback = Mock()
    graph._claim_reviewer.invoke.return_value = audit(2)
    state = AgentState(session_id="test", user_query="Fees?", sanitized_query="Fees?")
    graph.answer_with_evidence(state, [(CitationItem(title="Fees", url="https://www.au.bank.in/fees"), A)])
    graph.web_fallback.search.assert_not_called()


def test_reviewer_and_citation_share_verified_row_context(graph):
    source = "## Quarterly rate\n\nAlpha INR 75 / Beta INR 90\n\n## Other\nINR 120"
    graph._evidence_writer.invoke.return_value = {
        "claims": [claim("Beta costs INR 90 per quarter.", "Beta INR 90")]}
    graph._claim_reviewer.invoke.return_value = audit(1)
    state = AgentState(session_id="test", user_query="Fees?", sanitized_query="Fees?")
    result = graph.draft_grounded(state, [(CitationItem(title="Fees", url="https://www.au.bank.in/fees"), source)])
    payload = json.loads(graph._claim_reviewer.invoke.call_args.args[0][-1][1])
    expected = "## Quarterly rate\nAlpha INR 75 / Beta INR 90"
    assert payload["claims"][0]["quote"] == result["citations"][0].excerpt == expected


@pytest.mark.parametrize("source", [
    "## Monthly rate\nINR 75",
    "## Quarterly rate\n## Other\nINR 75",
    "## Quarterly rate\nINR 50\nOther INR 75",
    "## Quarterly rate\nINR 75\n## Annual rate\nINR 75",
    "## Quarterly rate\nINR 75 per month",
    "## Quarterly and monthly rates\nINR 75",
])
def test_ambiguous_or_unrelated_heading_does_not_supply_frequency(source):
    text = "Quarterly charge is INR 75."
    assert check_review(review(claim(text, "INR 75")), text, {1: source}) == "period_mismatch"


def test_neighboring_amount_cannot_supply_a_missing_value():
    text = "Quarterly charge is INR 90."
    source = "## Quarterly rate\nAlpha INR 75 / Beta INR 90"
    assert check_review(review(claim(text, "Alpha INR 75")), text, {1: source}) == "amount_mismatch"


@pytest.mark.parametrize("duplicate", [True, False])
def test_incomplete_repair_seeks_fresh_evidence(graph, duplicate):
    from app.graph.nodes import VerificationBudget

    state = AgentState(session_id="test", user_query="Both?", sanitized_query="Both?")
    source = CitationItem(title="Terms", url="https://www.au.bank.in/terms")
    graph._evidence_writer.invoke.side_effect = [
        {"claims": [claim(A, A)]}, {"claims": [claim(A if duplicate else A.rstrip("."), A)]},
    ]
    graph._claim_reviewer.invoke.return_value = {"verdict": "incomplete", "supported_ids": [1]}
    gaps = []
    assert graph.draft_grounded(state, [(source, A)], gaps=gaps, recovery=VerificationBudget()) is None
    assert gaps == ["unresolved_coverage"]
    assert graph._claim_reviewer.invoke.call_count == (1 if duplicate else 2)


def test_page_matching_learns_from_catalog_without_guessing():
    from app.retrieval.calibration import matching_pages

    base = "https://www.au.bank.in/"
    urls = [base + p for p in ("plans/green-plan", "plans/dark-green-plan", "plans/blue-plan")]
    assert matching_pages("Compare dark green plan and blue plan", urls) == urls[1:]
    assert matching_pages("green plan", [*urls, base + "other/green-plan"]) == []
    assert matching_pages("plans", urls) == []


def test_coverage_uses_nested_headings_and_detects_unindexed_records(tmp_path):
    from app.ingestion.chunker import StructureChunker, audit_coverage
    from app.schemas import RawWebRecord

    db = tmp_path / "parents.db"
    chunker = StructureChunker(db)
    rows = [RawWebRecord(record_id=str(i), url=f"https://www.au.bank.in/plans/plan-{i}",
                         content_markdown=("### Terms\n" if i < 3 else "") + "Example statement. " * 30)
            for i in range(4)]
    parents, _, _, _ = chunker.chunk_records(rows[:3])
    chunker.sync_parent_db(parents, [])
    audit_coverage(rows, db)
    report = json.loads(db.with_suffix(".coverage.json").read_text(encoding="utf-8"))
    assert report["findings"][rows[-1].url]["peer_sections_to_check"] == ["terms"]
    assert report["unindexed_records"] == 1
