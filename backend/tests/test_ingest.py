from pathlib import Path
import pymupdf
import pytest
from app.ingestion.pdf_extractor import reading_order, edition
from app.guardrails.grounding import Claim, check_claims
from app.guardrails.output_validator import validate_output_answer


def test_pdf():
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        check_pdf(Path(folder))


def check_pdf(tmp_path):
    path = Path(__file__).resolve().parents[2]/"data/indexes/v2_cpu/build_inputs/snapshots"
    fixture = next(path.glob("db7262f12978791d82*.pdf"), None)
    if not fixture:
        fixture = next((path.parents[1]/"raw/pdf_cache/discovered").glob("db7262f12978791d82*.pdf"), None)
    if not fixture:
        pytest.skip("snapshot not available")
    with pymupdf.open(fixture) as pdf:
        page=pdf[1]
        before=page.get_text(sort=True)
        after, ids=reading_order(page,before)
        (tmp_path/"new.txt").write_text(after,encoding="utf8")
        (tmp_path/"old.txt").write_text(before,encoding="utf8")
        assert ids and "details with anyone" in " ".join(after.split())
        assert after.index("UPI PIN") < after.index("transactions. AU Bank reserves")
        left,right=after.split("---")[-2:]
        splice=left.strip()[-20:]+" "+right.strip()[:20]
        assert check_claims([Claim(text="Test",quote=splice,source_number=1)],{1:after})=="unmatched_quote"


def test_edition():
    a=edition(b"a",["Effective 1 Dec 2026"])
    assert a["effective_dates"]==["2026-12-01"]
    assert a!=edition(b"b",["Effective 1 Dec 2026"])
    assert a!=edition(b"a",["Effective 2 Dec 2026"])


@pytest.mark.parametrize("value",["https://outside.example/path","foo@example.org","9876543210","1800 1200 1200"])
def test_output(value):
    assert value not in validate_output_answer("Contact "+value,[],[])


@pytest.mark.parametrize("asked,bound,inclusive,expected",[
    (4999,5000,True,"Yes"),(5000,5000,True,"Yes"),(6000,5000,True,"No"),
    (15,18,False,"Yes"),(18,18,False,"No")])
def test_threshold_contract(asked,bound,inclusive,expected):
    from app.graph.prompts import WRITER, AUDIT
    from app.guardrails.grounding import SingleRequestAudit
    assert "inclusive and exclusive" in WRITER and "rule-only answers incomplete" in AUDIT
    rule = ("On Android in the first 24 hours the limit is INR 5,000 or 20 transactions."
            if inclusive else "The applicant must be under 18.")
    from evaluation.v2_decisions import grade
    claim = Claim(text=expected+". "+rule, quote=rule, source_number=1)
    assert grade(claim.text,rule,asked,bound,inclusive)=="supported"
    assert grade(rule,rule,asked,bound,inclusive)=="incomplete"
    opposite = "No" if expected=="Yes" else "Yes"
    assert grade(opposite+". "+rule,rule,asked,bound,inclusive)=="unsupported"
    assert grade(expected+". "+rule+" Extra INR 100.",rule,asked,bound,inclusive)=="unsupported"
    assert check_claims([claim],{1:rule})=="accepted"
    assert SingleRequestAudit(verdict="incomplete",supported_ids=[1],resolutions=[]).result(1)=="incomplete"
