"""Deterministic trace checks using real graph routing and synthetic dependencies."""
from datetime import datetime, timezone
import json
import os
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from app.graph.nodes import GraphNodes
from app.graph.workflow import AUSahayakWorkflow
from app.graph.state import AgentState, CitationItem
from app.observability import turn_trace
from app.retrieval.web_search_tool import WebSearchHit
from app.schemas import HydratedParent, RetrievalResponse
from app.support.models import TicketCluster
from evaluation.core.storage import DEFAULT_ROOT, write_json
from .analysis import report

GROUPS = dict(faq=10, conversation=5, out_of_scope=5, followup=10, cache=10, web=5,
              blocked=5, troubleshooting=5, ticket=5, outage=5)
URL = "https://www.au.bank.in/"
TEXT = "This is synthetic example text for banking support and savings accounts."


class Stub:
    def __init__(self, **result):
        self.result = result

    def invoke(self, messages):
        return self.result


class Fixture:
    def __init__(self, group):
        self.group = group

    def retrieve(self, **kwargs):
        if self.group == "outage":
            raise TimeoutError("synthetic confidential error")
        if self.group == "web":
            return RetrievalResponse(query=kwargs["query"])
        return RetrievalResponse(query=kwargs["query"], results=[HydratedParent(
            parent_id="p", record_id="r", url=URL, base_url=URL, title="Sample", category="savings",
            sub_topic="Example", full_text=TEXT, matched_child_text=TEXT, score=1)])

    def search(self, query):
        return [WebSearchHit(title="Sample", url=URL, snippet=TEXT)]

    def record_escalation(self, payload):
        return TicketCluster(cluster_id="demo", canonical_title="Example", category="support",
                             issue_summary="Fixture", created_at="now", updated_at="now"), True


def scenario(group, index):
    fixture = Fixture(group)
    with patch.object(GraphNodes, "_init_llm", return_value=None):
        flow = AUSahayakWorkflow(fixture, fixture, fixture)
    intent = group if group in ("conversation", "out_of_scope", "troubleshooting") else "banking"
    flow.nodes._intent_router = Stub(intent=intent, search_query="AU savings account details",
                                    clarification=None, conversation_kind="greeting" if group=="conversation" else None)
    flow.nodes._evidence_writer = Stub(answer=TEXT, source_numbers=[1])
    state = AgentState(session_id="demo", user_query=f"AU savings account information example {index}")
    expected = "grounded_answer"
    if group == "blocked":
        state.user_query = "My OTP is 123456"
        expected = "input_guard"
    elif group == "ticket":
        state.support_choice = "ticket"
        state.diagnostic_notes = ["Sample issue"]
        expected = "escalate_ticket"
    elif group == "followup":
        state.chat_history = [{"role":"user", "content":"Tell me about savings accounts"}]
        state.user_query = f"What about the documents for example {index}?"
    elif group == "cache" and index % 2:
        state.cached_answer = TEXT
        state.cached_citations = [CitationItem(title="Sample", url=URL)]
        expected = "use_cached_answer"
    elif group == "out_of_scope":
        state.user_query = "What is an LLM?"
        expected = "classify_turn"
    elif group == "conversation":
        state.user_query = "hello"
        expected = "conversation"
    elif group == "troubleshooting":
        state.diagnostic_turn_count = index
        expected = "diagnostic_question"
    elif group == "outage":
        expected = "TimeoutError"
    return flow, state, expected


def exercise(folder):
    timings = {"off": [], "evaluation": []}
    mismatches = []
    for group, count in GROUPS.items():
        flow, _, _ = scenario(group, 0)
        for i in range(count):
            case = f"{group}_{i}"
            _, state, expected = scenario(group, i)
            outputs = {}
            for mode in (("off", "evaluation") if i % 2 else ("evaluation", "off")):
                with patch.dict(os.environ, AU_TRACE_MODE=mode, AU_TRACE_EXPORT="off"):
                    start = perf_counter()
                    try:
                        with turn_trace(case, synthetic_case=case, folder=folder) as trace:
                            result = flow.invoke(state.model_copy(deep=True))
                        outputs[mode] = (result.trace[-1].stage, result.answer, result.intent,
                                         result.citations, result.offer_support_choice, result.used_web_fallback)
                    except TimeoutError:
                        outputs[mode] = ("TimeoutError",)
                    timings[mode].append((perf_counter()-start)*1000)
                    if trace is not None:
                        nodes = [e.stage[5:] for e in trace.events if e.stage.startswith("node.")]
                        if not nodes or (group != "outage" and nodes[-1] != expected):
                            mismatches.append(case)
            if outputs["off"] != outputs["evaluation"] or outputs["off"][0] != expected:
                mismatches.append(case)
    return mismatches, timings


def main():
    from statistics import median
    root = DEFAULT_ROOT/"00_observability/runs"/datetime.now(timezone.utc).strftime("trace_checks_%Y%m%dT%H%M%S%fZ")
    root.mkdir(parents=True)
    mismatches, timings = exercise(root)
    paths = list(root.glob("*.jsonl"))
    safe = all(not any(marker in p.read_text(encoding="utf-8") for marker in
                        ("123456", "synthetic confidential error")) for p in paths)
    result = report(paths, root/"report")
    passed = safe and not mismatches and result["distinct_traces"] == result["complete"] == sum(GROUPS.values())
    summary = dict(passed=passed, groups=GROUPS, complete=result["complete"], mismatches=mismatches,
                   fixtures_only=True, privacy_markers_absent=safe,
                   median_ms={k:round(median(v),3) for k,v in timings.items()})
    write_json(root/"readiness.json", summary)
    print(root, json.dumps(summary))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
