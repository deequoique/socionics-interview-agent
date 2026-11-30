"""Shared label-leak checks for user-facing wording.

``contains_type_label`` is a pure extraction of the regex previously inlined
in ``socionics_agent.interview.conversation_provider._labels_and_ids_are_safe``
(behavior unchanged, only its source moved). ``contains_probe_label_leak``
extends the same idea to the probe bank: a probe's ``prompt_zh`` must never
leak a type code, an element code (Ti/Te/Fi/Fe/Ni/Ne/Si/Se), an E/I
orientation term, or a function word used in its Model-A sense.

This module is dependency-free (only ``re`` and ``socionics_agent.constants``)
so both ``conversation_provider.py`` and ``probe_bank.py`` can import it
without creating a cycle.
"""

from __future__ import annotations

import re

from .constants import SOCIONICS_TYPES
from .information_theory import ELEMENTS

__all__ = [
    "contains_probe_label_leak",
    "contains_type_label",
]

_ELEMENT_RE = re.compile(
    r"(?<![A-Za-z])(?:" + "|".join(re.escape(element) for element in ELEMENTS) + r")(?![A-Za-z])"
)
_ORIENTATION_TERMS: tuple[str, ...] = ("内向", "外向")
_FUNCTION_WORDS: tuple[str, ...] = ("逻辑", "伦理", "直觉", "感觉")
_FUNCTION_CONTEXT: tuple[str, ...] = ("功能", "元素")
_FUNCTION_CONTEXT_WINDOW = 6
# Always a leak on their own -- unlike the bare function words above, these
# terms only occur in this domain's own vocabulary for "socionics type" and
# "Model A function position" and have no ordinary-Chinese reading worth
# preserving in a probe/marker string.
_BARE_LEAK_TERMS: tuple[str, ...] = ("类型", "功能位")


def contains_type_label(text: str) -> bool:
    """True if ``text`` contains one of the 16 Socionics type codes as a token.

    Verbatim behavior of the regex formerly inlined in
    ``conversation_provider._labels_and_ids_are_safe``.
    """

    return any(
        re.search(r"(?<![A-Za-z])" + re.escape(label) + r"(?![A-Za-z])", text)
        for label in SOCIONICS_TYPES
    )


def _has_function_word_near_context(text: str) -> bool:
    for word_match in re.finditer("|".join(re.escape(word) for word in _FUNCTION_WORDS), text):
        window_start = max(0, word_match.start() - _FUNCTION_CONTEXT_WINDOW)
        window_end = min(len(text), word_match.end() + _FUNCTION_CONTEXT_WINDOW)
        window = text[window_start:window_end]
        if any(context in window for context in _FUNCTION_CONTEXT):
            return True
    return False


def contains_probe_label_leak(text: str) -> bool:
    """True if ``text`` leaks a type code, an element code, an orientation
    term, a bare "类型"/"功能位" term, or a function word adjacent to a
    function-context word.

    A bare function word (e.g. "逻辑" with no nearby "功能"/"元素") does not
    trip this check on its own -- ordinary Chinese vocabulary about being
    logical must remain usable in a probe prompt.
    """

    if contains_type_label(text):
        return True
    if _ELEMENT_RE.search(text):
        return True
    if any(term in text for term in _ORIENTATION_TERMS):
        return True
    if any(term in text for term in _BARE_LEAK_TERMS):
        return True
    return _has_function_word_near_context(text)
