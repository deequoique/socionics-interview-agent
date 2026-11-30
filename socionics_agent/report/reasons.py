"""Verbatim-verified, deduplicated reasons for the report's verdict type
(``09-26-report-generation`` PRD R4).

Pure: no I/O, no provider calls. ``document_text``/``manifest`` are exactly
what ``context.render.render_full`` already produced for the samples
(``RenderedContext.text``/``.manifest``) -- this module only re-derives
*where* each manifest entry landed inside ``text`` (``render_full`` itself
never returns per-segment offsets, only lengths) so a surviving quote can be
attributed back to the segment it came from.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ..context.render import _SEPARATOR as _RENDER_SEPARATOR
from ..interview.observations import locate_verbatim_span
from .sampling import Verdict

__all__ = ["Quote", "Reason", "select"]

_MAX_REASONS = 5  # PRD R4: "keep the 3-5 most frequent" -- an upper cap, never padded up to 3.
_MAX_QUOTES_PER_REASON = 3
_TRAILING_PUNCTUATION = "。，！？.,!?；;、…"


@dataclass(frozen=True, slots=True)
class Quote:
    text: str
    segment_ref: str | None

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "segment_ref": self.segment_ref}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Quote":
        return cls(text=value["text"], segment_ref=value.get("segment_ref"))


@dataclass(frozen=True, slots=True)
class Reason:
    claim_zh: str
    quotes: tuple[Quote, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"claim_zh": self.claim_zh, "quotes": [quote.to_dict() for quote in self.quotes]}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Reason":
        return cls(claim_zh=value["claim_zh"], quotes=tuple(Quote.from_dict(item) for item in value.get("quotes", ())))


@dataclass(frozen=True, slots=True)
class _Occurrence:
    sample_index: int
    claim_zh: str
    text: str
    start: int
    end: int
    segment_ref: str | None


def _segment_spans(text: str, manifest: Sequence[Any]) -> list[tuple[str, int, int]]:
    """Recompute each *included* manifest entry's ``(start, end)`` offset
    inside ``text``.

    ``render_full`` joins ``[header_line, *included_blocks]`` with a fixed
    separator, in manifest order, and each entry's ``chars`` is that
    segment's own full rendered-block length -- so the header's own length
    is exactly ``len(text)`` minus every included entry's ``chars`` plus one
    separator each; no private render internals beyond the separator
    constant itself need to be re-run to recover the header length.
    """

    included = [entry for entry in manifest if entry.included]
    if not included:
        return []
    separator_total = len(included) * len(_RENDER_SEPARATOR)
    header_len = len(text) - sum(entry.chars for entry in included) - separator_total
    spans: list[tuple[str, int, int]] = []
    offset = header_len
    for entry in included:
        offset += len(_RENDER_SEPARATOR)
        start = offset
        end = start + entry.chars
        spans.append((entry.segment_id, start, end))
        offset = end
    return spans


def _segment_ref_for_offset(offset: int, spans: Sequence[tuple[str, int, int]]) -> str | None:
    for segment_id, start, end in spans:
        if start <= offset < end:
            return segment_id
    return None


def _tied_leader_types(samples: Sequence[Any]) -> frozenset[str]:
    valid_samples = [sample for sample in samples if sample.valid and sample.top3]
    if not valid_samples:
        return frozenset()
    counts = Counter(sample.top3[0][0] for sample in valid_samples)
    top_count = counts.most_common(1)[0][1]
    return frozenset(type_code for type_code, count in counts.items() if count == top_count)


def _allowed_types_and_pool(samples: Sequence[Any], verdict: Verdict) -> tuple[frozenset[str], list[Any]]:
    """Which samples' reasons are eligible, and which reason ``type`` values
    among them count (PRD R4): normally the samples that voted for the
    verdict type, filtered to reasons naming that same type; on a tie
    (``undecided``), every valid sample, filtered to reasons naming one of
    the tied leading types (there is no single "the verdict type" to filter
    to when the vote is genuinely split between two or more types)."""

    if verdict.kind != "undecided":
        allowed_types = frozenset({verdict.type_code})
        pool = [sample for sample in samples if sample.valid and sample.top3 and sample.top3[0][0] == verdict.type_code]
        return allowed_types, pool
    allowed_types = _tied_leader_types(samples)
    pool = [sample for sample in samples if sample.valid]
    return allowed_types, pool


def _collect_occurrences(
    pool: Sequence[Any], allowed_types: frozenset[str], document_text: str, spans: Sequence[tuple[str, int, int]],
) -> list[_Occurrence]:
    occurrences: list[_Occurrence] = []
    for sample in pool:
        for reason in sample.reasons:
            if reason.type_code not in allowed_types:
                continue
            for quote in reason.quotes:
                located = locate_verbatim_span(quote, document_text)
                if located is None:
                    continue
                start = document_text.find(located)
                if start == -1:  # pragma: no cover - locate_verbatim_span guarantees a substring
                    continue
                occurrences.append(
                    _Occurrence(
                        sample_index=sample.index,
                        claim_zh=reason.claim_zh,
                        text=located,
                        start=start,
                        end=start + len(located),
                        segment_ref=_segment_ref_for_offset(start, spans),
                    )
                )
    return occurrences


def _cluster_by_overlap(occurrences: Sequence[_Occurrence]) -> list[list[_Occurrence]]:
    """Group occurrences whose located spans overlap into one cluster
    (PRD R4 "dedupe by quote overlap"): two reasons (from the same or
    different samples) that both cite the same or an overlapping stretch of
    the document are treated as the same underlying piece of evidence
    rather than counted twice."""

    ordered = sorted(occurrences, key=lambda item: (item.start, item.end))
    clusters: list[list[_Occurrence]] = []
    cluster_end = None
    for occurrence in ordered:
        if clusters and cluster_end is not None and occurrence.start < cluster_end:
            clusters[-1].append(occurrence)
            cluster_end = max(cluster_end, occurrence.end)
        else:
            clusters.append([occurrence])
            cluster_end = occurrence.end
    return clusters


def _quote_key(text: str) -> str:
    return text.strip().rstrip(_TRAILING_PUNCTUATION + " \t\r\n")


def _dedupe_quotes(kept: Sequence[Quote], incoming: Sequence[Quote]) -> list[Quote]:
    """Add ``incoming`` to ``kept``, dropping any quote fully contained in
    another one (compared without surrounding whitespace and trailing
    punctuation). The longer quote survives, takes the earlier position and
    keeps its own ``segment_ref``; merely overlapping quotes are both kept."""

    result = list(kept)
    for quote in incoming:
        key = _quote_key(quote.text)
        if any(key in _quote_key(existing.text) for existing in result):
            continue
        contained = [i for i, existing in enumerate(result) if _quote_key(existing.text) in key]
        if contained:
            result[contained[0]] = quote
            result = [item for i, item in enumerate(result) if i not in contained[1:]]
        else:
            result.append(quote)
    return result


def _reason_from_cluster(cluster: Sequence[_Occurrence]) -> tuple[Reason, int]:
    claim_counts = Counter(item.claim_zh for item in cluster)
    claim_zh = claim_counts.most_common(1)[0][0]
    quotes: list[Quote] = []
    for item in cluster:
        quotes = _dedupe_quotes(quotes, [Quote(text=item.text, segment_ref=item.segment_ref)])
    # The cap is applied once, after de-duplication (and again after merging
    # identical claims), so a dropped fragment never costs a slot.
    quotes = quotes[:_MAX_QUOTES_PER_REASON]
    frequency = len({item.sample_index for item in cluster})
    return Reason(claim_zh=claim_zh, quotes=tuple(quotes)), frequency


def select(samples: Sequence[Any], verdict: Verdict, document_text: str, manifest: Sequence[Any]) -> tuple[Reason, ...]:
    """Select the 3-5 most frequent verbatim-grounded reasons for ``verdict``.

    Every surviving quote is verified against ``document_text`` with
    ``observations.locate_verbatim_span`` and rewritten to the exact located
    substring; a quote that cannot be located verbatim is dropped, and a
    reason left with zero surviving quotes vanishes entirely (never
    reaches the output). Fewer than 3 reasons is returned as-is when fewer
    than 3 distinct pieces of evidence survive -- this function never
    invents a reason to pad the count.
    """

    allowed_types, pool = _allowed_types_and_pool(samples, verdict)
    if not allowed_types or not pool:
        return ()
    spans = _segment_spans(document_text, manifest)
    occurrences = _collect_occurrences(pool, allowed_types, document_text, spans)
    if not occurrences:
        return ()
    clusters = _cluster_by_overlap(occurrences)
    scored = _merge_identical_claims([_reason_from_cluster(cluster) for cluster in clusters])
    scored.sort(key=lambda pair: (-pair[1], pair[0].claim_zh))
    return tuple(reason for reason, _frequency in scored[:_MAX_REASONS])


def _merge_identical_claims(scored: Sequence[tuple[Reason, int]]) -> list[tuple[Reason, int]]:
    """Fold clusters that carry the same ``claim_zh`` into one reason.

    Overlap clustering separates evidence by *where* it sits in the document,
    so one claim supported by two distant quotes would otherwise appear twice
    on the report card (live walkthrough finding). The merged reason keeps up
    to ``_MAX_QUOTES_PER_REASON`` distinct quotes in first-seen order and the
    larger frequency of its parts.
    """

    merged: dict[str, tuple[list[Quote], int]] = {}
    order: list[str] = []
    for reason, frequency in scored:
        if reason.claim_zh not in merged:
            merged[reason.claim_zh] = ([], 0)
            order.append(reason.claim_zh)
        quotes, best = merged[reason.claim_zh]
        merged[reason.claim_zh] = (_dedupe_quotes(quotes, reason.quotes), max(best, frequency))
    return [
        (Reason(claim_zh=claim, quotes=tuple(merged[claim][0][:_MAX_QUOTES_PER_REASON])), merged[claim][1])
        for claim in order
    ]
