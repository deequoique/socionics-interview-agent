"""The theory-lookup tools as pure functions over the corpus and BM25 index.

Invalid arguments return ``{"error": "..."}``; the MCP wrapper turns that into a tool error.
"""

from __future__ import annotations

import functools
from typing import Any

from ..constants import SOCIONICS_TYPES
from ..probe_bank import CONTRAST_KEYS, load_probe_bank
from ..theory_vocab import ELEMENTS, POSITIONS
from .bm25 import BM25Index
from .corpus import Passage, get_corpus

__all__ = ["get_element", "get_model_a_position", "get_type_profile", "probe_intents", "search_theory"]

MAX_K = 10


@functools.lru_cache(maxsize=1)
def _index() -> BM25Index:
    return BM25Index(get_corpus())


@functools.lru_cache(maxsize=1)
def _by_id() -> dict[str, Passage]:
    return {p.id: p for p in get_corpus()}


def _error(name: str, value: Any, valid: tuple[str, ...]) -> dict[str, str]:
    return {"error": f"unknown {name} {value!r}; valid values: {', '.join(valid)}"}


def search_theory(query: str, k: int = 5) -> dict[str, Any]:
    if not isinstance(query, str):
        return {"error": "query must be a string"}
    if isinstance(k, bool) or not isinstance(k, int):
        return {"error": "k must be an integer"}
    k = max(1, min(MAX_K, k))
    return {
        "passages": [
            {**passage.to_dict(), "score": round(score, 6)} for passage, score in _index().search(query, k)
        ]
    }


def get_element(element: str) -> dict[str, Any]:
    if element not in ELEMENTS:
        return _error("element", element, ELEMENTS)
    ids = [f"rules:information-theory/element/{element}", f"doc:information-theory/02-信息元素/{element}"]
    return {"passages": [_by_id()[i].to_dict() for i in ids if i in _by_id()]}


def get_model_a_position(position: str) -> dict[str, Any]:
    if position not in POSITIONS:
        return _error("position", position, POSITIONS)
    return {"passages": [_by_id()[f"rules:model-a/position/{position}"].to_dict()]}


def get_type_profile(type: str) -> dict[str, Any]:  # noqa: A002 - public tool argument name
    if type not in SOCIONICS_TYPES:
        return _error("type", type, tuple(SOCIONICS_TYPES))
    return {"passages": [_by_id()[f"type:{type}"].to_dict()]}


def _probe_markers(item: Any) -> list[str]:
    observed = item.expected_observations
    if item.role == "element_probe":
        return list(observed.get("markers", ()))
    return [marker for side in ("a", "b") for marker in observed.get(side, {}).get("markers", ())]


def probe_intents(element: str | None = None, contrast: str | None = None, limit: int = 5) -> dict[str, Any]:
    """What probe-bank items want to learn, never how they phrase it.

    ``prompt_zh`` is deliberately not returned: the analyst turns an intent
    into its own question for the interviewer instead of copying bank wording.
    Task-style items (live exercises) are skipped.
    """

    if element is not None and element not in ELEMENTS:
        return _error("element", element, ELEMENTS)
    if contrast is not None and contrast not in CONTRAST_KEYS:
        return _error("contrast", contrast, CONTRAST_KEYS)
    if isinstance(limit, bool) or not isinstance(limit, int):
        return {"error": "limit must be an integer"}
    limit = max(1, min(MAX_K, limit))
    intents = []
    for item in load_probe_bank().items:
        if item.prompt_style == "task":
            continue
        if element is not None and item.element != element:
            continue
        if contrast is not None and item.contrast_key != contrast:
            continue
        intents.append(
            {
                "item_id": item.item_id,
                "element": item.element,
                "role": item.role,
                "contrast": item.contrast_key,
                "attitude_contrast": dict(item.attitude_contrast) if item.attitude_contrast else None,
                "markers": _probe_markers(item),
            }
        )
        if len(intents) == limit:
            break
    return {"intents": intents}
