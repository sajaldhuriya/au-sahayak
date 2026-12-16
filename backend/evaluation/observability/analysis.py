"""Local analysis of v2 turn traces. No judge, network or chatbot invocation."""
import argparse
from collections import Counter
from html import escape
import json
from pathlib import Path

from app.observability import TurnTrace
from evaluation.core.storage import write_json


def analyze(turn):
    events = turn.events
    spans = {e.span_id: e for e in events if e.span_id}
    issues = []
    missing = []
    calls = [e for e in events if e.span_id and e.stage.startswith("llm.")]
    roots = [e for e in spans.values() if e.stage == "turn"]
    if len(roots) != 1:
        missing.append("root")
    if len(spans) != sum(bool(e.span_id) for e in events):
        missing.append("unique_span_ids")
    for e in events:
        if e.parent_span_id and e.parent_span_id not in spans:
            missing.append("parent_span")
        if e.outcome == "failed":
            issues.append(e.stage + ":" + str(e.details.get("error", "failed")))
        if e.stage == "writer" or (e.stage == "web_search" and e.outcome == "miss"):
            issues.append(e.stage + ":" + e.outcome)
        if e.stage == "threshold" and e.outcome == "drop":
            issues.append("filtered_parent")
    usage = [e for e in events if e.stage == "usage"]
    for call in calls:
        if sum(e.parent_span_id == call.span_id for e in usage) != 1:
            missing.append(call.stage + ".usage")
    for e in events:
        if e.stage.startswith("node.") and e.outcome == "complete":
            if not any(s.stage == "result." + e.stage[5:] for s in events):
                missing.append(e.stage + ".outcome")
    amounts = [e.details.get("estimated_usd") for e in usage]
    routes = Counter(e.outcome for e in events if e.stage == "provider.route")
    return dict(trace_id=turn.trace_id, case_id=turn.case_id, spans=len(spans), llm_calls=len(calls),
                attempts=dict(Counter(e.details.get("model", "unknown") for e in calls)),
                fallback_attempts=routes["fallback"], provider_unavailable=bool(routes["unavailable"]),
                cache_eligible=any(e.stage=="cache.eligibility" and e.outcome=="eligible" for e in events),
                cache_used=any(e.stage=="response" and e.details.get("cache_used") for e in events),
                elapsed_ms=roots[0].duration_ms if roots else None,
                known_input_tokens=sum(e.details.get("input_tokens", 0) for e in usage),
                known_output_tokens=sum(e.details.get("output_tokens", 0) for e in usage),
                usage_unknown=sum(e.outcome=="unknown" for e in usage),
                estimated_token_usd=round(sum(amounts), 10) if len(amounts)==len(calls) and None not in amounts else None,
                tool_calls=sum(e.details.get("tool_calls", 0) for e in events),
                missing=sorted(set(missing)), observations=dict(Counter(issues)))


def attach(run, trace):
    """Attach redacted metadata before recording the case result."""
    if not trace.case_id:
        raise ValueError("A synthetic case is required")
    for e in trace.events:
        run.trace(dict(case_id=trace.case_id, trace_id=trace.trace_id, stage=e.stage.replace(".", "_"),
                       outcome=e.outcome, elapsed_ms=e.duration_ms or 0,
                       details={"offset_ms": e.offset_ms, "span_id": e.span_id,
                                "parent_span_id": e.parent_span_id,
                                **{k:v for k,v in e.details.items() if type(v) in (bool,int,float)}}))


def report(paths, folder):
    folder.mkdir(parents=True, exist_ok=False)
    summaries = []
    blocks = []
    for path in paths:
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                raw = json.loads(line)
                if raw.get("schema_version") != 2:
                    continue
                turn = TurnTrace.model_validate(raw)
                info = analyze(turn)
                summaries.append(info)
                label = escape(turn.case_id or turn.turn_id)
                rows = []
                total = max(info["elapsed_ms"] or 1, 0.001)
                def start(e):
                    return max(0, e.offset_ms-(e.duration_ms or 0))
                for e in sorted(turn.events, key=start):
                    pos = min(100, start(e)*100/total)
                    width = (e.duration_ms or 0)*100/total
                    details = escape(json.dumps(e.details, ensure_ascii=False, indent=2))
                    rows.append(f'<tr><td>{start(e):.2f}</td><td>{escape(e.stage)}</td>'
                                f'<td><div><i style="margin-left:{pos:.3f}%;width:{width:.3f}%"></i></div></td>'
                                f'<td>{e.duration_ms if e.duration_ms is not None else ""}</td>'
                                f'<td><details><summary>{escape(e.outcome)}</summary><pre>{details}</pre></details></td></tr>')
                blocks.append(f'<details class="case"><summary>{label} · {total:.1f} ms · {info["llm_calls"]} model calls</summary>'
                              f'<pre>{escape(json.dumps(info,indent=2))}</pre><table><thead><tr><th>Start ms</th>'
                              '<th>Stage</th><th>Timeline</th><th>ms</th><th>Details</th></tr></thead>'
                              f'<tbody>{"".join(rows)}</tbody></table></details>')
    if not summaries:
        raise ValueError("No v2 traces found")
    summary = dict(turns=len(summaries), complete=sum(not s["missing"] for s in summaries),
                   distinct_traces=len({s["trace_id"] for s in summaries}),
                   note="Token estimates exclude tool fees. Observations do not establish answer correctness.",
                   cases=summaries)
    durations = sorted(s["elapsed_ms"] for s in summaries if s["elapsed_ms"] is not None)
    from math import ceil
    if durations:
        summary["latency_ms"] = {f"p{p}": durations[ceil(len(durations)*p/100)-1] for p in (50, 95, 99)}
    summary["totals"] = {k:sum(s[k] for s in summaries) for k in (
        "llm_calls", "known_input_tokens", "known_output_tokens", "usage_unknown", "tool_calls")}
    attempts = Counter()
    for s in summaries:
        attempts.update(s["attempts"])
    routed = [s for s in summaries if s["llm_calls"] or s["provider_unavailable"]]
    eligible = [s for s in summaries if s["cache_eligible"]]
    summary["provider"] = dict(attempts=dict(attempts), turns=len(routed),
        fallbacks=sum(s["fallback_attempts"] for s in routed),
        unavailable_rate=sum(s["provider_unavailable"] for s in routed)/len(routed) if routed else None,
        estimated_token_usd=sum(s["estimated_token_usd"] for s in routed)
        if routed and all(s["estimated_token_usd"] is not None for s in routed) else None)
    summary["cache"] = dict(eligible=len(eligible), hits=sum(s["cache_used"] for s in eligible))
    summary["turns_with_failed_spans"] = sum(any(":" in key and not key.startswith(("writer:", "web_search:"))
                                             for key in row["observations"]) for row in summaries)
    write_json(folder / "summary.json", summary)
    html = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
    <title>AU Sahayak · Trace explorer</title><style>
    body{font:15px system-ui;background:#f6f4f7;color:#351633;margin:4%}
    .case{margin:10px 0;background:white;padding:14px;border-radius:10px}
    summary{cursor:pointer;font-weight:600}table{width:100%;text-align:left;border-collapse:collapse}
    td,th{padding:8px;border-bottom:1px solid #eee}div{width:20vw;background:#f3eef5}
    i{display:block;background:#df5815;min-width:2px;height:9px}
    pre{white-space:pre-wrap;overflow-wrap:anywhere;max-width:36vw;font-size:12px}
    </style><h1>AU Sahayak · Trace explorer</h1>
    <p>Expand a turn and select an outcome to inspect its evidence. Timings include nested work.</p>"""
    (folder/"timeline.html").write_text(html+"".join(blocks), encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(report([args.input], args.output)["turns"], "turns")
