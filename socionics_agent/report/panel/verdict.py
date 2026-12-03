"""Turn the panel's final positions into a verdict (PRD R7, R8).

Votes are the final top-1 of each valid panelist. A strict majority of the
valid panelists is ``judged`` (3-0, 2-1, 2-0); anything else is ``leaning``
on the top-voted type with the highest mean probability (absent from a panelist's
top-3 counts as 0; ties go to the type code). ``Verdict.share`` equals the verdict
type's candidate share (mean over all valid panelists, absent = 0), so the
card shows one consistent probability.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ...context.document import SubjectDocument
from .. import reasons as reasons_module
from ..reasons import Reason
from ..sampling import Candidate, Verdict
from .evidence import filter_evidence_quotes

__all__ = ["PanelVerdict", "decide_panel"]

_MAX_CANDIDATES = 3


@dataclass(frozen=True)
class PanelVerdict:
    """The panel's verdict with its candidates, vote split, minority view and reasons."""

    verdict: Verdict
    candidates: tuple[Candidate, ...]
    agreement: str  # "3-0" | "2-1" | "1-1-1" | "2-0" | "1-1"
    votes: dict[str, str]  # label -> final top-1
    minority: dict[str, Any] | None  # {"labels", "type", "reasons": [{"claim_zh", "quotes"}]}
    disagreement: tuple[dict[str, str], ...]  # leaning only: [{"label", "type"}]
    reasons: tuple[Reason, ...]

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form of the verdict for the report card and ``panel.json``."""
        return {
            "verdict": self.verdict.to_dict(),
            "candidates": [c.to_dict() for c in self.candidates],
            "agreement": self.agreement,
            "votes": dict(self.votes),
            "minority": self.minority,
            "disagreement": [dict(item) for item in self.disagreement],
            "reasons": [r.to_dict() for r in self.reasons],
        }


@dataclass(frozen=True)
class _PanelReason:
    type_code: str
    claim_zh: str
    quotes: tuple[str, ...]


@dataclass(frozen=True)
class _PanelSample:
    """Duck-types ``document_typer.Sample`` for ``reasons.select``; one per
    panelist, so reason frequency is measured in panelists."""

    index: int
    top3: tuple[tuple[str, float], ...]
    reasons: tuple[_PanelReason, ...]
    valid: bool = True


def _sample_for(index: int, output: Mapping[str, Any], document: SubjectDocument) -> _PanelSample:
    return _PanelSample(
        index=index,
        top3=tuple((item["type"], item["probability"]) for item in output["top3"]),
        reasons=tuple(
            _PanelReason(r["type"], r["claim_zh"], filter_evidence_quotes(r["quotes"], document))
            for r in output["reasons"]
        ),
    )


def _agreement(counts: Sequence[int]) -> str:
    ordered = sorted(counts, reverse=True)
    return "-".join(str(c) for c in (ordered if len(ordered) > 1 else [ordered[0], 0]))


def decide_panel(
    final: Mapping[str, Mapping[str, Any]],
    document: SubjectDocument,
    document_text: str,
    manifest: Sequence[Any],
) -> PanelVerdict:
    """``final`` is ``PanelOutcome.final`` (label -> latest valid output);
    it must hold at least two panelists."""

    if len(final) < 2:
        raise ValueError("a panel verdict needs at least two valid panelists")
    labels = sorted(final)
    votes = {label: final[label]["top3"][0]["type"] for label in labels}
    counts = Counter(votes.values())
    total = len(labels)

    listed: dict[str, list[float]] = {}
    for output in final.values():
        for item in output["top3"]:
            listed.setdefault(item["type"], []).append(item["probability"])
    mean_all = {code: sum(values) / total for code, values in listed.items()}
    candidates = tuple(
        Candidate(type_code=code, share=mean_all[code], mean_score=mean_all[code])
        for code in sorted(mean_all, key=lambda c: (-mean_all[c], c))[:_MAX_CANDIDATES]
    )

    top_type, top_count = counts.most_common(1)[0]
    majority = top_count * 2 > total
    if majority:
        verdict_type = top_type
        kind = "judged"
    else:
        kind = "leaning"
        verdict_type = sorted(counts, key=lambda c: (-mean_all[c], c))[0]
    verdict = Verdict(kind=kind, type_code=verdict_type, share=mean_all[verdict_type])

    minority = None
    disagreement: tuple[dict[str, str], ...] = ()
    if kind == "judged" and top_count < total:
        dissenters = [label for label in labels if votes[label] != verdict_type]
        minority = {
            "labels": dissenters,
            "type": votes[dissenters[0]],
            "reasons": [
                {"claim_zh": r.claim_zh, "quotes": list(r.quotes)}
                for label in dissenters
                for r in _sample_for(0, final[label], document).reasons
                if r.quotes
            ],
        }
    elif kind == "leaning":
        disagreement = tuple({"label": label, "type": votes[label]} for label in labels)

    samples = [_sample_for(index, final[label], document) for index, label in enumerate(labels)]
    selected = reasons_module.select(samples, verdict, document_text, manifest)
    return PanelVerdict(
        verdict=verdict,
        candidates=candidates,
        agreement=_agreement(list(counts.values())),
        votes=votes,
        minority=minority,
        disagreement=disagreement,
        reasons=selected,
    )
