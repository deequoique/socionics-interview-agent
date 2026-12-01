"""Deterministic rendering of a :class:`~.document.SubjectDocument` into
model-facing text (PRD R4, R6).

Layout, key order, and separators are fixed so that two renders of the same
document (same process or a fresh one) are byte-identical, which is what
lets a caller cache on a prefix of this text. Nothing here is randomised or
time-dependent.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import json
from typing import Any

from .doc_labels import doc_labels
from .document import Segment, SubjectDocument
from .labels import mask as mask_text

__all__ = ["ManifestEntry", "RenderedContext", "render_full", "render_panel", "select_dropped_segments"]

# Which part of the document budget-trimming drops first (PRD R4): whole
# interview segments from the end of the interview part, then the longest
# questionnaire segments.
_INTERVIEW_ROLES = frozenset({"user_turn", "accepted_fact"})
_QUESTIONNAIRE_ROLES = frozenset({"answer", "import_free_text"})
# Free-conversation panel sections that are not evidence; trimmed first
# (theory references before the review summary, each from the end).
_AUXILIARY_TRIM_ORDER = ("theory_reference", "review_summary")
_SEPARATOR = "\n\n"


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    """One segment's fate in a render (design.md SS3): ``chars`` is the
    length of that segment's own rendered block (metadata line + body,
    post-masking), the quantity budget trimming actually accounts against."""

    segment_id: str
    role: str
    chars: int
    included: bool

    def to_dict(self) -> dict[str, Any]:
        return {"segment_id": self.segment_id, "role": self.role, "chars": self.chars, "included": self.included}


@dataclass(frozen=True, slots=True)
class RenderedContext:
    text: str
    manifest: tuple[ManifestEntry, ...]
    context_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "manifest": [entry.to_dict() for entry in self.manifest],
            "context_digest": self.context_digest,
        }


def _header_line(document: SubjectDocument) -> str:
    counts = {"answer": 0, "import_free_text": 0, "user_turn": 0, "accepted_fact": 0}
    for segment in document.segments:
        counts[segment.role] = counts.get(segment.role, 0) + 1
    labels = doc_labels()
    source = labels.get(f"source_{document.source_kind}", document.source_kind)
    return labels["header"].format(
        source=source,
        total=len(document.segments),
        answers=counts["answer"],
        imports=counts["import_free_text"],
        turns=counts["user_turn"],
        facts=counts["accepted_fact"],
    )


def _segment_header(segment: Segment, counters: dict[str, int]) -> str:
    labels = doc_labels()
    if segment.role == "answer":
        question_id = segment.anchors.get("question_id", "?")
        elements = ", ".join(segment.meta.get("elements") or ())
        demands = ", ".join(segment.meta.get("explicit_demands") or ()) or labels["none"]
        observable = ", ".join(segment.meta.get("natural_observation_opportunities") or ()) or labels["none"]
        return labels["answer_header"].format(
            qid=question_id, elements=elements, demands=demands, observable=observable
        )
    if segment.role == "import_free_text":
        counters["import_free_text"] = counters.get("import_free_text", 0) + 1
        return labels["import_header"].format(n=counters["import_free_text"])
    if segment.role == "user_turn":
        sequence = segment.meta.get("turn_sequence")
        header = labels["turn_open_numbered"].format(n=sequence) if sequence is not None else labels["turn_open"]
        elements = segment.meta.get("elements") or ()
        if elements:
            demands = segment.meta.get("explicit_demands") or ()
            suffix = f" ({', '.join(demands)})" if demands else ""
            header += labels["turn_probe"].format(element=elements[0], suffix=suffix)
        return header + "]"
    if segment.role == "accepted_fact":
        counters["accepted_fact"] = counters.get("accepted_fact", 0) + 1
        domain = segment.meta.get("life_domain") or labels["unknown"]
        return labels["fact_header"].format(n=counters["accepted_fact"], domain=domain)
    if segment.role == "review_summary":
        return labels["review_summary_header"]
    if segment.role == "theory_reference":
        return labels["theory_header"]
    raise ValueError(f"unknown segment role: {segment.role!r}")


def _segment_body(segment: Segment, *, include_question_text: bool) -> str:
    if segment.role == "answer" and include_question_text:
        question_text = segment.meta.get("question_text")
        if question_text:
            labels = doc_labels()
            return f"{labels['question_prefix']} {question_text}\n{labels['answer_prefix']} {segment.text}"
    return segment.text


def select_dropped_segments(
    entries: Sequence[tuple[str, str, int]],
    *,
    header_chars: int,
    budget_chars: int,
) -> frozenset[str]:
    """Pure budget-trimming decision (PRD R4, design.md SS3).

    ``entries`` is ``(segment_id, role, chars)`` in document order, where
    ``chars`` is that segment's full rendered block length. Returns the set
    of segment_ids to drop so that ``header_chars`` plus every kept
    segment's ``chars + len(separator)`` fits within ``budget_chars``.
    Drops whole segments from the end of the interview part first (last
    document position first), then the longest questionnaire segments;
    never reorders what remains.
    """

    remaining = {segment_id: chars for segment_id, _role, chars in entries}

    def _total() -> int:
        return header_chars + sum(chars + len(_SEPARATOR) for chars in remaining.values())

    if not remaining or _total() <= budget_chars:
        return frozenset()

    dropped: set[str] = set()
    for auxiliary_role in _AUXILIARY_TRIM_ORDER:
        for segment_id in reversed([sid for sid, role, _ in entries if role == auxiliary_role]):
            if _total() <= budget_chars:
                break
            dropped.add(segment_id)
            del remaining[segment_id]
    interview_ids_in_order = [segment_id for segment_id, role, _ in entries if role in _INTERVIEW_ROLES]
    for segment_id in reversed(interview_ids_in_order):
        if _total() <= budget_chars:
            break
        dropped.add(segment_id)
        del remaining[segment_id]

    if _total() > budget_chars:
        questionnaire_ids_longest_first = sorted(
            (
                segment_id
                for segment_id, role, _ in entries
                if role in _QUESTIONNAIRE_ROLES and segment_id in remaining
            ),
            key=lambda segment_id: remaining[segment_id],
            reverse=True,
        )
        for segment_id in questionnaire_ids_longest_first:
            if _total() <= budget_chars:
                break
            dropped.add(segment_id)
            del remaining[segment_id]

    return frozenset(dropped)


def render_full(
    document: SubjectDocument,
    *,
    label_policy: str = "mask",
    budget_chars: int,
    include_question_text: bool = True,
) -> RenderedContext:
    """Render ``document`` into fixed-layout text (PRD R4).

    ``budget_chars`` has no default: callers pass
    ``socionics_agent.config.context_budget_chars()`` (or an override)
    explicitly rather than this module reading the environment itself.
    """

    if label_policy not in ("mask", "keep"):
        raise ValueError("label_policy must be 'mask' or 'keep'")
    if isinstance(budget_chars, bool) or not isinstance(budget_chars, int) or budget_chars < 1:
        raise ValueError("budget_chars must be a positive integer")

    blocks: list[tuple[Segment, str]] = []
    counters: dict[str, int] = {}
    for segment in document.segments:
        header = _segment_header(segment, counters)
        body = _segment_body(segment, include_question_text=include_question_text)
        block = f"{header}\n{body}"
        if label_policy == "mask":
            block = mask_text(block)
        blocks.append((segment, block))

    return _assemble(document, blocks, budget_chars=budget_chars)


def _panel_segment_header(segment: Segment, counters: dict[str, int]) -> str:
    """Panel headers carry no theory metadata (D5): no element, demand, or probe tags."""

    if segment.role == "answer":
        return f"[{segment.anchors.get('question_id', '?')}]"
    if segment.role == "user_turn":
        sequence = segment.meta.get("turn_sequence")
        labels = doc_labels()
        return labels["turn_panel_numbered"].format(n=sequence) if sequence is not None else labels["turn_panel"]
    return _segment_header(segment, counters)


def _panel_segment_body(segment: Segment) -> str:
    if segment.role == "user_turn":
        question_text = segment.meta.get("question_text")
        answer = segment.text
        if segment.meta.get("answer_kind") == "choice":
            options = " / ".join(segment.meta.get("options") or ())
            answer = doc_labels()["choice_answer"].format(options=options, choice=segment.text)
        if question_text:
            labels = doc_labels()
            return f"{labels['question_not_evidence']}: {question_text}\n{labels['answer_label']}: {answer}"
        return answer
    return _segment_body(segment, include_question_text=True)


def render_panel(document: SubjectDocument, *, budget_chars: int) -> RenderedContext:
    """Render ``document`` for the review panel (review-panel design SS1).

    Same layout machinery, separators, manifest shape and budget trimming as
    :func:`render_full`, but with metadata-free headers and each user turn's
    prompting question inside its own block, so trimming drops a question
    together with its answer. Type labels are always masked.
    """

    if isinstance(budget_chars, bool) or not isinstance(budget_chars, int) or budget_chars < 1:
        raise ValueError("budget_chars must be a positive integer")

    blocks: list[tuple[Segment, str]] = []
    counters: dict[str, int] = {}
    for segment in document.segments:
        header = _panel_segment_header(segment, counters)
        blocks.append((segment, mask_text(f"{header}\n{_panel_segment_body(segment)}")))
    return _assemble(document, blocks, budget_chars=budget_chars)


def _assemble(
    document: SubjectDocument, blocks: Sequence[tuple[Segment, str]], *, budget_chars: int,
) -> RenderedContext:
    header_line = _header_line(document)
    entries = [(segment.segment_id, segment.role, len(block)) for segment, block in blocks]
    dropped = select_dropped_segments(entries, header_chars=len(header_line), budget_chars=budget_chars)

    manifest = tuple(
        ManifestEntry(
            segment_id=segment.segment_id,
            role=segment.role,
            chars=len(block),
            included=segment.segment_id not in dropped,
        )
        for segment, block in blocks
    )
    included_blocks = [block for segment, block in blocks if segment.segment_id not in dropped]
    text = _SEPARATOR.join([header_line, *included_blocks]) if included_blocks else header_line

    context_digest = hashlib.sha256(
        json.dumps(
            {"text": text, "manifest": [entry.to_dict() for entry in manifest]},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return RenderedContext(text=text, manifest=manifest, context_digest=context_digest)
