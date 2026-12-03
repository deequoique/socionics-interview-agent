"""Deterministic PII redaction applied before text is stored or sent anywhere.

Validators (Chinese ID checksum, Luhn) live here, not in the rules file: they
are algorithms, not wording. Placeholders contain no digits (and no ``@``), so a
redacted text never re-matches any of the patterns below.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re
import unicodedata
from typing import Callable

from ..locale import pick

PLACEHOLDERS = {
    "email": "[邮箱]",
    "cn_id": "[身份证号]",
    "bank_card": "[银行卡号]",
    "phone": "[手机号]",
    "nric": "[证件号]",
}
PLACEHOLDERS_EN = {
    "email": "[email]",
    "cn_id": "[national ID]",
    "bank_card": "[bank card]",
    "phone": "[phone]",
    "nric": "[ID number]",
}


def placeholders() -> dict[str, str]:
    """Placeholders in the current language. They reach the transcript, the model input and the
    judge prompt, so all three must read the same table."""

    return pick({"zh": PLACEHOLDERS, "en": PLACEHOLDERS_EN})

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"

_EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_CN_ID_RE = re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])")
_CARD_RE = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_CN_MOBILE_RE = re.compile(r"(?<!\d)(?:\+?86[ -]?)?1[3-9]\d{9}(?!\d)")
_SG_MOBILE_RE = re.compile(r"(?<!\d)(?<!\d[ -])(?:\+65[ -]?)?[89]\d{3}[ -]?\d{4}(?!\d)")
_NRIC_RE = re.compile(r"(?<![A-Za-z0-9])[STFGMstfgm]\d{7}[A-Za-z](?![A-Za-z0-9])")

# v2 patterns tolerate separators (space, ``-``, ``.``) between digits. Python's
# ``\d`` already matches full-width digits; validators NFKC the match first.
_SEP = r"[ \-.]?"
_V2_CN_ID_RE = re.compile(rf"(?<![0-9A-Za-z])\d(?:{_SEP}\d){{16}}{_SEP}[\dXx](?![0-9A-Za-z])")
_V2_CARD_RE = re.compile(rf"(?<!\d)\d(?:{_SEP}\d){{12,18}}(?!\d)")
_V2_CN_MOBILE_RE = re.compile(
    rf"(?<!\d)(?<!\d[ \-.])(?:[+＋]?[8８][6６]{_SEP})?[1１]{_SEP}[3-9３-９](?:{_SEP}\d){{9}}(?!\d)")
_V2_SG_MOBILE_RE = re.compile(
    rf"(?<!\d)(?<!\d[ \-.])(?:[+＋][6６][5５]{_SEP})?[89８９](?:{_SEP}\d){{7}}(?!\d)")
_V2_NRIC_RE = re.compile(r"(?<![A-Za-z0-9])[STFGMstfgm][ \-]?\d{7}[ \-]?[A-Za-z](?![A-Za-z0-9])")


def valid_cn_id(candidate: str) -> bool:
    """18-digit resident ID: plausible date part and correct check character."""

    if len(candidate) != 18 or not candidate[:17].isdigit():
        return False
    year, month, day = int(candidate[6:10]), int(candidate[10:12]), int(candidate[12:14])
    if not (1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
        return False
    total = sum(int(digit) * weight for digit, weight in zip(candidate[:17], _ID_WEIGHTS))
    return _ID_CHECK[total % 11] == candidate[17].upper()


def luhn_valid(digits: str) -> bool:
    """Luhn checksum for 13-19 digit numbers; keeps ordinary long numbers from being redacted as bank cards."""
    if not digits.isdigit() or not 13 <= len(digits) <= 19:
        return False
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


@dataclass(frozen=True)
class Redaction:
    """Result of PII redaction: the text with placeholders and a count per PII kind (never the values)."""

    text: str
    counts: dict[str, int] = field(default_factory=dict)


def _compact(raw: str) -> str:
    """Digits-and-letters form of a match: NFKC, separators dropped."""

    return re.sub(r"[ \-.]", "", unicodedata.normalize("NFKC", raw))


def redact(text: str, *, legacy: bool = False) -> Redaction:
    """Replace PII with placeholders; counts carry kinds only, never values.

    ``legacy=True`` keeps the v1 patterns (no separator tolerance); it exists
    only so the evaluation can reproduce the v1 baseline.
    """

    counts: Counter[str] = Counter()
    # The frozen v1 baseline always uses the Chinese placeholders it was measured with.
    table = PLACEHOLDERS if legacy else placeholders()

    def apply(pattern: re.Pattern[str], kind: str, valid: Callable[[str], bool] | None = None) -> None:
        nonlocal text

        def replace(match: re.Match[str]) -> str:
            if valid is not None and not valid(match.group(0)):
                return match.group(0)
            counts[kind] += 1
            return table[kind]

        text = pattern.sub(replace, text)

    apply(_EMAIL_RE, "email")
    if legacy:
        apply(_CN_ID_RE, "cn_id", valid_cn_id)
        # CN mobile before card: an unspaced "+86 1…" run is Luhn-valid by chance
        # often enough; the digit-boundary lookarounds keep real cards out of it.
        apply(_CN_MOBILE_RE, "phone")
        apply(_CARD_RE, "bank_card", lambda raw: luhn_valid(re.sub(r"[ -]", "", raw)))
        apply(_SG_MOBILE_RE, "phone")
        apply(_NRIC_RE, "nric")
        return Redaction(text, dict(counts))
    apply(_V2_CN_ID_RE, "cn_id", lambda raw: valid_cn_id(_compact(raw)))
    apply(_V2_CN_MOBILE_RE, "phone")
    apply(_V2_CARD_RE, "bank_card", lambda raw: luhn_valid(_compact(raw)))
    apply(_V2_SG_MOBILE_RE, "phone")
    apply(_V2_NRIC_RE, "nric")
    return Redaction(text, dict(counts))


__all__ = ["PLACEHOLDERS", "PLACEHOLDERS_EN", "Redaction", "placeholders", "luhn_valid", "redact", "valid_cn_id"]
