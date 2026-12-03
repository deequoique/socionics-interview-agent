"""``ScribeResult`` and its two projections: the report-card block and ``scribe.json``."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...interview.store import _write_atomic

__all__ = [
    "SCRIBE_SCHEMA_VERSION",
    "STATUS_FAILED",
    "STATUS_OK",
    "STATUS_SKIPPED",
    "ScribeResult",
    "load",
    "store",
]

SCRIBE_SCHEMA_VERSION = "report-scribe.v1"
STATUS_OK = "ok"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"


@dataclass(frozen=True)
class ScribeResult:
    """Outcome of one scribe run: status, model identity, tool trace and the validated output."""

    status: str
    reason: str | None = None
    vendor: str | None = None
    model: str | None = None
    # Each: {"name", "arguments", "passage_ids", "elapsed_ms", "is_error"}.
    tool_calls: tuple[dict[str, Any], ...] = ()
    elapsed_ms: int = 0
    output: dict[str, Any] | None = None
    # checked_claims entries dropped as unusable: {"item", "reason"}.
    dropped_checked_claims: tuple[dict[str, Any], ...] = ()
    # id -> title for every passage a tool returned (used to label citations).
    passage_titles: dict[str, str] = field(default_factory=dict)

    def card_block(self) -> dict[str, Any]:
        """The ``scribe`` object on the report card (no tool trace, no input)."""

        block: dict[str, Any] = {
            "status": self.status,
            "reason": self.reason,
            "theory_basis": [],
            "discussion_summary_zh": "",
            "checked_claims": [],
        }
        if self.status != STATUS_OK or self.output is None:
            return block

        def passages(ids: list[str]) -> list[dict[str, str]]:
            return [{"id": i, "title": self.passage_titles.get(i, i)} for i in ids]

        block["theory_basis"] = [
            {"claim_zh": item["claim_zh"], "passages": passages(item["passage_ids"])}
            for item in self.output["theory_basis"]
        ]
        block["discussion_summary_zh"] = self.output["discussion_summary_zh"]
        block["checked_claims"] = [
            {**item, "passages": passages(item["passage_ids"])} for item in self.output["checked_claims"]
        ]
        return block

    def to_dict(self) -> dict[str, Any]:
        """Full form for ``scribe.json``, including the tool trace."""
        return {
            "schema_version": SCRIBE_SCHEMA_VERSION,
            "status": self.status,
            "reason": self.reason,
            "vendor": self.vendor,
            "model": self.model,
            "elapsed_ms": self.elapsed_ms,
            "tool_calls": [dict(call) for call in self.tool_calls],
            "output": self.output,
            "dropped_checked_claims": [dict(item) for item in self.dropped_checked_claims],
        }


def store(directory: Path, result: ScribeResult) -> None:
    """Write ``scribe.json`` atomically in the run's private directory."""
    _write_atomic(
        directory / "scribe.json",
        json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
    )


def load(directory: Path) -> dict[str, Any] | None:
    """Read ``scribe.json``, or ``None`` if absent; raises ``ValueError`` for an unknown schema version."""
    path = directory / "scribe.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != SCRIBE_SCHEMA_VERSION:
        raise ValueError(f"unsupported scribe schema: {data.get('schema_version')}")
    return data
