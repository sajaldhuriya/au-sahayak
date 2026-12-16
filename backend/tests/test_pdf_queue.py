from types import SimpleNamespace

import httpx
import pytest
from app.ingestion import pdf_queue as q
from app.ingestion.pdf_extractor import load_source_documents


@pytest.mark.parametrize("draft", ["", "Draft of an imaged page requiring visual inspection before indexing"])
def test_incomplete_pdf_is_held_even_with_a_good_first_page(tmp_path, monkeypatch, draft):
    import pymupdf
    from app.ingestion import pdf_extractor
    candidate(tmp_path)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 100), "A searchable page with enough information to pass the length check.")
        pdf.new_page()
        data = pdf.tobytes()
    monkeypatch.setattr(q, "download", lambda client, url: data)
    monkeypatch.setattr(pdf_extractor, "scan_text", lambda page: draft)
    for row in q.prepare(tmp_path).values():
        assert row["status"] == "review" and "verified" not in row
        assert row["pages"][1]["method"] == ("ocr_review" if draft else "unreadable")
    assert not list(q.prepared_records(tmp_path, set()))


def test_truncated_download_rejected():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"%PDF-1.7 truncated"))
    with httpx.Client(transport=transport) as client, pytest.raises(ValueError):
        q.download(client, "https://www.au.bank.in/file.pdf")


def candidate(folder, action="select"):
    rows = [dict(url=f"https://www.au.bank.in/{i}/English.pdf", action=action,
                 title=f"Form {i}", category="forms", found_on=["https://www.au.bank.in/"])
            for i in range(2)]
    q.write(folder / "pdf_candidates.json", {"documents": rows})
    return rows


def test_same_filename_distinct_paths_and_replay(tmp_path, monkeypatch):
    rows = candidate(tmp_path)
    monkeypatch.setattr(q, "download", lambda client, url: url.encode())
    monkeypatch.setattr(q, "extract_pdf", lambda *args: [SimpleNamespace(content_markdown="Policy")])
    assert len(q.prepare(tmp_path, 1)) == 1
    state = q.prepare(tmp_path, 1)
    assert len({item["sha256"] for item in state.values()}) == 2
    assert len(load_source_documents(tmp_path / "raw.json")) == 2
    monkeypatch.setattr(q, "MAX_AGE", 0)
    def fail(client, url):
        raise httpx.ReadTimeout("offline")
    monkeypatch.setattr(q, "download", fail)
    retry = q.prepare(tmp_path)
    assert all(r["status"] == "ready" and r["error"] == "ReadTimeout" for r in retry.values())
    digest = state[rows[0]["url"]]["sha256"]
    q.snapshot(tmp_path, digest).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="corrupt"):
        load_source_documents(tmp_path / "raw.json")
    candidate(tmp_path, "hold")
    q.prepare(tmp_path)
    assert not load_source_documents(tmp_path / "raw.json")


@pytest.mark.parametrize("text", ["Effective from 1 Jan 2999", "Effective from 2 Jan 2020 and effective from 3 Jan 2021",
                                  "Superseded by another circular", ""])
def test_uncertain_versions_and_scans_do_not_enter_index(tmp_path, monkeypatch, text):
    candidate(tmp_path)
    monkeypatch.setattr(q, "download", lambda client, url: b"pdf")
    monkeypatch.setattr(q, "extract_pdf", lambda *args: [SimpleNamespace(content_markdown=text)] if text else [])
    assert all(r["status"] == "review" for r in q.prepare(tmp_path).values())
    assert not load_source_documents(tmp_path / "raw.json")


def test_pinned_exclusions_and_duplicates(tmp_path, monkeypatch):
    rows = candidate(tmp_path)
    monkeypatch.setattr(q, "download", lambda client, url: b"same")
    monkeypatch.setattr(q, "extract_pdf", lambda *args: [SimpleNamespace(content_markdown="Effective from 1 May 2020")])
    assert len(q.prepare(tmp_path)) == 2
    assert len(load_source_documents(tmp_path / "raw.json")) == 1
    q.write(tmp_path / "official_source_documents.json", rows)
    assert all(r["status"] == "removed" for r in q.prepare(tmp_path).values())
    assert not q.official_pdf("https://www.au.bank.in.example.org/report.pdf")
