"""Evidence-only quote check for the review panel.

The panel document shows each answer next to the question that prompted it.
A panelist may accidentally quote the question line; that is not evidence
about the respondent. A quote counts only if it is found verbatim inside an
evidence body: user-turn text, questionnaire answer text, accepted-fact text
or import free text.
"""

from __future__ import annotations

from collections.abc import Sequence

from ...context.document import SubjectDocument
from ...context.labels import mask as mask_text
from ...interview.observations import locate_verbatim_span

__all__ = ["evidence_bodies", "evidence_quote", "filter_evidence_quotes"]

_EVIDENCE_ROLES = frozenset({"user_turn", "answer", "accepted_fact", "import_free_text"})


def evidence_bodies(document: SubjectDocument) -> tuple[str, ...]:
    """Masked evidence texts, matching what ``render_panel`` shows the panelists."""

    # A clicked option (meta answer_kind == "choice") is AI wording, never evidence.
    return tuple(
        mask_text(segment.text) for segment in document.segments
        if segment.role in _EVIDENCE_ROLES and segment.meta.get("answer_kind") != "choice"
    )


def evidence_quote(quote: str, bodies: Sequence[str]) -> str | None:
    """The exact evidence substring matching ``quote``, or None if it only
    appears in question text (or nowhere)."""

    for body in bodies:
        located = locate_verbatim_span(quote, body)
        if located is not None:
            return located
    return None


def filter_evidence_quotes(quotes: Sequence[str], document: SubjectDocument) -> tuple[str, ...]:
    """Keep only quotes found verbatim in the respondent's own text, returned as they appear in the document; question lines are dropped."""
    bodies = evidence_bodies(document)
    kept: list[str] = []
    for quote in quotes:
        located = evidence_quote(quote, bodies)
        if located is not None:
            kept.append(located)
    return tuple(kept)
