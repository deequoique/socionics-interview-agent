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

from ...context.document import SubjectDocument
from ...interview.diagnostics import measured
from .client import PanelistAbstained
from .evidence import evidence_bodies, evidence_quote
from .normalize import normalize_output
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

ROUND0_SYSTEM = (
    "你是一名社会人格学（Socionics）评审。请只根据受访者自己的回答判断其类型，输出概率最高的三个类型及各自概率"
    "（概率之和不超过 1）。文档中标注“提问（不是证据）”或以“问:”开头的行是提问文字，不是证据，不能作为引文。"
    "每条理由必须逐字引用文档中受访者的原话（每条理由最多 3 段、每段不超过 200 字），不要改写或概括引文。"
    "生活状况（年龄、职业、家庭、地区等）只是背景，本身不能作为类型证据；只有受访者在具体经历里的做法、反应和想法才算证据。标注“（选择）”的回答是受访者点选了提问方给的选项，选项文字不是受访者的原话，不能作为引文。"
)
DISCUSSION_SYSTEM = (
    "你是一名社会人格学（Socionics）评审，正在与其他匿名评审讨论同一份文档。请只根据受访者自己的回答判断；"
    "提问文字不是证据。你会看到自己上一轮的结论，以及其他评审（以 A/B/C 标记）最新的结论和理由（带编号）。"
    "请决定 keep 或 change：如果第一名与你上一轮不同，必须选 change，并在 changed_because 中给出说服你的理由编号"
    "（reason_ref）或文档中受访者原话的逐字引文（quote）。你也可以在 rebuttals 中用理由编号质疑他人的引文或论证。"
    "引文必须逐字出自受访者的回答。reason_ref 只能填“可引用的理由编号”清单中的编号原文（例如 B-r0-1，不加方括号），"
    "不能引用自己的理由；rebuttals 最多 3 条。"
    "生活状况（年龄、职业、家庭、地区等）只是背景，本身不能作为类型证据；只有受访者在具体经历里的做法、反应和想法才算证据。"
)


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
    return "；".join(f"{item['type']} {item['probability']:.2f}" for item in output["top3"])


def _format_reasons(output: Mapping[str, Any], *, with_ids: bool = True) -> str:
    """Own reasons are shown without ids: ids are for citing *others*, and models
    cited their own when they were visible (2026-11-30 analysis)."""

    lines = []
    for number, reason in enumerate(output["reasons"], start=1):
        tag = f"[{reason['id']}] " if with_ids else f"({number}) "
        lines.append(f"{tag}{reason['type']}：{reason['claim_zh']}")
        lines.extend(f"    引文：「{quote}」" for quote in reason["quotes"])
    return "\n".join(lines) if lines else "（无）"


class Moderator:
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
        return {label: dict(zip(("vendor", "model"), _identity(p))) for label, p in self.panelists.items()}

    # -- prompts ---------------------------------------------------------

    def round0_prompt(self) -> tuple[str, str]:
        return ROUND0_SYSTEM, f"文档如下：\n\n{self.document_text}"

    def discussion_prompt(self, label: str, latest: Mapping[str, Mapping[str, Any]]) -> tuple[str, str]:
        own = latest[label]
        parts = [
            f"你是评审 {label}。",
            f"你上一轮的结论：{_format_position(own)}\n你上一轮的理由：\n{_format_reasons(own, with_ids=False)}",
        ]
        for other in sorted(latest):
            if other == label:
                continue
            parts.append(
                f"评审 {other} 的最新结论：{_format_position(latest[other])}\n评审 {other} 的理由：\n"
                f"{_format_reasons(latest[other])}"
            )
        citable = [r["id"] for other in sorted(latest) if other != label for r in latest[other]["reasons"]]
        parts.append(
            "可引用的理由编号（reason_ref 只能从中选择，不能引用你自己的理由）："
            + (", ".join(citable) if citable else "（无）")
        )
        parts.append(f"文档如下：\n\n{self.document_text}")
        return DISCUSSION_SYSTEM, "\n\n".join(parts)

    # -- running ---------------------------------------------------------

    def run(self) -> PanelOutcome:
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
                pool.submit(contextvars.copy_context().run, self._call_one, round_index, label, latest)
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
