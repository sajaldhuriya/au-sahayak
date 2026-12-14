"""Sample public questions through the running application and audit its citations."""
import argparse
import json
import random
import secrets
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx

from faq_dataset import OUTPUT, normalized


def sample_cases(rows, count):
    by_category = defaultdict(list)
    for row in rows:
        if not row["paraphrase"]:
            by_category[row["category"]].append(row)
    rng = random.Random(29)
    candidates = sorted(by_category.values(), key=len, reverse=True)[:count]
    for group in candidates:
        rng.shuffle(group)
    sampled = []
    for rank in range(max(map(len, candidates), default=0)):
        for group in candidates:
            if rank < len(group):
                sampled.append(group[rank])
            if len(sampled) >= count:
                return sampled
    return sampled


def run_case(client, row):
    context = {"pageKey": "home"}
    created = client.post("/v1/chat/sessions", json={"language": "en", "pageContext": context})
    created.raise_for_status()
    session_url = created.headers["Location"]
    headers = {"X-CSRF-Token": created.headers["X-CSRF-Token"]}
    try:
        response = client.post(session_url + "/turns",
                               json={"pageContext": context, "input": {"type": "text", "text": row["question"]}},
                               headers={**headers, "Idempotency-Key": secrets.token_hex(16)})
        response.raise_for_status()
        deadline = time.monotonic() + 85
        while time.monotonic() < deadline:
            fetched = client.get(response.headers["Location"])
            fetched.raise_for_status()
            turn = fetched.json()
            if turn["status"] == "complete":
                answer = turn["answer"]
                urls = [citation["sourceUrl"] for citation in answer.get("citations", [])]
                matches = row["source_url"].rstrip("/") in {url.rstrip("/") for url in urls}
                reference_words = {word for word in normalized(row["answer"]).split() if len(word) >= 4}
                actual_words = set(normalized(answer["text"]).split())
                return {"kind": answer["kind"], "answer": answer["text"], "sources": urls,
                        "reference_source_cited": matches, "reference_word_recall":
                        round(len(reference_words & actual_words) / max(len(reference_words), 1), 3)}
            if turn["status"] == "failed":
                return {"kind": "failed"}
            time.sleep(0.8)
        return {"kind": "timeout"}
    finally:
        client.delete(session_url, headers=headers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=OUTPUT)
    parser.add_argument("--report", type=Path, default=OUTPUT.with_name("au_qa_5000_chat_sample.json"))
    parser.add_argument("--origin", default="http://localhost:5173")
    parser.add_argument("--count", type=int, default=16)
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.dataset.read_text(encoding="utf-8").splitlines() if line]
    results = []
    with httpx.Client(base_url=args.origin, headers={"Origin": args.origin}, timeout=15) as client:
        for row in sample_cases(rows, args.count):
            try:
                result = run_case(client, row)
            except httpx.HTTPError as exc:
                result = {"kind": "error", "error_type": type(exc).__name__}
            results.append({"id": row["id"], "category": row["category"], "question": row["question"],
                            "reference_answer": row["answer"], "reference_url": row["source_url"], **result})
            print(f"Checked {len(results)}/{args.count}: {result['kind']}", flush=True)
    summary = {"questions": len(results), "answer_kinds": dict(Counter(row["kind"] for row in results)),
               "reference_source_cited": sum(row.get("reference_source_cited", False) for row in results),
               "method": "Deterministic category sample. Citation match and lexical overlap are diagnostics, not a correctness grade."}
    args.report.write_text(json.dumps({**summary, "results": results}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
