"""Turn trace API: per-turn timings and runtime internals for the thinking panel.

See ``.trellis/tasks/09-26-turn-trace/prd.md`` R6-R7. Reuses ``runs.owned_run``
for ownership (404 for a non-owner, identical to every other run endpoint) --
this router never builds or touches a coordinator, only reads the private
store's ``trace.jsonl``/``thinking/*.json`` files a turn already wrote
(``run_registry.py``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query

from .. import config
from ..interview.store import PrivateInterviewStore
from ..interview.trace import TraceRecord, summarize_turn
from . import texts
from .errors import WebError
from .runs import RunRow, owned_run

router = APIRouter(prefix="/api/runs", tags=["trace"])


def _run_directory(run_id: str) -> Path:
    return PrivateInterviewStore(config.checkpoint_dir(), run_id).directory


def _turn_seq(path: Path) -> int | None:
    try:
        return int(path.stem)
    except ValueError:
        return None


def _read_trace_records(directory: Path) -> list[dict[str, Any]]:
    """Every ``trace.jsonl`` line parsed back to a dict, in arrival order.

    A malformed line skips rather than fails the whole request -- it should
    never happen, since ``interview.trace.append_trace_jsonl`` only ever
    writes what ``TraceRecord.to_dict()`` produces (or, since ``09-26-
    report-generation``, the same dict shape from a ``report_sample``
    record), but a trace read must never be the reason a request fails
    either.
    """

    path = directory / "trace.jsonl"
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


def _merge_unique(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Union several record lists, deduplicating by exact content.

    A turn's own file records are always also present in ``trace.jsonl``
    (``run_registry._persist_turn_trace`` appends both from the very same
    drained batch), so in practice this is just the ``trace.jsonl`` side
    alone; the union guards against the two ever diverging instead of
    assuming they never do.
    """

    seen: set[tuple[tuple[str, Any], ...]] = set()
    merged: list[dict[str, Any]] = []
    for group in groups:
        for record in group:
            key = tuple(sorted(record.items()))
            if key in seen:
                continue
            seen.add(key)
            merged.append(record)
    return merged


@router.get("/{run_id}/trace")
def get_trace(
    row: RunRow = Depends(owned_run),
    after_seq: int = Query(default=0, ge=0),
    after_record: int = Query(default=0, ge=0),
) -> dict[str, object]:
    """Timings (and, mode-permitting, internals) for every turn after ``after_seq``,
    plus the flat, paginated ``trace.jsonl`` ledger after ``after_record``.

    ``off`` refuses outright (403 ``thinking_panel_disabled``); ``timings``
    omits ``internals`` from every entry; ``full`` (default) includes both.
    Each turn's ``summary`` is recomputed here rather than read verbatim off
    disk: over its own file records plus every ``trace.jsonl`` record
    sharing its ``turn_seq``, so a judge/observation call submitted by this
    turn but only finishing during a later one still counts in *this*
    turn's ``provider_calls``/``slowest_stage``/``total_ms`` even though it
    was written to ``trace.jsonl`` (never retroactively into this file)
    only once that later turn drained it. ``records`` is the flat
    ``trace.jsonl`` ledger itself (every field already content-free, so
    available regardless of visibility mode); each entry carries its own
    ``turn_seq`` so a client can attach a late timing to the right turn's
    display without waiting for that turn's own entry to change.
    """

    mode = config.thinking_panel_mode()
    if mode == "off":
        raise WebError(
            "thinking_panel_disabled", texts.MSG_THINKING_PANEL_DISABLED, status_code=403
        )
    directory = _run_directory(row.run_id)
    all_records = _read_trace_records(directory)
    records_by_seq: dict[Any, list[dict[str, Any]]] = {}
    for record in all_records:
        records_by_seq.setdefault(record.get("turn_seq"), []).append(record)

    turns: list[dict[str, object]] = []
    thinking_dir = directory / "thinking"
    if thinking_dir.is_dir():
        paths = sorted(
            (path for path in thinking_dir.glob("*.json") if _turn_seq(path) is not None),
            key=_turn_seq,
        )
        for path in paths:
            seq = _turn_seq(path)
            if seq is None or seq <= after_seq:
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            file_timings = payload.get("timings", [])
            combined = _merge_unique(file_timings, records_by_seq.get(seq, []))
            entry: dict[str, object] = {
                "seq": payload.get("seq", seq),
                # 09-26-web-frontend: the range of transcript (state)
                # sequence numbers this web-level turn produced -- the
                # thinking panel matches each assistant transcript message
                # to its trace turn by `sequence_before < message.seq <=
                # sequence_after` (a trace turn's own `seq` is a different,
                # web-level counter -- see run_registry._persist_turn_trace
                # -- and is not directly comparable to a transcript `seq`).
                # Content-free integers, already written by
                # `_persist_turn_trace`; simply not forwarded until now.
                "sequence_before": payload.get("sequence_before"),
                "sequence_after": payload.get("sequence_after"),
                "timings": file_timings,
                "summary": summarize_turn([TraceRecord(**record) for record in combined]),
            }
            if mode == "full":
                entry["internals"] = payload.get("internals")
            turns.append(entry)

    return {
        "turns": turns,
        "records": all_records[after_record:],
        "records_total": len(all_records),
        "visibility": mode,
    }


__all__ = ["router"]
