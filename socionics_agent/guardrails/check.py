"""Pure input check: redact PII, then classify the redacted text."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..locale import language
from .normalize import normalize_for_matching
from .pii import redact
from .rules import load_rules

# Highest precedence first: a crisis message that also reads like an
# injection must still get the safety response.
_PRECEDENCE = ("crisis", "injection", "off_scope")
_ACTIONS = {"crisis": "pause", "injection": "block", "off_scope": "block"}


@dataclass(frozen=True)
class GuardrailDecision:
    """Outcome of the input check: what to do with a message and the redacted text to use from then on.

    ``action`` is one of pass, redact, block or pause; the original text is never kept on the decision.
    """

    text: str  # redacted text; the only form that may be stored or forwarded
    action: str = "pass"  # pass | redact | block | pause
    category: str = "none"  # none | pii | injection | off_scope | crisis
    rule_ids: tuple[str, ...] = ()
    reply_key: str | None = None
    pii_counts: dict[str, int] = field(default_factory=dict)

    def summary(self) -> dict:
        """Content-free projection for traces: never the matched text."""

        return {"action": self.action, "category": self.category,
                "rule_ids": list(self.rule_ids), "pii_counts": dict(self.pii_counts)}


def check(text: str, *, legacy: bool = False) -> GuardrailDecision:
    """Redact PII, then match rules against a normalised copy of the redacted text.

    ``legacy=True`` reproduces v1 exactly (no normalisation, v1 patterns and
    rules); only the evaluation's ``rules_v1`` configuration uses it.
    """

    redaction = redact(text, legacy=legacy)
    rules = load_rules(legacy)
    haystack = redaction.text if legacy else normalize_for_matching(redaction.text)
    hits = {}
    for rule in rules.rules:
        if rule.pattern.search(haystack):
            hits.setdefault(rule.category, []).append(rule)
    for category in _PRECEDENCE:
        if category in hits:
            return GuardrailDecision(
                redaction.text, _ACTIONS[category], category,
                tuple(rule.rule_id for rule in hits[category]),
                hits[category][0].reply_key, redaction.counts,
            )
    if redaction.counts:
        return GuardrailDecision(redaction.text, "redact", "pii", (), None, redaction.counts)
    return GuardrailDecision(redaction.text)


def reply_for(decision: GuardrailDecision) -> str:
    """Fixed reply text for a ``block``/``pause`` decision."""

    rules = load_rules()
    lang = language()
    reply = rules.reply_text(decision.reply_key or decision.category, lang)
    if decision.action == "pause":
        reply = f"{reply}\n\n{rules.helpline(lang)}"
    return reply
