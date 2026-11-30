"""Extension seam for verified Gulenko dichotomies.

The A1-skeleton must not invent mappings.  This module defines the boundary
that a later, source-backed implementation can fill after formal source,
translation, model scope, and disputed claims have been reviewed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence

from .schemas import CandidateState, EvidenceItem


@dataclass(frozen=True, slots=True)
class DichotomySpec:
    """A source-backed dichotomy definition, with no assumed type mapping."""

    dichotomy_id: str
    display_name: str
    source_ref: str
    model_scope: str
    claim_status: str


@dataclass(frozen=True, slots=True)
class DichotomyObservation:
    dichotomy_id: str
    value: str
    confidence: str
    evidence_ids: tuple[str, ...]
    unresolved: bool = False


class DichotomyProvider(Protocol):
    """Optional provider consulted by a future formal A1 implementation."""

    def specifications(self) -> Sequence[DichotomySpec]:
        """Return only reviewed, versioned dichotomy specifications."""

    def observe(
        self,
        *,
        candidates: Sequence[CandidateState],
        evidence: Sequence[EvidenceItem],
    ) -> Sequence[DichotomyObservation]:
        """Produce evidence-grounded observations without changing candidates."""


class NoDichotomyProvider:
    """Explicit A1-skeleton provider; it intentionally performs no mapping."""

    def specifications(self) -> tuple[DichotomySpec, ...]:
        return ()

    def observe(
        self,
        *,
        candidates: Sequence[CandidateState],
        evidence: Sequence[EvidenceItem],
    ) -> tuple[DichotomyObservation, ...]:
        return ()


__all__ = [
    "DichotomyObservation",
    "DichotomyProvider",
    "DichotomySpec",
    "NoDichotomyProvider",
]
