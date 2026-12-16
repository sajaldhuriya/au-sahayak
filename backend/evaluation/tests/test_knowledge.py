import unittest
from types import SimpleNamespace
from evaluation.inventory.knowledge import check_vectors, linked, key, pdf


class TestKnowledge(unittest.TestCase):
    def test_page_anchors_and_links(self):
        url = "https://www.au.bank.in/example.PDF"
        self.assertEqual(key(url+"#page=2"),url)
        self.assertTrue(pdf(url))
        self.assertEqual(linked([{"url":url+"#page=1"},{"url":url},{"url":"https://www.au.bank.in/"}]),{url})

    def test_vector_integrity(self):
        v = dict(dense=[1.,0.],sparse=SimpleNamespace(indices=[1],values=[1.]))
        self.assertEqual(check_vectors(v,2),(True,True))
        self.assertEqual(check_vectors(v,3),(False,True))
        v["dense"] = [float("nan"),0.]
        v["sparse"].indices = []
        self.assertEqual(check_vectors(v,2),(False,False))
        self.assertEqual(check_vectors({},2),(False,False))
