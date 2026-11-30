"""Report API: ``GET /api/runs/{run_id}/report`` (``09-26-report-generation`` PRD R7).

Reuses ``runs.owned_run`` for ownership (404 for a non-owner, identical to
every other run endpoint); never builds or touches a coordinator, only reads
the ``reports`` row and, once ``ready``, the private store's ``report.json``
a background :class:`~socionics_agent.report.runner.ReportRunner` already
wrote.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import config
from ..interview.store import PrivateInterviewStore
from ..report import builder
from . import texts
from .db import get_db
from .errors import WebError
from .runs import RunRow, owned_run

router = APIRouter(prefix="/api/runs", tags=["reports"])


def _run_directory(run_id: str):
    return PrivateInterviewStore(config.checkpoint_dir(), run_id).directory


@router.get("/{run_id}/report")
def get_report(
    request: Request,
    row: RunRow = Depends(owned_run),
    conn: sqlite3.Connection = Depends(get_db),
) -> JSONResponse:
    """200 with the report once ``ready``; 202 ``{status, attempts}`` while
    pending/running (including when generation has not even been enqueued
    yet, e.g. the run is still active); 409 ``report_failed`` after the
    final attempt; 404 ``report_not_found`` when no row exists *and*
    generation is disabled outright (``SOCIONICS_REPORT_ENABLED=0``) -- no
    row will ever be created for that run, so a caller must not be told to
    keep polling for one (R7)."""

    report_row = conn.execute(
        "SELECT status, attempts FROM reports WHERE run_id = ?", (row.run_id,)
    ).fetchone()
    if report_row is None:
        if not config.report_enabled():
            raise WebError("report_not_found", texts.MSG_REPORT_NOT_FOUND, status_code=404)
        return JSONResponse({"status": "pending", "attempts": 0}, status_code=202)

    status = report_row["status"]
    if status == "ready":
        report = builder.load(_run_directory(row.run_id))
        if report is None:
            # Status/file can only disagree if something outside this
            # service touched the private store; never trust the DB alone.
            raise WebError("report_not_found", texts.MSG_REPORT_NOT_FOUND, status_code=404)
        return JSONResponse(report.to_dict(), status_code=200)
    if status == "failed":
        raise WebError("report_failed", texts.MSG_REPORT_FAILED, status_code=409)
    body = {"status": status, "attempts": report_row["attempts"]}
    # Coarse progress for the loading page; absent until the runner reports one.
    runner = getattr(request.app.state, "report_runner", None)
    stage = runner.current_stage(row.run_id) if runner is not None else None
    if stage is not None:
        body["stage"] = stage
    return JSONResponse(body, status_code=202)


__all__ = ["router"]
