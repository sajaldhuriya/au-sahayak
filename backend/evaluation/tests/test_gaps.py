import unittest

from evaluation.inventory.gaps import tier


class ReviewTest(unittest.TestCase):
    def test_priority(self):
        for path, expected in [
            ("notice-board-language/deposit-policy/English.pdf", "High"),
            ("pdfs/au-forms/account-opening-forms/a.pdf", "Targeted"),
            ("pdfs/stock-exchange-disclosure/eca/a.pdf", "Defer"),
            ("pdf/credit-card/Schedule-of-Charges-CC.pdf", "High"),
            ("content-fragmnets/pdf/service-fees/loan/old/a.pdf", "Defer"),
            ("pdf/unknown.pdf", "Verify"),
        ]:
            with self.subTest(path=path):
                self.assertEqual(tier("https://www.au.bank.in/"+path)[0],expected)

    def test_external(self):
        self.assertEqual(tier("https://example.org/credit-card/test.pdf")[0],"Verify")
