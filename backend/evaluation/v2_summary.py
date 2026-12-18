"""Summarize an offline replay. Available ranks are constrained by the stage budget."""
import argparse
import json
import math
import statistics
from pathlib import Path


def summary(rows):
    eligible=[r for r in rows if r["case"]["eligible"]]
    lines=["# AU Sahayak V2 | Offline evidence replay", "",
           "The target is a labeled child. Prompt hits require the reference URL and a matching evidence pattern. "
           "Wrong first counts a different first source URL, even if an alternative might be valid. "
           "A missing first passage counts separately. None of these measures grades a new model answer.",
           "", "## Retrieval by language", "",
           "Ordinary RRF is the no-rerank control. Weighted fusion uses two parts BM25 to one part dense. "
           "Only the first 12 children can enter hydration. The top 20 are diagnostic. MiniLM only sees 12. "
           "The ablation runs without named-page or schedule supplements. The graph tables include them. "
           "Dual mode adds Latin-script inputs only. Hindi retains its English rewrite.",
           "", "|Query|Language|Method|N|@1|@5|@12|@20|Prompt|Wrong first|Empty|",
           "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for mode,label in zip("01",["Rewrite","Dual"]):
        for lang in ("all","en","hi","hinglish"):
            for method in ("dense","bm25","rrf","weighted","minilm"):
                subset=[r[mode]["ablation"][method] for r in eligible if lang=="all" or r["case"]["language"]==lang]
                if not subset:
                    continue
                vals=[sum((x["rank"] or 999)<=k for x in subset) for k in (1,5,12,20)]
                if method=="minilm":
                    vals[-1]="—"
                vals.extend([sum(bool(x["offsets"]) for x in subset),sum(x["wrong_top"] for x in subset),
                             sum(x["empty"] for x in subset)])
                lines.append("|"+"|".join(map(str,[label,lang,method,len(subset),*vals]))+"|")
    lines.extend(["","## Graph replay", "",
                  "Each cell shows baseline / rewrite / dual. Y means yes, N means no, and ? means ungraded. "
                  "Found and Text are frozen inventory labels. Search is an exact child in either lane at 20. "
                  "Prompt uses the URL and passage pattern. Valid means a response passed with recorded claims "
                  "and a recorded reviewer response. A reduced claim set needs independent review and is withheld. "
                  "EvidenceGap includes explicit conflict and missing evidence. The judge column carries historical grades only.",
                  "", "|Case|Found|Text|Search|Prompt|Valid|Judge|EvidenceGap|","|---|---|---|---|---|---|---|---|"])
    def flag(value):
        return "Y" if value else "N"
    for i,r in enumerate(rows,1):
        c=r["case"]
        gs=[r[j]["graph"] for j in "01"]
        def trio(base,values):
            return "/".join(map(flag,[base,*values]))
        before=c.get("baseline_search",c["eligible"] and c["id"]!="C011")
        search=[any(r[j]["ablation"][k]["rank"] for k in ("dense","bm25")) for j in "01"]
        cells=[f"Q{i} {c['id']}",flag(c["found"]),flag(c["eligible"]),
               trio(before,search) if c["eligible"] else "—",
               trio(c.get("baseline_prompt",before),[g["offsets"] for g in gs]) if c["eligible"] else "—",
               trio(c["review"],[g["answer"] for g in gs]),flag(c["judge"])+"/?/?",
               trio(c.get("baseline_gap",c["id"] in ("W005","W010","W018")),[g["gaps"] for g in gs])]
        lines.append("|"+"|".join(cells)+"|")
    lines += ["","## Latency and coverage", "",
              "Local graph retrieval plus sanitization only, with alternating order. The local model cache is warm. "
              "No provider HTTP requests, token usage, retries or estimated generation cost. "
              "The historical 57 tasks include generation and review and cannot be compared with a fixture replay.", ""]
    for mode,label in zip("01",["Rewrite","Dual"]):
        times=sorted(r[mode]["graph"]["ms"] for r in rows)
        coverage=sum(bool(r[mode]["graph"]["offsets"]) for r in eligible)
        retained=sum(bool(r[mode]["graph"]["answer"]) for r in rows if r["case"]["judge"])
        wrong=sum(bool(g["answer"]) and all(x.split("#")[0]!=r["case"]["url"].split("#")[0]
                   for x in g["citations"]) for r in eligible for g in [r[mode]["graph"]])
        accepted=sum(bool(r[mode]["graph"]["answer"]) for r in eligible)
        lines.append(f"- {label} had p50 {statistics.median(times):.0f} ms and p95 {times[math.ceil(.95*len(times))-1]:.0f} ms. "
                     f"Prompt hits {coverage}/{len(eligible)}. Retained passing drafts {retained}/{sum(r['case']['judge'] for r in rows)}. "
                     f"Accepted eligible responses without a reference citation {wrong}/{accepted}.")
    lines.extend(["","## Sensitive paths", "", "|Case|Mode|RRF|MiniLM|Matching slots|Outcome|",
                  "|---|---|---:|---:|---|---|"])
    for i,r in enumerate(rows,1):
        if r["case"]["id"] not in ("W024","C003","C010","C011","C135"):
            continue
        for mode,label in zip("01",["Rewrite","Dual"]):
            a=r[mode]["ablation"]
            g=r[mode]["graph"]
            slots=sorted(set(x["slot"] for x in g["offsets"]))
            lines.append(f"|Q{i}|{label}|{a['rrf']['rank'] or '—'}|{a['minilm']['rank'] or '—'}|{slots}|"
                         f"{g['gaps'] or 'recorded pass'}|")
    return "\n".join(lines)+"\n"


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("trace",type=Path)
    parser.add_argument("report",type=Path)
    args=parser.parse_args()
    rows=[json.loads(line) for line in args.trace.read_text(encoding="utf8").splitlines()]
    args.report.write_text(summary(rows),encoding="utf8")
