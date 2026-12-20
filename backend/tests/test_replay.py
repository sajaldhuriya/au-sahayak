"""Use AU_REPLAY_TRACE to check the immutable first-turn regression results."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import pytest
from app.retrieval.calibration import disputed_rates


def test_replay():
    path=os.getenv("AU_REPLAY_TRACE")
    if not path:
        pytest.skip("set AU_REPLAY_TRACE to the paired V2 JSONL")
    rows=[json.loads(line) for line in Path(path).read_text(encoding="utf8").splitlines()]
    assert len(rows)==20 and sum(r["case"]["judge"] for r in rows)==13
    for r in rows:
        g=r["0"]["graph"]
        assert len(g["parents"])<=6
        if r["case"]["judge"]:
            assert g["answer"] and g["offsets"],r["case"]["id"]
        if r["case"]["eligible"]:
            assert g["offsets"]
        if r["case"]["id"] in ("W014","C009"):
            assert g["gaps"] and not g["repair"]
    for mode in "01":
        g=rows[17][mode]["graph"]
        assert not g["answer"] and g["gaps"]==["conflict"]
        assert g["parents"][0].startswith("a84a1047")
        assert g["parents"][1].startswith("5763d23a")
        slots=json.loads(g["writer_input"][1][1])["sources"]
        sources=[(SimpleNamespace(title=s["title"],url=url),s["text"]) for s,url in zip(slots,
                 ["https://www.au.bank.in/loan",rows[17]["case"]["url"]]+["https://www.au.bank.in"]*4)]
        assert disputed_rates(sources,rows[17]["case"]["rewrite"])=={(2,1)}
    assert any(p[1].startswith("5763d23a") for p in rows[17]["raw"]["bm25"][:6])
    assert rows[8]["0"]["graph"]["offsets"][-1]["slot"]==6


def test_current_graph_on_saved_passages():
    """Recheck final deterministic code without issuing model or vector calls."""
    import sqlite3
    from contextlib import closing
    from app.graph.nodes import GraphNodes, VerificationBudget, CitationItem
    from app.config import settings
    path=os.getenv("AU_REPLAY_TRACE")
    if not path:
        pytest.skip("requires AU_REPLAY_TRACE")
    rows=[json.loads(line) for line in Path(path).read_text(encoding="utf8").splitlines()]
    g=GraphNodes.__new__(GraphNodes)
    g._evidence_writer=g._claim_reviewer=object()
    g._last_provider=SimpleNamespace(get=lambda:"recorded")
    g._backup={}
    # Historical V2 recordings reference the original V2 parent IDs.
    replay_db = Path(os.getenv("AU_REPLAY_PARENT_DB") or settings.PARENT_DB_PATH)
    with closing(sqlite3.connect(replay_db.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        for row in rows:
            case=row["case"]
            graph=row["0"]["graph"]
            def call(role,_,messages):
                if role=="grounded":
                    return dict(claims=graph["claims"],unresolved_conflict=False)
                return case["review"] or dict(verdict="missing_evidence",supported_ids=[],resolutions=[])
            g._call=call
            inputs=json.loads(graph["writer_input"][1][1])
            state=SimpleNamespace(language=case["language"],sanitized_query=case["question"],
                                  search_query=case["rewrite"],prior_query="",pending_requests=[])
            sources=[]
            for pid,slot in zip(graph["parents"],inputs["sources"],strict=True):
                url,=db.execute("select url from parent_chunks where parent_id=?",(pid,)).fetchone()
                sources.append((CitationItem(url=url,title=slot["title"],sub_topic="",is_page_match=False),
                                slot["text"]))
            gaps=[]
            budget=VerificationBudget(as_of="2026-12-18")
            result=g.draft_grounded(state,sources,gaps=gaps,recovery=budget)
            if case["id"] in {"W015", "C001"}:
                # These older recordings recite thresholds without a direct answer.
                assert not result and gaps == ["missing_evidence"]
                assert budget.repaired
                continue
            assert (result and result["answer"])==graph["answer"],case["id"]
            assert gaps==graph["gaps"],case["id"]
