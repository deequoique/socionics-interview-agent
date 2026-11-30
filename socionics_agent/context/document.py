"""Document model for the per-run context view (PRD R2, ``09-26-context-document``).

A :class:`SubjectDocument` assembles one subject's (respondent's or run's)
own sources -- questionnaire answers and/or interview turns/facts -- into an
ordered list of :class:`Segment` values. Nothing here calls a provider,
reads a private corpus/interview file, or touches
``socionics_agent.web``: builders in ``build_questionnaire.py``/
``build_interview.py`` turn already-loaded records/state into this model;
``render.py`` turns this model into the fixed-layout text a judge/typer
reads.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
import hashlib
import json
from typing import Any

from ..errors import SchemaError, ValidationError

__all__ = [
    "RENDER_VERSION",
    "SCHEMA_VERSION",
    "Provenance",
    "Segment",
    "SubjectDocument",
    "merge",
]

SCHEMA_VERSION = "context-document.v1"
# Bumped whenever the fixed render layout (render.py) changes in a way that
# would change context_digest for unchanged content; carried in Provenance
# so a stored document can be told apart from one rendered under an older
# layout.
RENDER_VERSION = "context-document-render.v1"

_SOURCE_KINDS = ("questionnaire", "interview", "mixed")
# ``review_summary`` / ``theory_reference`` are panel-only auxiliary sections of
# free-conversation runs: never evidence, always trimmed before user turns.
_SEGMENT_ROLES = (
    "answer", "import_free_text", "user_turn", "accepted_fact", "review_summary", "theory_reference",
)

# Only questionnaire-sourced documents ever carry a merge precedence of 0;
# an already-``mixed`` document (e.g. re-merging a previous merge result)
# sorts alongside plain questionnaire documents since it already contains
# questionnaire segments first internally.
_MERGE_SOURCE_ORDER = {"questionnaire": 0, "mixed": 0, "interview": 1}


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def split_paragraphs(text: str) -> tuple[tuple[int, int], ...]:
    """Split ``text`` into paragraph ``(start, end)`` character offsets.

    A paragraph is a run of one or more non-blank lines; a blank line (only
    whitespace) ends the current paragraph without starting one of its own.
    Offsets are exact indices into ``text`` (``text[start:end]`` recovers
    the paragraph, internal newlines included, trailing newline excluded).
    """

    paragraphs: list[tuple[int, int]] = []
    start: int | None = None
    end = 0
    pos = 0
    for line in text.splitlines(keepends=True):
        content_end = pos + len(line.rstrip("\r\n"))
        if line.strip():
            if start is None:
                start = pos
            end = content_end
        elif start is not None:
            paragraphs.append((start, end))
            start = None
        pos += len(line)
    if start is not None:
        paragraphs.append((start, end))
    return tuple(paragraphs)


@dataclass(frozen=True, slots=True)
class Segment:
    """One addressable unit of a :class:`SubjectDocument` (PRD R2).

    ``anchors`` and ``meta`` are role-specific (see ``build_questionnaire.py``
    /``build_interview.py`` for exactly which keys each role populates);
    unused keys are simply absent rather than filled with placeholders.
    """

    segment_id: str
    order: int
    role: str
    text: str
    anchors: Mapping[str, Any]
    meta: Mapping[str, Any]
    paragraphs: tuple[tuple[int, int], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.segment_id, str) or not self.segment_id.startswith("seg_"):
            raise SchemaError("segment.segment_id must be a seg_-prefixed string")
        if type(self.order) is not int or self.order < 0:
            raise SchemaError("segment.order must be a non-negative integer")
        if self.role not in _SEGMENT_ROLES:
            raise ValidationError(f"segment.role must be one of {_SEGMENT_ROLES}")
        if not isinstance(self.text, str) or not self.text.strip():
            raise SchemaError("segment.text must be a non-empty string")
        if not isinstance(self.anchors, Mapping):
            raise SchemaError("segment.anchors must be an object")
        object.__setattr__(self, "anchors", dict(self.anchors))
        if not isinstance(self.meta, Mapping):
            raise SchemaError("segment.meta must be an object")
        object.__setattr__(self, "meta", dict(self.meta))
        paragraphs = tuple(tuple(item) for item in self.paragraphs)
        if any(
            len(item) != 2
            or type(item[0]) is not int
            or type(item[1]) is not int
            or item[0] < 0
            or item[1] <= item[0]
            or item[1] > len(self.text)
            for item in paragraphs
        ):
            raise SchemaError("segment.paragraphs must be a tuple of valid (start, end) offsets")
        object.__setattr__(self, "paragraphs", paragraphs)

    @classmethod
    def create(
        cls,
        *,
        subject_key: str,
        order: int,
        role: str,
        text: str,
        anchors: Mapping[str, Any],
        meta: Mapping[str, Any],
    ) -> "Segment":
        """Build a segment, deriving ``segment_id``/``paragraphs`` from the
        rest (design.md SS1): the id is a stable hash of ``subject_key``,
        ``role``, and ``anchors`` so re-building the same source yields the
        same id.
        """

        segment_id = _stable_id("seg", subject_key, role, dict(anchors))
        return cls(
            segment_id=segment_id,
            order=order,
            role=role,
            text=text,
            anchors=dict(anchors),
            meta=dict(meta),
            paragraphs=split_paragraphs(text),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "order": self.order,
            "role": self.role,
            "text": self.text,
            "anchors": dict(self.anchors),
            "meta": dict(self.meta),
            "paragraphs": [list(pair) for pair in self.paragraphs],
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Segment":
        if not isinstance(value, Mapping):
            raise SchemaError("segment must be an object")
        return cls(
            segment_id=value.get("segment_id"),
            order=value.get("order"),
            role=value.get("role"),
            text=value.get("text"),
            anchors=dict(value.get("anchors", {})),
            meta=dict(value.get("meta", {})),
            paragraphs=tuple(tuple(pair) for pair in value.get("paragraphs", ())),
        )


@dataclass(frozen=True, slots=True)
class Provenance:
    """Identity of the inputs a document was built from (PRD R2).

    ``missing_question_ids`` is an addition beyond the PRD's four named
    fields, needed to satisfy AC1 ("a sparse record ... lists missing ids
    in provenance"); it is empty for an interview-only document (there is
    no notion of a "missing question" there).
    """

    question_bank_version: str | None
    theory_metadata_digest: str | None
    probe_bank_digest: str | None
    render_version: str
    missing_question_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("question_bank_version", "theory_metadata_digest", "probe_bank_digest"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise SchemaError(f"provenance.{name} must be a string or null")
        if not isinstance(self.render_version, str) or not self.render_version:
            raise SchemaError("provenance.render_version is required")
        missing = tuple(self.missing_question_ids)
        if any(not isinstance(item, str) or not item for item in missing):
            raise SchemaError("provenance.missing_question_ids must contain non-empty strings")
        object.__setattr__(self, "missing_question_ids", missing)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_bank_version": self.question_bank_version,
            "theory_metadata_digest": self.theory_metadata_digest,
            "probe_bank_digest": self.probe_bank_digest,
            "render_version": self.render_version,
            "missing_question_ids": list(self.missing_question_ids),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Provenance":
        if not isinstance(value, Mapping):
            raise SchemaError("provenance must be an object")
        return cls(
            question_bank_version=value.get("question_bank_version"),
            theory_metadata_digest=value.get("theory_metadata_digest"),
            probe_bank_digest=value.get("probe_bank_digest"),
            render_version=value.get("render_version", RENDER_VERSION),
            missing_question_ids=tuple(value.get("missing_question_ids", ())),
        )


@dataclass(frozen=True, slots=True)
class SubjectDocument:
    """One subject's assembled document (PRD R2).

    ``labels`` carries evaluation-only fields (currently just
    ``reference_label``, corpus records only) that ``render.py`` never
    reads: keeping them on the document rather than passing them alongside
    it makes "never rendered" a structural property that does not depend on
    every call site remembering to drop them.
    """

    schema_version: str
    subject_key: str
    source_kind: str
    provenance: Provenance
    segments: tuple[Segment, ...]
    labels: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValidationError(f"subject_document.schema_version must be {SCHEMA_VERSION!r}")
        if not isinstance(self.subject_key, str) or not self.subject_key:
            raise SchemaError("subject_document.subject_key must be a non-empty string")
        if self.source_kind not in _SOURCE_KINDS:
            raise ValidationError(f"subject_document.source_kind must be one of {_SOURCE_KINDS}")
        if not isinstance(self.provenance, Provenance):
            raise SchemaError("subject_document.provenance must be a Provenance")
        segments = tuple(self.segments)
        if any(not isinstance(item, Segment) for item in segments):
            raise SchemaError("subject_document.segments must contain Segment values")
        ids = [item.segment_id for item in segments]
        if len(ids) != len(set(ids)):
            raise ValidationError("subject_document segment_id values must be unique")
        if tuple(item.order for item in segments) != tuple(range(len(segments))):
            raise ValidationError("subject_document segment order must be a contiguous 0-based sequence")
        object.__setattr__(self, "segments", segments)
        if not isinstance(self.labels, Mapping):
            raise SchemaError("subject_document.labels must be an object")
        reference_label = self.labels.get("reference_label")
        if reference_label is not None and not isinstance(reference_label, str):
            raise SchemaError("subject_document.labels.reference_label must be a string or null")
        object.__setattr__(self, "labels", dict(self.labels))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "subject_key": self.subject_key,
            "source_kind": self.source_kind,
            "provenance": self.provenance.to_dict(),
            "segments": [item.to_dict() for item in self.segments],
            "labels": dict(self.labels),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "SubjectDocument":
        if not isinstance(value, Mapping):
            raise SchemaError("subject document must be an object")
        return cls(
            schema_version=value.get("schema_version", SCHEMA_VERSION),
            subject_key=value.get("subject_key"),
            source_kind=value.get("source_kind"),
            provenance=Provenance.from_dict(value.get("provenance", {})),
            segments=tuple(Segment.from_dict(item) for item in value.get("segments", ())),
            labels=dict(value.get("labels", {})),
        )

    def document_digest(self) -> str:
        """Sha256 over the document's canonical JSON (PRD R6): no timestamps
        exist anywhere in this model, so "excluding timestamps" holds
        trivially; same inputs always produce the same digest."""

        return hashlib.sha256(_canonical_json(self.to_dict()).encode("utf-8")).hexdigest()


def merge(documents: Sequence[SubjectDocument]) -> SubjectDocument:
    """Combine same-subject documents into one ``mixed`` document (PRD R3).

    Questionnaire segments come first, then interview segments, each in
    their own document's existing order; ``order`` is recomputed to stay a
    contiguous 0-based sequence across the merged whole. A single input
    document is accepted too (returned with its own ``source_kind``
    preserved, not forced to ``"mixed"``).
    """

    documents = tuple(documents)
    if not documents:
        raise ValueError("merge requires at least one document")
    subject_keys = {document.subject_key for document in documents}
    if len(subject_keys) != 1:
        raise ValueError("merge requires every document to share one subject_key")
    render_versions = {document.provenance.render_version for document in documents}
    if len(render_versions) != 1:
        raise ValueError("merge requires every document to share one render_version")

    ordered = sorted(documents, key=lambda document: _MERGE_SOURCE_ORDER.get(document.source_kind, 2))
    segments: list[Segment] = []
    for document in ordered:
        for segment in document.segments:
            segments.append(replace(segment, order=len(segments)))

    def _first_non_none(values: Sequence[str | None]) -> str | None:
        return next((value for value in values if value is not None), None)

    provenance = Provenance(
        question_bank_version=_first_non_none([d.provenance.question_bank_version for d in ordered]),
        theory_metadata_digest=_first_non_none([d.provenance.theory_metadata_digest for d in ordered]),
        probe_bank_digest=_first_non_none([d.provenance.probe_bank_digest for d in ordered]),
        render_version=next(iter(render_versions)),
        missing_question_ids=tuple(
            dict.fromkeys(qid for document in ordered for qid in document.provenance.missing_question_ids)
        ),
    )
    labels: dict[str, Any] = {}
    for document in ordered:
        labels.update(document.labels)

    source_kind = ordered[0].source_kind if len(ordered) == 1 else "mixed"
    return SubjectDocument(
        schema_version=SCHEMA_VERSION,
        subject_key=next(iter(subject_keys)),
        source_kind=source_kind,
        provenance=provenance,
        segments=tuple(segments),
        labels=labels,
    )
