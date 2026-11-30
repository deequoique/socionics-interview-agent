"""Offline stand-ins for the panel ablation: synthetic records, a fake typer
and fake panelists. No participant data; used by tests and ``--fake``.

The fakes are deterministic functions of the respondent id and run name, so a
run is reproducible, two runs can disagree (stability < 1) and the panel
exhibits both unanimous documents and a discussion where one panelist changes
its mind citing another panelist's reason id.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

from ..constants import SOCIONICS_TYPES
from ..report.panel.client import PanelistResult
from .corpus import NormalizedRecord

__all__ = ["FakeTyper", "SyntheticPanelist", "fake_panelists", "synthetic_labels", "synthetic_records"]

_REASON_REF = re.compile(r"\[([ABC]-r\d+-\d+)\]")
_OWN_LABEL = re.compile(r"你是评审 ([ABC])")


def _h(*parts: str) -> int:
    return int(hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest(), 16)


def _type(index: int) -> str:
    return SOCIONICS_TYPES[index % len(SOCIONICS_TYPES)]


def synthetic_records(count: int = 3) -> list[NormalizedRecord]:
    return [
        NormalizedRecord.from_dict({
            "respondent_id": f"synthetic_{i:02d}",
            "answers": [{"question_id": f"q0{q}", "text": f"合成回答 {i}-{q}：我会先列清单再行动。"} for q in (1, 2, 3)],
        })
        for i in range(count)
    ]


def synthetic_labels(records: list[NormalizedRecord]) -> dict[str, str]:
    return {r.respondent_id: _type(_h(r.respondent_id, "label")) for r in records}


def _top3(first: str) -> list[dict[str, Any]]:
    codes = [first] + [c for c in SOCIONICS_TYPES if c != first][:2]
    return [{"type": c, "probability": p} for c, p in zip(codes, (0.5, 0.3, 0.1))]


class FakeTyper:
    """Document typer: usually the consensus type, sometimes a deviating sample."""

    model_version = "fake-typer"

    def __init__(self, run_name: str, respondent_id: str) -> None:
        self._seed = (run_name, respondent_id)
        self.requests: list[Mapping[str, Any]] = []

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        self.requests.append(request)
        call = len(self.requests) - 1
        consensus = _h(self._seed[1], "typer") % 16
        deviate = _h(*self._seed, str(call)) % 4 == 0
        first = _type(consensus + 1 if deviate else consensus)
        codes = [first] + [c for c in SOCIONICS_TYPES if c != first][:2]
        return {
            "top3": [{"type": c, "score": s} for c, s in zip(codes, (0.5, 0.3, 0.1))],
            "reasons": [],
            "notes_zh": "",
        }


class SyntheticPanelist:
    """Panelist for one document. Two vendors always type the consensus type;
    ``gemini`` types a different one in round 0 on two thirds of documents and,
    on half of those, changes to the others' type in round 1 citing their reason."""

    def __init__(self, vendor: str, run_name: str, respondent_id: str) -> None:
        self.vendor = vendor
        self.model = f"fake-{vendor}"
        consensus = _h(respondent_id, "typer") % 16
        dissent = vendor == "gemini" and _h(respondent_id, run_name, "dissent") % 3 != 0
        self._consensus = _type(consensus)
        self._first = _type(consensus + 5) if dissent else self._consensus
        self._converts = dissent and _h(respondent_id, run_name, "convert") % 2 == 0
        self.prompts: list[tuple[str, str]] = []

    def _reasons(self, top1: str) -> list[dict[str, Any]]:
        return [{"type": top1, "claim_zh": "合成理由", "quotes": []}]

    def call(self, system: str, user: str, schema: Mapping[str, Any], name: str, *, semantic_validator=None, normalizer=None) -> PanelistResult:
        self.prompts.append((system, user))
        if name == "panel_round0":
            output = {"top3": _top3(self._first), "reasons": self._reasons(self._first), "notes_zh": ""}
        else:
            own = _OWN_LABEL.search(user).group(1)
            refs = [ref for ref in _REASON_REF.findall(user) if not ref.startswith(own)]
            current = self._first
            changing = self._converts and self._first != self._consensus and refs
            top1 = self._consensus if changing else current
            output = {
                "decision": "change" if changing else "keep",
                "top3": _top3(top1),
                "changed_because": {"reason_ref": refs[0] if changing else None, "quote": None},
                "rebuttals": [],
                "reasons": self._reasons(top1),
            }
            self._first = top1
        if semantic_validator is not None:
            semantic_validator(output)
        return PanelistResult(output=output, elapsed_ms=1, usage={})


def fake_panelists(run_name: str, respondent_id: str) -> list[Any]:
    return [SyntheticPanelist(v, run_name, respondent_id) for v in ("gpt", "claude", "gemini")]
