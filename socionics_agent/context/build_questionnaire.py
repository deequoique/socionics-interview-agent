"""Questionnaire-side document builders (PRD R3).

The 24Q calibration corpus (:func:`from_normalized_record`) and the
product's "paste/upload a completed questionnaire" import step
(:func:`from_import`) share this module because both ultimately produce
the same per-question ``answer`` segments; only the input record shape
differs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
from typing import Any

from ..calibration.corpus import NormalizedRecord
from ..constants import QUESTION_IDS
from ..errors import SchemaError
from ..schemas import QuestionBank
from ..theory_metadata import TheoryMetadataRegistry
from .document import RENDER_VERSION, SCHEMA_VERSION, Provenance, Segment, SubjectDocument

__all__ = [
    "DEFAULT_QUESTION_BANK_PATH",
    "from_import",
    "from_normalized_record",
    "load_question_bank",
]

DEFAULT_QUESTION_BANK_PATH = Path(__file__).resolve().parents[2] / "data" / "question-banks" / "core_24q.v1.json"


def load_question_bank(path: str | Path = DEFAULT_QUESTION_BANK_PATH) -> QuestionBank:
    """Small convenience loader.

    There is no existing shared "load the frozen question bank" function to
    reuse: ``socionics_agent.cli``'s own loader is a private, inline
    ``json.loads`` + ``QuestionBank.from_dict`` pair, and
    ``theory_metadata.py`` reads the same file only to check its digest, not
    to parse it into a :class:`QuestionBank`.
    """

    value = json.loads(Path(path).read_text(encoding="utf-8"))
    return QuestionBank.from_dict(value)


def _answer_segment(
    *,
    subject_key: str,
    order: int,
    question_id: str,
    text: str,
    metadata: TheoryMetadataRegistry,
    bank: QuestionBank | None,
) -> Segment:
    question_meta = metadata.question(question_id)
    question_text: str | None = None
    if bank is not None:
        try:
            question_text = bank.get(question_id).text
        except KeyError:
            question_text = None
    meta = {
        "elements": list(question_meta.primary_elements),
        "explicit_demands": list(question_meta.explicit_demands),
        "natural_observation_opportunities": list(question_meta.natural_observation_opportunities),
        "element_content": list(question_meta.element_content),
        "question_text": question_text,
    }
    return Segment.create(
        subject_key=subject_key,
        order=order,
        role="answer",
        text=text,
        anchors={"question_id": question_id},
        meta=meta,
    )


def from_normalized_record(
    record: NormalizedRecord,
    *,
    metadata: TheoryMetadataRegistry,
    bank: QuestionBank | None = None,
) -> SubjectDocument:
    """Build a questionnaire document from one 24Q calibration-corpus record.

    AC1: produces 24 answer segments in question order with metadata from
    the theory-metadata sidecar; a sparse record (fewer than 24 present
    answers) keeps only the present questions and lists the rest under
    ``provenance.missing_question_ids``. ``bank`` is optional so a caller
    that only needs the answers (never the question text) can skip loading
    it; when omitted, ``meta["question_text"]`` is ``None`` for every
    segment.
    """

    answer_by_question = {answer.question_id: answer.text for answer in record.answers if answer.text.strip()}
    segments: list[Segment] = []
    missing: list[str] = []
    for question_id in QUESTION_IDS:
        text = answer_by_question.get(question_id)
        if text is None:
            missing.append(question_id)
            continue
        segments.append(
            _answer_segment(
                subject_key=record.respondent_id,
                order=len(segments),
                question_id=question_id,
                text=text,
                metadata=metadata,
                bank=bank,
            )
        )
    provenance = Provenance(
        question_bank_version=bank.version if bank is not None else None,
        theory_metadata_digest=metadata.digest,
        probe_bank_digest=None,
        render_version=RENDER_VERSION,
        missing_question_ids=tuple(missing),
    )
    labels = {"reference_label": record.reference_label} if record.reference_label is not None else {}
    return SubjectDocument(
        schema_version=SCHEMA_VERSION,
        subject_key=record.respondent_id,
        source_kind="questionnaire",
        provenance=provenance,
        segments=tuple(segments),
        labels=labels,
    )


def from_import(
    import_payload: Mapping[str, Any],
    *,
    metadata: TheoryMetadataRegistry,
    bank: QuestionBank | None = None,
) -> SubjectDocument:
    """Build a questionnaire document from the product's import step (PRD R3, S5).

    ``09-26-questionnaire-import`` (a separate, later child task) owns
    turning whatever a user pastes/uploads into ``import_payload``; that
    task has not run yet, so this function only reads the following keys
    and ignores everything else -- which matters, because a later payload
    may also carry self-reported type, demographics, or contact fields
    (PRD S9, D4), and those are reference/profile data that must never
    become model context:

    - ``subject_key`` (str, required): the run/respondent identity for the
      produced document.
    - ``answers`` (optional list of ``{"question_id", "text"}`` objects,
      the same shape as the corpus's ``NormalizedAnswer``): produces
      ``answer`` segments exactly like :func:`from_normalized_record`.
    - ``free_text`` (optional str): raw pasted content that was not split
      into per-question answers; becomes one ``import_free_text`` segment
      with no theory metadata (there is no question to attach it to).
      ``provenance.missing_question_ids`` still lists all 24 ids in this
      case (no structured answer exists for any of them), which is
      accurate even though the reason differs from a sparse questionnaire.
    """

    subject_key = import_payload.get("subject_key")
    if not isinstance(subject_key, str) or not subject_key:
        raise SchemaError("import_payload.subject_key is required")

    raw_answers = import_payload.get("answers") or ()
    if not isinstance(raw_answers, Sequence) or isinstance(raw_answers, (str, bytes)):
        raise SchemaError("import_payload.answers must be a list")
    answer_by_question: dict[str, str] = {}
    for item in raw_answers:
        if not isinstance(item, Mapping):
            raise SchemaError("import_payload.answers entries must be objects")
        question_id = item.get("question_id")
        if not isinstance(question_id, str) or question_id not in QUESTION_IDS:
            raise SchemaError(f"import_payload answer has an invalid question_id: {question_id!r}")
        text = item.get("text")
        if isinstance(text, str) and text.strip():
            answer_by_question[question_id] = text

    segments: list[Segment] = []
    missing: list[str] = []
    for question_id in QUESTION_IDS:
        text = answer_by_question.get(question_id)
        if text is None:
            missing.append(question_id)
            continue
        segments.append(
            _answer_segment(
                subject_key=subject_key,
                order=len(segments),
                question_id=question_id,
                text=text,
                metadata=metadata,
                bank=bank,
            )
        )

    free_text = import_payload.get("free_text")
    if isinstance(free_text, str) and free_text.strip():
        segments.append(
            Segment.create(
                subject_key=subject_key,
                order=len(segments),
                role="import_free_text",
                text=free_text,
                anchors={},
                meta={},
            )
        )

    provenance = Provenance(
        question_bank_version=bank.version if bank is not None else None,
        theory_metadata_digest=metadata.digest,
        probe_bank_digest=None,
        render_version=RENDER_VERSION,
        missing_question_ids=tuple(missing),
    )
    return SubjectDocument(
        schema_version=SCHEMA_VERSION,
        subject_key=subject_key,
        source_kind="questionnaire",
        provenance=provenance,
        segments=tuple(segments),
        labels={},
    )
