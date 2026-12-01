"""``ReportCard`` model and private storage (``09-26-report-generation`` PRD R5, R7).

Assembly (:func:`build`) is a pure function over already-computed pieces
(verdict/candidates from ``sampling.decide``, reasons from ``reasons.
select``, raw samples from ``document_typer``); ``report/runner.py`` is the
only caller that also does I/O (loading the document, calling the typer,
writing the result).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from .. import locale
from ..interview.store import _write_atomic
from . import texts_en, texts_zh
from .reasons import Reason
from .sampling import Candidate, Verdict
from .type_display import get_display

__all__ = ["REPORT_SCHEMA_VERSION", "ReportCard", "build", "load", "store"]

REPORT_SCHEMA_VERSION = "report-card.v2"
# v1 cards (no ``panel`` block) written before the review panel stay loadable.
_READABLE_SCHEMA_VERSIONS = ("report-card.v1", REPORT_SCHEMA_VERSION)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _display_dict(type_code: str | None) -> dict[str, str] | None:
    if type_code is None:
        return None
    return get_display(type_code).to_dict()


def _sample_provenance(sample: Any) -> dict[str, Any]:
    return {
        "index": sample.index,
        "top3": [[type_code, score] for type_code, score in sample.top3] if sample.valid else None,
        "valid": sample.valid,
        "elapsed_ms": sample.elapsed_ms,
    }


@dataclass(frozen=True, slots=True)
class ReportCard:
    """The user's report card (PRD R5): judged type, verbatim-grounded
    reasons, and a probability -- plus a research-only provenance block
    never shown on the report card itself."""

    run_id: str
    generated_at: str
    verdict: Verdict
    candidates: tuple[Candidate, ...]
    reasons: tuple[Reason, ...]
    caveats_zh: tuple[str, ...]
    document_digest: str
    context_digest: str
    model: str
    contract: str
    samples: tuple[dict[str, Any], ...]
    runtime_final_report: Mapping[str, Any] | None
    # Panel summary (``panel.store.card_summary``); ``None`` for v1 cards and
    # when the panel is disabled.
    panel: Mapping[str, Any] | None = None
    # Scribe block (``scribe.result.ScribeResult.card_block``); additive to
    # report-card.v2, ``None`` when the scribe was never attempted.
    scribe: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "run_id": self.run_id,
            "generated_at": self.generated_at,
            "verdict": {**self.verdict.to_dict(), "display": _display_dict(self.verdict.type_code)},
            "candidates": [
                {**candidate.to_dict(), "display": _display_dict(candidate.type_code)}
                for candidate in self.candidates
            ],
            "reasons": [reason.to_dict() for reason in self.reasons],
            "caveats_zh": list(self.caveats_zh),
            "panel": dict(self.panel) if self.panel is not None else None,
            "scribe": dict(self.scribe) if self.scribe is not None else None,
            "provenance": {
                "document_digest": self.document_digest,
                "context_digest": self.context_digest,
                "model": self.model,
                "contract": self.contract,
                "samples": [dict(sample) for sample in self.samples],
                "runtime_final_report": (
                    dict(self.runtime_final_report) if self.runtime_final_report is not None else None
                ),
            },
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ReportCard":
        if value.get("schema_version") not in _READABLE_SCHEMA_VERSIONS:
            raise ValueError(f"report_card.schema_version must be one of {_READABLE_SCHEMA_VERSIONS!r}")
        verdict_raw = value["verdict"]
        provenance = value.get("provenance", {})
        return cls(
            run_id=value["run_id"],
            generated_at=value["generated_at"],
            verdict=Verdict.from_dict(verdict_raw),
            candidates=tuple(Candidate.from_dict(item) for item in value.get("candidates", ())),
            reasons=tuple(Reason.from_dict(item) for item in value.get("reasons", ())),
            caveats_zh=tuple(value.get("caveats_zh", ())),
            document_digest=provenance.get("document_digest"),
            context_digest=provenance.get("context_digest"),
            model=provenance.get("model"),
            contract=provenance.get("contract"),
            samples=tuple(dict(item) for item in provenance.get("samples", ())),
            runtime_final_report=provenance.get("runtime_final_report"),
            panel=value.get("panel"),
            scribe=value.get("scribe"),
        )


def build(
    *,
    run_id: str,
    verdict: Verdict,
    candidates: Sequence[Candidate],
    reasons: Sequence[Reason],
    samples: Sequence[Any],
    document_digest: str,
    context_digest: str,
    model: str,
    contract: str,
    runtime_final_report: Mapping[str, Any] | None,
    panel: Mapping[str, Any] | None = None,
    scribe: Mapping[str, Any] | None = None,
) -> ReportCard:
    """Assemble one :class:`ReportCard`, applying the R4 downgrade rule: a
    ``judged``/``leaning`` verdict with zero surviving reasons is downgraded
    to ``undecided`` with a fixed caveat explaining why -- a vote count with
    no grounded evidence behind it is not something 0.1 reports as fact."""

    final_verdict = verdict
    # ``caveats_zh`` is a historical key name; its content follows the language.
    texts = texts_en if locale.language() == "en" else texts_zh
    caveats = [texts.CAVEAT_SELF_REPORT_BASIS, texts.CAVEAT_RETEST_STABILITY]
    if verdict.kind in ("judged", "leaning") and not reasons:
        final_verdict = Verdict(kind="undecided", type_code=None, share=None)
        caveats = [texts.CAVEAT_NO_REASONS, *caveats]

    return ReportCard(
        run_id=run_id,
        generated_at=_now(),
        verdict=final_verdict,
        candidates=tuple(candidates),
        reasons=tuple(reasons),
        caveats_zh=tuple(caveats),
        document_digest=document_digest,
        context_digest=context_digest,
        model=model,
        contract=contract,
        samples=tuple(_sample_provenance(sample) for sample in samples),
        runtime_final_report=runtime_final_report,
        panel=panel,
        scribe=scribe,
    )


def store(directory: Path, report: ReportCard) -> None:
    """Write ``<run dir>/report.json`` (0600, atomic replace; PRD R7)."""

    payload = json.dumps(report.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    _write_atomic(directory / "report.json", payload)


def load(directory: Path) -> ReportCard | None:
    """The stored report card, or ``None`` if this run has none yet."""

    path = directory / "report.json"
    if not path.exists():
        return None
    return ReportCard.from_dict(json.loads(path.read_text(encoding="utf-8")))
