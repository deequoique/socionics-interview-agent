"""Interview-side document builder (PRD R3).

Probe-answer matching rule
--------------------------
``socionics_agent.interview.models.InterviewState`` does not durably record
a turn-to-probe link anywhere obvious, so this is documented here rather
than assumed:

``ConversationProgress.outstanding_probe`` only ever names the *current*
still-open probe (``OutstandingProbe.asked_turn_id`` is the *assistant*
turn that asked it) and is replaced or cleared the moment it is answered or
a new probe is asked (``orchestrator._check_probe_answer``,
``orchestrator._with_response``) -- by the time a whole-run document is
built, that field carries no history at all.

The one durable, per-turn record that survives is the element-observation
ledger: a ``source_kind="reflective_probe"`` observation's
``anchor_turn_id`` is the *user* turn whose reflective reply was extracted,
and its ``probe_item_id`` names which probe it answered
(``observations.ElementObservation.from_raw_reflective``,
``orchestrator._check_probe_answer``). This builder tags a user turn as a
probe answer exactly when the live ledger holds such an observation
anchored to it, and looks up that probe's ``element``/``demands`` in the
probe bank for the segment's metadata.

A ``situational_open`` probe cleared instead by an ordinary event/fact
narrative is *not* tagged this way: that reply already has its own segment
(an ordinary user turn, and the fact it produced has its own
``accepted_fact`` segment), and once a fact is accepted there is no durable
per-turn link back to the probe that prompted it.

Segment ordering
-----------------
User-turn segments are ordered by ``turn.sequence``; accepted-fact segments
follow, in ``ConfirmedFacts.active_facts()``'s own (confirmation) order.
Interleaving turns and facts by true chronology is not attempted: the PRD
does not require it, and ``InterviewState`` does not keep enough to
reconstruct it precisely (a fact's own turn-level provenance is the
*narrative* turns that fed it, not a single moment in the turn sequence).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..probe_bank import ProbeBank, ProbeItem
from .doc_labels import doc_labels
from .document import RENDER_VERSION, SCHEMA_VERSION, Provenance, Segment, SubjectDocument

__all__ = ["from_interview_state"]

# Text turns durably excluded from the document regardless of turn_kind
# (belt and suspenders: older checkpoints may hydrate turn_kind from this
# same text prefix -- see ConversationTurn.from_dict's default_kind -- but
# a duck-typed caller's turn_kind might not be trustworthy).
_EXCLUDED_USER_TURN_KINDS = frozenset({"verification", "system", "guardrail_blocked"})
_VERIFICATION_TEXT_PREFIX = "[fact_verification]"


def _probe_by_id(bank: ProbeBank, item_id: str) -> ProbeItem | None:
    return next((item for item in bank.items if item.item_id == item_id), None)


def _reflective_probe_item_id_by_turn(observations: Sequence[Any]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for observation in observations:
        if getattr(observation, "source_kind", None) != "reflective_probe":
            continue
        anchor_turn_id = getattr(observation, "anchor_turn_id", None)
        probe_item_id = getattr(observation, "probe_item_id", None)
        if anchor_turn_id and probe_item_id:
            mapping[anchor_turn_id] = probe_item_id
    return mapping


def _is_document_user_turn(turn: Any) -> bool:
    if getattr(turn, "speaker", None) != "user":
        return False
    if getattr(turn, "turn_kind", None) in _EXCLUDED_USER_TURN_KINDS:
        return False
    text = getattr(turn, "text", "") or ""
    return not text.startswith(_VERIFICATION_TEXT_PREFIX)


def _preceding_question_text(turns: Sequence[Any], *, after_sequence: int | None, before_sequence: int) -> str | None:
    """Text of the last assistant turn strictly between two user turns.

    ``after_sequence`` is the previous document user turn's sequence (None for
    the first). Used by the panel render to show what prompted an answer.
    """

    question: str | None = None
    for turn in sorted(turns, key=lambda item: item.sequence):
        if getattr(turn, "speaker", None) != "assistant":
            continue
        if after_sequence is not None and turn.sequence <= after_sequence:
            continue
        if turn.sequence >= before_sequence:
            break
        text = getattr(turn, "text", "") or ""
        if text:
            question = text
    return question


def _user_turn_segment(
    turn: Any, *, subject_key: str, order: int, probe: ProbeItem | None, question_text: str | None = None,
    choice_options: Sequence[str] | None = None,
) -> Segment:
    meta: dict[str, Any] = {"turn_kind": turn.turn_kind, "turn_sequence": turn.sequence}
    if choice_options:
        # A clicked option is the interviewer's wording, not the user's: the
        # panel renderer labels it and the evidence check excludes it.
        meta["answer_kind"] = "choice"
        meta["options"] = list(choice_options)
    if question_text:
        # Read only by render_panel; render_full ignores it.
        meta["question_text"] = question_text
    anchors: dict[str, str] = {"turn_id": turn.turn_id}
    if probe is not None:
        meta["elements"] = [probe.element]
        meta["explicit_demands"] = list(probe.demands)
        anchors["probe_item_id"] = probe.item_id
    return Segment.create(
        subject_key=subject_key, order=order, role="user_turn", text=turn.text, anchors=anchors, meta=meta,
    )


def _subject_key(state: Any) -> str:
    """The document's ``subject_key`` is the *run*, not the conversation.

    PRD R2/R3 define the subject key of a run as the run id, and
    ``document.merge`` requires the import document (``subject_key`` =
    ``run_id``) and this interview document to share one subject key --
    so ``InterviewState.run_id`` is the field to read here, not
    ``conversation_id``. The fallback to ``conversation_id`` exists only
    for duck-typed test doubles that predate ``run_id`` on their fixture;
    a real ``InterviewState`` always has ``run_id``.
    """

    run_id = getattr(state, "run_id", None)
    return run_id if run_id else state.conversation_id


def _accepted_fact_segment(confirmed: Any, *, subject_key: str, order: int, life_domain: str | None) -> Segment:
    fact = confirmed.fact
    labels = doc_labels()
    lines = [f"{labels['fact_situation']}: {fact.situation}", f"{labels['fact_action']}: {fact.actual_action}"]
    if fact.decision_factors:
        lines.append(f"{labels['fact_factors']}: {labels['fact_joiner'].join(fact.decision_factors)}")
    lines.append(f"{labels['fact_outcome']}: {fact.outcome}")
    meta = {"life_domain": life_domain}
    return Segment.create(
        subject_key=subject_key,
        order=order,
        role="accepted_fact",
        text="\n".join(lines),
        anchors={"confirmation_id": confirmed.confirmation_id},
        meta=meta,
    )


FALLBACK_THEORY_QUERY_K = 6
MAX_THEORY_REFERENCES = 8
# Bound the fallback BM25 query: the tail of the user's own words is the most
# recent and keeps the query cheap and deterministic.
_FALLBACK_QUERY_MAX_CHARS = 1500


def _theory_references(progress: Any, document_turns: Sequence[Any]) -> list[tuple[str, str]]:
    """``(passage_id, title)`` pairs: the analyst's retrieved passages, else a
    deterministic BM25 query over the user's own turns (top 6)."""

    analysis = getattr(progress, "analysis", None) or {}
    pairs: list[tuple[str, str]] = []
    for item in analysis.get("retrieved_passages") or ():
        if isinstance(item, dict) and item.get("passage_id") and item.get("title"):
            pairs.append((str(item["passage_id"]), str(item["title"])))
    if pairs:
        return pairs[:MAX_THEORY_REFERENCES]
    query = "\n".join(turn.text for turn in document_turns)[-_FALLBACK_QUERY_MAX_CHARS:]
    if not query.strip():
        return []
    from ..knowledge.tools import search_theory

    result = search_theory(query, FALLBACK_THEORY_QUERY_K)
    return [(p["id"], p["title"]) for p in result.get("passages", ())]


def _free_run_auxiliary_segments(
    state: Any, subject_key: str, document_turns: Sequence[Any], *, start_order: int,
) -> list[Segment]:
    """Review summary and theory references of a free-conversation run.

    Old-flow states carry neither ``progress.analysis`` nor ``progress.review``
    and get no extra segments, so their documents are unchanged. The analyst's
    ``leaning`` and any other analyst text are deliberately never read here.
    """

    progress = getattr(state, "progress", None)
    review = getattr(progress, "review", None)
    if getattr(progress, "analysis", None) is None and not review:
        return []
    segments: list[Segment] = []
    items = [
        item for item in ((review or {}).get("items") or ())
        if isinstance(item, dict) and not item.get("removed") and str(item.get("text", "")).strip()
    ]
    if items:
        segments.append(Segment.create(
            subject_key=subject_key, order=start_order + len(segments), role="review_summary",
            text="\n".join(f"{index}. {item['text'].strip()}" for index, item in enumerate(items, 1)),
            anchors={"review": "confirmed_items"}, meta={},
        ))
    references = _theory_references(progress, document_turns)
    if references:
        segments.append(Segment.create(
            subject_key=subject_key, order=start_order + len(segments), role="theory_reference",
            text="\n".join(f"- {title}（{passage_id}）" for passage_id, title in references),
            anchors={"theory": "references"}, meta={},
        ))
    return segments


def from_interview_state(state: Any, *, probe_bank: ProbeBank) -> SubjectDocument:
    """Build an interview document from ``InterviewState`` (duck-typed).

    AC2: excludes verification/system turns (and any text still carrying
    the legacy ``[fact_verification]`` prefix); a turn that answered an
    outstanding probe carries that probe's element (see the module
    docstring for the exact matching rule); only active (non-denied,
    non-superseded) facts appear as ``accepted_fact`` segments. The
    document's ``subject_key`` is the run id (see :func:`_subject_key`).
    """

    subject_key = _subject_key(state)
    probe_item_id_by_turn = _reflective_probe_item_id_by_turn(state.element_observations)

    document_turns = sorted(
        (turn for turn in state.turns if _is_document_user_turn(turn)),
        key=lambda turn: turn.sequence,
    )
    segments: list[Segment] = []
    previous_sequence: int | None = None
    for turn in document_turns:
        probe_item_id = probe_item_id_by_turn.get(turn.turn_id)
        probe = _probe_by_id(probe_bank, probe_item_id) if probe_item_id else None
        question_text = _preceding_question_text(
            state.turns, after_sequence=previous_sequence, before_sequence=turn.sequence,
        )
        turn_meta = getattr(getattr(state, "progress", None), "turn_meta", None) or {}
        choice = turn_meta.get(turn.turn_id) or {}
        segments.append(
            _user_turn_segment(
                turn, subject_key=subject_key, order=len(segments), probe=probe, question_text=question_text,
                choice_options=choice.get("options") if choice.get("answer_kind") == "choice" else None,
            )
        )
        previous_sequence = turn.sequence

    event_life_domains = state.event_life_domains
    for confirmed in state.confirmed_facts.active_facts():
        domain = event_life_domains.get(confirmed.confirmation_id)
        segments.append(
            _accepted_fact_segment(confirmed, subject_key=subject_key, order=len(segments), life_domain=domain)
        )

    segments.extend(_free_run_auxiliary_segments(state, subject_key, document_turns, start_order=len(segments)))

    provenance = Provenance(
        question_bank_version=None,
        theory_metadata_digest=None,
        probe_bank_digest=probe_bank.digest if probe_bank is not None else None,
        render_version=RENDER_VERSION,
        missing_question_ids=(),
    )
    return SubjectDocument(
        schema_version=SCHEMA_VERSION,
        subject_key=subject_key,
        source_kind="interview",
        provenance=provenance,
        segments=tuple(segments),
        labels={},
    )
