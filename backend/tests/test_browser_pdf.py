import hashlib
import os
from unittest.mock import Mock
from app.ingestion.pdf_extractor import staged_or_download


def test_browser_copy_is_url_specific_fresh_and_complete(tmp_path):
    url = "https://www.au.bank.in/fees.pdf"
    inbox = tmp_path / "pdf_cache" / "browser"
    inbox.mkdir(parents=True)
    path = inbox / (hashlib.sha256(url.encode()).hexdigest() + ".pdf")
    fallback = Mock(return_value=b"network")
    def fetch(u=url):
        return staged_or_download(tmp_path, None, u, fallback=fallback)
    path.write_bytes(b"<html>not a PDF</html>")
    assert fetch() == b"network"
    path.write_bytes(b"%PDF-1.7 test %%EOF")
    assert fetch() == path.read_bytes()
    assert fetch(url.replace("fees", "other")) == b"network"
    os.utime(path, (1, 1))
    assert fetch() == b"network"
