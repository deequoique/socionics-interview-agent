"""Shared theory vocabulary frozen for the element-evidence pipeline.

This module owns naming only: the canonical Model A element list, the eight
Model A position names (in leading-to-demonstrative order), the observation
attitude/dimension-marker enums used by the element observation ledger, the
strong/weak position split, and the life-domain enum. It does not know
candidate types, question-loop state, or provider tools.

See ``.trellis/tasks/09-19-element-evidence-typing/design.md`` (§1) for the
frozen contract this module implements.
"""

from __future__ import annotations

from .information_theory import ELEMENTS

# The eight Model A function positions, in canonical leading (1) to
# demonstrative (8) order. Index ``i`` in a Model A stack (see
# ``socionics_agent/model_a.py``) corresponds to ``POSITIONS[i]``.
POSITIONS: tuple[str, ...] = (
    "leading",
    "creative",
    "role",
    "vulnerable",
    "suggestive",
    "mobilising",
    "ignoring",
    "demonstrative",
)

# Positions considered "strong" (confident, frequently exercised) versus
# "weak" (avoided or unreliable) in Model A theory.
STRONG_POSITIONS: frozenset[str] = frozenset({"leading", "creative", "ignoring", "demonstrative"})
WEAK_POSITIONS: frozenset[str] = frozenset({"role", "vulnerable", "suggestive", "mobilising"})

# How a respondent relates to an element in their own account of events.
ATTITUDES: tuple[str, ...] = (
    "acted_with",
    "sought_from_others",
    "avoided",
    "silent_competent",
    "unclear",
)

# What kind of justification/evidence marker accompanies an element mention.
DIMENSION_MARKERS: tuple[str, ...] = (
    "precedent_only",
    "cites_norms",
    "situational_adaptation",
    "temporal_framing",
    "unknown",
)

# Coarse life-domain buckets used for coverage/sufficiency accounting.
LIFE_DOMAINS: tuple[str, ...] = (
    "work",
    "relationships",
    "health_body",
    "money_things",
    "plans_time",
    "other",
)

__all__ = [
    "ATTITUDES",
    "DIMENSION_MARKERS",
    "ELEMENTS",
    "LIFE_DOMAINS",
    "POSITIONS",
    "STRONG_POSITIONS",
    "WEAK_POSITIONS",
]
