"""Versioned Model A function-stack registry loader.

``data/rules/model-a-structure.v0.1.json`` is reference-only: its
``type_function_mapping`` deliberately ships no type-to-element stacks.
``data/rules/model-a-structure.v0.2.json`` freezes the standard Model A
function stacks for the 16 Socionics types, so element observations can be
related to positions (``leading`` .. ``demonstrative``) and to types.  v0.1
is untouched; legacy callers (``socionics_agent.interview.theory``) keep
loading it directly and are unaffected by this module.

Stack construction
-------------------
Each type code's first two letters name the Ego block's two function
classes (``I``=intuition, ``S``=sensing, ``L``=logic, ``E``=ethics); the
third letter is the type's overall attitude (``E``/``I``).  The *leading*
element is the first-letter class in the type's own attitude; the
*creative* element is the second-letter class in the opposite attitude.
From there the remaining six positions follow the standard Model A
dual/flip relations, using

* ``flip``: same function, opposite attitude (``Ne`` <-> ``Ni``, and so on)
* ``dual``: the Model A dual element (``Ne`` <-> ``Si``, ``Ni`` <-> ``Se``,
  ``Te`` <-> ``Fi``, ``Ti`` <-> ``Fe``)

as::

    position 1 (leading)       = L
    position 2 (creative)      = C
    position 5 (suggestive)    = dual(L)
    position 6 (mobilising)    = dual(C)
    position 7 (ignoring)      = flip(L)
    position 8 (demonstrative) = flip(C)
    position 3 (role)          = flip(position 5) = flip(dual(L))
    position 4 (vulnerable)    = flip(position 6) = flip(dual(C))

This construction is verified (see ``tests/test_model_a.py``) against the
quadra-value invariant: a type's valued positions (leading, creative,
suggestive, mobilising) equal exactly its quadra's valued element set
(Alpha = Ne/Si/Ti/Fe, Beta = Ni/Se/Ti/Fe, Gamma = Ni/Se/Te/Fi,
Delta = Ne/Si/Te/Fi), and against the frozen JSON registry itself, which is
the runtime source of truth.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from .constants import SOCIONICS_TYPES
from .errors import SchemaError, ValidationError
from .theory_vocab import ELEMENTS, POSITIONS, STRONG_POSITIONS, WEAK_POSITIONS

__all__ = [
    "ELEMENTS",
    "ModelARegistry",
    "POSITIONS",
    "STRONG_POSITIONS",
    "WEAK_POSITIONS",
    "contrast",
    "digest",
    "load_registry",
    "position_of",
    "stack",
]

_REGISTRY_DIR = Path(__file__).resolve().parents[1] / "data" / "rules"
_DEFAULT_PATHS: Mapping[str, Path] = {
    "0.1": _REGISTRY_DIR / "model-a-structure.v0.1.json",
    "0.2": _REGISTRY_DIR / "model-a-structure.v0.2.json",
}

_FLIP: Mapping[str, str] = {
    "Ne": "Ni", "Ni": "Ne",
    "Se": "Si", "Si": "Se",
    "Te": "Ti", "Ti": "Te",
    "Fe": "Fi", "Fi": "Fe",
}
_DUAL: Mapping[str, str] = {
    "Ne": "Si", "Si": "Ne",
    "Ni": "Se", "Se": "Ni",
    "Te": "Fi", "Fi": "Te",
    "Ti": "Fe", "Fe": "Ti",
}
_CLASS_ELEMENTS: Mapping[str, frozenset[str]] = {
    "I": frozenset({"Ne", "Ni"}),
    "S": frozenset({"Se", "Si"}),
    "L": frozenset({"Te", "Ti"}),
    "E": frozenset({"Fe", "Fi"}),
}
_DIMENSION_RANK: Mapping[str, int] = {"1D": 1, "2D": 2, "3D": 3, "4D": 4}


@dataclass(frozen=True, slots=True)
class ModelARegistry:
    """A loaded, validated Model A structure registry."""

    version: str
    registry_id: str
    stacks: Mapping[str, tuple[str, ...]]
    position_dimensions: Mapping[str, Mapping[str, Any]]
    digest: str

    def stack(self, type_code: str) -> tuple[str, ...]:
        try:
            return self.stacks[type_code]
        except KeyError as exc:
            raise ValidationError(f"Model A registry has no stack for type {type_code!r}") from exc

    def position_of(self, type_code: str, element: str) -> str:
        function_stack = self.stack(type_code)
        try:
            index = function_stack.index(element)
        except ValueError as exc:
            raise ValidationError(f"{element!r} is not a Model A element") from exc
        return POSITIONS[index]

    def contrast(self, type_a: str, type_b: str) -> tuple[tuple[str, str, str], ...]:
        """Per-element position contrast between two types.

        Returns one ``(element, position_in_a, position_in_b)`` tuple per
        Model A element (8 total), ordered so the theoretically sharpest
        contrasts come first.  Sort key, most to least significant:

        1. ``attitude_flip`` (descending): ``True`` when the element is
           valued (one of leading/creative/suggestive/mobilising) in one
           type but not the other.  A valued/unvalued flip is a stronger,
           more legible discriminator than a same-valuedness dimension
           gap, so these lead the tuple even when the raw dimension
           distance is 0 (e.g. a vulnerable-vs-suggestive pair, both 1D).
        2. ``dimension_distance`` (descending): ``|dimension(pos_a) -
           dimension(pos_b)|`` using 1D=1 .. 4D=4 from
           ``position_dimensions``.
        3. Element name (ascending), for a stable, deterministic order
           among ties.
        """

        stack_a = self.stack(type_a)
        stack_b = self.stack(type_b)
        entries: list[tuple[str, str, str, bool, int]] = []
        for element in ELEMENTS:
            index_a = stack_a.index(element)
            index_b = stack_b.index(element)
            dims_a = self.position_dimensions[str(index_a + 1)]
            dims_b = self.position_dimensions[str(index_b + 1)]
            attitude_flip = bool(dims_a["valued"]) != bool(dims_b["valued"])
            dimension_distance = abs(
                _DIMENSION_RANK[dims_a["dimension"]] - _DIMENSION_RANK[dims_b["dimension"]]
            )
            entries.append((element, POSITIONS[index_a], POSITIONS[index_b], attitude_flip, dimension_distance))
        entries.sort(key=lambda entry: (0 if entry[3] else 1, -entry[4], entry[0]))
        return tuple((element, pos_a, pos_b) for element, pos_a, pos_b, _, _ in entries)


def load_registry(version: str = "0.2", *, path: str | Path | None = None) -> ModelARegistry:
    """Load and validate a Model A structure registry.

    ``version`` selects the default path (``"0.1"`` or ``"0.2"``); pass an
    explicit ``path`` to validate an arbitrary fixture (used by tests to
    exercise the rejection paths without touching the real registry files).
    """

    if path is None:
        try:
            resolved = _DEFAULT_PATHS[version]
        except KeyError as exc:
            raise ValidationError(f"unsupported Model A registry version {version!r}") from exc
        if resolved in _CACHE_BY_PATH:
            return _CACHE_BY_PATH[resolved]
    else:
        resolved = Path(path)

    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("Model A registry could not be loaded") from exc

    registry = _build_registry(version, raw)
    if path is None:
        _CACHE_BY_PATH[resolved] = registry
    return registry


_CACHE_BY_PATH: dict[Path, ModelARegistry] = {}


def _build_registry(version: str, raw: Any) -> ModelARegistry:
    if not isinstance(raw, Mapping):
        raise SchemaError("Model A registry must be an object")
    registry_id = raw.get("registry_id")
    if not isinstance(registry_id, str) or not registry_id.strip():
        raise SchemaError("Model A registry_id must be a non-empty string")
    position_dimensions = raw.get("position_dimensions")
    if not isinstance(position_dimensions, Mapping) or set(position_dimensions.keys()) != {
        str(n) for n in range(1, 9)
    }:
        raise SchemaError("Model A registry position_dimensions must define positions 1-8")
    mapping = raw.get("type_function_mapping")
    if not isinstance(mapping, Mapping):
        raise SchemaError("Model A registry type_function_mapping must be an object")

    if mapping.get("status") == "frozen_for_runtime":
        stacks = _validate_stacks(mapping.get("stacks"))
    else:
        stacks = {}

    canonical = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return ModelARegistry(
        version=str(raw.get("version", version)),
        registry_id=registry_id,
        stacks=stacks,
        position_dimensions={key: dict(value) for key, value in position_dimensions.items()},
        digest=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )


def _validate_stacks(raw_stacks: Any) -> Mapping[str, tuple[str, ...]]:
    if not isinstance(raw_stacks, Mapping):
        raise SchemaError("Model A type_function_mapping.stacks must be an object")
    if set(raw_stacks.keys()) != set(SOCIONICS_TYPES):
        raise ValidationError(
            "Model A type_function_mapping.stacks must cover exactly the 16 Socionics types"
        )
    element_set = frozenset(ELEMENTS)
    seen: dict[tuple[str, ...], str] = {}
    stacks: dict[str, tuple[str, ...]] = {}
    for type_code in SOCIONICS_TYPES:
        raw_stack = raw_stacks[type_code]
        if not isinstance(raw_stack, list) or len(raw_stack) != 8:
            raise SchemaError(f"Model A stack for {type_code} must list exactly 8 elements")
        function_stack = tuple(raw_stack)
        if set(function_stack) != element_set or len(set(function_stack)) != 8:
            raise ValidationError(
                f"Model A stack for {type_code} must be a permutation of the 8 elements"
            )
        if function_stack in seen:
            raise ValidationError(
                f"Model A stacks for {type_code} and {seen[function_stack]} must not be identical"
            )
        seen[function_stack] = type_code
        _validate_ego_matches_letters(type_code, function_stack)
        stacks[type_code] = function_stack
    return stacks


def _validate_ego_matches_letters(type_code: str, function_stack: tuple[str, ...]) -> None:
    """The leading/creative pair must be drawn from the type code's own classes.

    E.g. ``ILE`` (classes Intuition, Logic) must have an intuition element
    and a logic element in {leading, creative}, in either order -- this is
    the "the two Ego elements match the letters" check from the PRD (e.g.
    ``xLE`` has ``Te`` or ``Ti`` in position 1 or 2).
    """

    letter_a, letter_b = type_code[0], type_code[1]
    class_a = _CLASS_ELEMENTS[letter_a]
    class_b = _CLASS_ELEMENTS[letter_b]
    leading, creative = function_stack[0], function_stack[1]
    matches = (leading in class_a and creative in class_b) or (leading in class_b and creative in class_a)
    if not matches:
        raise ValidationError(
            f"Model A ego block for {type_code} ({leading}, {creative}) does not match its type code letters"
        )


def stack(type_code: str, *, version: str = "0.2") -> tuple[str, ...]:
    return load_registry(version).stack(type_code)


def position_of(type_code: str, element: str, *, version: str = "0.2") -> str:
    return load_registry(version).position_of(type_code, element)


def contrast(type_a: str, type_b: str, *, version: str = "0.2") -> tuple[tuple[str, str, str], ...]:
    return load_registry(version).contrast(type_a, type_b)


def digest(*, version: str = "0.2") -> str:
    return load_registry(version).digest
