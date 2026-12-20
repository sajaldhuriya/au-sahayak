from types import SimpleNamespace
from contextlib import closing
import sqlite3
import pytest
from app.graph.source_budget import prepare
from app.guardrails.grounding import Claim, check_claims, numeric_failure
from app.retrieval.lexical import candidates
from app.retrieval.query_plan import plan
from app.retrieval.reranker import CrossEncoderReranker

def test_reranker_length_batches_preserve_identity():
    class Fake:
        def __init__(self):
            self.calls=[]
        def rerank(self,q,docs):
            self.calls.extend(docs)
            return [float(len(d)) for d in docs]
    ranker=CrossEncoderReranker(enabled=False)
    ranker.model=Fake()
    docs=["x"*n for n in (23,1,90,5,10,6,1,8)]
    assert ranker._score("a query",docs)==list(map(len,docs))
    assert len(ranker.model.calls)==len(set(docs))

def test_clause_index_handles_revision_and_queries(tmp_path):
    path=tmp_path/"parent.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE parent_chunks(parent_id TEXT,full_text TEXT)")
        db.execute("INSERT INTO parent_chunks VALUES ('a',?)",
            ("Satellite office appointments are managed locally. A satellite office allows scheduled appointments on weekdays.",))
        db.commit()
    assert candidates(path,"satellite office permits scheduled appointments")==["a"]
    assert candidates(path,"satellite AND (')")==[]
    with closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM parent_chunks")
        db.commit()
    assert candidates(path,"satellite office permits scheduled appointments")==[]

@pytest.mark.parametrize("text,quote,ok",[
    ("Within 24 hours","Within 24 days or 6 hours",False),
    ("Within २४ घंटे","Within 24 hours",True),
    ("Up to INR 900","Less than INR 900",False),
    ("More than ₹500","At least INR 500",False),
    ("At most ₹500","Up to Rs. 500",True),
    ("3 percent","3 days",False),
    ("The charge is 50 USD","The charge is 50 INR",False),
    ("₹1.25 lakh","Rs 1,25,000",True),
    ("10.5%","10.05%",False)])
def test_numeric_conditions(text,quote,ok):
    assert (numeric_failure(text,quote) is None) is ok

def test_scoped_identifier():
    src="### Can I use ZX 081 for transfers? Transfers are available."
    claim=Claim(text="ZX 081 allows transfers.",source_number=1,quote="Transfers are available.")
    assert check_claims([claim],{1:src})=="accepted"
    assert check_claims([claim],{1:src.replace("081","082")})=="identifier_mismatch"
    assert check_claims([claim],{1:src+" Transfers are available."})=="identifier_mismatch"
    assert check_claims([claim.model_copy(update={"text":"ZX 081 allows 12 transfers."})],{1:src})=="amount_mismatch"

def test_context_pruning_keeps_complete_conditions():
    src=SimpleNamespace(url="https://www.au.bank.in/example")
    body="### How does a permit work? "+("example "*360)+"\n### When is delivery free? Delivery is free unless exempt.\n### When does the office close? At noon."
    result=prepare([(src,body)],query="delivery free")
    assert "unless exempt." in result[0][1] and "permit" not in result[0][1]
    assert prepare([(src,body)],query="delivery free",preserve=True)[0][1]==body
    assert prepare([(src,body)],query="delivery free",budget=5,preserve=True)==[]

def test_followup_hygiene():
    assert plan("What documents do I need?", "I want a housing loan").linked
    assert not plan("ATM charges?", "I want a housing loan").linked
    assert not plan("And its fees?", "My email is user@sample.example for a loan").linked
    assert not plan("What about UPI instead?", "I want a housing loan").linked
    assert "monthly" in plan("हर महीने ब्याज का भुगतान").primary.lower()

@pytest.mark.parametrize("q",["account kaise khole","खाता कैसे खोलें","account kaise kholun?"])
def test_open_query(q):
    resolved=plan(q)
    assert resolved.primary=="how to open an account"
    assert resolved.secondary==q

def test_open_scope_and_negation():
    assert "current account" in plan("current account kaise kholen").primary
    assert "not" in plan("account kaise nahi khole").primary

def test_preview_health_preserves_dependency_and_deployment_checks(monkeypatch):
    from app.health import Monitor
    from app.config import settings
    import time
    monitor=object.__new__(Monitor)
    monitor.nodes=SimpleNamespace(_primary_name="primary",_backup_name="other",provider="groq",llm=None,_backup={})
    monitor.checks={"vectors":None}
    monkeypatch.setattr(settings,"AU_LOCAL_EXCERPTS",True)
    monkeypatch.setattr(settings,"AU_ENV","local")
    monitor.last=(time.monotonic(),{"vectors":True},{})
    assert monitor.report()["status"]=="ok"
    monkeypatch.setattr(settings,"AU_ENV","production")
    assert monitor.report()["status"]=="unavailable"
    monkeypatch.setattr(settings,"AU_ENV","local")
    monitor.last=(time.monotonic(),{"vectors":False},{})
    assert monitor.report()["status"]=="unavailable"
