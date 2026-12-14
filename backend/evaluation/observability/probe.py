"""Run one public synthetic graph turn against configured services."""
import os
from datetime import datetime, timezone


def main():
    os.environ["AU_TRACE_MODE"] = "evaluation"
    os.environ["AU_TRACE_EXPORT"] = "off"
    from app.graph.workflow import AUSahayakWorkflow
    from app.graph.state import AgentState
    from app.observability import turn_trace
    from evaluation.observability.analysis import report
    from evaluation.core.storage import DEFAULT_ROOT

    stamp = datetime.now(timezone.utc).strftime("live_trace_%Y%m%dT%H%M%S%fZ")
    folder = DEFAULT_ROOT / "00_observability" / "runs" / stamp
    flow = AUSahayakWorkflow(cluster_manager=object())
    state = AgentState(session_id=stamp,
                       user_query="What is the minimum balance for AU Women Savings Account?")
    try:
        with turn_trace("synthetic_demo", synthetic_case="au_balance", folder=folder):
            result = flow.invoke(state)
    finally:
        if any(folder.glob("*.jsonl")):
            summary = report(folder.glob("*.jsonl"), folder / "report")
            print(folder / "report" / "timeline.html", summary["totals"])
    print("Citations", len(result.citations))


if __name__ == "__main__":
    main()
