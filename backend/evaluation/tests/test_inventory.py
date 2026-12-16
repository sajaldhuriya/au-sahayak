import unittest
from evaluation.inventory.website import BASE, hub, parse_map
from evaluation.inventory.report import inventory, canonical


class TestDiscovery(unittest.TestCase):
    def test_map(self):
        xml = '<urlset xmlns="urn:demo"><url><loc>https://www.au.bank.in</loc><lastmod>2026</lastmod></url></urlset>'
        self.assertEqual(parse_map(xml), [("url", BASE, "2026")])
        self.assertEqual(parse_map("<sitemapindex><sitemap><loc>x</loc></sitemap></sitemapindex>"),
                         [("sitemap", "x", "")])
        with self.assertRaises(ValueError):
            parse_map("<html>Verification</html>")

    def test_scope(self):
        self.assertIsNone(canonical(BASE+".example/"))
        self.assertIsNone(canonical(BASE+"/foo?token=private"))
        self.assertEqual(canonical(BASE), BASE+"/")
        self.assertTrue(hub(BASE+"/au-forms"))
        self.assertFalse(hub(BASE+"/blogs/interest-rates"))

    def test_pdf_provenance(self):
        rows = inventory([dict(url=BASE+"/one",items=[("link",BASE+"/A.PDF#page=3","")]),
                          dict(url=BASE+"/two",items=[("link",BASE+"/A.PDF",""),
                                                      ("sitemap",BASE+"/index.xml","")])])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["type"], "pdf")
        self.assertEqual(len(rows[0]["found_on"]), 2)
        self.assertFalse(rows[0]["in_sitemap"])
