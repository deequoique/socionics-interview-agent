"""Interview runs API: create, list, read, turn, finish, abandon.

Puts the fact-gated interview runtime behind authenticated HTTP endpoints
(``.trellis/tasks/09-26-interview-runs-api/prd.md`` R3). The runtime itself
is untouched; this module owns run identity, ownership, resumption and
concurrency through :class:`~socionics_agent.web.run_registry.RunRegistry`.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import sqlite3
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError, field_validator

from .. import config
from ..interview.models import InterviewState
from ..interview.store import PrivateInterviewStore
from . import imports, texts, transcript
from .db import get_db, transaction
from .errors import WebError
from .run_ids import is_valid_run_id, new_run_id
from .run_registry import RunRegistry
from .security import now_str
from .users import ProfileUpdate, SelfReportCreate, User, current_user, insert_self_report, require_consented_user, upsert_profile

router = APIRouter(prefix="/api/runs", tags=["runs"])

_TEXT_MAX_LENGTH = 4000
_CLIENT_TURN_ID_MAX_LENGTH = 64
# Same identifier shape the interview runtime itself uses (models._ID_RE),
# capped to the column's own limit.
_CLIENT_TURN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
# R6: the coarse statuses that can never process another turn again. A run
# in one of these never needs -- and, per the item 3 fix below, must never
# trigger -- a coordinator rebuild just to answer a read.
_FINISHED_STATUSES = frozenset({"completed", "abandoned"})
# client_turn_id prefix of turns created by the finish endpoint (see finish_run).
_FINISH_TURN_PREFIX = "finish:"


@dataclass(frozen=True)
class RunRow:
    """One ``test_runs`` row, exactly as R1 defines the table."""

    run_id: str
    user_id: int
    kind: str
    status: str
    created_at: str
    updated_at: str
    started_at: str | None
    finished_at: str | None
    abandoned_at: str | None
    last_seq: int
    final_report_json: str | None


def owned_run(
    run_id: str,
    user: User = Depends(current_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> RunRow:
    """404 ``run_not_found`` for an unknown run or one this user does not own.

    Every run endpoint below depends on this (R3/AC5): the response is
    identical whether the run_id is malformed, does not exist, or belongs
    to someone else, so this can never be used to enumerate other users'
    runs.
    """

    if not is_valid_run_id(run_id):
        raise WebError("run_not_found", texts.MSG_RUN_NOT_FOUND, status_code=404)
    row = conn.execute("SELECT * FROM test_runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None or row["user_id"] != user.id:
        raise WebError("run_not_found", texts.MSG_RUN_NOT_FOUND, status_code=404)
    return RunRow(**dict(row))


class TurnCreate(BaseModel):
    """Request body for posting one user turn.

    ``client_turn_id`` is an optional idempotency key (id-safe characters only) so a retried request is not applied twice.
    """

    text: str = Field(min_length=1, max_length=_TEXT_MAX_LENGTH)
    client_turn_id: str | None = Field(default=None, max_length=_CLIENT_TURN_ID_MAX_LENGTH)
    # "choice" is honoured only when the text equals one of the latest
    # assistant message's options (checked by the coordinator); else free.
    answer_kind: Literal["choice", "free"] = "free"

    @field_validator("text")
    @classmethod
    def _text_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value

    @field_validator("client_turn_id")
    @classmethod
    def _client_turn_id_is_id_safe(cls, value: str | None) -> str | None:
        if value is not None and not _CLIENT_TURN_ID_RE.fullmatch(value):
            raise ValueError("client_turn_id must be id-safe")
        return value


def _registry(request: Request) -> RunRegistry:
    return request.app.state.run_registry


def _load_finished_state(run_id: str) -> InterviewState:
    """Read a finished run's state straight from the private store (item 3
    fix). ``registry.acquire`` is reserved for a run that might still
    process a turn: it can build a fresh ``InterviewCoordinator`` (a
    provider call with the real adapter, plus new judge/observation runner
    threads) and, before this fix, did so on every read of a completed or
    abandoned run's detail or transcript for no reason -- the run can never
    change again."""

    return PrivateInterviewStore(config.checkpoint_dir(), run_id).load()


def _parse_json_form(raw: str | None, model: type[BaseModel]) -> BaseModel | None:
    """Parse+validate an optional JSON-string form field against ``model``.

    ``None``/blank means the field was not sent. A malformed or
    schema-invalid value is a client error (422 ``invalid_request``), same
    code the dedicated ``/api/me/...`` endpoints use for a bad JSON body --
    this is the same validation, just carried as one more field of a
    multipart request instead of its own call (R2).
    """

    if raw is None or not raw.strip():
        return None
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        raise WebError("invalid_request", texts.MSG_INVALID_REQUEST, status_code=422) from exc


@router.post("", status_code=201)
def create_run(
    request: Request,
    user: User = Depends(require_consented_user),
    conn: sqlite3.Connection = Depends(get_db),
    import_file: UploadFile | None = File(default=None),
    import_text: str | None = Form(default=None),
    self_report: str | None = Form(default=None),
    profile: str | None = Form(default=None),
) -> JSONResponse:
    """At most one unfinished interview run per user (R3): a second call
    while one is active returns 200 with that same run instead of a new one.

    The existing-run check and the insert share one ``BEGIN IMMEDIATE``
    transaction (like every other check-then-act write in this service,
    e.g. ``auth.request_code``'s rate-limit check) so two concurrent
    creates for the same user can never both see "none active" and both
    insert a row -- the second blocks until the first commits, then finds
    the row the first just created.

    ``09-26-questionnaire-import`` R2 extends this endpoint (still callable
    with no body at all, as above) with optional multipart fields: at most
    one of ``import_file``/``import_text``, plus ``self_report``/``profile``
    JSON strings validated the same way their dedicated ``/api/me/...``
    endpoints do. Every field is validated *before* any database write, so a
    validation failure (422/413) never creates a run (constraint: "on
    validation failure nothing is created"). The extras only ever apply to
    a genuinely new run: reusing an already-active run silently ignores
    them, since import is "allowed only at creation" and self-report/
    profile have their own dedicated endpoints for every other case.
    """

    self_report_body = _parse_json_form(self_report, SelfReportCreate)
    profile_body = _parse_json_form(profile, ProfileUpdate)
    prepared_import = imports.parse_upload(import_file=import_file, import_text=import_text)

    with transaction(conn):
        existing = conn.execute(
            "SELECT run_id FROM test_runs WHERE user_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
            (user.id,),
        ).fetchone()
        if existing is not None:
            run_id = existing["run_id"]
            created_new = False
        else:
            run_id = new_run_id()
            moment = now_str()
            conn.execute(
                """
                INSERT INTO test_runs
                    (run_id, user_id, kind, status, created_at, updated_at, started_at, last_seq)
                VALUES (?, ?, 'interview', 'active', ?, ?, ?, 0)
                """,
                (run_id, user.id, moment, moment, moment),
            )
            created_new = True

    if not created_new:
        return JSONResponse({"run_id": run_id, "status": "active"}, status_code=200)

    if self_report_body is not None:
        insert_self_report(conn, user.id, self_report_body)
    if profile_body is not None:
        upsert_profile(conn, user.id, profile_body)
    if prepared_import is not None:
        # Written before the coordinator is ever built (below), so
        # ``imports.has_import`` sees it in time to pick the opening notice
        # (R7), and inserted in its own transaction (never nested inside the
        # one above -- sqlite3 does not support that).
        imports.store(config.checkpoint_dir(), run_id, prepared_import)
        with transaction(conn):
            conn.execute(
                """
                INSERT INTO imports (run_id, format, outcome, question_count, flags_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    prepared_import.format,
                    prepared_import.outcome,
                    prepared_import.question_count,
                    json.dumps(list(prepared_import.flags), ensure_ascii=False),
                    now_str(),
                ),
            )

    # Builds the coordinator and persists the opening turn now (design.md
    # §2) rather than lazily on the first transcript read, so the greeting
    # is already there the instant the client asks for it.
    handle = _registry(request).acquire(run_id, user_id=user.id)
    if prepared_import is not None:
        imports.schedule_extraction(
            _registry(request), handle, request.app.state.settings.db_path, run_id, prepared_import,
        )
    return JSONResponse({"run_id": run_id, "status": "active"}, status_code=201)


@router.get("")
def list_runs(
    user: User = Depends(current_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, object]:
    """History, newest first (R3).

    ``09-26-questionnaire-import`` R2 adds ``has_import`` (never the
    outcome/text -- just whether this run started from one).
    ``09-26-report-generation`` R7 adds ``report`` (status/type/verdict/
    share summary, or ``None`` before a report has even been enqueued) --
    never the reasons/quotes themselves, which stay behind the dedicated
    ``GET /{run_id}/report`` endpoint.
    """

    rows = conn.execute(
        """
        SELECT tr.run_id, tr.kind, tr.status, tr.created_at, tr.finished_at,
               COUNT(rt.seq) AS turn_count,
               i.run_id IS NOT NULL AS has_import,
               r.status AS report_status, r.type_code AS report_type_code,
               r.verdict_kind AS report_verdict_kind, r.share AS report_share
        FROM test_runs tr
        LEFT JOIN run_turns rt ON rt.run_id = tr.run_id
        LEFT JOIN imports i ON i.run_id = tr.run_id
        LEFT JOIN reports r ON r.run_id = tr.run_id
        WHERE tr.user_id = ?
        GROUP BY tr.run_id
        ORDER BY tr.created_at DESC
        """,
        (user.id,),
    ).fetchall()
    return {
        "runs": [
            {
                "run_id": row["run_id"],
                "kind": row["kind"],
                "status": row["status"],
                "created_at": row["created_at"],
                "finished_at": row["finished_at"],
                "turn_count": row["turn_count"],
                "has_import": bool(row["has_import"]),
                "report": (
                    {
                        "status": row["report_status"],
                        "type_code": row["report_type_code"],
                        "verdict_kind": row["report_verdict_kind"],
                        "share": row["report_share"],
                    }
                    if row["report_status"] is not None
                    else None
                ),
            }
            for row in rows
        ]
    }


@router.get("/active")
def get_active_run(
    user: User = Depends(current_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    """The user's unfinished run, or 204 (R3). Registered before
    ``/{run_id}`` so this literal path is never swallowed by it."""

    row = conn.execute(
        "SELECT run_id FROM test_runs WHERE user_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
        (user.id,),
    ).fetchone()
    if row is None:
        return Response(status_code=204)
    return JSONResponse({"run_id": row["run_id"], "status": "active"}, status_code=200)


@router.get("/{run_id}")
def get_run(
    request: Request,
    row: RunRow = Depends(owned_run),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, object]:
    """Run detail from ``safe_summary()`` only -- never spans or candidate ids (AC6).

    A finished run (``completed``/``abandoned``) is read straight from the
    private store instead of through the registry (item 3 fix): see
    :func:`_load_finished_state`. ``InterviewState.to_safe_dict()`` is the
    exact same safe projection ``InterviewCoordinator.safe_summary()`` uses
    (that method is just ``state.to_safe_dict()`` plus a live
    ``judge_in_flight`` flag this endpoint never surfaces), so this returns
    an identical shape without needing a coordinator at all.

    ``09-26-questionnaire-import`` R2 adds ``import``: ``{outcome,
    question_count}`` from the ``imports`` table (never the text itself),
    or ``None`` when this run has no import.
    """

    if row.status in _FINISHED_STATUSES:
        summary = _load_finished_state(row.run_id).to_safe_dict()
        busy = False
    else:
        handle = _registry(request).acquire(row.run_id, user_id=row.user_id)
        summary = handle.coordinator.safe_summary()
        busy = handle.busy
    mapped_status = transcript.status_for(
        abandoned=row.abandoned_at is not None, runtime_status=summary["status"]
    )
    import_row = conn.execute(
        "SELECT outcome, question_count FROM imports WHERE run_id = ?", (row.run_id,)
    ).fetchone()
    return {
        "run_id": row.run_id,
        "status": mapped_status,
        "runtime_status": summary["status"],
        "busy": busy,
        "sequence": summary["sequence"],
        "accepted_event_count": len(summary["confirmed_fact_ids"]),
        "judgement_count": summary["judgement_count"],
        "gate_open": summary["sufficiency_gate"]["open"],
        "started_at": row.started_at,
        "finished_at": row.finished_at,
        "import": (
            {"outcome": import_row["outcome"], "question_count": import_row["question_count"]}
            if import_row is not None
            else None
        ),
    }


def _review_payload(state: object) -> dict[str, object] | None:
    """The end-of-interview review items (active and removed), only while it is open."""

    if getattr(state, "status", None) != "awaiting_final_review":
        return None
    review = getattr(getattr(state, "progress", None), "review", None)
    if not review:
        return None
    items = [
        {"item_id": str(item["item_id"]), "text": str(item["text"]), "removed": bool(item.get("removed"))}
        for item in review.get("items", [])
    ]
    return {"items": items}


@router.get("/{run_id}/transcript")
def get_transcript(
    request: Request,
    row: RunRow = Depends(owned_run),
    after: int = Query(default=0, ge=0),
    wait: float = Query(default=0.0, ge=0.0),
) -> dict[str, object]:
    """Long-polls up to ``min(wait, SOCIONICS_WEB_POLL_WAIT_SECONDS)`` (R3).

    Reading ``handle.coordinator.state`` needs no lock: it is replaced
    atomically after each commit (design.md §3), so this always sees either
    the previous or the newest state, never a half-updated one.

    A finished run (``completed``/``abandoned``) never long-polls and never
    goes through the registry (item 3 fix): its transcript cannot grow
    again, so the private store's last committed state is read directly
    (:func:`_load_finished_state`) instead of building a coordinator.
    """

    if row.status in _FINISHED_STATUSES:
        state = _load_finished_state(row.run_id)
        turns = tuple(item for item in transcript.project(state) if item.seq > after)
        status = transcript.status_for(abandoned=row.abandoned_at is not None, runtime_status=state.status)
        return {
            "turns": [item.to_dict() for item in turns],
            "last_seq": state.sequence,
            "status": status,
            "runtime_status": state.status,
            "busy": False,
        }

    handle = _registry(request).acquire(row.run_id, user_id=row.user_id)
    bounded_wait = min(wait, config.web_poll_wait_seconds())

    def _has_new_turns() -> bool:
        return handle.coordinator.state.sequence > after

    if bounded_wait > 0 and not _has_new_turns():
        with handle.condition:
            handle.condition.wait_for(_has_new_turns, timeout=bounded_wait)

    state = handle.coordinator.state
    turns = tuple(item for item in transcript.project(state) if item.seq > after)
    status = transcript.status_for(abandoned=row.abandoned_at is not None, runtime_status=state.status)
    return {
        "turns": [item.to_dict() for item in turns],
        "last_seq": state.sequence,
        "status": status,
        "runtime_status": state.status,
        "busy": handle.busy,
        "review": _review_payload(state),
    }


@router.post("/{run_id}/turns")
def create_turn(
    request: Request,
    body: TurnCreate,
    row: RunRow = Depends(owned_run),
    conn: sqlite3.Connection = Depends(get_db),
) -> JSONResponse:
    """202 on a new turn; 200 with the original ``seq`` on a duplicate
    ``client_turn_id``; 409 while busy or once the run is not active (R3)."""

    if row.status != "active":
        raise WebError("run_not_active", texts.MSG_RUN_NOT_ACTIVE, status_code=409)
    registry = _registry(request)
    handle = registry.acquire(row.run_id, user_id=row.user_id)
    seq, is_new = registry.begin_turn(
        conn, handle, row.run_id, text=body.text, client_turn_id=body.client_turn_id,
        answer_kind=body.answer_kind,
    )
    return JSONResponse({"seq": seq}, status_code=202 if is_new else 200)


@router.post("/{run_id}/finish", status_code=202)
def finish_run(
    request: Request,
    row: RunRow = Depends(owned_run),
    conn: sqlite3.Connection = Depends(get_db),
) -> JSONResponse:
    """Routes the existing ``:finish`` command through the coordinator,
    same response shape as a turn (R3)."""

    if row.status != "active":
        raise WebError("run_not_active", texts.MSG_RUN_NOT_ACTIVE, status_code=409)
    registry = _registry(request)
    handle = registry.acquire(row.run_id, user_id=row.user_id)
    # A finish that is still queued or running absorbs further clicks. A
    # fixed per-run id would also swallow the legitimate second finish that
    # closes an already-presented final review, so only an *unfinished*
    # finish turn de-duplicates; each new one gets its own unique id.
    pending = conn.execute(
        "SELECT seq FROM run_turns WHERE run_id = ? AND client_turn_id LIKE ? AND finished_at IS NULL "
        "ORDER BY seq DESC LIMIT 1",
        (row.run_id, f"{_FINISH_TURN_PREFIX}%"),
    ).fetchone()
    if pending is not None:
        return JSONResponse({"seq": pending["seq"]}, status_code=200)
    seq, _is_new = registry.begin_turn(
        conn, handle, row.run_id, text=":finish", client_turn_id=f"{_FINISH_TURN_PREFIX}{uuid.uuid4().hex}"
    )
    return JSONResponse({"seq": seq}, status_code=202)


@router.post("/{run_id}/abandon", status_code=204)
def abandon_run(
    request: Request,
    row: RunRow = Depends(owned_run),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    """Marks ``abandoned_at``, closes and evicts the coordinator; the
    private store is kept (R3). Idempotent once already abandoned; refused
    on an already-completed run."""

    if row.status == "completed":
        raise WebError("run_not_active", texts.MSG_RUN_NOT_ACTIVE, status_code=409)
    if row.status != "abandoned":
        registry = _registry(request)
        handle = registry.peek(row.run_id)
        if handle is not None and not registry.evict(row.run_id):
            raise WebError("turn_in_progress", texts.MSG_TURN_IN_PROGRESS, status_code=409)
        moment = now_str()
        with transaction(conn):
            conn.execute(
                "UPDATE test_runs SET status = 'abandoned', abandoned_at = ?, updated_at = ? WHERE run_id = ?",
                (moment, moment, row.run_id),
            )
    return Response(status_code=204)


__all__ = ["owned_run", "router", "RunRow", "TurnCreate"]
