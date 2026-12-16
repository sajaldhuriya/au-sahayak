import json
import sqlite3
from array import array

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from app.api import admin_router, chat_router
from app.api.chat_routes import POLICY_VERSION, SessionStore
from app.api.telemetry_routes import TelemetryStore
from app.cache.semantic_cache import SemanticCache
from app.config import settings
from app.graph.workflow import AUSahayakWorkflow
from app.ingestion import pipeline, qdrant_sync
from app.ingestion.chunker import StructureChunker
from app.ingestion.delta_detector import DeltaDetector
from app.ingestion.qdrant_sync import QdrantSync
from app.schemas import EmbeddedChunk
from app.support.clustering import TicketClusterManager
from app.support.known_issues_kb import KnownIssuesKBPromoter
from app.support.models import EscalationPayload


class FixedHybridEmbedder:
    dense_dim = 2

    def embed_chunks(self, chunks, batch_size=16):
        return [
            EmbeddedChunk(
                chunk=chunk,
                dense_vector=[1.0, 0.0],
                sparse_indices=[1],
                sparse_values=[1.0],
            )
            for chunk in chunks
        ]


class FixedDenseModel:
    def embed(self, texts):
        return (array("f", [1.0, 0.0]) for _ in texts)


def test_cache_hits_still_apply_input_guard(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    cache = SemanticCache(tmp_path / "cache.db", dense_model=FixedDenseModel())
    revision = cache.revision()
    scope = json.dumps([POLICY_VERSION, revision, "en", "home", ""], separators=(",", ":"))
    cache.store(
        "What is an AU savings account?", "Test answer", [{"title": "AU Bank", "url": "https://www.au.bank.in/"}],
        scope=scope, revision=revision,
    )
    test_app = FastAPI()
    test_app.include_router(chat_router)
    test_app.state.workflow = AUSahayakWorkflow(retriever=object(), cluster_manager=object())
    test_app.state.semantic_cache = cache
    test_app.state.sessions = SessionStore(tmp_path / "sessions.db")
    test_app.state.telemetry = TelemetryStore(tmp_path / "telemetry.db")

    origin = "http://127.0.0.1:8001"
    monkeypatch.setattr(settings, "CHAT_ALLOWED_ORIGINS", [origin])
    with TestClient(test_app, base_url=origin, headers={"Origin": origin}) as client:
        session = client.post("/v1/chat/sessions", json={"language": "en", "pageContext": {"pageKey": "home"}})
        assert session.status_code == 201, session.text
        csrf = {"X-CSRF-Token": session.headers["X-CSRF-Token"]}
        payload = {"session_id": session.json()["id"], "message": "What is an AU savings account?"}
        cached = client.post("/api/chat", json=payload, headers={**csrf, "Idempotency-Key": "cache-test"})
        assert cached.status_code == 200
        assert cached.json()["cache_hit"]
        cached_turn = client.get(session.headers["Location"] + "/turns").json()["items"][0]["answer"]
        assert any(step["stage"] == "cache" and step["outcome"] == "hit" for step in cached_turn["trace"])

        blocked = client.post(
            "/api/chat", json={**payload, "message": "   "}, headers={**csrf, "Idempotency-Key": "guard-test"}
        )
        assert blocked.status_code == 200
        assert blocked.json()["intent"] == "out_of_scope"
        assert not blocked.json()["cache_hit"]

        sensitive = client.post(
            "/api/chat",
            json={**payload, "message": "Card 1234 5678 9012 3456"},
            headers={**csrf, "Idempotency-Key": "sensitive-test"},
        )
        assert sensitive.status_code == 200
        assert not sensitive.json()["cache_hit"]
        turns = client.get(session.headers["Location"] + "/turns").json()["items"]
        assert all("3456" not in turn["question"] for turn in turns)


def test_delta_ingestion_and_staff_promotion(tmp_path, monkeypatch):
    local_qdrant = QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_sync, "QdrantClient", lambda **_: local_qdrant)
    vector_store = QdrantSync(collection_name="api_test")

    embedder = FixedHybridEmbedder()
    source = tmp_path / "articles.json"
    article = {
        "record_id": "article",
        "url": "https://www.au.bank.in/support/test",
        "title": "Test Article",
        "content_markdown": "This synthetic article contains enough text to be indexed for the isolated test.",
    }
    source.write_text(json.dumps([article]), encoding="utf-8")
    monkeypatch.setattr(settings, "RAW_JSON_PATH", source)
    detector = DeltaDetector(state_db_path=tmp_path / "state.db")
    chunker = StructureChunker(parent_db_path=tmp_path / "parents.db")
    monkeypatch.setattr(pipeline, "DeltaDetector", lambda: detector)
    monkeypatch.setattr(pipeline, "StructureChunker", lambda: chunker)
    monkeypatch.setattr(pipeline, "HybridEmbedder", lambda: embedder)
    monkeypatch.setattr(pipeline, "QdrantSync", lambda: vector_store)

    manager = TicketClusterManager(tmp_path / "support.db", dense_model=FixedDenseModel())
    cache = SemanticCache(tmp_path / "cache.db", dense_model=FixedDenseModel())
    test_app = FastAPI()
    test_app.include_router(admin_router)
    test_app.state.semantic_cache = cache
    test_app.state.kb_promoter = KnownIssuesKBPromoter(
        support_db_path=manager.db_path,
        parent_db_path=chunker.parent_db_path,
        embedder=embedder,
        qdrant=vector_store,
    )

    monkeypatch.setattr(settings, "ADMIN_SECRET_KEY", "isolated-test-key")
    with TestClient(test_app) as client:
        assert client.get("/api/admin/board").status_code == 401
        client.headers["Authorization"] = "Bearer isolated-test-key"
        assert client.post("/api/admin/ingest?full_rebuild=true").status_code == 400

        cache.store("Test question", "Test answer", [])
        first = client.post("/api/admin/ingest")
        assert first.status_code == 200
        assert first.json()["child_chunks_upserted"] == 1
        assert cache.stats()["cached_entries"] == 0
        second = client.post("/api/admin/ingest")
        assert second.status_code == 200
        assert second.json()["unchanged_records"] == 1
        assert second.json()["child_chunks_upserted"] == 0

        (existing_point,) = local_qdrant.scroll("api_test", limit=1)[0]
        article["content_markdown"] += " It now contains an updated sentence."
        source.write_text(json.dumps([article]), encoding="utf-8")

        def fail_embedding(*args, **kwargs):
            raise RuntimeError("Synthetic embedding failure")

        with monkeypatch.context() as failure:
            failure.setattr(embedder, "embed_chunks", fail_embedding)
            with pytest.raises(RuntimeError, match="Synthetic embedding failure"):
                client.post("/api/admin/ingest")

        (preserved_point,) = local_qdrant.retrieve(
            "api_test", ids=[existing_point.id], with_payload=True
        )
        assert preserved_point.payload["text"] == existing_point.payload["text"]

        retry = client.post("/api/admin/ingest")
        assert retry.status_code == 200, retry.text
        assert retry.json()["child_chunks_upserted"] == 1
        assert retry.json()["stale_points_deleted"] == 0
        (updated_point,) = local_qdrant.retrieve(
            "api_test", ids=[existing_point.id], with_payload=True
        )
        assert "updated sentence" in updated_point.payload["text"]
        cache.store("Test question", "Test answer", [])
        cleared = client.post("/api/admin/cache/clear")
        assert cleared.status_code == 200
        assert cleared.json()["cleared_entries"] == 1

        cluster, _ = manager.record_escalation(
            EscalationPayload(
                session_id="test-session",
                user_query="Test issue",
                issue_summary="Synthetic troubleshooting issue",
                diagnostic_turns=2,
            )
        )
        payload = {
            "cluster_id": cluster.cluster_id,
            "reference_url": "https://www.au.bank.in/",
            "approved_title": "Verified test resolution",
            "approved_answer": "Synthetic resolution for the isolated test.",
        }
        assert client.post("/api/admin/promote-kb", json={**payload, "cluster_id": "missing"}).status_code == 404
        assert client.post("/api/admin/promote-kb", json=payload).status_code == 409
        resolved = client.patch(f"/api/admin/clusters/{cluster.cluster_id}/status", json={
            "status": "resolved", "resolution": "Private review completed.", "updated_at": cluster.updated_at,
        })
        assert resolved.status_code == 200
        promoted = client.post("/api/admin/promote-kb", json=payload)
        assert promoted.status_code == 200, promoted.text
        assert promoted.json()["status"] == "promoted_to_kb"
        point_id = promoted.json()["kb_point_id"]
        (point,) = local_qdrant.retrieve("api_test", ids=[point_id], with_payload=True)
        assert len(point.payload["content_hash"]) == 64
        with sqlite3.connect(chunker.parent_db_path) as connection:
            row = connection.execute(
                "SELECT full_text FROM parent_chunks WHERE parent_id = ?",
                (point.payload["parent_id"],),
            ).fetchone()
        assert payload["approved_answer"] in row[0]
        assert cluster.issue_summary not in row[0]
        assert local_qdrant.count("api_test", exact=True).count == 2
