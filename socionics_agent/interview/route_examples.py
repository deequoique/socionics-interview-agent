"""Synthetic labelled examples for the intent router's dynamic few-shot.

The bank is selected per turn by character-bigram similarity to the user text
and is purely in-context material for ``ProviderConversationPolicy.route``;
it never touches the ledger and nothing is learned across runs.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any

from .conversation import ConversationRoute

# Number of examples placed in each route request, and the cap per route kind
# so near-duplicates of one kind cannot crowd out the contrasting kinds.
FEWSHOT_K = 6
MAX_PER_KIND = 3

_DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "fewshot"
DEFAULT_EXAMPLES_PATH = _DATA_DIR / "route_examples.v1.jsonl"
DEFAULT_EVAL_PATH = _DATA_DIR / "route_eval.v1.jsonl"
# Extra English rows, kept apart so the reviewed Chinese bank (10 per kind) stays untouched.
EN_EXAMPLES_PATH = _DATA_DIR / "route_examples.en.v1.jsonl"

_CJK = re.compile(r"[一-鿿]+")
_LATIN = re.compile(r"[A-Za-z]")
_ASCII_WORD = re.compile(r"[a-z0-9']+")
_ROUTE_KEYS = frozenset({"kind", "new_event", "correction_field", "correction_value",
                         "factual_text", "conversation_text", "target_index"})
_CONTEXT_KEYS = frozenset({"recent_facts", "in_final_review", "requested_field", "has_presented_target"})


@dataclass(frozen=True, slots=True)
class RouteExample:
    """One labelled routing example: a user message, its context and the expected route."""

    id: str
    kind: str
    user_text: str
    context: dict[str, Any]
    route: dict[str, Any]

    def to_request(self) -> dict[str, Any]:
        """The example in the form sent to the model as few-shot context."""
        return {"id": self.id, "user_text": self.user_text, "context": self.context, "route": self.route}


def tokens(text: str) -> frozenset[str]:
    """CJK character bigrams (a lone CJK char counts as itself) plus lowercase ASCII words."""

    found: set[str] = set()
    for run in _CJK.findall(text):
        if len(run) > 1:
            found.update(run[i:i + 2] for i in range(len(run) - 1))
        else:
            found.add(run)
    found.update(_ASCII_WORD.findall(text.lower()))
    return frozenset(found)


def _validate(record: dict[str, Any]) -> RouteExample:
    example = RouteExample(record["id"], record["kind"], record["user_text"], record["context"], record["route"])
    if set(example.route) != _ROUTE_KEYS or set(example.context) != _CONTEXT_KEYS:
        raise ValueError(f"{example.id}: unexpected route or context keys")
    if example.route["kind"] != example.kind:
        raise ValueError(f"{example.id}: route kind differs from record kind")
    route = ConversationRoute(**example.route)
    route.validate_spans(example.user_text)
    target = example.route["target_index"]
    if target is not None and target > len(example.context["recent_facts"]):
        raise ValueError(f"{example.id}: target_index beyond recent_facts")
    return example


def load_records(path: Path) -> tuple[RouteExample, ...]:
    """Read a JSONL file of examples, validating each row and rejecting duplicate ids."""
    records = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(_validate(json.loads(line)))
    if len({r.id for r in records}) != len(records):
        raise ValueError("duplicate example ids")
    return tuple(records)


class RouteExampleBank:
    """A searchable bank of routing examples that picks the ones most similar to a new message.

    Banks are cached per file so the JSONL is parsed once per process.
    """

    _cache: dict[Path, "RouteExampleBank"] = {}

    def __init__(self, examples: tuple[RouteExample, ...]) -> None:
        self.examples = examples
        self._tokens = {example.id: tokens(example.user_text) for example in examples}

    @classmethod
    def load(cls, path: Path = DEFAULT_EXAMPLES_PATH) -> "RouteExampleBank":
        """The cached bank for a JSONL file (the default Chinese examples unless a path is given)."""
        key = Path(path).resolve()
        if key not in cls._cache:
            cls._cache[key] = cls(load_records(key))
        return cls._cache[key]

    @classmethod
    def load_with_english(cls) -> "RouteExampleBank":
        """The default bank plus the English rows (English input needs same-language examples)."""

        key = Path(EN_EXAMPLES_PATH).resolve()
        if key not in cls._cache:
            cls._cache[key] = cls(load_records(DEFAULT_EXAMPLES_PATH) + load_records(EN_EXAMPLES_PATH))
        return cls._cache[key]

    def select(self, user_text: str, k: int = FEWSHOT_K) -> tuple[RouteExample, ...]:
        """Top ``k`` by Jaccard similarity, ties by id, at most ``MAX_PER_KIND`` per kind."""

        query = tokens(user_text)

        def score(example: RouteExample) -> float:
            other = self._tokens[example.id]
            union = len(query | other)
            return len(query & other) / union if union else 0.0

        # For a Latin-script query, equal scores prefer rows without Chinese so an English
        # message is not padded with arbitrary Chinese examples.
        latin_query = bool(_LATIN.search(user_text)) and not _CJK.search(user_text)

        def cjk_penalty(example: RouteExample) -> int:
            return 1 if latin_query and _CJK.search(example.user_text) else 0

        ranked = sorted(self.examples, key=lambda e: (-score(e), cjk_penalty(e), e.id))
        chosen: list[RouteExample] = []
        per_kind: dict[str, int] = {}
        for example in ranked:
            if per_kind.get(example.kind, 0) >= MAX_PER_KIND:
                continue
            chosen.append(example)
            per_kind[example.kind] = per_kind.get(example.kind, 0) + 1
            if len(chosen) == k:
                break
        return tuple(chosen)


def to_request_examples(selected: tuple[RouteExample, ...]) -> list[dict[str, Any]]:
    """Convert selected examples to the request payload form."""
    return [example.to_request() for example in selected]
