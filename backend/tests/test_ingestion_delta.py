from app.ingestion.delta_detector import DeltaDetector
from app.schemas import RawWebRecord


def test_refresh_only_replaces_changed_or_removed_points(tmp_path):
    detector = DeltaDetector(tmp_path / "state.db")

    def record(key, text):
        return RawWebRecord(record_id=key, url=f"https://example.org/{key}", content_markdown=text)

    before = [record(key, "Original content") for key in ("same", "edit", "remove")]
    detector.mark_committed({r.record_id: (r, [f"point-{r.record_id}"]) for r in before}, [])

    delta = detector.detect_changes([before[0], record("edit", "Updated content"), record("add", "New")])
    assert delta.unchanged_count == 1
    assert {r.record_id for r in delta.to_upsert} == {"edit", "add"}
    assert delta.deleted_record_ids == ["remove"]
    assert set(delta.stale_point_ids) == {"point-edit", "point-remove"}
