"""Pure helpers for the free-conversation flow (no I/O, no provider calls).

The coordinator (``free_coordinator.py``) owns persistence and the model
calls; this module holds the decisions that are easy to pin in tests: command
parsing, analysis freshness, when to offer a wrap-up, and how the analyst's
result is merged into ``progress.analysis``.
"""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from ..locale import language

# Safety valve: after this many user turns the interviewer offers to wrap up
# even if the analyst never says there is enough to type. The user can always
# decline and continue, or finish at any time.
MAX_USER_TURNS = 20
# After a declined offer, wait this many user turns before offering again.
WRAP_UP_COOLDOWN_TURNS = 4

# "Getting to know you" phase (R10): the first few user turns ask about the
# person's everyday situation. It ends after this many user turns, or earlier
# once the analyst reports the user has told a concrete episode.
GET_TO_KNOW_TURNS = 3
# R13: this many consecutive user replies of at most SHORT_REPLY_CHARS chars
# (Chinese) or SHORT_REPLY_WORDS words (English: a character count would make
# one ordinary word "short") count as "very short"; the interviewer may then
# ask what to talk about.
SHORT_REPLY_STREAK = 3
SHORT_REPLY_CHARS = 8
SHORT_REPLY_WORDS = 3

KNOWN_COMMANDS = frozenset({"continue", "finish", "review_remove", "review_confirm", "label", "retry"})
_COMMAND_RE = re.compile(r"^:([A-Za-z][A-Za-z_]*)(?:\s+(.*))?$", re.DOTALL)


def parse_command(text: str) -> tuple[str, str] | None:
    """``(name, argument)`` for a known ``:command``, else ``None`` (plain text)."""

    match = _COMMAND_RE.fullmatch(text.strip())
    if match is None or match.group(1).lower() not in KNOWN_COMMANDS:
        return None
    return match.group(1).lower(), (match.group(2) or "").strip()


def user_turn_count(state: Any) -> int:
    """Real user contributions: narrative turns, not controls or guardrail blocks."""

    return sum(1 for turn in state.turns if turn.speaker == "user" and turn.turn_kind == "narrative")


def interview_phase(analysis: Mapping[str, Any] | None, user_turns: int) -> str:
    """``getting_to_know`` for the first turns unless an episode was already told, else ``deepen``."""

    if user_turns > GET_TO_KNOW_TURNS or (analysis and analysis.get("episode_told")):
        return "deepen"
    return "getting_to_know"


def _is_short_reply(text: str) -> bool:
    if language() == "en":
        return len(text.split()) <= SHORT_REPLY_WORDS
    return len(text) <= SHORT_REPLY_CHARS


def replies_are_short(state: Any) -> bool:
    """True when the last few narrative replies were all short, so the interviewer should ask lighter, easier questions."""
    texts = [turn.text.strip() for turn in state.turns if turn.speaker == "user" and turn.turn_kind == "narrative"]
    recent = texts[-SHORT_REPLY_STREAK:]
    return len(recent) == SHORT_REPLY_STREAK and all(_is_short_reply(text) for text in recent)


def interest_map(analysis: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The user's own life domains and suggested main thread (never ``leaning``)."""

    if not analysis or not (analysis.get("life_domains") or analysis.get("main_thread")):
        return None
    return {"domains": list(analysis.get("life_domains", ())), "main_thread": analysis.get("main_thread")}


def analysis_status(progress: Any, user_turns: int, *, failed: bool) -> str:
    """``absent`` | ``failed`` | ``ok`` (at most one turn behind) | ``stale``."""

    analysis = progress.analysis
    if analysis is None:
        return "failed" if failed else "absent"
    if failed:
        return "failed"
    return "ok" if analysis.get("analyzed_user_turns", 0) >= user_turns - 1 else "stale"


def intent_for_reply(analysis: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Only the question intent crosses to the interviewer; ``leaning`` never does."""

    if not analysis:
        return None
    intent = analysis.get("next_intent")
    if not isinstance(intent, Mapping) or not intent.get("learn"):
        return None
    return {key: intent.get(key) for key in ("learn", "kind_of_experience", "anchor")}


def should_offer_wrap_up(progress: Any, user_turns: int, *, enough_to_type: bool) -> bool:
    """Decide whether this turn may offer to wrap up.

    Only once there is enough to type (or the turn cap is hit), and not again until the cooldown has passed since the last offer.
    """
    if not (enough_to_type or user_turns >= MAX_USER_TURNS):
        return False
    offered_at = progress.wrap_up_offered_at
    return offered_at == 0 or user_turns - offered_at >= WRAP_UP_COOLDOWN_TURNS


def merge_analysis(previous: Mapping[str, Any] | None, result: Mapping[str, Any], analyzed_user_turns: int) -> dict[str, Any]:
    """The stored analysis: the validated result plus freshness; passages carry over when none were found."""

    merged = dict(result)
    merged["analyzed_user_turns"] = analyzed_user_turns
    if not merged.get("retrieved_passages") and previous:
        merged["retrieved_passages"] = list(previous.get("retrieved_passages", ()))
    return merged


def analyst_trace_summary(analysis: Mapping[str, Any] | None, status: str) -> dict[str, Any]:
    """Content the notebook shows for the analysis the interviewer used this turn."""

    analysis = analysis or {}
    intent = analysis.get("next_intent") or {}
    return {
        "status": status,
        "learn": intent.get("learn"),
        "kind_of_experience": intent.get("kind_of_experience"),
        "anchor_quote": intent.get("anchor"),
        "unresolved": list(analysis.get("unresolved", ())),
        "tool_calls": list(analysis.get("tool_calls", ())),
        "enough_to_type": bool(analysis.get("enough_to_type", False)),
        "life_domains": list(analysis.get("life_domains", ())),
        "main_thread": analysis.get("main_thread"),
        "leaning": list(analysis.get("leaning", ())),
    }


__all__ = [
    "GET_TO_KNOW_TURNS",
    "MAX_USER_TURNS",
    "WRAP_UP_COOLDOWN_TURNS",
    "analysis_status",
    "analyst_trace_summary",
    "intent_for_reply",
    "interest_map",
    "interview_phase",
    "replies_are_short",
    "merge_analysis",
    "parse_command",
    "should_offer_wrap_up",
    "user_turn_count",
]
