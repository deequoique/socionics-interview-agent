"""English-report guard against Chinese in model-written free text.

The ``*_zh`` JSON keys pull some models into Chinese even when the prompt asks
for English (live finding, 2026-12-01). Under the English locale a CJK
character in a *model-authored* field is a validation problem; quotes are the
user's verbatim words and are never checked. Under ``zh`` nothing happens.
"""

from __future__ import annotations

import re
from typing import Any

from .. import locale

__all__ = ["has_cjk", "enforced"]

_CJK = re.compile(r"[一-鿿]")


def enforced() -> bool:
    return locale.language() == "en"


def has_cjk(value: Any) -> bool:
    return isinstance(value, str) and _CJK.search(value) is not None
