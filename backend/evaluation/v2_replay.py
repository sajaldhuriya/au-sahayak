"""Local V2 replay. No live generator, crawling, indexing or cloud calls."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

os.environ.update(HF_HUB_OFFLINE="1", AU_TRACE_MODE="off")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import settings
from app.graph import prompts, nodes
from app.graph.nodes import GraphNodes, AgentState, VerificationBudget, sanitize_retrieved_parents
from app.retrieval.calibration import select_evidence, disputed_rates
from app.retrieval.parent_expander import AUBankRetriever
from app.schemas import RetrievedChild


def merge(a, b):
    seen = {}
    for pair in zip_longest(a,b):
        for p in pair:
            if p:
                seen.setdefault(p.point_id,p)
    return list(seen.values())


def lanes(h, query):
    dense,sparse = h._encode_query(query)
    k = max(20,settings.RRF_PREFETCH_LIMIT)
    def convert(points):
        return [RetrievedChild(**{**p.payload, "point_id":str(p.id), "rrf_score":p.score}) for p in points]
    d,b = [convert(h.client.query_points(h.collection_name,query=v,using=name,limit=k,
                                        with_payload=True).points)
           for name,v in (("dense",dense),("sparse",sparse))]
    fusion = convert(h._run_rrf_query(dense,sparse,None,settings.RRF_PREFETCH_LIMIT,20))
    scores = {}
    for lane, weight in ((d,1),(b,2)):
        for i, p in enumerate(lane[:settings.RRF_PREFETCH_LIMIT]):
            scores[p.point_id] = scores.get(p.point_id,0)+weight/(2+i)
    weighted = sorted((p.model_copy(update=dict(rrf_score=scores[p.point_id]))
                       for p in merge(d,b) if p.point_id in scores),key=lambda p:-p.rrf_score)
    return dict(dense=d,bm25=b,rrf=fusion,weighted=weighted)


def ranked(rows):
    return [[p.point_id,p.parent_id,p.chunk_index,p.rrf_score,p.rerank_score] for p in rows[:20]]


def rank(case, rows):
    return next((i for i,p in enumerate(rows[:20],1)
                 if f"{p.parent_id[:8]}:{p.chunk_index}" in case["targets"]),None)


def offsets(case, sources):
    return [dict(slot=i,start=m.start(),end=m.end()) for i,(item,t) in enumerate(sources,1)
            if item.url.split("#")[0] == case["url"].split("#")[0]
            for m in re.finditer(case["pattern"].replace(" ",r"\s+"),t,re.I)]


def compare(ret, case, primary, raw):
    results = {}
    for method, items in primary.items():
        hits = merge(items,raw.get(method,[]))[:20]
        variants = {method:hits}
        if method=="rrf":
            variants["minilm"]=ret.reranker.rerank(case["rewrite"],[p.model_copy() for p in hits[:12]])
        for name, lane in variants.items():
            parents = ret.expander.hydrate(lane[:12],6)
            clean = sanitize_retrieved_parents(parents,case["rewrite"])
            selected = select_evidence(case["rewrite"],clean,settings.RETRIEVAL_CONFIDENCE_THRESHOLD)
            sources = GraphNodes.local_evidence(selected)
            results[name]=dict(rank=rank(case,lane),points=ranked(lane),
                               parents=[p.parent_id for p in selected], offsets=offsets(case,sources),
                               wrong_top=bool(sources and sources[0][0].url.split("#")[0]!=case["url"].split("#")[0]),
                               empty=not sources)
    return results


def replay(ret, case, dual):
    settings.DUAL_SEARCH = dual
    g = GraphNodes.__new__(GraphNodes)
    g.retriever = ret
    g.confidence_threshold = settings.RETRIEVAL_CONFIDENCE_THRESHOLD
    g._evidence_writer = g._claim_reviewer = object()
    g._last_provider = SimpleNamespace(get=lambda:"recorded")
    g._backup = {}
    st = AgentState(session_id="offline",user_query=case["question"],sanitized_query=case["question"],
                    search_query=case["rewrite"],classifier="deepseek",intent="faq_inquiry",
                    language=case["language"],subqueries=case["subqueries"])
    start=perf_counter()
    from unittest.mock import patch
    from app.retrieval import parent_expander
    log={}
    def observe(stage, rows):
        if stage in ("hybrid","reranked","raw","rewrite"):
            log.setdefault(stage,[]).append(ranked(rows))
    with patch.object(parent_expander,"ranked",observe):
        st=st.model_copy(update=g.retrieve_and_sanitize_node(st))
    elapsed=round((perf_counter()-start)*1000,2)
    parents=st.retrieved_parents[:6]
    sources=g.local_evidence(parents)
    out=dict(ranks=log,ms=elapsed,parents=[p.parent_id for p in parents],offsets=offsets(case,sources),
             disputes=sorted(disputed_rates(sources,case["rewrite"])),events=[],review=None)
    def call(role, _, messages):
        payload=json.loads(messages[1][1])
        if role=="grounded":
            out["writer_input"]=messages
            claims=[]
            for claim in case["draft"]:
                slots=[x["source_number"] for x in payload["passages"]
                       if " ".join(claim["quote"].split()) in " ".join(x["text"].split())]
                claims.append({**claim,"source_number":slots[0] if slots else claim["source_number"]})
            out["claims"]=claims
            return dict(claims=claims,unresolved_conflict=False)
        if case["review"] and len(payload["claims"])==len(case["draft"]):
            out["review"]="recorded"
            return case["review"]
        out["review"]="fresh_review_required"
        return dict(verdict="missing_evidence",supported_ids=[],resolutions=[])
    g._call=call
    gaps=[]
    budget=VerificationBudget(as_of="2026-12-18")
    def record(stage,outcome="complete",**kwargs):
        out["events"].append([stage,outcome,kwargs])
    with patch.object(nodes,"event",record):
        result=g.draft_grounded(st,sources,gaps=gaps,recovery=budget)
    out.update(gaps=gaps,repair=budget.repaired,answer=result["answer"] if result else None,
               citations=[c.url for c in result["citations"]] if result else [])
    return out


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    parser.add_argument("--cases",type=Path,default=Path(__file__).with_name("v2_cases.json"))
    args=parser.parse_args()
    if settings.QDRANT_URL!="http://127.0.0.1:6337" or settings.QDRANT_COLLECTION!="au_bank_rag_v2":
        raise SystemExit("Local V2 only")
    index=settings.PARENT_DB_PATH.parent
    if index.name!="v2_cpu" or not settings.PARENT_DB_PATH.is_file():
        raise SystemExit("Expected V2 parent store")
    ret=AUBankRetriever()
    h=ret.searcher
    count=h.client.get_collection(h.collection_name).points_count
    if count!=15470 or not ret.reranker.enabled:
        raise SystemExit("Unexpected corpus or missing reranker")
    meta=dict(revision=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
              diff=hashlib.sha256(subprocess.check_output(["git","diff","HEAD","--","backend/app"])).hexdigest(),
              version=prompts.VERSION,fingerprint=(index/"fingerprint.txt").read_text().strip(),
              corpus={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in
                      [settings.PARENT_DB_PATH,index/"build_inputs/checksums.json",args.cases]},
              count=count,collection=h.collection_name,provider="deepseek-flash recorded",failover=None,
              models=[settings.DENSE_MODEL_NAME,settings.SPARSE_MODEL_NAME,settings.RERANKER_MODEL_NAME],
              calls=0,retries=0,tokens=0,cost=0)
    cases=json.loads(args.cases.read_text(encoding="utf8"))
    with args.output.open("x",encoding="utf8") as stream, ThreadPoolExecutor(2) as pool:
        for i,case in enumerate(cases,1):
            raw=case["question"]
            alternate=pool.submit(lanes,h,raw) if all(c.isascii() or not c.isalpha() for c in raw) else None
            primary=lanes(h,case["rewrite"])
            other=alternate.result() if alternate else {}
            row=dict(meta=meta,case=case,raw={k:ranked(v) for k,v in other.items()})
            for dual in ([False,True] if i%2 else [True,False]):
                row[str(int(dual))]=dict(ablation=compare(ret,case,primary,other if dual else {}),
                                         graph=replay(ret,case,dual))
            print(json.dumps(row,ensure_ascii=False),file=stream,flush=True)
            print(i,[(bool(row[j]["graph"]["answer"]),len(row[j]["graph"]["offsets"])) for j in "01"],flush=True)


if __name__=="__main__":
    main()
