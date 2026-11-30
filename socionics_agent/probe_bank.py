"""Unified probe bank loader: 24Q + Augusta + authored contrast probes.

``data/question-banks/probes.v0.1.json`` is the single canonical bank (see
``.trellis/tasks/09-19-probe-bank/design.md`` SS2 for the schema). This module
owns loading, schema/enum/label-leak validation, digesting, ``select`` and
``coverage_report``, following the ``TheoryMetadataRegistry`` pattern
(``socionics_agent/theory_metadata.py``): a frozen dataclass built by
``from_dict``, a ``digest`` field, no mutation after construction.

Nothing here reads or writes conversation state; the planner that will
eventually call ``select`` lives in a different task.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

from .errors import SchemaError, ValidationError
from .label_safety import contains_probe_label_leak
from .theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS, POSITIONS

__all__ = [
    "CONTRAST_KEYS",
    "CONTRAST_POSITION_PAIRS",
    "DEFAULT_PROBE_BANK_PATH",
    "EXPECTED_PROBE_BANK_SHA256",
    "CoverageReport",
    "ProbeBank",
    "ProbeItem",
    "ProbeReview",
    "ProbeSource",
    "load_probe_bank",
]

_ROLES = frozenset({"element_probe", "contrast_probe"})
# "task" marks an item that instructs the respondent to perform a live
# exercise (e.g. a word-association task) rather than recount or describe a
# past experience; such items are not conversational probes and are excluded
# from ``select()`` by default (defect 4).
_PROMPT_STYLES = frozenset({"situational_open", "reflective_open", "task"})
_DEMANDS = frozenset({"EX", "NR", "ST", "TM"})
_ORIGINS = frozenset({"core_24q", "augusta_scs_2016", "authored"})
_REVIEW_STATUSES = frozenset({"imported", "needs_review", "reviewed"})
_ORIGINAL_LANGS = frozenset({"zh", "en"})
_LICENCES = frozenset({"internal", "unstated"})

# The four Model A position contrasts this bank authors probes for (parent
# design SS4): a contrast is an *unordered* pair of these positions.
CONTRAST_POSITION_PAIRS: tuple[tuple[str, str], ...] = (
    ("vulnerable", "suggestive"),
    ("mobilising", "demonstrative"),
    ("role", "ignoring"),
    ("leading", "creative"),
)
_CANONICAL_PAIR_BY_SET: Mapping[frozenset[str], tuple[str, str]] = {
    frozenset(pair): pair for pair in CONTRAST_POSITION_PAIRS
}

# leading and creative are both strong (mental, valued) positions, so the
# 5-value attitude vocabulary cannot reliably separate them (Finding B: 19/30
# drafted items had attitude_contrast.a == .b). The dimensionality axis can:
# leading is 4D (temporal framing), creative is 3D (situational adaptation).
_LEADING_CREATIVE_DIMENSION: Mapping[str, str] = {
    "leading": "temporal_framing",
    "creative": "situational_adaptation",
}

# All 32 contrast keys (8 elements x 4 contrasts), in a fixed, stable order.
CONTRAST_KEYS: tuple[str, ...] = tuple(
    f"{element}:{pos_a}_vs_{pos_b}" for element in ELEMENTS for pos_a, pos_b in CONTRAST_POSITION_PAIRS
)

DEFAULT_PROBE_BANK_PATH = Path(__file__).resolve().parents[1] / "data" / "question-banks" / "probes.v0.1.json"
# Pinned to the digest of the committed data/question-banks/probes.v0.1.json
# (implement.md step 13). Re-pin by re-running build_probe_bank.py and
# copying the printed digest here if the bank content changes.
EXPECTED_PROBE_BANK_SHA256 = "c3c6adcc6ec0d993bb28104c8754b6e2c73c55c709a7cb9d37a756af8c784dbc"

_MIN_ITEMS_PER_KEY = 3
# A marker names what the ledger records observing, not a question to ask;
# one that reads like a full probe (ends in a question mark, or is exactly
# as long as a prompt, or duplicates a prompt verbatim) means the item was
# drafted wrong (defect B4).
_MAX_MARKER_LENGTH = 60


def _contrast_key(element: str, contrast: tuple[str, str]) -> str:
    canonical = _CANONICAL_PAIR_BY_SET[frozenset(contrast)]
    return f"{element}:{canonical[0]}_vs_{canonical[1]}"


@dataclass(frozen=True, slots=True)
class ProbeSource:
    origin: str
    original_id: str | None
    original_lang: str
    original_text_en: str | None
    licence: str
    adapted: bool

    @classmethod
    def from_dict(cls, value: Any) -> "ProbeSource":
        if not isinstance(value, Mapping):
            raise SchemaError("probe source must be an object")
        origin = value.get("origin")
        if origin not in _ORIGINS:
            raise ValidationError(f"probe source.origin must be one of {sorted(_ORIGINS)}")
        original_id = value.get("original_id")
        if original_id is not None and not isinstance(original_id, str):
            raise SchemaError("probe source.original_id must be a string or null")
        original_lang = value.get("original_lang")
        if original_lang not in _ORIGINAL_LANGS:
            raise ValidationError(f"probe source.original_lang must be one of {sorted(_ORIGINAL_LANGS)}")
        original_text_en = value.get("original_text_en")
        if original_text_en is not None and not isinstance(original_text_en, str):
            raise SchemaError("probe source.original_text_en must be a string or null")
        licence = value.get("licence")
        if licence not in _LICENCES:
            raise ValidationError(f"probe source.licence must be one of {sorted(_LICENCES)}")
        adapted = value.get("adapted")
        if not isinstance(adapted, bool):
            raise SchemaError("probe source.adapted must be a boolean")
        return cls(
            origin=origin,
            original_id=original_id,
            original_lang=original_lang,
            original_text_en=original_text_en,
            licence=licence,
            adapted=adapted,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "original_id": self.original_id,
            "original_lang": self.original_lang,
            "original_text_en": self.original_text_en,
            "licence": self.licence,
            "adapted": self.adapted,
        }


@dataclass(frozen=True, slots=True)
class ProbeReview:
    status: str
    reviewer: str | None
    notes: str | None

    @classmethod
    def from_dict(cls, value: Any) -> "ProbeReview":
        if not isinstance(value, Mapping):
            raise SchemaError("probe review must be an object")
        status = value.get("status")
        if status not in _REVIEW_STATUSES:
            raise ValidationError(f"probe review.status must be one of {sorted(_REVIEW_STATUSES)}")
        reviewer = value.get("reviewer")
        if reviewer is not None and not isinstance(reviewer, str):
            raise SchemaError("probe review.reviewer must be a string or null")
        notes = value.get("notes")
        if notes is not None and not isinstance(notes, str):
            raise SchemaError("probe review.notes must be a string or null")
        return cls(status=status, reviewer=reviewer, notes=notes)

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "reviewer": self.reviewer, "notes": self.notes}


def _require_string_list(value: Any, *, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise SchemaError(f"{field} must be a list of non-empty strings")
    return tuple(value)


@dataclass(frozen=True, slots=True)
class ProbeItem:
    item_id: str
    role: str
    element: str
    contrast: tuple[str, str] | None
    attitude_contrast: Mapping[str, str] | None
    dimension_contrast: Mapping[str, str] | None
    dimension_note: str | None
    prompt_zh: str
    prompt_style: str
    expected_observations: Mapping[str, Any]
    demands: tuple[str, ...]
    targets_relations: tuple[str, ...]
    source: ProbeSource
    review: ProbeReview

    @classmethod
    def from_dict(cls, value: Any) -> "ProbeItem":
        if not isinstance(value, Mapping):
            raise SchemaError("probe item must be an object")
        item_id = value.get("item_id")
        if not isinstance(item_id, str) or not item_id.strip():
            raise SchemaError("probe item_id must be a non-empty string")
        role = value.get("role")
        if role not in _ROLES:
            raise ValidationError(f"probe role must be one of {sorted(_ROLES)}")
        element = value.get("element")
        if element not in ELEMENTS:
            raise ValidationError(f"probe element must be one of {ELEMENTS}")

        contrast = _parse_contrast(value.get("contrast"), role=role)
        attitude_contrast = _parse_attitude_contrast(value.get("attitude_contrast"), role=role)
        dimension_contrast = _parse_dimension_contrast(value.get("dimension_contrast"), role=role)
        if role == "contrast_probe":
            if attitude_contrast is None and dimension_contrast is None:
                raise ValidationError(
                    "contrast_probe items must carry attitude_contrast and/or dimension_contrast"
                )
            if contrast is not None and frozenset(contrast) == frozenset(_LEADING_CREATIVE_DIMENSION):
                expected_dimension_contrast = {
                    "a": _LEADING_CREATIVE_DIMENSION[contrast[0]],
                    "b": _LEADING_CREATIVE_DIMENSION[contrast[1]],
                }
                if dimension_contrast != expected_dimension_contrast:
                    raise ValidationError(
                        "leading_vs_creative contrast_probe items must carry "
                        f"dimension_contrast == {expected_dimension_contrast}"
                    )
        dimension_note = value.get("dimension_note")
        if dimension_note is not None and not isinstance(dimension_note, str):
            raise SchemaError("probe dimension_note must be a string or null")

        prompt_zh = value.get("prompt_zh")
        if not isinstance(prompt_zh, str) or not prompt_zh.strip():
            raise SchemaError("probe prompt_zh must be a non-empty string")
        if contains_probe_label_leak(prompt_zh):
            raise ValidationError(f"probe {item_id!r} prompt_zh leaks a type/element/function label")

        prompt_style = value.get("prompt_style")
        if prompt_style not in _PROMPT_STYLES:
            raise ValidationError(f"probe prompt_style must be one of {sorted(_PROMPT_STYLES)}")

        expected_observations = _parse_expected_observations(value.get("expected_observations"), role=role)
        for marker in _iter_expected_observation_markers(expected_observations, role=role):
            if contains_probe_label_leak(marker):
                raise ValidationError(
                    f"probe {item_id!r} expected_observations leaks a type/element/function label: {marker!r}"
                )

        demands = _require_string_list(value.get("demands", []), field="probe demands")
        if not set(demands).issubset(_DEMANDS):
            raise ValidationError(f"probe demands must be a subset of {sorted(_DEMANDS)}")

        targets_relations = _require_string_list(
            value.get("targets_relations", []), field="probe targets_relations"
        )

        source = ProbeSource.from_dict(value.get("source"))
        if demands and source.origin != "core_24q":
            raise ValidationError("only core_24q probes may carry non-empty demands")
        review = ProbeReview.from_dict(value.get("review"))

        return cls(
            item_id=item_id,
            role=role,
            element=element,
            contrast=contrast,
            attitude_contrast=attitude_contrast,
            dimension_contrast=dimension_contrast,
            dimension_note=dimension_note,
            prompt_zh=prompt_zh,
            prompt_style=prompt_style,
            expected_observations=expected_observations,
            demands=demands,
            targets_relations=targets_relations,
            source=source,
            review=review,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "role": self.role,
            "element": self.element,
            "contrast": (
                {"position_a": self.contrast[0], "position_b": self.contrast[1]}
                if self.contrast is not None
                else None
            ),
            "attitude_contrast": dict(self.attitude_contrast) if self.attitude_contrast is not None else None,
            "dimension_contrast": dict(self.dimension_contrast) if self.dimension_contrast is not None else None,
            "dimension_note": self.dimension_note,
            "prompt_zh": self.prompt_zh,
            "prompt_style": self.prompt_style,
            "expected_observations": dict(self.expected_observations),
            "demands": list(self.demands),
            "targets_relations": list(self.targets_relations),
            "source": self.source.to_dict(),
            "review": self.review.to_dict(),
        }

    @property
    def contrast_key(self) -> str | None:
        if self.contrast is None:
            return None
        return _contrast_key(self.element, self.contrast)


def _parse_contrast(value: Any, *, role: str) -> tuple[str, str] | None:
    if role == "element_probe":
        if value is not None:
            raise ValidationError("element_probe items must not carry a contrast")
        return None
    if not isinstance(value, Mapping):
        raise SchemaError("contrast_probe items must carry a contrast object")
    position_a = value.get("position_a")
    position_b = value.get("position_b")
    if position_a not in POSITIONS or position_b not in POSITIONS:
        raise ValidationError("contrast positions must be Model A position names")
    if position_a == position_b:
        raise ValidationError("contrast positions must be distinct")
    if frozenset((position_a, position_b)) not in _CANONICAL_PAIR_BY_SET:
        raise ValidationError(
            f"contrast {position_a!r}/{position_b!r} is not one of the supported contrast pairs"
        )
    return (position_a, position_b)


def _parse_attitude_contrast(value: Any, *, role: str) -> Mapping[str, str] | None:
    if role == "element_probe":
        if value is not None:
            raise ValidationError("element_probe items must not carry an attitude_contrast")
        return None
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value.keys()) != {"a", "b"}:
        raise SchemaError("attitude_contrast must be null or an object with exactly keys a, b")
    for key in ("a", "b"):
        if value[key] not in ATTITUDES:
            raise ValidationError(f"attitude_contrast.{key} must be one of {ATTITUDES}")
    if value["a"] == value["b"]:
        raise ValidationError("attitude_contrast.a and .b must be distinct")
    return {"a": value["a"], "b": value["b"]}


def _parse_dimension_contrast(value: Any, *, role: str) -> Mapping[str, str] | None:
    if role == "element_probe":
        if value is not None:
            raise ValidationError("element_probe items must not carry a dimension_contrast")
        return None
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value.keys()) != {"a", "b"}:
        raise SchemaError("dimension_contrast must be null or an object with exactly keys a, b")
    for key in ("a", "b"):
        if value[key] not in DIMENSION_MARKERS:
            raise ValidationError(f"dimension_contrast.{key} must be one of {DIMENSION_MARKERS}")
    if value["a"] == value["b"]:
        raise ValidationError("dimension_contrast.a and .b must be distinct")
    return {"a": value["a"], "b": value["b"]}


def _parse_expected_observations(value: Any, *, role: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SchemaError("expected_observations must be an object")
    if role == "element_probe":
        if set(value.keys()) != {"markers"}:
            raise SchemaError("element_probe expected_observations must have exactly key 'markers'")
        _require_string_list(value["markers"], field="expected_observations.markers")
        return {"markers": tuple(value["markers"])}
    if set(value.keys()) != {"a", "b"}:
        raise SchemaError("contrast_probe expected_observations must have exactly keys a, b")
    poles: dict[str, Any] = {}
    for key in ("a", "b"):
        pole = value[key]
        if not isinstance(pole, Mapping) or set(pole.keys()) != {"attitude", "markers"}:
            raise SchemaError(f"expected_observations.{key} must have exactly keys attitude, markers")
        if pole["attitude"] not in ATTITUDES:
            raise ValidationError(f"expected_observations.{key}.attitude must be one of {ATTITUDES}")
        _require_string_list(pole["markers"], field=f"expected_observations.{key}.markers")
        poles[key] = {"attitude": pole["attitude"], "markers": tuple(pole["markers"])}
    return poles


def _iter_expected_observation_markers(
    expected_observations: Mapping[str, Any], *, role: str
) -> tuple[str, ...]:
    """Flatten every marker string out of a parsed ``expected_observations``.

    Ledger-facing marker wording must never leak a type/element code or the
    bare words "类型"/"功能位" (Finding B follow-up: the label-leak check
    previously only covered ``prompt_zh``).
    """

    if role == "element_probe":
        return tuple(expected_observations["markers"])
    markers: list[str] = []
    for key in ("a", "b"):
        markers.extend(expected_observations[key]["markers"])
    return tuple(markers)


def _validate_marker_shape(marker: str, *, item_id: str, prompts: Sequence[str]) -> None:
    """Reject a marker that reads like a probe prompt instead of a label (defect B4).

    A marker names *what to observe* the ledger recording, never a question
    to put to the user: it must not end in a question mark, must be short
    (``_MAX_MARKER_LENGTH`` chars), and must not duplicate any ``prompt_zh``
    in the bank verbatim.
    """

    if marker.endswith(("?", "？")):
        raise ValidationError(f"probe {item_id!r} expected_observations marker must not end with a question mark: {marker!r}")
    if len(marker) > _MAX_MARKER_LENGTH:
        raise ValidationError(
            f"probe {item_id!r} expected_observations marker exceeds {_MAX_MARKER_LENGTH} chars: {marker!r}"
        )
    if marker in prompts:
        raise ValidationError(f"probe {item_id!r} expected_observations marker duplicates a prompt_zh verbatim: {marker!r}")


@dataclass(frozen=True, slots=True)
class CoverageReport:
    element_probe_counts: Mapping[str, int]
    contrast_counts: Mapping[str, int]
    under_covered_elements: tuple[str, ...]
    under_covered_contrasts: tuple[str, ...]

    def render(self) -> str:
        lines: list[str] = []
        for element in ELEMENTS:
            count = self.element_probe_counts.get(element, 0)
            flag = " UNDER" if element in self.under_covered_elements else ""
            lines.append(f"{element} element_probe: {count}{flag}")
        for key in CONTRAST_KEYS:
            count = self.contrast_counts.get(key, 0)
            flag = " UNDER" if key in self.under_covered_contrasts else ""
            lines.append(f"{key}: {count}{flag}")
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class ProbeBank:
    registry_id: str
    version: str
    status: str
    language: str
    items: tuple[ProbeItem, ...]
    digest: str

    @classmethod
    def from_dict(cls, value: Any) -> "ProbeBank":
        if not isinstance(value, Mapping):
            raise SchemaError("probe bank must be an object")
        registry_id = value.get("registry_id")
        if not isinstance(registry_id, str) or not registry_id.strip():
            raise SchemaError("probe bank registry_id must be a non-empty string")
        version = value.get("version")
        if not isinstance(version, str) or not version.strip():
            raise SchemaError("probe bank version must be a non-empty string")
        status = value.get("status")
        if not isinstance(status, str) or not status.strip():
            raise SchemaError("probe bank status must be a non-empty string")
        language = value.get("language")
        if not isinstance(language, str) or not language.strip():
            raise SchemaError("probe bank language must be a non-empty string")
        raw_items = value.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise SchemaError("probe bank items must be a non-empty list")
        items = tuple(ProbeItem.from_dict(item) for item in raw_items)
        seen_ids: set[str] = set()
        for item in items:
            if item.item_id in seen_ids:
                raise ValidationError(f"duplicate probe item_id {item.item_id!r}")
            seen_ids.add(item.item_id)
        all_prompts = {item.prompt_zh for item in items}
        for item in items:
            for marker in _iter_expected_observation_markers(item.expected_observations, role=item.role):
                _validate_marker_shape(marker, item_id=item.item_id, prompts=all_prompts)

        canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return cls(
            registry_id=registry_id,
            version=version,
            status=status,
            language=language,
            items=items,
            digest=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "registry_id": self.registry_id,
            "version": self.version,
            "status": self.status,
            "language": self.language,
            "contrast_keys": list(CONTRAST_KEYS),
            "items": [item.to_dict() for item in self.items],
        }

    def select(
        self,
        role: str,
        *,
        element: str | None = None,
        contrast: tuple[str, str] | None = None,
        exclude: Sequence[str] = (),
        include_tasks: bool = False,
    ) -> tuple[ProbeItem, ...]:
        if role not in _ROLES:
            raise ValidationError(f"select role must be one of {sorted(_ROLES)}")
        excluded = frozenset(exclude)
        contrast_set = frozenset(contrast) if contrast is not None else None
        results = []
        for item in self.items:
            if item.role != role:
                continue
            if item.item_id in excluded:
                continue
            if element is not None and item.element != element:
                continue
            if contrast_set is not None and (item.contrast is None or frozenset(item.contrast) != contrast_set):
                continue
            if item.prompt_style == "task" and not include_tasks:
                continue
            results.append(item)
        return tuple(results)

    def coverage_report(self) -> CoverageReport:
        element_probe_counts: dict[str, int] = {element: 0 for element in ELEMENTS}
        contrast_counts: dict[str, int] = {key: 0 for key in CONTRAST_KEYS}
        for item in self.items:
            if item.role == "element_probe":
                element_probe_counts[item.element] += 1
            else:
                key = item.contrast_key
                assert key is not None
                contrast_counts[key] += 1
        under_covered_elements = tuple(
            element for element in ELEMENTS if element_probe_counts[element] < _MIN_ITEMS_PER_KEY
        )
        under_covered_contrasts = tuple(
            key for key in CONTRAST_KEYS if contrast_counts[key] < _MIN_ITEMS_PER_KEY
        )
        return CoverageReport(
            element_probe_counts=element_probe_counts,
            contrast_counts=contrast_counts,
            under_covered_elements=under_covered_elements,
            under_covered_contrasts=under_covered_contrasts,
        )


def load_probe_bank(
    path: str | Path = DEFAULT_PROBE_BANK_PATH,
    *,
    expected_digest: str | None = EXPECTED_PROBE_BANK_SHA256,
) -> ProbeBank:
    source = Path(path)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("probe bank could not be loaded") from exc
    bank = ProbeBank.from_dict(raw)
    if expected_digest is not None and bank.digest != expected_digest:
        raise ValidationError("probe bank digest mismatch")
    return bank
