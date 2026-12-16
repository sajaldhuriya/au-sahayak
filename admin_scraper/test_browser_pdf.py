import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from admin_scraper.browser_pdf import stage


class BrowserFetch(unittest.IsolatedAsyncioTestCase):
    async def test_only_selected_complete_official_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tab = AsyncMock()
            data = b"%PDF-1.7 test %%EOF"
            tab.evaluate.side_effect = ["pdf:" + base64.b64encode(data).decode(), "invalid", "http_403"]
            rows = [dict(url="https://www.au.bank.in/" + name + ".pdf", action="select")
                    for name in "abcd"]
            rows.extend([dict(url="https://external.example/a.pdf", action="select"),
                         dict(url="https://www.au.bank.in/0.pdf", action="hold")])
            (root / "pdf_candidates.json").write_text(json.dumps({"documents": rows}))
            result = await stage(tab, root)
            self.assertEqual(list(result.values()), ["staged", "invalid", "http_403"])
            self.assertEqual([p.read_bytes() for p in root.rglob("*.pdf")], [data])
