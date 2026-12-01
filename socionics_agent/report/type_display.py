"""Loader for the 16 Socionics type Chinese display names (PRD R6, D8).

See ``docs/theory/type-display-reference.md`` for how the draft content in
``data/rules/type-display.v0.1.json`` was constructed and why it needs owner
review before release; this module only validates shape (exactly 16 known
codes, non-empty strings), never wording.

Language: ``name_zh`` / ``one_line_zh`` are historical key names (JSON contract,
report cards, tests). Under the English locale the loader fills them from
``name_en`` / ``one_line_en`` instead, so callers never change.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import json

from .. import locale
from ..constants import SOCIONICS_TYPES
from ..errors import SchemaError, ValidationError

__all__ = ["DEFAULT_TYPE_DISPLAY_PATH", "TypeDisplay", "get_display", "load_type_display"]

DEFAULT_TYPE_DISPLAY_PATH = Path(__file__).resolve().parents[2] / "data" / "rules" / "type-display.v0.1.json"


@dataclass(frozen=True, slots=True)
class TypeDisplay:
    code: str
    name_zh: str
    one_line_zh: str

    def to_dict(self) -> dict[str, str]:
        return {"name_zh": self.name_zh, "one_line_zh": self.one_line_zh}


def load_type_display(path: str | Path = DEFAULT_TYPE_DISPLAY_PATH) -> Mapping[str, TypeDisplay]:
    """Load and validate the type-display registry: exactly the 16 frozen
    codes, each with non-empty ``name_zh``/``one_line_zh`` (PRD AC6), plus
    ``name_en``/``one_line_en`` when the current language is English. Not
    cached: this is a small file, read at most once per report."""

    source = Path(path)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("type display registry could not be loaded") from exc
    if not isinstance(raw, Mapping):
        raise SchemaError("type display registry must be an object")
    entries = raw.get("types")
    if not isinstance(entries, list):
        raise SchemaError("type display registry.types must be a list")

    parsed: dict[str, TypeDisplay] = {}
    for item in entries:
        if not isinstance(item, Mapping):
            raise SchemaError("type display entry must be an object")
        code = item.get("code")
        if code not in SOCIONICS_TYPES:
            raise ValidationError(f"type display entry has an invalid code: {code!r}")
        if code in parsed:
            raise ValidationError(f"type display registry has a duplicate code: {code}")
        name_zh = item.get("name_zh")
        one_line_zh = item.get("one_line_zh")
        if not isinstance(name_zh, str) or not name_zh.strip():
            raise SchemaError(f"type display entry {code} name_zh must be a non-empty string")
        if not isinstance(one_line_zh, str) or not one_line_zh.strip():
            raise SchemaError(f"type display entry {code} one_line_zh must be a non-empty string")
        if locale.language() == "en":
            name_en = item.get("name_en")
            one_line_en = item.get("one_line_en")
            if not isinstance(name_en, str) or not name_en.strip():
                raise SchemaError(f"type display entry {code} name_en must be a non-empty string")
            if not isinstance(one_line_en, str) or not one_line_en.strip():
                raise SchemaError(f"type display entry {code} one_line_en must be a non-empty string")
            name_zh, one_line_zh = name_en, one_line_en
        parsed[code] = TypeDisplay(code=code, name_zh=name_zh, one_line_zh=one_line_zh)

    missing = set(SOCIONICS_TYPES) - set(parsed)
    if missing:
        raise ValidationError(f"type display registry is missing codes: {sorted(missing)}")
    return parsed


def get_display(type_code: str, *, path: str | Path = DEFAULT_TYPE_DISPLAY_PATH) -> TypeDisplay:
    registry = load_type_display(path)
    try:
        return registry[type_code]
    except KeyError as exc:  # pragma: no cover - load_type_display already guarantees all 16
        raise ValidationError(f"no display entry for type {type_code!r}") from exc
