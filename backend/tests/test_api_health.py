from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from qdrant_client.http.exceptions import ResponseHandlingException

from app.main import app


@pytest.mark.parametrize(
    "available, status_code",
    [(True, 200), (False, 503), (None, 503)],
)
def test_health_exposes_collection_readiness(monkeypatch, available, status_code):
    def collection_exists(collection_name):
        assert collection_name == "api_test"
        if available is None:
            raise ResponseHandlingException(ConnectionError("Unavailable test service"))
        return available

    searcher = SimpleNamespace(
        collection_name="api_test",
        client=SimpleNamespace(collection_exists=collection_exists),
    )
    workflow = SimpleNamespace(nodes=SimpleNamespace(retriever=SimpleNamespace(searcher=searcher)))
    monkeypatch.setattr(app.state, "workflow", workflow, raising=False)

    response = TestClient(app).get("/health")

    assert response.status_code == status_code
    assert response.json()["qdrant_available"] is bool(available)
