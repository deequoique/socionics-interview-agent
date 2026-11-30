import unittest

from socionics_agent.knowledge.bm25 import BM25Index, tokenize
from socionics_agent.knowledge.corpus import Passage


def _p(pid, text):
    return Passage(pid, "x", pid, text)


class Bm25Test(unittest.TestCase):
    def test_tokenize_mixed(self):
        self.assertEqual(tokenize("Ni 在创造位"), ["ni", "在创", "创造", "造位"])
        self.assertEqual(tokenize("a意b"), ["a", "意", "b"])
        self.assertEqual(tokenize("Ne2 leading"), ["ne2", "leading"])

    def test_ranking_and_tiebreak(self):
        index = BM25Index([_p("b", "定义 分类"), _p("a", "定义 分类"), _p("c", "情绪 气氛")])
        hits = [p.id for p, _ in index.search("定义分类")]
        self.assertEqual(hits, ["a", "b"])
        self.assertEqual([p.id for p, _ in index.search("情绪")], ["c"])

    def test_empty_query(self):
        index = BM25Index([_p("a", "定义")])
        self.assertEqual(index.search("   "), [])
        self.assertEqual(index.search("zzz"), [])


if __name__ == "__main__":
    unittest.main()
