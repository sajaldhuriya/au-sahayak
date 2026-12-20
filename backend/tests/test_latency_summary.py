from app.api.telemetry_routes import TelemetryStore, TelemetryEvent
from app.config import settings


def test_nearest_rank_and_median(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "OPERATIONAL_DB", "sqlite")
    store = TelemetryStore(tmp_path / "metrics.db")
    assert store.summarize({}).total_queries == 0
    for ms in [60000] + list(range(1900, 0, -100)):
        store.record(TelemetryEvent(session_id="", intent="faq", latency_ms=ms))
    result = store.summarize({})
    assert result.total_queries == 20
    assert result.p95_latency_ms == 1900
    assert result.median_latency_ms == 1050
    assert result.avg_latency_ms == 3950
