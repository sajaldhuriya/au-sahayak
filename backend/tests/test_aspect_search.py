from app.guardrails.context_sanitizer import focused_blocks
from app.retrieval.query_plan import plan, retry_query
from app.retrieval.calibration import supporting_pages
from types import SimpleNamespace


def test_query_preserves_language_and_restrictions():
    p = plan("रविवार को मोबाइल बैंकिंग नहीं चलती है?")
    assert "रविवार" in p.secondary
    assert "sunday" in p.primary and "not" in p.primary
    assert plan(p.primary).primary == p.primary
    assert "repayment modes" in plan("How do I pay my vehicle loan EMI?").primary
    assert "repayment modes" not in plan("When is my loan EMI payment due?").primary


def test_retry_only_when_aspect_missing():
    q = plan("Can I use mobile banking at night?").primary
    assert retry_query(q, [SimpleNamespace(text="General help")])
    assert not retry_query(q, [SimpleNamespace(text="Mobile banking service availability")])
    assert not retry_query("What is an account?", [])


def test_late_rule_and_qualification():
    text = "### Advertising\n" + "Other features. " * 200
    text += "\n### How can I pay?\nRepayment modes for vehicle loans include transfer except on weekends."
    hit = focused_blocks(text, "vehicle loan repayment modes")
    assert "except on weekends" in hit
    assert "Advertising" not in hit
    assert len(hit) <= 1700


def test_scoped_pages_do_not_select_unrelated_campaigns():
    urls = ["https://www.au.bank.in/blogs/banking", "https://www.au.bank.in/faq/mobile-banking"]
    assert not supporting_pages("service availability timings working hours at night", urls)
    assert not supporting_pages("unrelated", urls)


def test_rescue_requires_the_channel_and_an_actual_condition():
    from app.retrieval.calibration import select_evidence
    from app.schemas import HydratedParent
    p = HydratedParent(parent_id="a",record_id="a",score=-2,hybrid_rank=3,
                       url="https://www.au.bank.in/mobile",base_url="https://www.au.bank.in/mobile",
                       title="Mobile banking",sub_topic="Services",category="digital",
                       full_text="Service available during branch hours.",matched_child_text="")
    q = plan("When is WhatsApp banking open on Sunday?").primary
    assert not select_evidence(q,[p],.25)
    p.title="WhatsApp banking"
    p.full_text="Contact WhatsApp banking to change your profile."
    p.hybrid_rank=5
    assert not select_evidence(q,[p],.25)
    p.full_text="WhatsApp banking is available during branch hours."
    assert select_evidence(q,[p],.25)==[p]
    p.score=-9
    assert not select_evidence(q,[p],.25)


def test_second_score_only_applies_to_matching_channels():
    from app.retrieval.reranker import CrossEncoderReranker
    from app.schemas import RetrievedChild
    class Scores:
        def __init__(self):
            self.calls=[]
        def rerank(self, query, docs):
            self.calls.append(docs)
            return [(-3 if len(self.calls)==1 else 2)] * len(docs)
    reranker=CrossEncoderReranker(enabled=False)
    reranker.enabled=True
    reranker.model=Scores()
    def make(i, body):
        return RetrievedChild(point_id=i,parent_id=i,record_id=i,chunk_index=0,url="https://www.au.bank.in/",
                              base_url="https://www.au.bank.in/",category="digital",
                              title="Channels",sub_topic="Cards",text=body)
    right=make("one","WhatsApp temporary block for a debit card")
    wrong=make("two","WhatsApp temporary block for a credit card")
    results=reranker.rerank(plan("Can I freeze a debit card on WhatsApp?").primary,[wrong,right])
    assert reranker.model.calls[-1]==[right.text]
    assert results[0].point_id=="one" and results[1].rerank_score==-3
