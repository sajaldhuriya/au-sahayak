"""A small, revision-bound lexical index for policy clauses spanning child boundaries."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import re
import sqlite3
from threading import RLock
from app.observability import event, span
from app.retrieval.calibration import terms
from app.retrieval.web_search_tool import is_au_bank_url
from app.schemas import RetrievedChild

_lock = RLock()
_GENERIC = set("account accounts finance banking bank service services indian india small limited online charges fees payment product customer customers details information eligibility terms conditions applicable apply check use using get new one first form".split())

@lru_cache(maxsize=1)
def _index(path, revision):
    db=sqlite3.connect(":memory:",check_same_thread=False)
    db.execute("CREATE VIRTUAL TABLE pages USING fts5(pid UNINDEXED, body, tokenize='porter unicode61')")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as src:
        db.executemany("INSERT INTO pages VALUES(?,?)",
                       src.execute("SELECT parent_id, full_text FROM parent_chunks WHERE length(full_text)>80"))
    db.commit()
    return db

def words(query):
    return {w for w in terms(query) if re.fullmatch("[a-z]{3,32}", w)}

def _stem(items):
    return {w[:-1] if len(w)>4 and w.endswith("s") else w for w in items}

def candidates(path, query):
    # Only indexed English keywords, never raw user FTS syntax.
    tokens=words(query)
    if len(tokens-_GENERIC)<2 or len(tokens)<4 or len(tokens)>32:
        return []
    wal=Path(str(path)+"-wal")
    stamp=(path.stat().st_mtime_ns,wal.stat().st_mtime_ns if wal.exists() else 0)
    expr=" OR ".join('"'+w+'"' for w in sorted(tokens))
    with _lock:
        db=_index(path,stamp)
        rows=db.execute("""SELECT pid,snippet(pages,1,'','',' ',84) FROM pages
                        WHERE pages MATCH ? ORDER BY rank LIMIT 28""",(expr,)).fetchall()
    result=[]
    phrases=set(re.findall(r"\b[a-z]{4,}\s+[a-z]{4,}\b",query.lower()))
    for index,(pid, section) in enumerate(rows):
        shared=_stem(tokens)&_stem(words(section))
        # Demand locality and multiple independent lexical anchors.
        if len(shared)>=3 and len(shared-_GENERIC)>=2:
            text=" ".join(section.lower().split())
            score=len(shared)+len(shared-_GENERIC)+sum(1.5 for p in phrases if p in text)
            result.append((score+3/(1+index),pid))
    return [pid for _,pid in sorted(result,reverse=True)[:2]]

def supplement(searcher,path,query,children,category=None):
    from qdrant_client import models
    try:
        with span("retrieval.lexical"):
            wanted=candidates(path,query)
            ids=[pid for pid in wanted if pid not in {c.parent_id for c in children}]
            if not ids:
                return []
            conditions=[models.FieldCondition(key="parent_id",match=models.MatchAny(any=ids))]
            if category:
                conditions.append(models.FieldCondition(key="category",match=models.MatchValue(value=category)))
            with span("tool.qdrant_lexical",count=len(ids)):
                points,_=searcher.client.scroll(collection_name=searcher.collection_name,
                    scroll_filter=models.Filter(must=conditions),limit=64,with_vectors=False,with_payload=True)
            selected={}
            scope=_stem(words(query))
            for point in points:
                item=point.payload or {}
                pid=item.get("parent_id")
                if pid not in ids or not is_au_bank_url(item.get("url","")):
                    continue
                overlap=_stem(words(item.get("text","")))&scope
                if len(overlap)<3 or len(overlap-_GENERIC)<2:
                    continue
                score=len(overlap)+len(overlap-_GENERIC)
                if pid not in selected or score>selected[pid][0]:
                    # Retain real point IDs and apply the ordinary cross-encoder and evidence gates.
                    fields={k:item[k] for k in ("parent_id","record_id","chunk_index","url","base_url",
                                                 "category","sub_topic","title","text","documents") if k in item}
                    selected[pid]=(score,RetrievedChild(point_id=str(point.id),**fields))
            event("lexical.hits",count=len(selected))
            return [selected[pid][1] for pid in ids if pid in selected]
    except Exception as exc:
        event("lexical","unavailable",error=type(exc).__name__)
        return []
