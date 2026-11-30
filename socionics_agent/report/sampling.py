"""Turn N independent document-typer samples into a verdict and candidate
ranking (``09-26-report-generation`` PRD R3).

Pure: takes a sequence of already-produced ``document_typer.Sample`` values
(or any duck-typed equivalent exposing ``.valid``/``.top3``) and a minimum
share threshold; no I/O, no provider calls, no randomness.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

__all__ = ["Candidate", "Verdict", "decide"]

_VERDICT_KINDS = ("judged", "leaning", "undecided")


@dataclass(frozen=True, slots=True)
class Candidate:
    """One type's aggregate standing across the valid samples (PRD R5)."""

    type_code: str
    share: float
    mean_score: float

    def to_dict(self) -> dict[str, Any]:
        return {"type_code": self.type_code, "share": self.share, "mean_score": self.mean_score}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Candidate":
        return cls(type_code=value["type_code"], share=value["share"], mean_score=value["mean_score"])


@dataclass(frozen=True, slots=True)
class Verdict:
    """The report's headline outcome (PRD R3/R10): ``judged`` when the top
    type's vote share is at least the configured minimum, ``leaning`` when
    it is the unique top type but below that share, ``undecided`` on a tie
    for first place (or when there are no valid samples at all)."""

    kind: str
    type_code: str | None
    share: float | None

    def __post_init__(self) -> None:
        if self.kind not in _VERDICT_KINDS:
            raise ValueError(f"verdict.kind must be one of {_VERDICT_KINDS}")
        if self.kind == "undecided" and (self.type_code is not None or self.share is not None):
            raise ValueError("an undecided verdict must not name a single type_code/share")
        if self.kind != "undecided" and (self.type_code is None or self.share is None):
            raise ValueError("a judged/leaning verdict must name a type_code and share")

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "type_code": self.type_code, "share": self.share}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Verdict":
        return cls(kind=value["kind"], type_code=value.get("type_code"), share=value.get("share"))


def decide(samples: Sequence[Any], min_share: float) -> tuple[Verdict, tuple[Candidate, ...]]:
    """Decide the verdict and rank every type any valid sample mentioned.

    ``share`` is the fraction of *valid* samples (invalid ones are excluded
    from both the numerator and the denominator, PRD R3: "counted, not
    retried individually" describes the runner's retry policy, not this
    pure vote count) ranking a type first; ``mean_score`` averages that
    type's own reported score across every valid sample that named it
    anywhere in its top3 (not just when it was first). Candidates are
    ordered by vote share, then mean score, then type code, all descending
    except the type-code tie-break (ascending, for a stable order).
    """

    valid_samples = [sample for sample in samples if sample.valid]
    if not valid_samples:
        return Verdict(kind="undecided", type_code=None, share=None), ()

    top1_counts: Counter[str] = Counter(sample.top3[0][0] for sample in valid_samples)
    score_sums: dict[str, float] = {}
    score_counts: dict[str, int] = {}
    for sample in valid_samples:
        for type_code, score in sample.top3:
            score_sums[type_code] = score_sums.get(type_code, 0.0) + score
            score_counts[type_code] = score_counts.get(type_code, 0) + 1

    total_valid = len(valid_samples)

    def _mean_score(type_code: str) -> float:
        return score_sums[type_code] / score_counts[type_code]

    def _share(type_code: str) -> float:
        return top1_counts.get(type_code, 0) / total_valid

    candidates = tuple(
        Candidate(type_code=type_code, share=_share(type_code), mean_score=_mean_score(type_code))
        for type_code in sorted(
            score_sums, key=lambda code: (-_share(code), -_mean_score(code), code)
        )
    )

    ranked = top1_counts.most_common()
    top_type, top_count = ranked[0]
    tied_for_first = len(ranked) > 1 and ranked[1][1] == top_count
    top_share = top_count / total_valid

    if tied_for_first:
        return Verdict(kind="undecided", type_code=None, share=None), candidates
    if top_share >= min_share:
        return Verdict(kind="judged", type_code=top_type, share=top_share), candidates
    return Verdict(kind="leaning", type_code=top_type, share=top_share), candidates
