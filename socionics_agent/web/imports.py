"""Questionnaire import: parse a completed 24Q, store it privately, extract in the background.

See ``.trellis/tasks/09-26-questionnaire-import/{prd,design}.md``. Three
things live here: (1) turning an uploaded file or pasted text into a
:class:`PreparedImport` (R2/R3), (2) writing it to the run's private
directory as ``import.json`` (R4) and inserting the ``imports`` row (never
the text itself, into SQLite), and (3) scheduling the background job that
extracts questionnaire-source element observations and merges them into the
run's ledger (R5/R6/R8/R9). The parsing core itself lives in
``socionics_agent.questionnaire_parse``; the extraction request/chunking/
verbatim-validation core lives in
``socionics_agent.calibration.questionnaire_observations`` -- both shared
with the 24Q corpus-building tooling.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import UploadFile

from .. import config
from ..calibration.questionnaire_observations import (
    extract_tagged_observations,
    questionnaire_extractor_from_env,
)
from ..constants import QUESTION_IDS
from ..context.build_questionnaire import load_question_bank
from ..facts import RawElementObservation
from ..interview.diagnostics import measured, observe
from ..interview.observations import ElementObservation
from ..interview.store import PrivateInterviewStore, _write_atomic
from ..guardrails import redact
from ..questionnaire_parse import map_paragraph_text, parse_questionnaire, paragraphs_from_docx_bytes, paragraphs_from_text
from ..theory_metadata import load_theory_metadata
from . import db, texts
from .errors import WebError
from .security import now_str

if TYPE_CHECKING:
    from .run_registry import RunHandle, RunRegistry

__all__ = [
    "IMPORT_SCHEMA_VERSION",
    "MAX_IMPORT_FILE_BYTES",
    "MAX_IMPORT_TEXT_CHARS",
    "PreparedImport",
    "has_import",
    "parse_upload",
    "schedule_extraction",
    "store",
]

IMPORT_SCHEMA_VERSION = "run-import.v1"

# R2: "≤ 2 MB" / "≤ 60,000 characters", fixed product limits (not
# environment-configurable -- unlike operational settings, these shape what
# outcome class an import lands in, so they stay pinned in code).
MAX_IMPORT_FILE_BYTES = 2 * 1024 * 1024
MAX_IMPORT_TEXT_CHARS = 60_000

_SUPPORTED_FILE_SUFFIXES = {".docx", ".txt"}


@dataclass(frozen=True)
class PreparedImport:
    """A validated, parsed import, ready to be stored and (maybe) extracted from."""

    format: str
    outcome: str
    question_count: int
    flags: tuple[str, ...]
    answers: list[dict[str, str]]
    free_text: str | None


def _has_file(import_file: UploadFile | None) -> bool:
    return import_file is not None and bool(import_file.filename)


def _has_text(import_text: str | None) -> bool:
    return import_text is not None and import_text.strip() != ""


def parse_upload(
    *, import_file: UploadFile | None, import_text: str | None,
) -> PreparedImport | None:
    """Validate and parse the optional import fields from ``POST /api/runs``.

    Returns ``None`` when neither field was given (no import for this run).
    Raises ``WebError`` for a validation failure (R2: "on validation
    failure nothing is created" -- the caller must call this before writing
    anything for the run being created).
    """

    has_file = _has_file(import_file)
    has_text = _has_text(import_text)
    if has_file and has_text:
        raise WebError(
            "import_conflicting_fields", texts.MSG_IMPORT_CONFLICTING_FIELDS, status_code=422,
        )
    if not has_file and not has_text:
        return None

    if has_file:
        suffix = Path(import_file.filename or "").suffix.lower()
        if suffix not in _SUPPORTED_FILE_SUFFIXES:
            raise WebError(
                "import_file_type_unsupported", texts.MSG_IMPORT_FILE_TYPE_UNSUPPORTED, status_code=422,
            )
        # ``UploadFile.file`` is a plain (sync) SpooledTemporaryFile; reading
        # it directly avoids needing an async route handler (design.md's
        # threading model keeps every route a plain ``def``). Read fully in
        # memory: the raw upload is never written to disk by this module.
        data = import_file.file.read()
        if len(data) > MAX_IMPORT_FILE_BYTES:
            raise WebError("import_file_too_large", texts.MSG_IMPORT_FILE_TOO_LARGE, status_code=413)
        if suffix == ".docx":
            try:
                paragraphs = paragraphs_from_docx_bytes(data)
            except Exception as exc:
                raise WebError(
                    "import_file_invalid", texts.MSG_IMPORT_FILE_INVALID, status_code=422,
                ) from exc
            file_format = "docx"
        else:
            paragraphs = paragraphs_from_text(data.decode("utf-8", errors="replace"))
            file_format = "txt"
    else:
        assert import_text is not None
        if len(import_text) > MAX_IMPORT_TEXT_CHARS:
            raise WebError("import_text_too_long", texts.MSG_IMPORT_TEXT_TOO_LONG, status_code=413)
        paragraphs = paragraphs_from_text(import_text)
        file_format = "pasted"

    # Redaction only (no injection/crisis rules: imports are answers to fixed
    # questions); runs before parsing so nothing raw reaches import.json.
    paragraphs = map_paragraph_text(paragraphs, lambda value: redact(value).text)
    bank = load_question_bank()
    parsed = parse_questionnaire(paragraphs, bank)
    non_empty_answers = {
        question_id: text for question_id, text in parsed.answers.items() if text.strip()
    }
    if "no_question_markers" in parsed.flags or not non_empty_answers:
        outcome = "unrecognized"
        free_text = "\n\n".join(paragraph.text for paragraph in paragraphs).strip()
        answers_payload: list[dict[str, str]] = []
    else:
        outcome = "full" if len(non_empty_answers) == 24 else "partial"
        free_text = None
        answers_payload = [
            {"question_id": question_id, "text": non_empty_answers[question_id]}
            for question_id in QUESTION_IDS
            if question_id in non_empty_answers
        ]
    return PreparedImport(
        format=file_format,
        outcome=outcome,
        question_count=len(non_empty_answers),
        flags=parsed.flags,
        answers=answers_payload,
        free_text=free_text,
    )


def store(checkpoint_dir: str | Path, run_id: str, prepared: PreparedImport) -> None:
    """Write ``<run dir>/import.json`` (0600) for a newly created run (R4).

    Must run before the run's ``InterviewCoordinator`` is ever built (the
    registry checks :func:`has_import` at build time to decide the opening
    notice), and before :func:`schedule_extraction` (the background job
    reads the same directory's private store through the coordinator, not
    this file, but creating the run directory here first keeps the
    coordinator's own first ``mkdir(exist_ok=True)`` a no-op).
    """

    target = PrivateInterviewStore(checkpoint_dir, run_id)
    target.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.directory.chmod(0o700)
    payload = {
        "schema_version": IMPORT_SCHEMA_VERSION,
        "subject_key": run_id,
        "format": prepared.format,
        "outcome": prepared.outcome,
        "answers": prepared.answers,
        "free_text": prepared.free_text,
        "flags": list(prepared.flags),
        "created_at": now_str(),
    }
    _write_atomic(
        target.directory / "import.json",
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"),
    )


def has_import(checkpoint_dir: str | Path, run_id: str) -> bool:
    """Whether ``run_id`` has a stored import -- read by the registry at build
    time to decide the opening notice (R7), so a resumed run keeps the same
    ``ConversationContext`` regardless of when this is checked."""

    return (PrivateInterviewStore(checkpoint_dir, run_id).directory / "import.json").exists()


def _set_extraction_status(db_path: Path, run_id: str, status: str) -> None:
    conn = db.connect(db_path)
    try:
        with db.transaction(conn):
            conn.execute("UPDATE imports SET extraction_status = ? WHERE run_id = ?", (status, run_id))
    finally:
        conn.close()


def _run_extraction_job(handle: "RunHandle", db_path: Path, run_id: str, answers: dict[str, str]) -> None:
    """Background job body (R5/R8/R9): extract, merge, record status.

    Runs on the registry's own worker pool, entirely off the request
    thread. Never raises -- any failure (metadata load, provider call,
    merge) is audited and recorded as ``extraction_status='failed'``; the
    run and its interview continue normally either way (R8).
    """

    try:
        metadata = load_theory_metadata()
        tagged = [
            (question_id, metadata.question(question_id).primary_elements, text)
            for question_id, text in answers.items()
        ]
        extractor = questionnaire_extractor_from_env(config.interview_adapter())
        extraction_version = str(getattr(extractor, "model_version", "questionnaire-extraction.v1"))
        with handle.trace.activate(0, thread_role="observation"):
            with measured("questionnaire_extraction"):
                kept, _dropped = extract_tagged_observations(extractor, run_id, tagged)
        rows = tuple(
            ElementObservation.from_raw_questionnaire(
                RawElementObservation.from_dict(item),
                respondent_id=run_id,
                question_id=item["question_id"],
                index=index,
                extraction_version=extraction_version,
            )
            for index, item in enumerate(kept)
        )
        with handle.lock:
            handle.coordinator.merge_questionnaire_observations(rows)
    except Exception as exc:
        observe("imports", f"extraction_failed:{type(exc).__name__}")
        _set_extraction_status(db_path, run_id, "failed")
        return
    _set_extraction_status(db_path, run_id, "done")


def schedule_extraction(
    registry: "RunRegistry", handle: "RunHandle", db_path: Path, run_id: str, prepared: PreparedImport,
) -> None:
    """Kick off background questionnaire-observation extraction, or skip it.

    An ``unrecognized`` import (no structured answers) has nothing to
    extract from: marks ``extraction_status='skipped'`` synchronously and
    returns. Otherwise submits one job to the registry's worker pool; the
    job records ``done``/``failed`` itself once it finishes (never blocking
    the request that created the run).
    """

    if prepared.outcome == "unrecognized" or not prepared.answers:
        _set_extraction_status(db_path, run_id, "skipped")
        return
    answers = {item["question_id"]: item["text"] for item in prepared.answers}
    registry.schedule_background(lambda: _run_extraction_job(handle, db_path, run_id, answers))
