import hashlib
import unittest
from unittest.mock import patch

from admin_scraper.fast_au_scraper import clean_and_extract, coverage_ok, is_rag_relevant_url
from admin_scraper.pdf_discovery import classify

BASE = "https://www.au.bank.in"


class CoverageTests(unittest.TestCase):
    def test_article_scope(self):
        url = BASE + "/blogs/payment-frauds"
        self.assertTrue(is_rag_relevant_url(url))
        for other in (BASE+"/blogs", BASE+"/blogs/holidays", "https://example.org/blogs/frauds",
                      BASE+"/blogs/frauds/details"):
            self.assertFalse(is_rag_relevant_url(other))
        html = """<title>Article</title><div class="blog-post-container">
        <div class="blog-header">Jan 1, 2026</div><div class="content-section">
        <h2>Service</h2><p>""" + "Read these terms. " * 8 + """</p></div>
        <div class="rating-section">Vote now</div></div>"""
        with patch("admin_scraper.fast_au_scraper.reviewed_blog", return_value=None):
            self.assertEqual(clean_and_extract(html, url, ""), [])
        review = {"sha256": hashlib.sha256(html.encode()).hexdigest()}
        with patch("admin_scraper.fast_au_scraper.reviewed_blog", return_value=review):
            row, = clean_and_extract(html, url, "")
        self.assertEqual(row["source_type"], "blog")
        self.assertEqual(row["review"], review)
        self.assertIn("Jan 1, 2026", row["title"])
        self.assertNotIn("Vote", row["content_markdown"])

    def test_hidden_faq_and_coverage(self):
        html = """<title>Service</title><main><h2>Start</h2><div class="faq-item">
        <div class="faq-question">When is it open?</div>
        <div hidden class="faq-answer"><p>Weekdays except holidays.</p></div></div></main>"""
        rows = clean_and_extract(html, BASE+"/service", "")
        self.assertIn("except holidays", rows[0]["content_markdown"])
        self.assertEqual(rows, [rows[0]])
        empty = clean_and_extract(html.replace("Weekdays except holidays.", ""), BASE+"/service", "")
        self.assertFalse(coverage_ok(rows, empty))
        self.assertFalse(coverage_ok(rows * 3, rows))
        self.assertTrue(coverage_ok(rows, rows))

    def test_current_only(self):
        url = BASE + "/notice-board-language/Citizen-Charter/English.pdf"
        self.assertEqual(classify(url, []), ("select", "customer rights"))
        self.assertEqual(classify(url, ["superseded"]), ("hold", "historical"))
