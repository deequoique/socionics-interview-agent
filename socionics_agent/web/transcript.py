"""Pure transcript projection and status mapping for the interview runs API.

See ``.trellis/tasks/09-26-interview-runs-api/prd.md`` R5/R6 and
``design.md`` §4. Both functions here are pure (no I/O, no coordinator
access) so they are unit-tested directly against synthetic
``InterviewState``/``ConversationTurn`` values.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..interview.models import InterviewState

# R5: a transcript turn is dropped when its ``turn_kind`` is one of these --
# private application bookkeeping, never something the user said or a reply
# meant for them.
_DROPPED_TURN_KINDS = frozenset({"verification", "system"})
# Belt-and-suspenders (R5): an accepted-by-default acceptance is recorded as
# a *system*-speaker ``verification`` turn (already dropped above), but this
# catches the same prefix regardless of speaker/turn_kind bookkeeping drift.
_VERIFICATION_TEXT_PREFIX = "[fact_verification]"
# Explicit runtime commands (``:finish``, ``:confirm <id>`` ...) are submitted as
# user turns by the web layer's finish endpoint and the CLI; they are control
# input, never something the person said, so the owner-facing transcript drops
# them (the assistant's reply to the command is still shown).
_COMMAND_PREFIX = ":"


@dataclass(frozen=True, slots=True)
class TranscriptTurn:
    """One transcript entry returned to the run's owner (R5)."""

    seq: int
    speaker: str
    text: str
    created_at: str
    # Short choices the interviewer offered with this (assistant) message.
    options: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {
            "seq": self.seq, "speaker": self.speaker, "text": self.text, "created_at": self.created_at,
        }
        if self.options:
            data["options"] = list(self.options)
        return data


def project(state: InterviewState) -> tuple[TranscriptTurn, ...]:
    """Project ``state.turns`` down to what the owner may see (R5).

    Keeps only ``user``/``assistant`` speaker turns, drops
    ``verification``/``system`` turn kinds and any accepted-by-default
    ``[fact_verification]``-prefixed text, and never carries a
    ``source_span`` (the output shape below simply has no such field).
    """

    kept: list[TranscriptTurn] = []
    for turn in state.turns:
        if turn.speaker not in ("user", "assistant"):
            continue
        if turn.turn_kind in _DROPPED_TURN_KINDS:
            continue
        if turn.text.startswith(_VERIFICATION_TEXT_PREFIX):
            continue
        if turn.speaker == "user" and turn.text.lstrip().startswith(_COMMAND_PREFIX):
            continue
        options = ()
        if turn.speaker == "assistant":
            options = tuple(state.progress.turn_meta.get(turn.turn_id, {}).get("options", ()))
        kept.append(TranscriptTurn(
            seq=turn.sequence, speaker=turn.speaker, text=turn.text, created_at=turn.created_at, options=options,
        ))
    return tuple(kept)


def status_for(*, abandoned: bool, runtime_status: str) -> str:
    """The coarse web-level status (R6): ``completed``/``abandoned``/``active``.

    ``abandoned`` wins even over a runtime status of ``completed`` -- once a
    run is marked abandoned it stays abandoned regardless of what the
    (frozen, no-longer-advancing) coordinator state happens to say.
    """

    if abandoned:
        return "abandoned"
    if runtime_status == "completed":
        return "completed"
    return "active"


__all__ = ["TranscriptTurn", "project", "status_for"]
