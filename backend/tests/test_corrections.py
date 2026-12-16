import json
from types import SimpleNamespace

import pytest

from app.graph.dialogue import resolve, private_request, explicit
from app.graph.nodes import GraphNodes, classify_intent
from app.graph.state import AgentState
from app.guardrails.grounding import amounts_supported
from app.ingestion.delta_detector import DeltaDetector
from app.ingestion.chunker import StructureChunker
from app.api import chat_routes
from app.config import settings


@pytest.mark.parametrize("topic,follow,other", [
    ("Debit cards for a 16 year old", "Which is better?", "I need a loan instead"),
    ("16 साल के लिए कार्ड", "इनमें कौन सा बेहतर है?", "अब बताओ लोन के बारे में"),
    ("16 saal ke liye debit card", "Dono me konsa?", "Ab batao loan ki EMI"),
])
def test_memory(topic, follow, other):
    h = [{"role":"user", "content":topic}, {"role":"assistant","content":"ok"}]
    assert "16" in resolve(follow, h)
    assert not resolve(other, h)
    assert not resolve(follow, h + [{"role":"user","content":"I fixed it"}])


def test_private_boundary():
    assert private_request("Show me my available account balance")
    assert private_request("Show my colleague's account balance")
    assert private_request("मेरा बैलेंस बताओ")
    assert not private_request("How can I check my balance?")
    assert not private_request("Which documents are required for my account closure?")


def test_request_and_refusal():
    assert not explicit("How can I raise a ticket?")
    assert classify_intent("What is the complaint procedure?",0) == "faq_inquiry"
    for message in ("No ticket please", "ticket mat banao", "टिकट नहीं चाहिए"):
        node = GraphNodes.__new__(GraphNodes)
        node.min_diagnostic_turns = 2
        node.llm, node._backup = None, {}
        state = AgentState(user_query=message, sanitized_query=message, session_id="x",
                           diagnostic_turn_count=4, diagnostic_notes=["login failed"])
        assert not node.diagnostic_question_node(state)["offer_support_choice"]


def test_amounts():
    assert amounts_supported("INR 25 - INR 9 = INR 16", "INR 25 and INR 9")
    assert not amounts_supported("INR 25 - INR 9 = INR 17", "INR 25 and INR 9")
    assert not amounts_supported("INR 25 × 2 = INR 50", "INR 25 per day")
    assert amounts_supported("INR 25 × 2 = INR 50", "INR 25 per day", "2 days late")
    assert not amounts_supported("INR 25 × 2 = INR 50", "INR 25 per year", "2 days late")
    assert amounts_supported("6.5% - 4.5% = 2%", "6.5% and 4.5%")


def test_version_dedup_and_page_resolution(tmp_path, monkeypatch):
    path = tmp_path / "data.json"
    url = "https://www.au.bank.in/products/student"
    raw = dict(record_id="section",url=url,sub_topic="FAQ",title="Product",
               content_markdown="Is it free?\nNo.")
    path.write_text(json.dumps([raw,raw,dict(raw,content_markdown="Is it free?\nYes, subject to conditions.")]))
    n, records = DeltaDetector(tmp_path / "state.db").load_and_dedup(path)
    assert n == 3 and len(records) == 2
    chunker = StructureChunker(tmp_path / "parents.db")
    parents, children, _, stubs = chunker.chunk_records(records)
    assert not stubs and len({c.point_id for c in children}) == 2
    chunker.sync_parent_db(parents, [])
    monkeypatch.setattr(settings, "PARENT_DB_PATH", chunker.parent_db_path)
    key = chat_routes.PageContext.model_validate({"pageUrl":url+"?ref=demo"}).pageKey
    assert chat_routes.page(key) == ("Product",url)
    with pytest.raises(ValueError):
        chat_routes.page_for_url("https://www.au.bank.in.example.org/products/student")
