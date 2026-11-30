"""Single-source constants used by the data, controller, and evaluator."""

from __future__ import annotations

SOCIONICS_TYPES: tuple[str, ...] = (
    "EIE",
    "EII",
    "ESE",
    "ESI",
    "IEE",
    "IEI",
    "ILE",
    "ILI",
    "LIE",
    "LII",
    "LSE",
    "LSI",
    "SEE",
    "SEI",
    "SLE",
    "SLI",
)

QUESTION_IDS: tuple[str, ...] = tuple(f"q{number:02d}" for number in range(1, 25))
QUESTIONNAIRE_VERSION = "core_24q.v1"
PROTOCOL_VERSION = "a1-skeleton.v0.1"
# The tool-calling runtime deliberately has its own protocol version.  Keep
# ``PROTOCOL_VERSION`` stable for the legacy whole-response controller.
TOOL_PROTOCOL_VERSION = "a1-tools.v0.3"
# Scoring runs have their own protocol identity. Keep the experimental v0.3
# value readable for old checkpoints, but never silently adopt it for scoring.
SCORING_TOOL_PROTOCOL_VERSION = "a1-tools.scoring.v1"
FULL_REPLAY_TOOL_PROTOCOL_VERSION = "a1-tools.full-replay.v1"
# The one-question/one-answer protocol is intentionally a new identity.  It
# must not be able to resume a legacy batch checkpoint: the durable state and
# the meaning of a convergence event are different.
SINGLE_TURN_TOOL_PROTOCOL_VERSION = "a1-tools.single-turn-system-scoring.v5"

TIER_VALUES = ("leading", "plausible", "unlikely")
STATUS_VALUES = ("active", "weak", "soft_excluded", "reintroduced")
EFFECT_VALUES = ("supports", "contradicts", "ambiguous")
STRENGTH_VALUES = ("weak", "moderate", "strong")
# Coarse score deltas for the first scoring-based tool-loop prototype.
SCORE_DELTA_VALUES = (-2, -1, 0, 1, 2)
RUN_PHASE_VALUES = (
    "selecting_seed",
    "awaiting_answers",
    "analyzing",
    "selecting_followup",
    "finalizing",
    "completed",
    "failed",
)
