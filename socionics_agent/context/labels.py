"""Type-code masking for rendered context text (PRD R5).

The token-boundary rule (a match must not be immediately adjacent to an
ASCII letter on either side) mirrors ``label_safety.contains_type_label``'s
own lookaround so ``"file"``/``"self"`` are never touched even though they
contain a type code as a substring (``"file"`` contains ``"ile"``, one of
the 16 codes, immediately preceded by the letter ``"f"``). Socionics codes
are matched case-sensitively (uppercase only), same as
``contains_type_label``: several of the 16 codes are ordinary lowercase
English words ("see", "lie", "lii", ...) that must not be masked inside a
respondent's own prose. This module still cannot simply call
``contains_type_label`` -- it substitutes rather than only detecting, and
it also masks the 16 four-letter MBTI codes case-insensitively (a casual
lowercase "intj" should still mask), which that stricter, Socionics-only
probe-leak check has no notion of.
"""

from __future__ import annotations

import re

from .. import locale
from ..constants import SOCIONICS_TYPES

__all__ = ["MASK_TOKEN", "mask", "mask_token"]

# Chinese token, kept under its old name; the language-aware form is mask_token().
MASK_TOKEN = "[类型代码]"
_MASK_TOKENS = {"zh": MASK_TOKEN, "en": "[type code]"}


def mask_token() -> str:
    return locale.pick(_MASK_TOKENS)

MBTI_TYPES: tuple[str, ...] = (
    "ISTJ", "ISFJ", "INFJ", "INTJ",
    "ISTP", "ISFP", "INFP", "INTP",
    "ESTP", "ESFP", "ENFP", "ENTP",
    "ESTJ", "ESFJ", "ENFJ", "ENTJ",
)

# Two separate alternations, not one shared list: Socionics codes are
# 3-letter and case-sensitive, MBTI codes are 4-letter and case-insensitive,
# so only the MBTI branch sits inside a scoped inline-flag group
# (``(?i:...)`` applies ``IGNORECASE`` to just that group, not the whole
# pattern). The boundary lookaround wraps both branches identically.
_SOCIONICS_ALTERNATION = "|".join(re.escape(code) for code in SOCIONICS_TYPES)
_MBTI_ALTERNATION = "|".join(re.escape(code) for code in MBTI_TYPES)
_MASK_RE = re.compile(
    r"(?<![A-Za-z])(?:" + _SOCIONICS_ALTERNATION + r"|(?i:" + _MBTI_ALTERNATION + r"))(?![A-Za-z])"
)


def mask(text: str) -> str:
    """Replace every Socionics (16, 3-letter, case-sensitive/uppercase-only)
    or MBTI (16, 4-letter, case-insensitive) type code in ``text`` with
    :func:`mask_token`."""

    if not text:
        return text
    return _MASK_RE.sub(mask_token(), text)
