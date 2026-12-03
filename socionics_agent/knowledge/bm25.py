"""Pure-Python BM25 over ASCII word tokens and overlapping CJK bigrams."""

from __future__ import annotations

from collections import Counter
import math
import re
from typing import Sequence

from .corpus import Passage

__all__ = ["BM25Index", "K1", "B", "tokenize"]

K1 = 1.5
B = 0.75

_TOKEN = re.compile(r"[a-z0-9]+|[㐀-䶿一-鿿豈-﫿]+")
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def tokenize(text: str) -> list[str]:
    """Lowercase ASCII words, CJK bigrams; a lone CJK char (a run of length 1) is a unigram."""
    tokens: list[str] = []
    for run in _TOKEN.findall(text.lower()):
        if not _CJK.match(run):
            tokens.append(run)
        elif len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


class BM25Index:
    """In-memory BM25 index over a fixed set of passages.

    Term statistics are computed once at construction. Scoring is deterministic (ties break by passage id), so retrieval results are reproducible across runs.
    """

    def __init__(self, passages: Sequence[Passage]) -> None:
        self._passages = tuple(passages)
        self._tfs = [Counter(tokenize(f"{p.title}\n{p.text}")) for p in self._passages]
        self._lengths = [sum(tf.values()) for tf in self._tfs]
        self._avg = (sum(self._lengths) / len(self._lengths)) if self._lengths else 0.0
        document_frequency: Counter[str] = Counter()
        for tf in self._tfs:
            document_frequency.update(tf.keys())
        n = len(self._passages)
        self._idf = {
            term: math.log(1 + (n - df + 0.5) / (df + 0.5)) for term, df in document_frequency.items()
        }

    def search(self, query: str, k: int = 5) -> list[tuple[Passage, float]]:
        """The top ``k`` passages for ``query`` with their scores; passages that share no term with the query are not returned."""
        terms = sorted(set(tokenize(query)))
        if not terms or k <= 0:
            return []
        scored: list[tuple[float, str, Passage]] = []
        for passage, tf, length in zip(self._passages, self._tfs, self._lengths):
            score = 0.0
            for term in terms:
                freq = tf.get(term)
                if not freq:
                    continue
                norm = K1 * (1 - B + B * length / self._avg) if self._avg else K1
                score += self._idf[term] * freq * (K1 + 1) / (freq + norm)
            if score > 0:
                scored.append((score, passage.id, passage))
        # Higher score first; ties by passage ID ascending.
        scored.sort(key=lambda entry: (-round(entry[0], 12), entry[1]))
        return [(passage, score) for score, _, passage in scored[:k]]
