import pytest

from app.ingestion.chunker import StructureChunker, cleaning_revision
from app.ingestion.delta_detector import DeltaDetector
from app.schemas import RawWebRecord


@pytest.mark.parametrize("widget", [
    "Why AU\n------\n* ### National presence\nPromotional copy.",
    "Bank anywhere anytime, on the AU 0101\nmobile app\n* Open app\nDownload the app",
    "Download AU 0101 - Digital Banking app\n© Copyright Example\nDisclaimer\nPrivacy Policy",
    "Category\nList\nShowing results for\nNo results found\n### Topics\n23 Articles",
    "© Copyright Example",
    "Frequently Asked Questions\nView All",
])
def test_middle_widget_does_not_swallow_following_content(widget):
    before = "Page: Product\nOriginal product description."
    after = "### How do I qualify?\nSee the conditions below.\nशर्तें लागू हैं।\n* Exception\n| A | B |"
    raw = f"{before}\n{widget}\n{after}"
    expected = before + ("\nFrequently Asked Questions" if widget.endswith("View All") else "")
    assert StructureChunker.strip_boilerplate(raw) == expected + "\n" + after
    assert StructureChunker.strip_boilerplate(raw.replace("\n", "\r\n")).endswith(after)


def test_keep_ambiguous_prose_and_short_answers():
    text = ("Terms\nWhy AU charges a fee\nDownload AU 0101 to check the statement.\n"
            "Bank anywhere anytime eligibility\n### Is it free?\nNo.\nView All")
    assert StructureChunker.strip_boilerplate(text) == text


def test_existing_index_refreshes_only_changed_text_once(tmp_path, monkeypatch):
    detector = DeltaDetector(tmp_path / "state.db")
    chunker = StructureChunker(tmp_path / "parents.db")
    intro = "Original product information retained in the existing index."
    footer = "\nDownload AU 0101 - Digital Banking app"
    answer = "### Can I apply?\nOnly after submitting the required documents."
    records = [RawWebRecord(record_id=str(i), url=f"https://example.org/{i}", content_markdown=text)
               for i, text in enumerate([intro, intro + footer, intro + footer + "\n" + answer])]
    with monkeypatch.context() as old:
        old.setattr("app.ingestion.delta_detector.cleaning_revision", lambda text: None)
        detector.mark_committed({r.record_id: (r, [r.record_id]) for r in records}, [])
    delta = detector.detect_changes(records)
    assert delta.stale_point_ids == ["2"]
    parents, children, mapping, _ = chunker.chunk_records(delta.to_upsert)
    assert answer in parents[0].full_text and answer in children[0].text
    assert cleaning_revision(intro + footer) is None
    detector.mark_committed(mapping, [])
    assert detector.detect_changes(records).unchanged_count == 3
