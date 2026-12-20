"""Local retrieval diagnostic. Reads unreviewed rows without promoting them to approved tests."""
import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend/evaluation"), str(ROOT / "backend")]
for key in ("GROQ_API_KEY", "DEEPSEEK_API_KEY", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY",
            "LOGFIRE_TOKEN", "LANGFUSE_SECRET_KEY"):
    os.environ[key] = ""
os.environ.update(LIVE_CHAT_PROVIDER="groq", GROQ_FAILOVER_ENABLED="false", HF_HUB_OFFLINE="1",
                  FASTEMBED_CACHE_PATH=str(ROOT / "data/models"), AU_TRACE_EXPORT="off",
                  LANGCHAIN_TRACING_V2="false", LANGSMITH_TRACING="false")
from run import BOOK, ZipFile, rows
from metrics import contains, normalize
from ingestion import evaluate, references

def load():
    with ZipFile(BOOK) as book:
        cases = list(rows(book, "Cases"))
        refs = {e["Evidence ID"]: e for e in rows(book, "Evidence")}
        web = [w for w in rows(book, "Website") if w["Customer question"]]
    messages = {}
    for c in cases:
        key = c["Case ID"] + "." + c["Turn"]
        ref = refs.get(c["Evidence ID"])
        if c["Evidence ID"] and (not ref or ref["Turn"] != c["Turn"] or ref["Case ID"] != c["Case ID"]):
            raise ValueError("Invalid evidence link on " + key)
        messages[key] = (c["Message"], c["Language"], c["Status"], c["Action"], c["Evidence ID"],
                         c["Type"], c["Case ID"] + "." + str(int(c["Turn"])-1))
    for w in web:
        messages[w["ID"]] = (w["Customer question"], w["Language"], w["Status"], "Answer", w["ID"], "Website", "")
    assert len(messages) == len(cases) + len(web)
    return messages, refs

def base(url):
    return url.partition("#")[0].rstrip("/")

def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--snapshot", help="Fresh directory below outputs, for an updated index")
    parser.add_argument("--include-context", action="store_true", help="Keep retrieved public excerpts for offline review")
    parser.add_argument("--page-trial", action="store_true", help="Run a separate test of explicit page references")
    parser.add_argument("--context", action="store_true", help="Provide the prior user turn to the enhanced retriever")
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9_-]+", args.name):
        parser.error("Use a simple run name")
    from app.config import settings
    from app.graph.nodes import GraphNodes
    from app.guardrails.context_sanitizer import sanitize_retrieved_parents
    from app.retrieval.parent_expander import AUBankRetriever
    from app.retrieval.calibration import select_evidence
    from serve import Capture
    if settings.QDRANT_URL != "http://127.0.0.1:6339" or settings.QDRANT_COLLECTION != "au_bank_rag_v3":
        raise RuntimeError("Local V3 only")
    fingerprint = hashlib.sha256(BOOK.read_bytes()).hexdigest()
    folder = ROOT.parent / "outputs" / ("v3-retrieval-" + fingerprint[:12])
    if args.snapshot:
        if not re.fullmatch("[a-z0-9_-]+", args.snapshot):
            parser.error("Use a simple snapshot name")
        folder = ROOT.parent / "outputs" / args.snapshot
    folder.mkdir(exist_ok=True, parents=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    messages, refs = load()
    with ZipFile(BOOK) as book:
        pages = {c["Case ID"] + "." + c["Turn"]: c["Page"] for c in rows(book, "Cases")}
    dest = folder / (args.name + ".jsonl")
    if dest.exists():
        raise FileExistsError(dest)
    retriever = AUBankRetriever()
    cap = retriever.reranker = Capture(retriever.reranker)
    if not cap.enabled:
        raise RuntimeError("Reranker unavailable")
    manifest = folder / (args.name + "-inventory.json" if args.snapshot else "inventory.json")
    if not manifest.exists():
        entries = list(references(BOOK, {}, refs, rows))
        anchors, stats, _ = evaluate(entries, True)
        manifest.write_text(json.dumps(dict(hash=fingerprint, anchors=anchors, stats=stats),
                                        ensure_ascii=False), encoding="utf8")
    inventory = json.loads(manifest.read_text(encoding="utf8"))
    assert inventory["hash"] == fingerprint
    labels = {a["evidence"]: a for a in inventory["anchors"]}
    if len(labels) != len(inventory["anchors"]):
        raise ValueError("Multiple anchors per reference require separate scoring")
    print("Workbook", fingerprint[:12], len(messages), "turns", len(labels), "labels", flush=True)
    with dest.open("x", encoding="utf8") as f:
        for i, (key, (q, lang, status, action, evidence, kind, previous)) in enumerate(messages.items(), 1):
            prev = messages.get(previous, ("",))[0]
            extra = dict(previous_query=prev) if args.context else {}
            if args.page_trial:
                from app.api.chat_routes import PAGES
                if pages.get(key) not in PAGES or not re.search(r"\b(?:this page|this screen|on here)\b",q,re.I):
                    continue
                extra["current_url"] = PAGES[pages[key]][1]
            start = time.perf_counter()
            res = retriever.retrieve(q, **extra)
            elapsed = time.perf_counter() - start
            clean = sanitize_retrieved_parents(res.results, res.query)
            kept = select_evidence(res.query, clean, settings.RETRIEVAL_CONFIDENCE_THRESHOLD)
            final = GraphNodes.local_evidence(kept)
            label = labels.get(evidence, {})
            url, anchor = base(label.get("url","")), label.get("anchor")
            points = set(label.get("points", []))
            def has(text):
                return bool(anchor and contains(normalize(text), anchor))
            before = sorted(cap.after, key=lambda x: cap.before[x.point_id])
            def rank(seq, pred):
                return next((j for j,r in enumerate(seq,1) if pred(r)), None)
            def target(p):
                return base(p.url) == url
            def match(p):
                return target(p) and (has(p.full_text) or has(p.matched_child_text))
            def point(p):
                return p.point_id in points
            data = dict(id=key,language=lang,status=status,action=action,kind=kind,evidence=evidence,
                        scoreable=bool(points),source=url,child_count=len(before),parent_count=len(res.results),
                        changed=res.query != q, hybrid=rank(before,point), rerank=rank(cap.after,point),
                        hybrid_url=rank(before,target),rerank_url=rank(cap.after,target),
                        parent_url=rank(res.results,target),parent=rank(res.results,match),
                        clean=rank(clean,match), kept=rank(kept,match), selected=len(kept),
                        final=any(target(p) and has(t) for p,t in final),final_url=any(target(p) for p,t in final),
                        top=base(cap.after[0].url) if cap.after else "", ms=round(1000*elapsed),
                        timings=res.timings.model_dump(),
                        trace=[[cap.before[p.point_id], j, p.point_id, round(p.rerank_score,4), base(p.url)]
                               for j,p in enumerate(cap.after,1)])
            if args.include_context:
                data.update(local_evidence=[[p.url,t] for p,t in final],
                            page=extra.get("current_url"), retry=bool(res.retry_query),
                            parents=[[p.url,p.score,p in kept] for p in clean])
            f.write(json.dumps(data, ensure_ascii=False) + "\n")
            f.flush()
            if i % 20 == 0 or i == 1:
                print(i, key, flush=True)
    assert hashlib.sha256(BOOK.read_bytes()).hexdigest()==fingerprint
    print("Complete", dest)

if __name__ == "__main__":
    run()
