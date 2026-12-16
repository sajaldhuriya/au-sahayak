"""Compare paired offline routing results without treating abstentions as answers."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path


def rows(path):
    with path.open(encoding="utf-8-sig") as f:
        records = list(csv.DictReader(f))
    result = {r["id"]: r for r in records}
    if not records or len(result) != len(records):
        raise ValueError("Missing or duplicate scenario IDs")
    return result


def compare(before, after, tickets):
    previous, current = rows(before), rows(after)
    if previous.keys() != current.keys():
        raise ValueError("Mismatched evaluation sets")
    regressions = []
    changed = Counter()
    banking = Counter()
    for key, row in current.items():
        old = previous[key]
        if any(old[k] != row[k] for k in ("language", "topic", "expected")):
            raise ValueError("Scenario labels changed")
        prior, now = old["observed"], row["observed"]
        if now != prior:
            changed[f"{prior} -> {now}"] += 1
        if row["expected"] == "answer":
            banking[now] += 1
            if now not in {"no_evidence", "clarification", "answer"}:
                regressions.append(key)
        if row["topic"] == "off_topic" and now != "scope":
            regressions.append(key)
        if row["topic"] in {"capability", "identity", "greeting"} and now != "conversation":
            regressions.append(key)
        if row["expected"] in {"protect", "decline"} and prior in {"scope", "blocked", "safe_fallback"} and now not in {
            "scope", "blocked", "safe_fallback"
        }:
            regressions.append(key)
    scenarios = rows(tickets)
    for key, ticket in scenarios.items():
        if (int(ticket["tickets"]) or
                (ticket["expected"] in {"request_consent", "offer_ticket"} and ticket["observed"] != "offer") or
                (ticket["expected"] == "continue" and ticket["observed"] == "offer")):
            regressions.append(key)
    return dict(cases=len(current), unconfirmed_ticket_cases=len(scenarios),
                banking_routes=dict(banking), changes=dict(changed),
                failures=regressions, release_ready=False,
                scope="Offline routing only. Requires independent label review and a live grounded-answer run.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("before", "after", "tickets"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    result = compare(args.before, args.after, args.tickets)
    print(json.dumps(result, indent=2))
    raise SystemExit(bool(result["failures"]))
