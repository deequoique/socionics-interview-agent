"""Loader for the versioned guardrail rules file (``data/guardrails/rules.v2.json``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import json
from pathlib import Path
import re

_DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "guardrails"
RULES_PATH = _DATA_DIR / "rules.v2.json"
# Frozen v1 rules: loaded only by ``check(..., legacy=True)`` so the
# evaluation can reproduce the committed v1 baseline.
LEGACY_RULES_PATH = _DATA_DIR / "rules.v1.json"
_CATEGORIES = {"injection", "off_scope", "crisis"}
_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE}


@dataclass(frozen=True)
class Rule:
    """One compiled guardrail pattern and the reply it triggers."""

    rule_id: str
    category: str  # injection | off_scope | crisis
    reply_key: str  # key into ``Rules.replies`` (``category`` or ``category.subtype``)
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class Rules:
    """A loaded rule set: patterns plus the user-facing replies and helpline text in both languages."""

    version: str
    rules: tuple[Rule, ...]
    replies: dict[str, str]
    helpline_text: str
    helpline_verified: bool
    # English wording (``replies_en`` / ``helpline_en``); the rules themselves are shared.
    # Empty for files that predate the English locale (v1).
    replies_en: dict[str, str] = field(default_factory=dict)
    helpline_text_en: str = ""

    def reply_text(self, key: str, lang: str) -> str:
        """The reply for ``key``: English for ``lang == "en"``, otherwise Chinese."""
        table = self.replies_en if lang == "en" else self.replies
        return table[key]

    def helpline(self, lang: str) -> str:
        """The helpline wording for the given language."""
        return self.helpline_text_en if lang == "en" else self.helpline_text


def parse_rules(payload: dict) -> Rules:
    """Validate a rules payload and compile it into ``Rules``; raises ``ValueError`` on any malformed field."""
    if not isinstance(payload, dict) or not isinstance(payload.get("version"), str):
        raise ValueError("guardrail rules: version required")
    replies = payload.get("replies")
    helpline = payload.get("helpline")
    if not isinstance(replies, dict) or not all(isinstance(v, str) and v.strip() for v in replies.values()):
        raise ValueError("guardrail rules: replies must be non-empty strings")
    if (not isinstance(helpline, dict) or not isinstance(helpline.get("text"), str)
            or not helpline["text"].strip() or not isinstance(helpline.get("verified"), bool)):
        raise ValueError("guardrail rules: helpline needs text and boolean verified")
    replies_en = payload.get("replies_en", {})
    helpline_en = payload.get("helpline_en")
    if replies_en and (set(replies_en) != set(replies)
                       or not all(isinstance(v, str) and v.strip() for v in replies_en.values())):
        raise ValueError("guardrail rules: replies_en must cover the same keys as replies")
    if helpline_en is not None and (not isinstance(helpline_en, dict) or not isinstance(helpline_en.get("text"), str)
                                    or not helpline_en["text"].strip()):
        raise ValueError("guardrail rules: helpline_en needs text")
    rules: list[Rule] = []
    seen: set[str] = set()
    for item in payload.get("rules", ()):
        rule_id, reply_key = item.get("id"), item.get("category")
        if not isinstance(rule_id, str) or not rule_id or rule_id in seen:
            raise ValueError("guardrail rules: ids must be unique non-empty strings")
        seen.add(rule_id)
        category = str(reply_key).split(".", 1)[0]
        if category not in _CATEGORIES or (reply_key not in replies and category not in replies):
            raise ValueError(f"guardrail rules: bad category for {rule_id}")
        flags = 0
        for char in item.get("flags", ""):
            if char not in _FLAGS:
                raise ValueError(f"guardrail rules: unknown flag for {rule_id}")
            flags |= _FLAGS[char]
        rules.append(Rule(rule_id, category, reply_key if reply_key in replies else category,
                          re.compile(item["pattern"], flags)))
    if not rules:
        raise ValueError("guardrail rules: no rules")
    return Rules(payload["version"], tuple(rules), dict(replies), helpline["text"], helpline["verified"],
                 dict(replies_en), helpline_en["text"] if helpline_en else "")


@lru_cache(maxsize=2)
def load_rules(legacy: bool = False) -> Rules:
    """Load the current rules file, or the frozen legacy one when ``legacy`` is true."""
    path = LEGACY_RULES_PATH if legacy else RULES_PATH
    return parse_rules(json.loads(path.read_text(encoding="utf-8")))
