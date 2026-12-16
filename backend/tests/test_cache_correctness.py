"""Check cache safety even when two different inputs have identical embeddings."""
import json
from array import array
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.api import chat_routes as api
from app.cache.semantic_cache import SemanticCache
from app.config import settings
from app.graph.workflow import AUSahayakWorkflow
from app.guardrails import validate_user_input
from app.schemas import RetrievalResponse


class CollidingModel:
    def embed(self, texts):
        return (array("f", [1, 0]) for _ in texts)


@pytest.fixture
def cache(tmp_path):
    return SemanticCache(tmp_path / "cache.db", dense_model=CollidingModel())


@pytest.mark.parametrize("before,after", [
    ("with PIN", "without PIN"), ("with consent", "without consent"),
    ("3 joint holders", "4 joint holders"), ("5%", "5.5%"),
    ("₹500", "$500"), ("₹500", "₹5000"), ("above 18", "below 18"),
    ("from A to B", "from B to A"), ("at least two", "at most two"),
    ("online", "offline"), ("valid ID", "expired ID"),
    ("Alpha savings", "Beta savings"), ("card", "card renewal"),
    ("free", "not free"), ("account open", "account close"),
    ("PIN ke saath", "PIN ke bina"), ("कार्ड के साथ", "कार्ड के बिना"),
    ("तीन धारक", "चार धारक"), ("१८ साल", "१६ साल"),
    ("per day", "per month"), ("<=10", "<10"), ("A+", "A"),
    ("approved", "approved and rejected"), ("merchant", "friend"),
])
def test_content_changes_never_reuse_even_at_similarity_one(cache, before, after):
    cache.store("How do I check " + before + "?", "old", [])
    assert cache.lookup("How can I check " + after + "?") is None
    assert cache.stats()["total_cache_hits"] == 1  # initial store only


@pytest.mark.parametrize("a,b", [
    ("How do I open a savings account?", "How can I open a savings account?"),
    ("How to renew a card?", "Please, how can I renew a card?"),
    ("What is a debit card?", "What's a debit card?"),
    ("What documents do I need for KYC?", "Which documents are required for KYC?"),
    ("कृपया खाता कैसे खोलें?", "खाता कैसे खोलें"),
    ("ACCOUNT   TYPES?", "account types?"),
])
def test_equivalent_phrasing(cache, a, b):
    cache.store(a, "answer", [])
    assert cache.lookup(b).answer == "answer"


def test_best_eligible_candidate_not_first_embedding_collision(cache):
    cache.store("How do I activate a card?", "activate", [])
    cache.store("How do I deactivate a card?", "deactivate", [])
    assert cache.lookup("How can I activate a card?").answer == "activate"


def test_threshold_still_applies_and_exact_matches_skip_embedding(cache):
    cache.store("How do I open a savings account?", "answer", [])
    cache.dense_model.embed = Mock(return_value=iter([array("f", [0, 1])]))
    assert cache.lookup("How do I open a savings account?").answer == "answer"
    assert cache.lookup("How do I close a savings account?") is None
    cache.dense_model.embed.assert_not_called()
    assert cache.lookup("How can I open a savings account?") is None


@pytest.mark.parametrize("old,new", [
    ("Can I withdraw money using a debit card with a PIN?",
     "Can I withdraw money using a debit card without a PIN?"),
    ("Does the account closure form need extra paperwork for 3 holders?",
     "Does the account closure form need extra paperwork for 4 holders?"),
])
def test_wrong_warm_answer_falls_through_to_retriever(cache, monkeypatch, old, new):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    rev = cache.revision()
    scope = json.dumps([api.POLICY_VERSION, rev, "en", "home", ""], separators=(",", ":"))
    cache.store(old, "WRONG ANSWER", [{"title": "Fixture", "url": "https://www.au.bank.in/"}],
                scope=scope, revision=rev)
    assert cache.lookup(old, scope=scope, revision=rev)
    retriever, web = Mock(), Mock()
    retriever.retrieve.return_value = RetrievalResponse(query=new, results=[])
    web.search.return_value = []
    flow = AUSahayakWorkflow(retriever, web, object())
    runtime = SimpleNamespace(workflow=flow, semantic_cache=cache, sessions=Mock(), telemetry=Mock())
    session = dict(id="s_test", language="en", page_key="home", diagnostic_turns=0,
                   history="[]", diagnostic_notes="[]")
    turn = SimpleNamespace(session=session, previous_question=None, support_choice=None,
                           turn=dict(id="t_test", question=new))
    api.process_and_save(runtime, turn, validate_user_input(new), None, None)
    result = json.loads(runtime.sessions.finish.call_args.args[2])["answer"]
    assert result["trace"][1]["outcome"] == "miss"
    assert not result["cacheHit"] and "WRONG ANSWER" not in result["text"]
    retriever.retrieve.assert_called_once()
