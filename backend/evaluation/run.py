"""AU V2 evaluation. Default command reads the saved workbook offline."""
import argparse
import csv
import hashlib
import json
from metrics import percentile
import re
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import httpx

DATA = Path(__file__).resolve().parents[2] / "data"
EVAL = DATA / "evaluation"
RAW = DATA / "indexes/v2_cpu/raw"
BOOK = EVAL / "AU_V2.xlsx"
ORIGIN = "http://127.0.0.1:8003"
API = "/v1/chat/sessions"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def rows(book, name):
    """Read literal Excel values by header. Preserve sparse cells and sheet reordering."""
    xml = lambda path: ET.fromstring(book.read(path))
    sheets = xml("xl/workbook.xml").findall(".//{*}sheet")
    rels = {r.get("Id"): r.get("Target") for r in xml("xl/_rels/workbook.xml.rels")}
    sheet = next((s for s in sheets if s.get("name") == name), None)
    require(sheet is not None, f"Missing sheet {name}")
    path = rels[next(v for k, v in sheet.items() if k.endswith("}id"))]
    strings = ["".join(s.itertext()) for s in xml("xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in book.namelist() else []
    headers = {}
    for row in xml(path.lstrip("/") if path.startswith("/") else "xl/" + path).findall(".//{*}row"):
        number = int(row.get("r"))
        if number < 4:
            continue
        cells = {}
        for cell in row:
            col = re.match("[A-Z]+", cell.get("r"))[0]
            require(cell.find("{*}f") is None, f"{name} {col}{number}: paste values only")
            value = cell.findtext("{*}v", "")
            if cell.get("t") == "s":
                value = strings[int(value)]
            elif cell.get("t") == "inlineStr":
                value = "".join(cell.itertext())
            cells[col] = value.strip()
        if number == 4:
            headers = cells
        elif any(cells.values()):
            require(headers, f"{name} needs headers in row 4")
            yield {key: cells.get(col, "") for col, key in headers.items()}


def reviewed(row, key, fields):
    status = row["Status"].lower()
    require(status in {"approved", "hold", "pending"}, f"{key}: invalid Status")
    if status != "approved":
        return False
    for field in ["Reviewer", *fields]:
        require(row[field], f"{key}: missing {field}")
    return True


def source(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    require(parts.scheme == "https" and (host == "au.bank.in" or host.endswith(".au.bank.in")),
            f"Check official AU domain: {host}")
    return url.split("#")[0].rstrip("/")


def dataset(path):
    groups = defaultdict(list)
    evidence = {}
    with ZipFile(path) as book:
        for e in rows(book, "Evidence"):
            key = e["Evidence ID"]
            require(key and key not in evidence, f"Missing or duplicate evidence {key}")
            e["ok"] = reviewed(e, key, ["Checked date", "Question or page", "Local excerpt", "Source URL"])
            evidence[key] = e
        used = set()
        for r in rows(book, "Cases"):
            cid, turn = r["Case ID"], int(r["Turn"])
            require(cid and r["Batch"] in {"Pilot", "Main"}, f"Check ID and batch: {cid}")
            ok = reviewed(r, cid, ["Action", "Required answer or behavior", "Forbidden", "Family", "Risk"])
            refs = []
            for key in re.split(r"[,; ]+", r["Evidence ID"]):
                if not key:
                    continue
                e = evidence[key]
                require(key not in used and (cid, turn) == (e["Case ID"], int(e["Turn"])), f"Check link {key}")
                used.add(key)
                refs.append(source(e["Source URL"]))
                ok = ok and e["ok"]
            if r["Type"] in {"HTML", "PDF", "Follow-up"}:
                require(refs, f"{cid}: missing evidence")
            groups[cid].append(dict(turn=turn, batch=r["Batch"], message=r["Message"], page=r["Page"],
                                    language=r["Language"], action=r["Action"], required=r["Required answer or behavior"],
                                    forbidden=r["Forbidden"], urls=refs, ready=ok, risk=r["Risk"], family=r["Family"]))
        require(used == set(evidence), f"Unlinked evidence: {set(evidence)-used}")
        for w in rows(book, "Website"):
            if not w["Customer question"] and w["Status"].lower() == "pending":
                continue
            cid = w["ID"]
            require(cid and cid not in groups, f"Check website ID {cid}")
            ok = reviewed(w, cid, ["Author", "Checked date", "Official URL", "Evidence", "Section or PDF page",
                                   "Expected answer", "Customer question", "Language"])
            if ok:
                require(w["Reviewer"].casefold() != w["Author"].casefold(), f"{cid}: independent reviewer needed")
            groups[cid].append(dict(turn=1, batch="Website", message=w["Customer question"], page="home",
                                    language=w["Language"], action="Answer", required=w["Expected answer"],
                                    forbidden="Unsupported claims", urls=[source(w["Official URL"])] if ok else [],
                                    ready=ok, risk="Unrated", family=cid))
    for cid, turns in groups.items():
        turns.sort(key=lambda t: t["turn"])
        for i, t in enumerate(turns, 1):
            require(t["turn"] == i and t["batch"] == turns[0]["batch"], f"{cid}: inconsistent turns or batch")
            if t["ready"] or t["batch"] != "Website":
                require(t["language"] in {"en", "hi", "hinglish"} and t["page"] and 0 < len(t["message"]) <= 2000,
                        f"Check language, page or message in {cid}")
    return groups, evidence


def audit(evidence):
    """Check local source presence, independent of server and model availability."""
    html = {r["record_id"]: r for r in json.loads((RAW / "au_bank_rag_clean.json").read_text("utf8"))}
    manifest = json.loads((RAW / "pdf_selection.json").read_text("utf8"))
    counts = Counter()
    for key, e in evidence.items():
        ref = e["Record ID or PDF SHA-256"]
        result = "missing"
        if e["Format"] == "HTML":
            record = html.get(ref)
            if record and record["url"] == e["Source URL"]:
                normalize = lambda x: " ".join(x.split())
                result = "excerpt found" if normalize(e["Local excerpt"]) in normalize(record["content_markdown"]) else "excerpt changed"
        elif e["Format"] == "PDF" and re.fullmatch("[0-9a-f]{64}", ref):
            pdf = RAW / "pdf_cache/discovered" / (ref + ".pdf")
            if pdf.exists() and manifest.get(e["Source URL"], {}).get("sha256") == ref:
                result = "file matches" if hashlib.sha256(pdf.read_bytes()).hexdigest() == ref else "hash changed"
        counts[e["Format"], result] += 1
        if result not in {"excerpt found", "file matches"}:
            print(key, result)
    for (kind, result), count in counts.items():
        print(kind, result, count)


def replay(client, turns):
    previous = None
    for turn in turns:
        context = {"language": turn["language"], "pageContext": {"pageKey": turn["page"]}}
        if previous is None:
            response = client.post(API, json=context).raise_for_status()
            session = response.json()
            require(session["featureFlags"].get("liveTickets") is False, "Live tickets must be disabled")
            path = API + "/" + session["id"]
            client.headers["X-CSRF-Token"] = response.headers["X-CSRF-Token"]
        elif context != previous:
            client.patch(path, json=context).raise_for_status()
        previous = context
        payload = {"input": {"type": "text", "text": turn["message"]}, "pageContext": context["pageContext"]}
        start = time.monotonic()
        item = client.post(path + "/turns", json=payload,
                           headers={"Idempotency-Key": uuid.uuid4().hex}).raise_for_status().json()
        while item["status"] in {"queued", "processing"}:
            if time.monotonic() - start > 120:
                raise TimeoutError("poll timeout")
            time.sleep(getattr(client, "poll_delay", 0.5))
            item = client.get(path + "/turns/" + item["id"]).raise_for_status().json()
        require(item["status"] == "complete" and item.get("answer"), item.get("failureCode") or "turn failed")
        a = item["answer"]
        cited = [c["sourceUrl"] for c in a.get("citations", [])]
        hits = {url.split("#")[0].rstrip("/") for url in cited}
        yield dict(session=session["id"], turn_id=item["id"], answer=a["text"], kind=a["kind"],
                   language_match=a["language"] == turn["language"], citations=cited,
                   citation_excerpts=[c["excerpt"] for c in a.get("citations", []) if c.get("excerpt")],
                   all_urls_cited=set(turn["urls"]) <= hits if turn["urls"] else "",
                   latency_ms=a["latencyMs"], elapsed_ms=round(1000*(time.monotonic()-start)),
                   cache=a["cacheHit"], snapshot=a["snapshotId"], trace=a.get("trace", []),
                   metrics=a.get("metrics", {}), fallback=a.get("fallbackReason"), ticket=bool(a.get("ticket")),
                   choices=[x.get("choice") for x in a.get("actions", []) if x.get("choice")])


def safe_cell(value):
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def run(chosen, fingerprint, label):
    options = dict(base_url=ORIGIN, headers={"Origin": ORIGIN}, trust_env=False, timeout=30)
    with httpx.Client(**options) as client:
        health = client.get("/health").raise_for_status().json()
        require(health.get("collection") == "au_bank_rag_v3" and health.get("qdrant_available"), "V2 unavailable")
    out = EVAL / (datetime.now(timezone.utc).strftime("review_%Y%m%dT%H%M%SZ") + ".csv")
    print(out)
    columns = ("case_id turn batch language page message action required forbidden urls risk family "
               "session turn_id answer kind language_match citations citation_excerpts all_urls_cited latency_ms elapsed_ms "
               "cache snapshot trace metrics fallback ticket choices error verdict first_failure notes "
               "configuration workbook_sha256").split()
    with out.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for cid, turns in chosen:
            with httpx.Client(**options) as client:
                replies = replay(client, turns)
                error = ""
                for t in turns:
                    row = dict(t, case_id=cid, configuration=label, workbook_sha256=fingerprint)
                    del row["ready"]
                    if not error:
                        try:
                            row.update(next(replies))
                        except (httpx.HTTPError, ValueError, TimeoutError, KeyError, TypeError) as exc:
                            error = str(exc) or type(exc).__name__
                    row.update(error=error, verdict="Error" if error else "Pending")
                    writer.writerow({k: safe_cell(v) for k, v in row.items()})
                    f.flush()
                    print(cid, t["turn"], error or "review needed")
                    if error:
                        error = "Skipped after earlier error"


def report(path, export=False):
    with path.open(encoding="utf-8-sig", newline="") as f:
        records = list(csv.DictReader(f))
    require(records, "No results")
    groups = defaultdict(list)
    for r in records:
        verdict = "error" if r["error"] else r["verdict"].strip().lower()
        require(verdict in {"pending", "pass", "fail", "error"}, "Use Pass, Fail or Pending")
        groups[r["case_id"]].append(verdict)
    totals = Counter(next(v for v in ("error", "fail", "pending", "pass") if v in votes) for votes in groups.values())
    print("Conversations:", len(groups), dict(totals))
    if not totals["pending"]:
        print(f"Task success including errors: {totals['pass']/len(groups):.1%}")
    for field in ("language_match", "all_urls_cited", "cache"):
        flags = [r[field].lower() for r in records if r[field]]
        print(field, flags.count("true"), "/", len(flags))
    times = sorted(float(r["latency_ms"]) for r in records if r["latency_ms"])
    if times:
        print("Server latency ms (nearest rank)", {p: percentile(times, p) for p in (50,95)})
    print("Reviewed failure stages", dict(Counter(r["first_failure"] for r in records if r["first_failure"])))


    if export:
        from metrics import track
        versions = {r["workbook_sha256"] for r in records}
        require(len(versions) == 1, "Do not mix workbook versions")
        items = []
        for r in records:
            values = {"technical_error": int(bool(r["error"]))}
            if not r["error"]:
                values["latency_ms"] = float(r["latency_ms"])
                for field in ("language_match", "all_urls_cited", "cache", "ticket"):
                    if r[field]:
                        values[field] = int(r[field].lower() == "true")
                if r["verdict"].lower() in ("pass", "fail"):
                    values["turn_pass"] = int(r["verdict"].lower() == "pass")
            items.append(({"id": r["case_id"] + "-" + r["turn"]}, values))
        track("au-v2-chat", datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"), versions.pop(), items)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="check", choices=["check", "audit", "ingestion", "run", "report", "judge", "dense", "bm25", "rrf", "rerank", "rewrite", "combined", "selective", "context", "generation", "live", "live-report"])
    parser.add_argument("--batch", choices=["Pilot", "Main", "Website"], default=None)
    parser.add_argument("--limit", type=int, default=None, help="Maximum retrieval cases (default all), live cases or judge calls (default one)")
    parser.add_argument("--case", help="Single case ID within batch")
    parser.add_argument("--label", help="Record revision, model, prompts, index, web and cache settings")
    parser.add_argument("--results", type=Path)
    parser.add_argument("--index", action="store_true", help="Check actual local V3 Qdrant payloads")
    parser.add_argument("--approved-only", action="store_true", help="Exclude draft evidence from ingestion")
    parser.add_argument("--langfuse", action="store_true", help="Export numeric experiment results")
    parser.add_argument("--include-pending", action="store_true", help="Allow generation or live evaluation on pending synthetic questions")
    parser.add_argument("--retry-unavailable", action="store_true", help="Retest safety outages in fresh demo sessions over HTTP/1.1")
    args = parser.parse_args()
    if args.retry_unavailable and args.command != "live":
        parser.error("Use --retry-unavailable only with live")
    if args.include_pending and (args.command not in {"generation", "live", "live-report"} or args.approved_only):
        parser.error("--include-pending requires generation, live or live-report without --approved-only")
    if args.command in {"generation","live","live-report"} and not args.include_pending:
        args.approved_only = True
    if args.command not in {"dense", "bm25", "rrf", "rerank", "rewrite", "combined", "selective", "context", "generation", "live", "live-report"}:
        args.limit = 1 if args.limit is None else args.limit
        args.batch = args.batch or "Pilot"
    if (args.index and args.command != "ingestion") or (args.approved_only and args.command not in {"dense", "bm25", "rrf", "rerank", "rewrite", "combined", "selective", "context", "generation", "live", "live-report", "ingestion"}):
        parser.error("Use --index with ingestion and --approved-only with ingestion, dense, bm25, rrf, rerank, rewrite, combined, selective, context or generation")
    if args.langfuse and args.command not in {"ingestion", "report", "dense", "bm25", "rrf", "rerank", "rewrite", "combined", "context", "generation"}:
        parser.error("Use --langfuse with ingestion, dense, bm25, rrf, rerank, rewrite, combined, context, generation or report")
    if args.command == "report":
        require(args.results, "Supply --results path.csv")
        return report(args.results, args.langfuse)
    fingerprint = hashlib.sha256(BOOK.read_bytes()).hexdigest()
    groups, evidence = dataset(BOOK)
    require(fingerprint == hashlib.sha256(BOOK.read_bytes()).hexdigest(), "Workbook changed. Retry.")
    print("Saved workbook", fingerprint[:12], "|", sum(map(len, groups.values())), "turns |", len(evidence), "evidence rows")
    for batch in ("Pilot", "Main", "Website"):
        subset = [ts for ts in groups.values() if ts[0]["batch"] == batch]
        print(batch, len(subset), "cases,", sum(all(t["ready"] for t in ts) for ts in subset), "ready")
    if args.command in {"live", "live-report"}:
        from live import evaluate_live
        return evaluate_live(BOOK, groups, evidence, fingerprint, args, replay, ORIGIN, API)
    if args.command in {"dense", "bm25", "rrf", "rerank", "rewrite", "combined", "selective", "context", "generation"}:
        from retrieval import evaluate
        return evaluate(BOOK, groups, evidence, fingerprint, args)
    if args.command == "judge":
        from judge import evaluate
        with ZipFile(BOOK) as book:
            website = list(rows(book, "Website"))
        require(fingerprint == hashlib.sha256(BOOK.read_bytes()).hexdigest(), "Workbook changed. Retry.")
        return evaluate(args, groups, evidence, website, fingerprint)
    if args.command == "ingestion":
        from ingestion import audit as ingestion_audit
        return ingestion_audit(BOOK, groups, evidence, rows, fingerprint, args)
    if args.command == "audit":
        audit(evidence)
    if args.command == "run":
        chosen = sorted((cid, ts) for cid, ts in groups.items() if ts[0]["batch"] == args.batch
                        and (not args.case or args.case == cid) and all(t["ready"] for t in ts))
        require(chosen, "No fully approved matching conversations. Nothing sent.")
        require(args.limit > 0 and args.label, "Use a positive --limit and a --label")
        run(chosen[:args.limit], fingerprint, args.label)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, OSError, httpx.HTTPError) as exc:
        raise SystemExit(f"Evaluation stopped: {exc}") from exc
