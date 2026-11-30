"""Rubric loader/validator and system-prompt rendering for the element-signal
labeler (``10-06-element-signal-labeler``, PRD R3, design.md "Rubric file
shape"/"Dimension derivation").

The committed rubric (``data/rules/element-signal-rubric.v0.1.json``) is
versioned data, not code: this module only loads, validates, digests, and
renders it. It carries no respondent content and makes no provider call.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

from ..errors import SchemaError
from ..theory_vocab import ELEMENTS

__all__ = [
    "DEFAULT_RUBRIC_PATH",
    "SignalRubric",
    "load_rubric",
    "prompt_digest",
    "render_system_prompt",
]

DEFAULT_RUBRIC_PATH = Path(__file__).resolve().parents[2] / "data/rules/element-signal-rubric.v0.1.json"

# Fixed by PRD R2/R4 (three-way choices; dimension levels). The loader
# requires the rubric file to declare exactly these, so a future edit to the
# rubric content can never silently change the labeling contract's shape.
_STRENGTH_CHOICES = ("strong", "weak", "unclear")
_VALUE_CHOICES = ("valued", "unvalued", "unclear")
_PARAMETER_NAMES = ("EX", "NR", "ST", "TM")
_DIMENSION_LEVELS = {"TM": 4, "ST": 3, "NR": 2, "EX": 1}

_VARIANTS = ("base", "alt_wording", "reordered")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def prompt_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _non_empty_str(value: Any, error: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(error)
    return value


def _mapping(value: Any, error: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SchemaError(error)
    return value


def _exact_keys(value: Mapping[str, Any], expected: Sequence[str], error: str) -> None:
    if set(value) != set(expected):
        raise SchemaError(error)


@dataclass(frozen=True, slots=True)
class SignalRubric:
    """Validated rubric content plus its canonical-JSON digest.

    ``elements`` maps each of the eight :data:`~socionics_agent.theory_vocab.ELEMENTS`
    to ``{"gloss": str, "strength": {"strong": str, "weak": str},
    "value": {"valued": str, "unvalued": str}}``.
    """

    rubric_id: str
    version: str
    status: str
    instructions: Mapping[str, str]
    scales: Mapping[str, Mapping[str, Any]]
    elements: Mapping[str, Mapping[str, Any]]
    parameters_order: tuple[str, ...]
    dimension_levels: Mapping[str, int]
    digest: str

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "SignalRubric":
        value = _mapping(value, "rubric must be a JSON object")

        rubric_id = _non_empty_str(value.get("rubric_id"), "rubric.rubric_id must be a non-empty string")
        version = _non_empty_str(value.get("version"), "rubric.version must be a non-empty string")
        status = value.get("status", "")
        if not isinstance(status, str):
            raise SchemaError("rubric.status must be a string")

        instructions = _mapping(value.get("instructions"), "rubric.instructions must be an object")
        base_instruction = _non_empty_str(
            instructions.get("base"), "rubric.instructions.base must be a non-empty string"
        )
        alt_instruction = _non_empty_str(
            instructions.get("alt_wording"), "rubric.instructions.alt_wording must be a non-empty string"
        )

        scales = _mapping(value.get("scales"), "rubric.scales must be an object")
        _exact_keys(scales, ("strength", "value"), "rubric.scales must have exactly strength and value")
        _validate_scale(scales.get("strength"), _STRENGTH_CHOICES, "strength")
        _validate_scale(scales.get("value"), _VALUE_CHOICES, "value")

        elements_raw = _mapping(value.get("elements"), "rubric.elements must be an object")
        if set(elements_raw) != set(ELEMENTS):
            raise SchemaError("rubric.elements must declare exactly the eight Model A elements")
        elements: dict[str, Mapping[str, Any]] = {}
        for element in ELEMENTS:
            elements[element] = _validate_element(elements_raw[element], element)

        parameters = _mapping(value.get("parameters"), "rubric.parameters must be an object")
        order_raw = parameters.get("order")
        if isinstance(order_raw, (str, bytes)) or not isinstance(order_raw, Sequence):
            raise SchemaError("rubric.parameters.order must be a list")
        order = tuple(order_raw)
        if set(order) != set(_PARAMETER_NAMES) or len(order) != len(_PARAMETER_NAMES):
            raise SchemaError("rubric.parameters.order must be a permutation of EX/NR/ST/TM")

        dimension_rule = _mapping(value.get("dimension_rule"), "rubric.dimension_rule must be an object")
        levels = dimension_rule.get("levels")
        if not isinstance(levels, Mapping) or dict(levels) != _DIMENSION_LEVELS:
            raise SchemaError("rubric.dimension_rule.levels must be exactly {TM: 4, ST: 3, NR: 2, EX: 1}")

        return cls(
            rubric_id=rubric_id,
            version=version,
            status=status,
            instructions={"base": base_instruction, "alt_wording": alt_instruction},
            scales=scales,
            elements=elements,
            parameters_order=order,
            dimension_levels=dict(_DIMENSION_LEVELS),
            digest=_digest(value),
        )


def _validate_scale(value: Any, choices: Sequence[str], name: str) -> None:
    scale = _mapping(value, f"rubric.scales.{name} must be an object")
    if not isinstance(scale.get("meaning"), str) or not scale["meaning"].strip():
        raise SchemaError(f"rubric.scales.{name}.meaning must be a non-empty string")
    choice_map = _mapping(scale.get("choices"), f"rubric.scales.{name}.choices must be an object")
    _exact_keys(choice_map, choices, f"rubric.scales.{name}.choices must have exactly {choices}")
    for key in choices:
        _non_empty_str(choice_map.get(key), f"rubric.scales.{name}.choices.{key} must be a non-empty string")


def _validate_element(value: Any, element: str) -> Mapping[str, Any]:
    entry = _mapping(value, f"rubric.elements.{element} must be an object")
    gloss = _non_empty_str(entry.get("gloss"), f"rubric.elements.{element}.gloss must be a non-empty string")
    strength = _mapping(entry.get("strength"), f"rubric.elements.{element}.strength must be an object")
    _exact_keys(strength, ("strong", "weak"), f"rubric.elements.{element}.strength must have exactly strong/weak")
    for key in ("strong", "weak"):
        _non_empty_str(strength.get(key), f"rubric.elements.{element}.strength.{key} must be a non-empty string")
    value_side = _mapping(entry.get("value"), f"rubric.elements.{element}.value must be an object")
    _exact_keys(value_side, ("valued", "unvalued"), f"rubric.elements.{element}.value must have exactly valued/unvalued")
    for key in ("valued", "unvalued"):
        _non_empty_str(value_side.get(key), f"rubric.elements.{element}.value.{key} must be a non-empty string")
    return {
        "gloss": gloss,
        "strength": {"strong": strength["strong"], "weak": strength["weak"]},
        "value": {"valued": value_side["valued"], "unvalued": value_side["unvalued"]},
    }


def load_rubric(path: str | Path = DEFAULT_RUBRIC_PATH) -> SignalRubric:
    source = Path(path)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SchemaError("element-signal rubric could not be loaded") from exc
    return SignalRubric.from_dict(raw)


def render_system_prompt(
    rubric: SignalRubric,
    variant: str,
    parameter_definitions: Mapping[str, str],
) -> str:
    """Render the rubric into one system prompt for ``variant``.

    Deterministic: identical ``(rubric, variant, parameter_definitions)``
    always renders to the identical string (fixed element order from
    :data:`~socionics_agent.theory_vocab.ELEMENTS`; the rubric's own
    ``parameters.order`` for the parameter section). ``reordered`` lists the
    weak/unvalued side before the strong/valued side (scale choices and every
    element) and reverses the parameter order; it otherwise shares content
    with ``base``. Putting the full rubric (all eight elements) in one system
    message keeps the prompt prefix identical across calls so provider-side
    prompt caching applies -- only the short per-answer user message varies.
    """

    if variant not in _VARIANTS:
        raise ValueError(f"unknown rubric variant: {variant!r}; expected one of {_VARIANTS}")

    instruction = rubric.instructions["alt_wording"] if variant == "alt_wording" else rubric.instructions["base"]
    reordered = variant == "reordered"

    strength_order = ("weak", "strong") if reordered else ("strong", "weak")
    value_order = ("unvalued", "valued") if reordered else ("valued", "unvalued")
    parameter_order = tuple(reversed(rubric.parameters_order)) if reordered else rubric.parameters_order

    sections: list[str] = [instruction.strip()]

    strength_scale = rubric.scales["strength"]
    strength_lines = [f"强弱量表（strength）\n含义：{strength_scale['meaning']}"]
    for key in strength_order:
        strength_lines.append(f"{key}：{strength_scale['choices'][key]}")
    strength_lines.append(f"unclear：{strength_scale['choices']['unclear']}")
    sections.append("\n".join(strength_lines))

    value_scale = rubric.scales["value"]
    value_lines = [f"价值量表（value）\n含义：{value_scale['meaning']}"]
    for key in value_order:
        value_lines.append(f"{key}：{value_scale['choices'][key]}")
    value_lines.append(f"unclear：{value_scale['choices']['unclear']}")
    sections.append("\n".join(value_lines))

    element_lines = ["元素定义"]
    for element in ELEMENTS:
        entry = rubric.elements[element]
        element_lines.append(f"{element}：{entry['gloss']}")
        for key in strength_order:
            element_lines.append(f"  strength {key}：{entry['strength'][key]}")
        for key in value_order:
            element_lines.append(f"  value {key}：{entry['value'][key]}")
    sections.append("\n".join(element_lines))

    parameter_lines = ["参数定义（是否出现）"]
    for name in parameter_order:
        definition = parameter_definitions.get(name, "")
        parameter_lines.append(f"{name}：{definition}")
    sections.append("\n".join(parameter_lines))

    sections.append(
        "请输出 strength（strong/weak/unclear）、value（valued/unvalued/unclear）以及参数 "
        "EX/NR/ST/TM 各自的 present/absent 判断；每个不是 unclear 的判断、每个判定为 present 的参数，"
        "都要给出从回答原文逐字摘取的 evidence，其余情况 evidence 为 null。"
    )

    return "\n\n".join(sections)
