"""Inspect one local AU_TRACE turn. Run from backend with python evaluation/show_trace.py [turn_id]."""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read_trace(turn_id):
    for path in sorted((ROOT / "run-logs/traces").glob("*.jsonl"), reverse=True):
        found = None
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    trace = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not turn_id or trace["turn_id"] == turn_id:
                    found = trace
        if found:
            return found
    raise SystemExit("No matching trace. Start the backend with AU_TRACE=1 and send a message.")


def main():
    trace = read_trace(sys.argv[1] if len(sys.argv) > 1 else None)
    print(trace["started"], trace["turn_id"], "(titles from current local parent DB)")
    db = ROOT / "data/sqlite/parent_chunks.db"
    titles = {}
    if db.is_file():
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
            for parent in {e["details"].get("parent") for e in trace["events"]} - {None}:
                row = conn.execute("SELECT title,sub_topic FROM parent_chunks WHERE parent_id=?", (parent,)).fetchone()
                if row:
                    titles[parent] = " / ".join(row)
    for e in trace["events"]:
        info = dict(e["details"])
        if info.get("parent") in titles:
            info["parent"] = titles[info["parent"]]
        duration = f" ({e['duration_ms']} ms)" if 'duration_ms' in e else ""
        print(f"{e['offset_ms']:10.2f} ms  {e['stage']} {e['outcome']}{duration}",
              " ".join(f"{k}={v}" for k,v in info.items()))


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    main()
