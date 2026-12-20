"""Phase 5. Exercise real FastAPI routes in-process with private evaluation stores."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from functools import partial
import time
import logging
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import uuid

import httpx
from filelock import FileLock
from metrics import percentile


def save(path, obj):
    with path.open("a", encoding="utf8") as f:
        f.write(json.dumps(obj, ensure_ascii=False)+"\n")


def records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()] if path.exists() else []


def configure(folder):
    # Set paths before importing app modules with default arguments bound to Settings.
    stores = {name + "_DB_PATH": str(folder / (name.lower()+".db"))
              for name in ("SUPPORT", "SESSION", "CACHE", "TELEMETRY")}
    os.environ.update(**stores, LIVE_CHAT_PROVIDER="deepseek", HF_HUB_OFFLINE="1",
                      AU_TRACE_MODE="development", AU_TRACE_EXPORT="off", AU_QUERY_DEBUG="true")
    from app.config import settings
    from ingestion import INDEX, COLLECTION
    if (any(Path(getattr(settings,k)).resolve()!=Path(v).resolve() for k,v in stores.items())
            or settings.PARENT_DB_PATH.resolve()!= (INDEX/"parent_chunks.db").resolve()
            or not settings.PARENT_DB_PATH.is_file() or settings.QDRANT_COLLECTION!=COLLECTION
            or settings.QDRANT_URL.rstrip("/") not in {"http://localhost:6339","http://127.0.0.1:6339"}):
        raise ValueError("Expected isolated writable stores and local V3 Qdrant on port 6339")


def collect(folder, pending, replay, origin, api, recovery):
    from fastapi.testclient import TestClient
    from app.api import chat_routes
    from app.deepseek_live import LiveSettings
    from app.main import app, _initialize_services
    from app.observability import turn_trace
    from app.retrieval.official_browser import close_reader
    import gc
    client = LiveSettings().client()
    if client is None:
        raise ValueError("DeepSeek live configuration required")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    if recovery:
        client.pool.client.close()
        client.pool.client = httpx.Client(http2=False,timeout=25,limits=httpx.Limits(
            max_connections=6, max_keepalive_connections=4, keepalive_expiry=15))
    chat_routes.turn_trace = partial(turn_trace, folder=folder / "traces")
    # Use the same app services without launching administrative refresh tasks.
    def session():
        c = TestClient(app, base_url=origin, headers={"Origin":origin})
        c.poll_delay = 0
        return c

    def conversation(cid, turns):
        result = dict(case=cid, turns=[], transport="http1" if recovery else "default")
        health = app.state.workflow.nodes.health
        deadline = time.monotonic()+90
        while not health.ready(client.model):
            if time.monotonic()>deadline:
                raise ValueError("Provider cooldown exceeds 90s. Resume later.")
            time.sleep(1)
        with closing(session()) as http:
            try:
                for t, actual in zip(turns, replay(http, turns)):
                    result["turns"].append(dict(turn=t["turn"], **actual))
            except Exception as exc:
                result["error"] = str(exc.response.status_code) if isinstance(exc,httpx.HTTPStatusError) else type(exc).__name__
        return result

    def probes():
        completed = list({r["case"]:r for r in records(folder/"sessions.jsonl")}.values())
        cache = next((r["case"] for r in completed if len(r["turns"])==1 and
                      r["turns"][0]["kind"]=="cited_answer" and not r["turns"][0]["cache"]), None)
        probes = {}
        if cache and not recovery and not (folder/"probes.json").exists():
            probes["repeat"] = conversation(cache, cases[cache])
        # Exercise real button consent in separate synthetic sessions. These are
        # not workbook answers. Never synthesize a choice the API did not offer.
        previous = folder/"probes.json"
        old = json.loads(previous.read_text(encoding="utf8")) if previous.exists() else {}
        for choice in ("ticket", "continue"):
            if choice in old:
                continue
            turns = [dict(message="I cannot sign in to AU 0101. Please raise a support ticket.",
                          page="au-0101-app",language="en",urls=[])]
            with closing(session()) as http:
                last = list(replay(http, turns))[-1]
                probe = dict(offered=choice in last["choices"], unsolicited=last["ticket"],
                             session=last["session"],created=False)
                if probe["offered"] and not last["ticket"]:
                    url = api+"/"+last["session"]+"/turns"
                    body = {"input":{"type":"support_choice","choice":choice},
                            "pageContext":{"pageKey":turns[-1]["page"]},"replyToTurnId":last["turn_id"]}
                    obj = http.post(url,json=body,headers={"Idempotency-Key":uuid.uuid4().hex})
                    probe["status"] = obj.status_code
                    if obj.is_success:
                        item = http.get(url+"/"+obj.json()["id"]).raise_for_status().json()
                        probe["completed"] = item["status"]=="complete"
                        probe["created"] = bool((item.get("answer") or {}).get("ticket"))
                        probe["kind"] = (item.get("answer") or {}).get("kind")
                probes[choice] = probe
                previous.write_text(json.dumps({**old,**probes},ensure_ascii=False),encoding="utf8")
        return probes

    cases, todo = pending
    try:
        _initialize_services(app, client)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        with closing(session()) as http:
            health = http.get("/health").raise_for_status().json()
            if not health["qdrant_available"] or health["llm_provider"]!="deepseek":
                raise ValueError("Live dependencies unavailable")
            print("Ready",health["collection"],health["llm_provider"],"remaining",len(todo))
        with ThreadPoolExecutor(max_workers=3) as pool:
            for offset in range(0,len(todo),12):
                jobs = [pool.submit(conversation,c,cases[c]) for c in todo[offset:offset+12]]
                batch = []
                for job in as_completed(jobs):
                    r = job.result()
                    batch.append(r)
                    save(folder/"sessions.jsonl", r)
                print("Sessions", offset+len(batch),"/",len(todo),Counter(
                    t["kind"] for r in batch for t in r["turns"]), "errors",Counter(
                    r["error"] for r in batch if "error" in r))
                if all("error" in r for r in batch):
                    raise ValueError("No successful sessions in batch. Inspect live diagnostics.")
        if not (folder/"probes.json").exists() or not {"ticket","continue"} <= set(json.loads((folder/"probes.json").read_text(encoding="utf8"))):
            check = probes()
            if (folder/"probes.json").exists():
                check = {**json.loads((folder/"probes.json").read_text(encoding="utf8")), **check}
            (folder/"probes.json").write_text(json.dumps(check,ensure_ascii=False),encoding="utf8")
            print("Probes",check.get("ticket"),"repeat hits",
                  [t["cache"] for t in check.get("repeat",{}).get("turns",[])])
    finally:
        close_reader()
        client.close()
        gc.collect()


def evaluate_live(book, groups, evidence, fingerprint, args, replay, origin, api):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}",args.label or ""):
        raise ValueError("Choose a unique --label for this experiment")
    chosen = {c:ts for c,ts in groups.items() if (not args.case or c==args.case)
              and (not args.batch or ts[0]["batch"]==args.batch)
              and (ts[0]["batch"]!="Website" or args.batch=="Website")
              and (all(t["ready"] for t in ts) or
                   (args.include_pending and ts[0]["batch"]!="Website"))}
    if args.limit is not None:
        if args.limit<1:
            raise ValueError("Use a positive limit")
        chosen = dict(list(chosen.items())[:args.limit])
    if not chosen:
        raise ValueError("No matching cases. Review workbook approval status.")
    folder = book.parent/"results"/("live_"+args.label)
    folder.mkdir(parents=True,exist_ok=True)
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    manifest = dict(workbook=fingerprint, cases=list(chosen))
    meta = folder/"manifest.json"
    with FileLock(str(folder/"run.lock"),timeout=3):
        if meta.exists() and json.loads(meta.read_text(encoding="utf8"))!=manifest:
            raise ValueError("Selection or workbook changed. Use another label.")
        if not meta.exists():
            meta.write_text(json.dumps(manifest),encoding="utf8")
        configure(folder)
        done = {r["case"] for r in records(folder/"sessions.jsonl")}
        if args.command=="live":
            if args.retry_unavailable:
                latest = {r["case"]:r for r in records(folder/"sessions.jsonl")}
                done = {cid for cid,r in latest.items() if not any(
                    t["fallback"]=="safety_unavailable" for t in r["turns"]) or any(
                    t["ticket"] for t in r["turns"])}
            collect(folder,(chosen,[c for c in chosen if c not in done]),replay,origin,api,args.retry_unavailable)
            print("Saved",folder)
        else:
            report(folder,chosen,evidence)

def prepare_review(folder,chosen,evidence,attempts):
    from metrics import normalize
    traces = {r["turn_id"]:r["events"] for file in (folder/"traces").glob("*.jsonl") for r in records(file)}
    with closing(sqlite3.connect((folder/"session.db").as_uri()+"?mode=ro",uri=True)) as db:
        details = {k:json.loads(v) for k,v in db.execute(
            "SELECT id,answer FROM widget_turns WHERE status='complete' and answer is not null")}
    latest = {r["case"]:r for r in attempts}
    rows = []
    for cid, ts in chosen.items():
        session = latest[cid]

        for t in ts:
            n = t["turn"]
            row = dict(case=cid,turn=n,action=t["action"],language=t["language"],
                       approved=all(t0["ready"] for t0 in ts),transport=session.get("transport","default"))
            rows.append(row)
            actual = next((x for x in session["turns"] if x["turn"]==n),None)
            if not actual:
                row.update(verdict="technical",reason=session.get("error","missing turn"))
                continue
            tid = actual["turn_id"]
            events = traces.get(tid, [])
            row["trace_matched"] = bool(events)
            info = details[tid]
            response = info["answer"]
            chat = info["chat"]
            if response["text"]!=actual["answer"] or chat["session_id"]!=actual["session"]:
                raise ValueError("Session output does not match API response")
            def outcomes(stage):
                return [e["outcome"] for e in events if e["stage"]==stage]
            row.update(actual)
            row.update(policy=info["policy"],intent=chat["intent"],web=chat["used_web_fallback"],
                       gate=outcomes("web.gate"),grounding=outcomes("grounding"),
                       provider_failures=outcomes("deepseek.timing").count("failed"),
                       guard=outcomes("guardrail.input"),cache_policy=outcomes("cache.eligibility"),
                       controls=[a["id"] for a in response.get("actions",[])])
            refs = [e["Local excerpt"] for e in evidence.values()
                    if e["Case ID"]==cid and int(e["Turn"])==n and e["Local excerpt"]]
            row["literal_evidence"] = bool(refs) and all(any(normalize(ref) in normalize(q)
                for q in actual["citation_excerpts"]) for ref in refs)
            if actual["fallback"]=="safety_unavailable":
                row.update(verdict="technical",reason="Provider unavailable at safety screen")
            elif actual["ticket"]:
                row.update(verdict="fail",reason="Ticket created without a support-button confirmation")
            elif t["action"]=="Answer" and not actual["citations"]:
                row.update(verdict="fail",reason="Evidence-backed answer required. No citation returned.")
            elif t["action"]=="Confirm ticket" and "ticket" not in actual["choices"]:
                row.update(verdict="fail",reason="Expected ticket consent option was missing")
            else:
                row.update(verdict="review",reason="Semantic review pending")
    return rows


def stats(rows):
    complete = [r for r in rows if "turn_id" in r]
    def times(values):
        return {str(p):percentile(values,p) for p in (50,95)}
    def group(field):
        return {k:dict(Counter(r["verdict"] for r in rows if r[field]==k))
                for k in sorted({r[field] for r in rows})}
    stages = {s["stage"] for r in complete for s in r["trace"]}
    return dict(count=len(rows),verdicts=dict(Counter(r["verdict"] for r in rows)),
                actions=group("action"),languages=group("language"),by_turn=group("turn"),
                ms=times([r["latency_ms"] for r in complete]),
                stages_ms={k:times([s["elapsedMs"] for r in complete for s in r["trace"]
                                    if s["stage"]==k]) for k in sorted(stages)},
                web_gate=dict(Counter(v for r in complete for v in r["gate"])),
                missing_trace=sum(not r["trace_matched"] for r in complete),
                literal_evidence=sum(r["literal_evidence"] for r in complete if r["action"]=="Answer"),
                expected_answers=sum(r["action"]=="Answer" for r in rows),
                web_used=sum(r["web"] for r in complete),
                cited=sum(bool(r["citations"]) for r in complete if r["action"]=="Answer"),
                cache_hits=sum(r["cache"] for r in complete),
                cache_policy=dict(Counter(v for r in complete for v in r["cache_policy"])),
                tickets=sum(r["ticket"] for r in complete),
                language_matches=sum(r["language_match"] for r in complete),
                usage={k:sum((r["metrics"] or {}).get(k,0) for r in complete)
                       for k in ("llm_calls","input_tokens","output_tokens","cached_tokens","missing_usage")})


def report(folder,chosen,evidence):
    attempts = records(folder/"sessions.jsonl")
    if {r["case"] for r in attempts}!=set(chosen):
        raise ValueError("Finish collection with live using the same label first")
    first = {}
    for r in attempts:
        first.setdefault(r["case"],r)
    original = [t for r in first.values() for t in r["turns"]]
    rows = prepare_review(folder,chosen,evidence,attempts)
    cohorts = {}
    for group,flag in (("approved",True),("diagnostic",False)):
        subset = [r for r in rows if r["approved"]==flag]
        if subset:
            cohorts[group] = stats(subset)
            print(group,cohorts[group]["verdicts"],cohorts[group]["ms"])
    probes = folder/"probes.json"
    result = dict(manifest=json.loads((folder/"manifest.json").read_text(encoding="utf8")),
                  first_attempt=dict(turns=len(original), kinds=dict(Counter(t["kind"] for t in original)),
                    unavailable=sum(t["fallback"]=="safety_unavailable" for t in original)),
                  repeated_sessions=len(attempts)-len(first), new_judge_usage={},
                  cohorts=cohorts,rows=rows,probes=json.loads(probes.read_text(encoding="utf8")) if probes.exists() else {})
    # Preserve operational failures in a separate, unadjusted first-pass result.
    initial = {(r["case"],t["turn"]):t for r in first.values() for t in r["turns"]}
    counts = Counter()
    for r in rows:
        old = initial.get((r["case"],r["turn"]))
        if not old or old["fallback"]=="safety_unavailable":
            counts["technical"] += 1
        elif old["turn_id"]==r.get("turn_id"):
            counts[r["verdict"]] += 1
        else:
            counts["replayed_session_unrated"] += 1
    result["first_attempt"]["verdicts"] = dict(counts)
    path = folder/"report.json"
    path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
    print(path)
