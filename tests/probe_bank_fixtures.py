"""Shared, self-contained probe bank fixtures for the deferred-judge-planner tests.

The real ``data/question-banks/probes.v0.1.json`` file is owned by a sibling
task and is mid-flight (see task dispatch notes); these tests build a small,
independently valid :class:`~socionics_agent.probe_bank.ProbeBank` via the
public ``ProbeBank.from_dict`` API instead of depending on that file.
"""

from __future__ import annotations

from typing import Any

from socionics_agent import model_a
from socionics_agent.probe_bank import ProbeBank


def _source(origin: str = "authored") -> dict[str, Any]:
    return {
        "origin": origin,
        "original_id": None,
        "original_lang": "zh",
        "original_text_en": None,
        "licence": "internal",
        "adapted": False,
    }


def _review() -> dict[str, Any]:
    return {"status": "reviewed", "reviewer": "fixture", "notes": None}


def element_probe_item(
    item_id: str, element: str, *, prompt_zh: str | None = None, prompt_style: str = "situational_open",
) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "role": "element_probe",
        "element": element,
        "contrast": None,
        "attitude_contrast": None,
        "dimension_contrast": None,
        "dimension_note": None,
        "prompt_zh": prompt_zh or "最近有没有遇到类似的事，需要你自己拿主意？",
        "prompt_style": prompt_style,
        "expected_observations": {"markers": ["示例标记"]},
        "demands": [],
        "targets_relations": [],
        "source": _source(),
        "review": _review(),
    }


_LEADING_CREATIVE_DIMENSION = {"leading": "temporal_framing", "creative": "situational_adaptation"}


def contrast_probe_item(
    item_id: str, element: str, position_a: str, position_b: str, *, prompt_zh: str | None = None,
    prompt_style: str = "situational_open",
) -> dict[str, Any]:
    is_leading_creative = frozenset((position_a, position_b)) == frozenset(_LEADING_CREATIVE_DIMENSION)
    dimension_contrast = (
        {"a": _LEADING_CREATIVE_DIMENSION[position_a], "b": _LEADING_CREATIVE_DIMENSION[position_b]}
        if is_leading_creative
        else None
    )
    return {
        "item_id": item_id,
        "role": "contrast_probe",
        "element": element,
        "contrast": {"position_a": position_a, "position_b": position_b},
        "attitude_contrast": None if is_leading_creative else {"a": "acted_with", "b": "sought_from_others"},
        "dimension_contrast": dimension_contrast,
        "dimension_note": None,
        "prompt_zh": prompt_zh or f"遇到类似情况，你通常是自己决定还是找人商量？",
        "prompt_style": prompt_style,
        "expected_observations": {
            "a": {"attitude": "acted_with", "markers": ["示例标记a"]},
            "b": {"attitude": "sought_from_others", "markers": ["示例标记b"]},
        },
        "demands": [],
        "targets_relations": [],
        "source": _source(),
        "review": _review(),
    }


def build_probe_bank(items: list[dict[str, Any]]) -> ProbeBank:
    return ProbeBank.from_dict({
        "registry_id": "fixture-probe-bank",
        "version": "fixture.v1",
        "status": "fixture",
        "language": "zh",
        "items": items,
    })


ELEMENTS_ORDER = ("Ti", "Te", "Fi", "Fe", "Ni", "Ne", "Si", "Se")


def full_coverage_bank(*, extra_contrasts: list[dict[str, Any]] | None = None) -> ProbeBank:
    """A bank with >=1 element_probe per element plus any extra contrast probes."""

    items = [element_probe_item(f"elem_{element}_1", element) for element in ELEMENTS_ORDER]
    items += [
        element_probe_item(f"elem_{element}_2", element, prompt_zh="再举一个类似的例子，你当时是怎么做的？")
        for element in ELEMENTS_ORDER
    ]
    items += extra_contrasts or []
    return build_probe_bank(items)


def contrast_probe_for_pair(type_a: str, type_b: str, *, item_id: str = "contrast_top2") -> dict[str, Any]:
    """Author a contrast_probe item matching ``model_a.contrast(type_a, type_b)``'s top entry."""

    element, pos_a, pos_b = model_a.contrast(type_a, type_b)[0]
    return contrast_probe_item(item_id, element, pos_a, pos_b)
