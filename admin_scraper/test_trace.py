import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class Diagnostics(unittest.TestCase):
    def test_review_and_drops(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, AU_REFRESH_DIR=d,
                AU_EXTRACTION_TRACE=d+"/trace", AU_BLOG_REVIEWS=d+"/reviews"):
            from .fast_au_scraper import clean_and_extract, is_rag_relevant_url
            url="https://www.au.bank.in/blogs/pilot"
            html="<main><h2>Device</h2><p>Laptop camera</p><h2>Other</h2><p>"+"text "*30+"</p></main>"
            self.assertFalse(is_rag_relevant_url(url))
            Path(d+"/reviews").write_text(json.dumps({url:dict(topic="safety", reviewer="editor",
                reviewed="2025-01-01", expires="2099-01-01",sha256=hashlib.sha256(html.encode()).hexdigest())}))
            self.assertTrue(is_rag_relevant_url(url))
            self.assertEqual(clean_and_extract(html,url,"")[0]["source_type"],"blog")
            clean_and_extract(html,"https://www.au.bank.in/personal-banking/digital-banking/video-banking","")
            trace=json.loads(Path(d+"/trace").read_text().splitlines()[-1])
            self.assertEqual(trace["sections"][0]["reason"],"under_50")
            self.assertFalse(clean_and_extract(html+"changed",url,""))
