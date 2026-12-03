"""``panel.json``: the full discussion, kept in the run's private directory
(never in SQLite)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ...interview.store import _write_atomic
from .protocol import PanelOutcome
from .verdict import PanelVerdict

__all__ = ["PANEL_SCHEMA_VERSION", "PATH_PANEL", "PATH_SINGLE_MODEL", "card_summary", "load", "payload", "store"]

PANEL_SCHEMA_VERSION = "report-panel.v1"
PATH_PANEL = "panel"
PATH_SINGLE_MODEL = "single_model_vote"


def payload(outcome: PanelOutcome, verdict: PanelVerdict | None) -> dict[str, Any]:
    """Labels -> vendor/model, every round (status, validated output,
    error_code, repaired, elapsed_ms, usage), change log, verdict and path."""

    data = outcome.to_dict()
    return {
        "schema_version": PANEL_SCHEMA_VERSION,
        "run_id": data["run_id"],
        "path": PATH_SINGLE_MODEL if outcome.fallback_reason else PATH_PANEL,
        "fallback_reason": outcome.fallback_reason,
        "stopped_reason": data["stopped_reason"],
        "labels": data["labels"],
        "rounds": data["rounds"],
        "changes": data["changes"],
        "verdict": verdict.to_dict() if verdict is not None else None,
    }


def card_summary(
    outcome: PanelOutcome | None, verdict: PanelVerdict | None, *, fallback_reason: str | None = None
) -> dict[str, Any]:
    """The report card's panel block: positions per round, changes, minority
    and the path used. No quote text beyond what the change log cites."""

    reason = outcome.fallback_reason if outcome is not None else fallback_reason
    rounds = []
    for turns in outcome.rounds if outcome is not None else ():
        positions = {
            turn.label: {"top1": turn.output["top3"][0]["type"], "probability": turn.output["top3"][0]["probability"]}
            for turn in turns
            if turn.status == "valid"
        }
        rounds.append({"round": turns[0].round if turns else len(rounds), "positions": positions})
    return {
        "path": PATH_SINGLE_MODEL if reason else PATH_PANEL,
        "agreement": verdict.agreement if verdict is not None else None,
        "labels": dict(outcome.labels) if outcome is not None else {},
        "rounds": rounds,
        "changes": list(outcome.changes) if outcome is not None else [],
        "minority": verdict.minority if verdict is not None else None,
        "fallback_reason": reason,
    }


def store(directory: Path, data: dict[str, Any]) -> None:
    """Write the discussion to ``panel.json`` in the run's private directory, atomically."""
    _write_atomic(
        directory / "panel.json",
        json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
    )


def load(directory: Path) -> dict[str, Any] | None:
    """Read ``panel.json``, or ``None`` if absent; raises ``ValueError`` for an unknown schema version."""
    path = directory / "panel.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != PANEL_SCHEMA_VERSION:
        raise ValueError(f"unsupported panel schema: {data.get('schema_version')}")
    return data
