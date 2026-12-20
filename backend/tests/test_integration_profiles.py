"""Integration boundaries shared by V2 and V3."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException


def test_optional_export_failure(monkeypatch, tmp_path):
    from app import observability as obs, langfuse_export as exporter
    from app.config import settings
    monkeypatch.setenv("AU_TRACE_MODE", "development")
    monkeypatch.setenv("AU_TRACE_EXPORT", "langfuse")
    monkeypatch.setattr(settings, "AU_TRACE_EXCERPTS", False)
    attempts = []

    def unavailable(turn):
        attempts.append(1)
        raise ConnectionError("test collector offline")

    monkeypatch.setattr(exporter, "submit", unavailable)
    with obs.turn_trace("offline-collector", folder=tmp_path):
        obs.event("response", "answered")
    assert attempts == [1]


@pytest.mark.parametrize("env", ["staging", "production"])
def test_no_browser_refresh_on_servers(monkeypatch, env):
    from app.api import admin_routes as routes
    monkeypatch.setattr(routes.settings, "AU_ENV", env)
    for fn, args in [(routes.refresh, (None,)), (routes.schedule, (SimpleNamespace(enabled=True), None))]:
        with pytest.raises(HTTPException) as blocked:
            fn(*args)
        assert blocked.value.status_code == 403


def test_public_answer_contract():
    from app.api.chat_routes import Answer, ChatResponse
    for model in (Answer, ChatResponse):
        assert not {"trace", "metrics", "provider", "claims", "searchQuery"} & model.model_fields.keys()
