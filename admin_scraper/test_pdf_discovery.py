import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from admin_scraper import fast_au_scraper as scraper
from admin_scraper.pdf_discovery import Catalog, classify, links

BASE = "https://www.au.bank.in"


class DiscoveryTests(unittest.TestCase):
    def test_dynamic_files_and_internal_navigation(self):
        with tempfile.TemporaryDirectory() as folder:
            c = Catalog(folder)
            c.observe(BASE + "/forms", r"""<base href="/assets/">
                <option value="fees.pdf">Fees</option>
                <script>const data = {"url":"\/docs\/rules.PDF?token=secret"}</script>
                <button onclick="open('x.pdf')"></button>
                <a href="/help#faq">help</a><a href="/help?session=secret">private</a>
                <a href="https://external.example/page">external</a>
                <a href="/logout">logout</a>""", "")
            self.assertEqual(c.frontier, {BASE + "/help"})
            self.assertEqual({row["url"] for row in c.rows()},
                             {BASE + path for path in ("/assets/fees.pdf", "/docs/rules.PDF", "/assets/x.pdf")})

    def test_embedded_and_dynamic_links(self):
        html = """<footer><a href="/a.PDF?utm_source=web#page=1">Policy</a></footer>
        <object data="b.pdf"></object><iframe src="/a.PDF"></iframe>
        <button data-pdf="/c.pdf"></button><embed src="file:///bad.pdf">
        <a href="https://www.au.bank.in.evil.example/x.pdf">bad</a>"""
        self.assertEqual(set(links(html, BASE + "/docs/page")),
                         {BASE + path for path in ("/a.PDF", "/docs/b.pdf", "/c.pdf")})

    def test_history_and_provenance(self):
        with tempfile.TemporaryDirectory() as d:
            c = Catalog(d)
            for page in ["/account", "/forms"]:
                c.observe(BASE + page, '<a href="/service-fees/new.pdf">Fees</a>', "v1")
            c.observe(BASE + "/forms", "<title>Access denied</title>", "v2")
            c.save()
            item, = Catalog(d).rows()
            self.assertEqual(len(item["found_on"]), 2)
            self.assertEqual(item["action"], "select")
            c.observe(BASE + "/forms", "<main>Changed</main>", "v3")
            self.assertEqual(c.rows()[0]["found_on"], [BASE + "/account"])
            self.assertEqual(classify(BASE + "/old/service-fees/x.pdf", set())[0], "hold")
            self.assertEqual(classify(BASE + "/annual-report/fees.pdf", set())[0], "exclude")

    def test_nested_sitemaps_keep_non_english_and_direct_pdfs(self):
        tab = AsyncMock()
        tab.evaluate.side_effect = [
            f"<sitemapindex><sitemap><loc>{BASE}/child.xml</loc></sitemap></sitemapindex>",
            f"<urlset><url><loc>{BASE}/hi/forms</loc></url><url><loc>{BASE}/debit-card.pdf</loc></url></urlset>",
        ]
        with tempfile.TemporaryDirectory() as d, patch.object(scraper, "wait_for_cloudflare", AsyncMock(return_value=True)):
            c, pages = Catalog(Path(d)), {}
            html = asyncio.run(scraper.fetch_sitemap_entries(tab, BASE + "/sitemap.xml", catalog=c, pdf_pages=pages))
            self.assertFalse(html)
            self.assertIn(BASE + "/hi/forms", pages)
            self.assertEqual(c.rows()[0]["url"], BASE + "/debit-card.pdf")
