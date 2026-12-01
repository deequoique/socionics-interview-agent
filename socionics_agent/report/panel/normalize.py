"""Lenient normalisation of a panelist's auxiliary fields (task 11-30).

Applied to parsed output *before* validation. It only touches fields that do
not decide a verdict (reason references, list lengths, over-long quotes);
``top3``, ``decision`` and the "a change needs evidence" rule stay strict and
are checked afterwards by ``schemas``. Each adjustment is recorded as a short
tag so ``panel.json`` and the ablation can show how often it happened.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Collection, Mapping
from typing import Any

from .schemas import MAX_QUOTES_PER_REASON, max_quote_chars, MAX_REASONS, MAX_REBUTTALS

__all__ = ["normalize_output", "normalize_reason_ref"]

# Everything that is not a letter, digit or hyphen is wrapper noise around an
# id: brackets, spaces, full-width punctuation, quotes.
_NOISE = re.compile(r"[^0-9A-Za-z-]+")
_ID_IN_TEXT = re.compile(r"[ABC]-r\d+-\d+", re.IGNORECASE)


def normalize_reason_ref(value: Any, known_ids: Collection[str]) -> str | None:
    """The known id that ``value`` names, or ``None``.

    Accepts the id exactly, wrapped in brackets/whitespace/full-width
    punctuation, in any case, or as the only id mentioned in a short phrase.
    A partial id (``B-r``) or prose without an id does not match.
    """

    if not isinstance(value, str):
        return None
    by_folded = {known.casefold(): known for known in known_ids}
    cleaned = _NOISE.sub("", value).casefold()
    if cleaned in by_folded:
        return by_folded[cleaned]
    mentioned = {m.group(0).casefold() for m in _ID_IN_TEXT.finditer(value)}
    if len(mentioned) == 1 and (only := next(iter(mentioned))) in by_folded:
        return by_folded[only]
    return None


def _trim_reasons(output: dict[str, Any], notes: list[str]) -> None:
    reasons = output.get("reasons")
    if not isinstance(reasons, list):
        return
    if len(reasons) > MAX_REASONS:
        del reasons[MAX_REASONS:]
        notes.append("reasons_trimmed")
    for reason in reasons:
        quotes = reason.get("quotes") if isinstance(reason, dict) else None
        if not isinstance(quotes, list):
            continue
        # A quote must stay verbatim, so an over-long one is dropped, not cut.
        limit = max_quote_chars()
        kept = [q for q in quotes if not (isinstance(q, str) and len(q) > limit)]
        if len(kept) != len(quotes):
            notes.append("quote_too_long_dropped")
        if len(kept) > MAX_QUOTES_PER_REASON:
            kept = kept[:MAX_QUOTES_PER_REASON]
            notes.append("quotes_trimmed")
        reason["quotes"] = kept


def _normalize_refs(output: dict[str, Any], known_ids: Collection[str], notes: list[str]) -> None:
    rebuttals = output.get("rebuttals")
    if isinstance(rebuttals, list):
        kept = []
        for rebuttal in rebuttals:
            ref = rebuttal.get("reason_ref") if isinstance(rebuttal, dict) else None
            canonical = normalize_reason_ref(ref, known_ids)
            if canonical is None:
                notes.append("rebuttal_unknown_ref_dropped")
                continue
            if canonical != ref:
                rebuttal["reason_ref"] = canonical
                notes.append("reason_ref_normalized")
            kept.append(rebuttal)
        if len(kept) > MAX_REBUTTALS:
            kept = kept[:MAX_REBUTTALS]
            notes.append("rebuttals_trimmed")
        output["rebuttals"] = kept
    because = output.get("changed_because")
    if isinstance(because, dict) and because.get("reason_ref") is not None:
        canonical = normalize_reason_ref(because["reason_ref"], known_ids)
        if canonical != because["reason_ref"]:
            notes.append("reason_ref_normalized" if canonical is not None else "change_unknown_ref_nulled")
            because["reason_ref"] = canonical


def normalize_output(
    output: Mapping[str, Any], *, known_ids: Collection[str] | None = None
) -> tuple[dict[str, Any], list[str]]:
    """Return ``(normalised copy, tags)``. ``known_ids`` are the reason ids shown
    to this panelist (discussion rounds); ``None`` means round 0 (no refs)."""

    result = copy.deepcopy(dict(output))
    notes: list[str] = []
    _trim_reasons(result, notes)
    if known_ids is not None:
        _normalize_refs(result, known_ids, notes)
    # Tags are a set per turn: counts say how many turns needed each fix.
    return result, sorted(set(notes))
