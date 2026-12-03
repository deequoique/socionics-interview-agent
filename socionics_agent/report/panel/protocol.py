"""Deterministic moderator for the review panel (no LLM involved).

Round 0 is independent typing. Rounds 1-2 are an anonymous discussion in
which panelists see the others' latest top-3 and reasons under labels A/B/C
(never vendor names) and answer keep/change. The moderator stops as soon as
every valid panelist's top-1 agrees, or after ``MAX_ROUNDS``.
"""

from __future__ import annotations

import contextvars
import hashlib
import random
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from ... import locale
from ...context.document import SubjectDocument
from ...interview.diagnostics import measured
from .client import PanelistAbstained
from .evidence import evidence_bodies, evidence_quote
from .normalize import normalize_output
from .prompts import ZH_DISCUSSION_SYSTEM, ZH_ROUND0_SYSTEM, discussion_system, round0_system, scaffold
from .schemas import discussion_schema, round0_schema, validate_discussion, validate_round0

__all__ = [
    "FALLBACK_TOO_FEW_VALID",
    "MAX_ROUNDS",
    "Moderator",
    "PanelOutcome",
    "PanelTurn",
    "assign_labels",
]

MAX_ROUNDS = 2
LABELS = ("A", "B", "C")
FALLBACK_TOO_FEW_VALID = "fewer_than_two_valid_panelists"
MIN_VALID_PANELISTS = 2

# Chinese prompts under their old names; the live prompts come from
# ``prompts.round0_system()`` / ``discussion_system()`` in the current language.
ROUND0_SYSTEM = ZH_ROUND0_SYSTEM
DISCUSSION_SYSTEM = ZH_DISCUSSION_SYSTEM


@dataclass(frozen=True)
class PanelTurn:
    """One panelist's result in one round (valid output or abstention)."""

    round: int
    label: str
    status: str  # "valid" | "abstained"
    output: dict[str, Any] | None = None
    error_code: str | None = None
    error_detail: str | None = None  # <= 200 chars; diagnostics only (panel.json), never the report card
    repaired: bool = False
    elapsed_ms: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    retries: int = 0  # transient provider errors retried before this result
    normalized: tuple[str, ...] = ()  # tags of auxiliary-field fixes (see normalize.py)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form of one panelist turn, for ``panel.json``."""
        return {
            "round": self.round,
            "label": self.label,
            "status": self.status,
            "output": self.output,
            "error_code": self.error_code,
            "error_detail": self.error_detail,
            "repaired": self.repaired,
            "elapsed_ms": self.elapsed_ms,
            "usage": dict(self.usage),
            "retries": self.retries,
            "normalized": list(self.normalized),
        }


@dataclass(frozen=True)
class PanelOutcome:
    """Everything the moderator produced. ``final`` maps label -> the latest
    valid output (empty when the runner must fall back)."""

    run_id: str
    labels: dict[str, dict[str, str]]  # label -> {"vendor", "model"}
    rounds: tuple[tuple[PanelTurn, ...], ...]
    final: dict[str, dict[str, Any]]
    changes: tuple[dict[str, Any], ...]
    stopped_reason: str  # "agreement" | "max_rounds" | "fallback"
    fallback_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form of the whole discussion, for ``panel.json``."""
        return {
            "run_id": self.run_id,
            "labels": self.labels,
            "rounds": [[turn.to_dict() for turn in turns] for turns in self.rounds],
            "final": self.final,
            "changes": list(self.changes),
            "stopped_reason": self.stopped_reason,
            "fallback_reason": self.fallback_reason,
        }


def _identity(panelist: Any) -> tuple[str, str]:
    slot = getattr(panelist, "slot", None)
    source = slot if slot is not None else panelist
    return source.vendor, source.model


def assign_labels(run_id: str, panelists: Sequence[Any]) -> dict[str, Any]:
    """Label -> panelist, shuffled with a seed derived from ``run_id`` only
    (input order does not matter), so a resumed run keeps its labels."""

    ordered = sorted(panelists, key=_identity)
    random.Random(int(hashlib.sha256(run_id.encode("utf-8")).hexdigest(), 16)).shuffle(ordered)
    return dict(zip(LABELS, ordered))


def _top1(output: Mapping[str, Any]) -> str:
    return output["top3"][0]["type"]


def _with_reason_ids(output: Mapping[str, Any], label: str, round_index: int) -> dict[str, Any]:
    result = dict(output)
    result["reasons"] = [
        {"id": f"{label}-r{round_index}-{i}", **reason} for i, reason in enumerate(output["reasons"], start=1)
    ]
    return result


def _format_position(output: Mapping[str, Any]) -> str:
    return scaffold()["position_joiner"].join(f"{item['type']} {item['probability']:.2f}" for item in output["top3"])


def _format_reasons(output: Mapping[str, Any], *, with_ids: bool = True) -> str:
    """Own reasons are shown without ids: ids are for citing *others*, and models
    cited their own when they were visible (2026-11-30 analysis)."""

    text = scaffold()
    lines = []
    for number, reason in enumerate(output["reasons"], start=1):
        tag = f"[{reason['id']}] " if with_ids else f"({number}) "
        lines.append(text["reason_line"].format(tag=tag, type=reason["type"], claim=reason["claim_zh"]))
        lines.extend(text["quote_line"].format(quote=quote) for quote in reason["quotes"])
    return "\n".join(lines) if lines else text["none"]


class Moderator:
    """Deterministic moderator: runs round 0 and the discussion rounds and records the outcome.

    Panelists are called in parallel within a round and addressed only by anonymous labels.
    """

    def __init__(
        self,
        run_id: str,
        panelists: Sequence[Any],
        *,
        document: SubjectDocument,
        document_text: str,
        max_rounds: int = MAX_ROUNDS,
    ) -> None:
        self.run_id = run_id
        self.panelists = assign_labels(run_id, panelists)
        self.document_text = document_text
        self.max_rounds = max_rounds
        self._bodies = evidence_bodies(document)

    @property
    def labels(self) -> dict[str, dict[str, str]]:
        """Label to ``{vendor, model}`` mapping, recorded for audit but never shown to panelists."""
        return {label: dict(zip(("vendor", "model"), _identity(p))) for label, p in self.panelists.items()}

    # -- prompts ---------------------------------------------------------

    def round0_prompt(self) -> tuple[str, str]:
        """The (system, user) prompt for independent typing from the document alone."""
        return round0_system(), scaffold()["document_intro"].format(document=self.document_text)

    def discussion_prompt(self, label: str, latest: Mapping[str, Mapping[str, Any]]) -> tuple[str, str]:
        """The (system, user) prompt for one panelist: own position, the others' positions, and the reason ids it may cite."""
        text = scaffold()
        own = latest[label]
        parts = [
            text["you_are"].format(label=label),
            text["own_position"].format(position=_format_position(own), reasons=_format_reasons(own, with_ids=False)),
        ]
        for other in sorted(latest):
            if other == label:
                continue
            parts.append(
                text["other_position"].format(
                    label=other, position=_format_position(latest[other]), reasons=_format_reasons(latest[other])
                )
            )
        citable = [r["id"] for other in sorted(latest) if other != label for r in latest[other]["reasons"]]
        parts.append(text["citable"].format(ids=", ".join(citable) if citable else text["none"]))
        parts.append(text["document_intro"].format(document=self.document_text))
        return discussion_system(), "\n\n".join(parts)

    # -- running ---------------------------------------------------------

    def run(self) -> PanelOutcome:
        """Run the panel and return the outcome.

        Falls back when too few round-0 answers are valid; stops early on top-1 agreement, drops panelists that fail a round, and records every position change with its stated reason.
        """
        round0 = self._run_round(0, list(self.panelists), None)
        rounds: list[tuple[PanelTurn, ...]] = [tuple(round0)]
        latest = {t.label: t.output for t in round0 if t.status == "valid"}
        if len(latest) < MIN_VALID_PANELISTS:
            return self._outcome(rounds, {}, [], "fallback", FALLBACK_TOO_FEW_VALID)
        active = set(latest)
        changes: list[dict[str, Any]] = []
        stopped = "max_rounds"
        for round_index in range(1, self.max_rounds + 1):
            if len({_top1(output) for output in latest.values()}) == 1:
                stopped = "agreement"
                break
            if len(active) < MIN_VALID_PANELISTS:
                break
            turns = self._run_round(round_index, sorted(active), dict(latest))
            rounds.append(tuple(turns))
            for turn in turns:
                if turn.status != "valid":
                    active.discard(turn.label)
                    continue
                previous = latest[turn.label]
                if _top1(turn.output) != _top1(previous):
                    because = turn.output["changed_because"]
                    changes.append(
                        {
                            "round": round_index,
                            "label": turn.label,
                            "from": _top1(previous),
                            "to": _top1(turn.output),
                            "because": {"reason_ref": because["reason_ref"], "quote": because["quote"]},
                        }
                    )
                latest[turn.label] = turn.output
        else:
            if len({_top1(output) for output in latest.values()}) == 1:
                stopped = "agreement"
        return self._outcome(rounds, latest, changes, stopped, None)

    def _outcome(self, rounds, final, changes, stopped, fallback) -> PanelOutcome:
        return PanelOutcome(
            run_id=self.run_id,
            labels=self.labels,
            rounds=tuple(rounds),
            final=dict(final),
            changes=tuple(changes),
            stopped_reason=stopped,
            fallback_reason=fallback,
        )

    def _run_round(
        self, round_index: int, labels: Sequence[str], latest: dict[str, dict[str, Any]] | None
    ) -> list[PanelTurn]:
        with ThreadPoolExecutor(max_workers=max(1, len(labels))) as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, locale.bound(self._call_one), round_index, label, latest)
                for label in labels
            ]
            return [future.result() for future in futures]

    def _call_one(self, round_index: int, label: str, latest: dict[str, dict[str, Any]] | None) -> PanelTurn:
        panelist = self.panelists[label]
        if latest is None:
            system, user = self.round0_prompt()
            schema, name, validator = round0_schema(), "panel_round0", validate_round0
        else:
            system, user = self.discussion_prompt(label, latest)
            previous_top1 = _top1(latest[label])
            other_ids = {r["id"] for other, out in latest.items() if other != label for r in out["reasons"]}

            def validator(output: Mapping[str, Any]) -> None:
                validate_discussion(
                    output,
                    previous_top1=previous_top1,
                    other_reason_ids=other_ids,
                    quote_is_evidence=lambda quote: evidence_quote(quote, self._bodies) is not None,
                )

            schema, name = discussion_schema(), "panel_discussion"
        if latest is None:
            normalizer = normalize_output
        else:
            def normalizer(output: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
                return normalize_output(output, known_ids=other_ids)
        try:
            with measured(f"panel_r{round_index}_{label}"):
                result = panelist.call(system, user, schema, name, semantic_validator=validator, normalizer=normalizer)
        except PanelistAbstained as exc:
            return PanelTurn(round=round_index, label=label, status="abstained", error_code=exc.error_code,
                             error_detail=(exc.detail or None) and exc.detail[:200], retries=exc.retries)
        return PanelTurn(
            round=round_index,
            label=label,
            status="valid",
            output=_with_reason_ids(result.output, label, round_index),
            repaired=result.repaired,
            elapsed_ms=result.elapsed_ms,
            usage=dict(result.usage),
            retries=result.retries,
            normalized=tuple(result.normalized),
        )
