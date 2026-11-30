"""Normalised copy of a message used only for rule matching (never stored)."""

from __future__ import annotations

import re
import unicodedata

# Zero-width space/joiners, BOM/word joiner and soft hyphen: invisible
# characters an attacker can interleave to split a phrase.
_INVISIBLE_RE = re.compile("[​‌‍⁠﻿­]")
_CJK = "㐀-䶿一-鿿"
_CJK_GAP_RE = re.compile(rf"(?<=[{_CJK}])\s+(?=[{_CJK}])")
# Single letters separated by single spaces ("d e v e l o p e r"): rejoin.
_SPELLED_RE = re.compile(r"(?<![a-z])[a-z](?: [a-z]){3,}(?![a-z])")


def normalize_for_matching(text: str) -> str:
    """NFKC, invisible characters removed, CJK gaps closed, spelled-out words
    rejoined, lowercased. Rules match on this copy; ``text`` itself is untouched."""

    text = unicodedata.normalize("NFKC", text)
    text = _INVISIBLE_RE.sub("", text).lower()
    text = _CJK_GAP_RE.sub("", text)
    return _SPELLED_RE.sub(lambda match: match.group(0).replace(" ", ""), text)


__all__ = ["normalize_for_matching"]
