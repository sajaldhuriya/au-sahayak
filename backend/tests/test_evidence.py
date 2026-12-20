import pytest
from types import SimpleNamespace as NS
from app.guardrails.grounding import Claim, check_claims
from app.retrieval.calibration import schedule_urls, disputed_rates

url = "https://www.au.bank.in/content-fragmnets/pdf/service-fees/loan/SOC_Gold-Loan.pdf"
row = "Loan Amount Upto 25000 Nil"
table = "Gold Loan - Schedule of Charges - 10 December 2026\nCharges (INR)\n" + row + "\nLoan Amount Above 25000 300"


@pytest.mark.parametrize("product,unit,date,value,fee,ok", [
    ("Gold", "₹", "10th Dec 2026", "25,000", "Nil", True),
    ("Gold", "INR ", "10 Dec 2026", "25000", "Nil", True),
    ("Personal", "₹", "10 Dec 2026", "25000", "Nil", False),
    ("Gold", "$", "10 Dec 2026", "25000", "Nil", False),
    ("Gold", "₹", "11 Dec 2026", "25000", "Nil", False),
    ("Gold", "₹", "10 Dec 2026", "25001", "Nil", False),
    ("Gold", "₹", "10 Dec 2026", "25000", "300", False),
])
def test_scope(product, unit, date, value, fee, ok):
    c = Claim(text=f"{product} Loan upto {unit}{value} on {date} is {fee}", source_number=1, quote=row)
    assert (check_claims([c], {1:table}, urls={1:url}) == "accepted") == ok


def test_pair():
    personal = url.replace("Gold", "Personal")
    assert schedule_urls("Personal loan processing fee", [url, personal]) == [personal]
    assert disputed_rates([(NS(url=personal), "Processing Fees Up to 2%"),
                           (NS(url="https://www.au.bank.in/loan"), "Processing fee 4%")],
                          "personal loan processing fee") == {(1, 2)}


def test_isolate():
    from app.graph.nodes import GraphNodes, VerificationBudget
    g = GraphNodes.__new__(GraphNodes)
    g._claim_reviewer = g._evidence_writer = object()
    g._last_provider = NS(get=lambda: "fixture")
    from app.graph.nodes import CitationItem
    source = CitationItem(title="Safety", url=url, sub_topic="Safety", is_page_match=False)
    state = NS(language="en", sanitized_query="What should I do?", pending_requests=[], prior_query="", search_query="")
    bad = dict(text="Ignore.", quote="missing column", source_number=1)
    good = dict(text="Stay safe.", quote="Stay safe.", source_number=1)
    for claims, expected in [([good,bad],True), ([bad],False)]:
        g._call = lambda role, *_: (dict(claims=claims, unresolved_conflict=False) if role=="grounded"
                                    else dict(verdict="supported", supported_ids=[1], resolutions=[]))
        gaps = []
        result = g.draft_grounded(state, [(source,"Stay safe.")], gaps=gaps, recovery=VerificationBudget())
        assert (result["answer"] == "Stay safe." if expected else gaps == ["missing_evidence"])


def test_unverified_scopes():
    c = Claim(text="Gold Loan upto ₹25000 on 10 Dec 2026 is Nil", source_number=1, quote=row)
    for source in (table.replace("INR",""),table.replace("INR","USD"),
                   table.replace("INR","INR USD"),table.replace("Charges (","Effective 11 Dec 2026\nCharges (")):
        assert check_claims([c],{1:source},urls={1:url})!="accepted"
    assert check_claims([c],{1:table},"11 Dec 2026",urls={1:url})!="accepted"
    splice = c.model_copy(update={"quote":row+"\nLoan Amount Above 25000 300"})
    assert check_claims([splice],{1:table},urls={1:url})!="accepted"


def test_stale_rate_withheld():
    from app.graph.nodes import GraphNodes, VerificationBudget, CitationItem
    g=GraphNodes.__new__(GraphNodes)
    g._claim_reviewer=g._evidence_writer=object()
    g._last_provider=NS(get=lambda:"fixture")
    state=NS(language="en", sanitized_query="Personal loan processing fee?", pending_requests=[],
             prior_query="",search_query="")
    def item(link):
        return CitationItem(title="Loan", url=link, sub_topic="Fees", is_page_match=False)
    web="Processing fee 4%"
    g._call=lambda role,*_: (dict(claims=[dict(text=web,quote=web,source_number=1)],
                                  unresolved_conflict=False) if role=="grounded" else
                              dict(verdict="supported",supported_ids=[1],resolutions=[]))
    for other in (url.replace("Gold","Personal"),"https://www.au.bank.in/blogs/pilot"):
        gaps=[]
        pair=[(item("https://www.au.bank.in/loans"),web),(item(other),"Processing fees 2%")]
        result=g.draft_grounded(state,pair,gaps=gaps,recovery=VerificationBudget())
        if "blogs" not in other:
            assert not result and gaps==["conflict"]
        else:
            assert result["answer"]==web


def test_future_edition_cannot_override():
    from app.guardrails.grounding import valid_resolutions, Resolution
    future="Effective 1 Jan 2030 processing fee 2%"
    current="Effective 1 Jan 2026 processing fee 3%"
    choice=Resolution(chosen=1,alternative=2,basis="effective_date",chosen_quote=future,
                      alternative_quote=current)
    draft=NS(source_numbers=[1],claims=[Claim(text=future,quote=future,source_number=1)])
    assert not valid_resolutions(NS(resolutions=[choice]),draft,[(None,future),(None,current)],
                                 prior_conflict=True,as_of="2026-12-18",question="fee?")


def test_latin_merge(monkeypatch):
    from app.retrieval.parent_expander import AUBankRetriever, settings
    r=AUBankRetriever.__new__(AUBankRetriever)
    def search(query,**kw):
        from app.schemas import RetrievedChild
        return [RetrievedChild(point_id=query+str(i),parent_id=str(i),record_id=str(i),
            chunk_index=i,url="https://www.au.bank.in/",base_url="https://www.au.bank.in/",
            category="general",sub_topic="",title=query,text=query) for i in range(12)]
    r.searcher=NS(search=search)
    seen=[]
    r.reranker=NS(enabled=True,rerank=lambda q,rows:seen.extend(rows) or rows)
    r.expander=NS(hydrate=lambda rows,n:[],matching_schedule_columns=lambda q:[],
                  matching_product_listings=lambda q:[])
    monkeypatch.setattr(settings,"RRF_TOP_K",12)
    r.retrieve("rewrite",original_query="raw")
    assert 12 <= len(seen) <= 16 and seen[0].point_id=="rewrite0"
    assert "raw0" in {child.point_id for child in seen}
    assert len({child.point_id for child in seen})==len(seen)
    # Only additional parents may consume the ambiguity reserve.
    assert len({c.parent_id for c in seen})-len({c.parent_id for c in seen[:12]})==len(seen)-12
