"""Loader for the versioned guardrail rules file (``data/guardrails/rules.v2.json``)."""

from __future__ import annotations

from dataclasses import dataclass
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
    rule_id: str
    category: str  # injection | off_scope | crisis
    reply_key: str  # key into ``Rules.replies`` (``category`` or ``category.subtype``)
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class Rules:
    version: str
    rules: tuple[Rule, ...]
    replies: dict[str, str]
    helpline_text: str
    helpline_verified: bool


def parse_rules(payload: dict) -> Rules:
    if not isinstance(payload, dict) or not isinstance(payload.get("version"), str):
        raise ValueError("guardrail rules: version required")
    replies = payload.get("replies")
    helpline = payload.get("helpline")
    if not isinstance(replies, dict) or not all(isinstance(v, str) and v.strip() for v in replies.values()):
        raise ValueError("guardrail rules: replies must be non-empty strings")
    if (not isinstance(helpline, dict) or not isinstance(helpline.get("text"), str)
            or not helpline["text"].strip() or not isinstance(helpline.get("verified"), bool)):
        raise ValueError("guardrail rules: helpline needs text and boolean verified")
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
    return Rules(payload["version"], tuple(rules), dict(replies), helpline["text"], helpline["verified"])


@lru_cache(maxsize=2)
def load_rules(legacy: bool = False) -> Rules:
    path = LEGACY_RULES_PATH if legacy else RULES_PATH
    return parse_rules(json.loads(path.read_text(encoding="utf-8")))
