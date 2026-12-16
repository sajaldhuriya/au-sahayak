"""Exercise the actual pipeline against isolated SQLite databases."""
import json
from array import array
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.api import chat_routes as chat
from app.cache.semantic_cache import SemanticCache
from app.config import settings
from app.graph.trace import TraceStep
from app.guardrails import validate_user_input
from app.ingestion import pipeline


class Dense:
    def embed(self, texts):
        return (array("f", [1, 0]) for _ in texts)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    source = tmp_path / "articles.json"
    source.write_text(json.dumps([dict(record_id="r", url="https://www.au.bank.in/example",
                                       title="Example", content_markdown="Example article body. " * 20)]))
    monkeypatch.setattr(settings, "RAW_JSON_PATH", source)
    monkeypatch.setattr(settings, "CACHE_DB_PATH", tmp_path / "answers.db")
    detector = pipeline.DeltaDetector(tmp_path / "state.db")
    chunker = pipeline.StructureChunker(tmp_path / "parents.db")
    store = Mock()
    store.client.collection_exists.return_value = True
    store.upsert_chunks.return_value = 1
    store.delete_points.return_value = 0
    model = Mock(dense_dim=2)
    model.embed_chunks.return_value = []
    monkeypatch.setattr(pipeline, "DeltaDetector", lambda: detector)
    monkeypatch.setattr(pipeline, "StructureChunker", lambda: chunker)
    monkeypatch.setattr(pipeline, "HybridEmbedder", lambda: model)
    monkeypatch.setattr(pipeline, "QdrantSync", lambda: store)
    cache = SemanticCache(dense_model=Dense())
    cache.store("question", "old", [])
    return cache, detector, model, store


def test_cli_refresh_noop_and_full_rebuild(isolated, monkeypatch):
    cache, _, _, _ = isolated
    old = cache.revision()
    monkeypatch.setattr("sys.argv", ["ingest"])
    pipeline.main()
    assert cache.revision() != old and not cache.lookup("question")
    cache.store("question", "late", [], revision=old)
    assert not cache.lookup("question")
    current = cache.revision()
    cache.store("question", "new", [], revision=current)
    pipeline.main()
    assert cache.revision() == current and cache.lookup("question").answer == "new"
    monkeypatch.setattr("sys.argv", ["ingest", "--full-rebuild"])
    pipeline.main()
    assert cache.revision() != current and not cache.lookup("question")


def test_embedding_failure_preserves_cache(isolated):
    cache, _, model, store = isolated
    before = cache.revision()
    model.embed_chunks.side_effect = RuntimeError("embedding")
    with pytest.raises(RuntimeError, match="embedding"):
        pipeline.run_ingestion_pipeline()
    store.ensure_collection.assert_not_called()
    assert cache.revision() == before and cache.lookup("question").answer == "old"


def test_commit_failure_fences_other_workers_until_retry(isolated, monkeypatch):
    cache, detector, _, _ = isolated
    other = SemanticCache(cache.db_path, Dense())
    old = other.revision()
    with monkeypatch.context() as fail:
        fail.setattr(detector, "mark_committed", Mock(side_effect=RuntimeError("commit")))
        with pytest.raises(RuntimeError, match="commit"):
            pipeline.run_ingestion_pipeline()
    pending = other.revision()
    assert pending.startswith("pending-") and not other.lookup("question")
    other.clear()
    assert cache.revision() == pending
    other.store("question", "unsafe", [])
    assert cache.stats()["cached_entries"] == 0
    pipeline.run_ingestion_pipeline()
    for rev in (old, pending):
        other.store("question", "stale", [], revision=rev)
    assert not cache.lookup("question")
    cache.store("question", "new", [])
    assert other.lookup("question").answer == "new"


def test_committed_refresh_recovers_on_noop(isolated, monkeypatch):
    cache, _, _, store = isolated
    with monkeypatch.context() as fail:
        fail.setattr(SemanticCache, "finish_refresh", Mock(side_effect=RuntimeError("interrupted")))
        with pytest.raises(RuntimeError, match="interrupted"):
            pipeline.run_ingestion_pipeline()
    assert cache.revision().startswith("pending-")
    assert pipeline.run_ingestion_pipeline().processed_records == 0
    store.upsert_chunks.assert_called_once()
    assert not cache.revision().startswith("pending-")
    assert not cache.lookup("question")


def test_older_refresh_cannot_unlock_newer_one(isolated):
    cache, *_ = isolated
    first = cache.begin_refresh(cache.db_path)
    second = cache.begin_refresh(cache.db_path)
    cache.finish_refresh(cache.db_path, first)
    assert cache.revision() == second
    cache.finish_refresh(cache.db_path, second)
    assert not cache.revision().startswith("pending-")


def test_noop_cannot_release_uncommitted_rebuild(isolated):
    cache, *_ = isolated
    pipeline.run_ingestion_pipeline()
    token = cache.begin_refresh(cache.db_path)
    with pytest.raises(RuntimeError, match="Incomplete index"):
        pipeline.run_ingestion_pipeline()
    assert cache.revision() == token
    pipeline.run_ingestion_pipeline(full_rebuild=True)
    assert cache.pending_refresh(cache.db_path) is None


def test_inflight_store_does_not_restore_stale_answer(isolated):
    cache, *_ = isolated
    def embed(_):
        token = cache.begin_refresh(cache.db_path)
        cache.finish_refresh(cache.db_path, token)
        return iter([array("f", [1, 0])])
    cache.dense_model.embed = embed
    cache.store("question", "stale", [])
    assert not cache.lookup("question")


def test_changed_revision_during_classification_retrieves_again(isolated):
    cache, *_ = isolated
    q = "What is a savings account?"
    rev = cache.revision()
    scope = json.dumps([chat.POLICY_VERSION, rev, "en", "home", ""], separators=(",", ":"))
    cache.store(q, "obsolete", [{"title": "Fixture", "url": "https://www.au.bank.in/"}],
                scope=scope, revision=rev)
    def invoke(state):
        if state.cached_answer:
            token = cache.begin_refresh(cache.db_path)
            cache.finish_refresh(cache.db_path, token)
            stage, answer = "use_cached_answer", state.cached_answer
        else:
            stage, answer = "grounded_answer", "fresh"
        return state.model_copy(update={"answer": answer,
            "trace": [*state.trace, TraceStep(stage=stage, elapsedMs=1)]})
    workflow = Mock()
    workflow.invoke.side_effect = invoke
    runtime = SimpleNamespace(workflow=workflow, semantic_cache=cache, sessions=Mock(), telemetry=Mock())
    session = dict(id="s_test", language="en", page_key="home", diagnostic_turns=0,
                   history="[]", diagnostic_notes="[]")
    turn = SimpleNamespace(session=session, previous_question=None, support_choice=None,
                           turn=dict(id="t_test", question=q))
    chat.process_and_save(runtime, turn, validate_user_input(q), None, None)
    answer = json.loads(runtime.sessions.finish.call_args.args[2])["answer"]
    assert workflow.invoke.call_count == 2
    assert answer["text"] == "fresh" and not answer["cacheHit"]
    assert answer["snapshotId"] == "index-" + cache.revision()
