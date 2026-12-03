"""Deterministic passage corpus built only from allowlisted project-authored sources.

Never indexed: ``data/question-banks/sources/``, probe ``prompt_zh`` and
``source.original_text_en``, provenance fields of rule files, participant data.
"""

from __future__ import annotations

from dataclasses import dataclass
import functools
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping

from .. import locale
from ..constants import SOCIONICS_TYPES
from ..model_a import load_registry
from ..probe_bank import load_probe_bank
from ..report.type_display import load_type_display
from ..theory_vocab import ELEMENTS, POSITIONS

__all__ = ["ALLOWED_SOURCES", "Passage", "build_corpus", "corpus_digest", "get_corpus"]

_ROOT = Path(__file__).resolve().parents[2]

# The zh type-display doc is English prose with Chinese naming examples, so en
# gets its own copy without CJK; headings (hence passage ids) are identical.
_TYPE_DISPLAY_DOC = ("docs/theory/type-display-reference.md", "type-display", ("##",))
_TYPE_DISPLAY_DOC_EN = ("docs/theory/en/type-display-reference.md", "type-display", ("##",))
DOC_SOURCES_BY_LANGUAGE = {
    "zh": (
        ("docs/theory/information-theory-reference.md", "information-theory", ("##",)),
        ("docs/theory/quadra-language-reference.md", "quadra-language", ("##", "###", "####")),
        _TYPE_DISPLAY_DOC,
    ),
    "en": (
        ("docs/theory/en/information-theory-reference.md", "information-theory", ("##",)),
        ("docs/theory/en/quadra-language-reference.md", "quadra-language", ("##", "###", "####")),
        _TYPE_DISPLAY_DOC_EN,
    ),
}
DOC_SOURCES = DOC_SOURCES_BY_LANGUAGE["zh"]
RULES_IT = "data/rules/information-theory-rules.v0.1.json"
RULES_MODEL_A = "data/rules/model-a-structure.v0.2.json"
RULES_QUADRA = "data/rules/quadra-language-rules.v0.1.json"
PROBES = "data/question-banks/probes.v0.1.json"
PROBE_MARKERS_EN = "data/question-banks/probes.v0.1.markers.en.json"
TYPE_DISPLAY = "data/rules/type-display.v0.1.json"

# Every passage's ``source`` must be one of these (asserted by tests).
ALLOWED_SOURCES = frozenset(
    [path for docs in DOC_SOURCES_BY_LANGUAGE.values() for path, _, _ in docs]
    + [RULES_IT, RULES_MODEL_A, RULES_QUADRA, PROBES, TYPE_DISPLAY]
)

# Provenance fields name a private reference document; never indexed.
_PROVENANCE_KEYS = frozenset({"source_document", "source_class", "type_membership_source", "sources"})

# Heading of the element table section in information-theory-reference.md.
ELEMENT_DOC_HEADING_BY_LANGUAGE = {"zh": "信息元素", "en": "Information Elements"}
ELEMENT_DOC_HEADING = ELEMENT_DOC_HEADING_BY_LANGUAGE["zh"]

# Chinese position names exactly as defined in quadra-language-reference.md
# (position table, section 核心对象 / 1. 功能与模型位置), indexed like POSITIONS.
POSITION_NAMES_ZH = ("主导", "创造", "角色", "薄弱", "暗示", "激活", "忽略", "演示")
POSITION_NAMES_EN = (
    "leading", "creative", "role", "vulnerable", "suggestive", "mobilizing", "ignoring", "demonstrative",
)
POSITION_NAMES_BY_LANGUAGE = {"zh": POSITION_NAMES_ZH, "en": POSITION_NAMES_EN}


def position_names() -> tuple[str, ...]:
    """The eight Model A position names in the active language."""
    return locale.pick(POSITION_NAMES_BY_LANGUAGE)


def element_doc_heading() -> str:
    """The heading under which element documents are listed, in the active language."""
    return locale.pick(ELEMENT_DOC_HEADING_BY_LANGUAGE)


@functools.lru_cache(maxsize=1)
def _en_probe_markers() -> Mapping[str, Any]:
    return _read_json(PROBE_MARKERS_EN)["items"]


def probe_item_markers(item: Any) -> list[str]:
    """Observable markers of a probe item in the current language.

    The English sidecar is aligned to ``expected_observations`` by item id and
    list position; the reviewed Chinese bank file itself is never edited.
    """

    observed = item.expected_observations
    if locale.language() == "en":
        entry = _en_probe_markers()[item.item_id]
        if item.role == "element_probe":
            return list(entry.get("markers", ()))
        return [marker for side in ("a", "b") for marker in entry.get(side, {}).get("markers", ())]
    if item.role == "element_probe":
        return list(observed.get("markers", ()))
    return [marker for side in ("a", "b") for marker in observed.get(side, {}).get("markers", ())]


@dataclass(frozen=True, slots=True)
class Passage:
    """One retrievable piece of theory text with a stable id, so that citations can be verified later."""

    id: str
    source: str
    title: str
    text: str

    def to_dict(self) -> dict[str, str]:
        """The passage as returned by the theory tools (the ``source`` path is not exposed)."""
        return {"id": self.id, "title": self.title, "text": self.text}


def _slug(heading: str) -> str:
    return re.sub(r"\s+", "-", heading.strip())


def _render(value: Any, indent: int = 0) -> list[str]:
    """Render JSON as readable ``key: value`` lines, in file order, minus provenance."""
    pad = "  " * indent
    lines: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in _PROVENANCE_KEYS:
                continue
            if isinstance(item, (Mapping, list)):
                lines.append(f"{pad}{key}:")
                lines.extend(_render(item, indent + 1))
            else:
                lines.append(f"{pad}{key}: {item}")
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (Mapping, list)):
                lines.append(f"{pad}-")
                lines.extend(_render(item, indent + 1))
            else:
                lines.append(f"{pad}- {item}")
    else:
        lines.append(f"{pad}{value}")
    return lines


def _text(value: Any) -> str:
    return "\n".join(_render(value))


def _read_json(relative: str) -> Any:
    return json.loads((_ROOT / relative).read_text(encoding="utf-8"))


def _doc_passages(relative: str, slug: str, levels: tuple[str, ...]) -> list[Passage]:
    """One passage per deepest heading in ``levels``; text before the first heading is skipped.

    A heading that has a deeper heading beneath it contributes only its own
    lead text (up to the next heading), so ``###`` parents do not duplicate children.
    """
    lines = (_ROOT / relative).read_text(encoding="utf-8").splitlines()
    sections: list[tuple[str, list[str]]] = []
    in_fence = False
    for line in lines:
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        match = None if in_fence else re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
        if match:
            hashes = match.group(1)
            if hashes in levels:
                sections.append((match.group(2), []))
            else:
                # Headings outside ``levels`` (e.g. the H1 title or a deeper level)
                # end the current section.
                sections.append(("", []))
            continue
        if sections:
            sections[-1][1].append(line)
    passages: list[Passage] = []
    ordinal = 0
    for heading, body in sections:
        if not heading:
            continue
        ordinal += 1
        text = "\n".join(body).strip()
        if not text:
            continue
        passages.append(
            Passage(f"doc:{slug}/{ordinal:02d}-{_slug(heading)}", relative, heading, text)
        )
        if slug == "information-theory" and heading == element_doc_heading():
            passages.extend(_element_row_passages(relative, slug, ordinal, heading, body))
    return passages


def _element_row_passages(
    relative: str, slug: str, ordinal: int, heading: str, body: list[str]
) -> list[Passage]:
    rows: list[Passage] = []
    for line in body:
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0] in ELEMENTS:
            rows.append(
                Passage(
                    f"doc:{slug}/{ordinal:02d}-{_slug(heading)}/{cells[0]}",
                    relative,
                    f"{heading}: {cells[0]}",
                    f"{cells[0]}: {' | '.join(cells[1:])}",
                )
            )
    return rows


def _information_theory_rules() -> list[Passage]:
    raw = _read_json(RULES_IT)
    passages = [
        Passage(f"rules:information-theory/element/{name}", RULES_IT, f"Element {name}", _text(raw["elements"][name]))
        for name in raw["elements"]
    ]
    passages += [
        Passage(f"rules:information-theory/dimension/{name}", RULES_IT, f"Dimension {name}", _text(value))
        for name, value in raw["dimensions"].items()
    ]
    passages += [
        Passage(f"rules:information-theory/route/{name}", RULES_IT, f"Question route {name}", _text(value))
        for name, value in raw["question_routes"].items()
    ]
    passages.append(
        Passage("rules:information-theory/constraints", RULES_IT, "Information theory constraints", _text(raw["constraints"]))
    )
    return passages


def _model_a_rules() -> list[Passage]:
    raw = _read_json(RULES_MODEL_A)
    passages: list[Passage] = []
    names = position_names()
    for index, name in enumerate(POSITIONS, start=1):
        dims = raw["position_dimensions"][str(index)]
        local = names[index - 1]
        label = f"{name}（{local}位）" if locale.language() == "zh" else name
        text = f"position: {index}\nname: {label}\n" + _text(dims)
        passages.append(
            Passage(f"rules:model-a/position/{name}", RULES_MODEL_A, f"Model A position {index} {label}", text)
        )
    passages.append(
        Passage(
            "rules:model-a/interpretation",
            RULES_MODEL_A,
            "Model A interpretation rules",
            _text({"interpretation_rules": raw["interpretation_rules"], "constraints": raw["constraints"]}),
        )
    )
    return passages


def _quadra_rules() -> list[Passage]:
    raw = _read_json(RULES_QUADRA)
    passages: list[Passage] = []
    for name, value in raw["quadras"].items():
        members = raw["type_membership"].get(name, [])
        text = _text(value) + f"\ntypes: {', '.join(members)}"
        passages.append(Passage(f"rules:quadra/quadra/{name}", RULES_QUADRA, f"Quadra {name}", text))
    for axis in raw["axes"]:
        passages.append(
            Passage(f"rules:quadra/axis/{axis['axis_id']}", RULES_QUADRA, f"Axis {axis['axis_id']}", _text(axis))
        )
    passages.append(
        Passage("rules:quadra/signal-semantics", RULES_QUADRA, "Quadra signal semantics", _text(raw["signal_semantics"]))
    )
    return passages


def _type_profiles() -> list[Passage]:
    display = load_type_display()
    registry = load_registry("0.2")
    quadras = _read_json(RULES_QUADRA)["type_membership"]
    zh_mode = locale.language() == "zh"
    passages: list[Passage] = []
    for code in SOCIONICS_TYPES:
        quadra = next((q for q, members in quadras.items() if code in members), "unknown")
        stack_lines = "\n".join(
            f"{pos}（{local}）: {el}" if zh_mode else f"{pos}: {el}"
            for pos, local, el in zip(POSITIONS, position_names(), registry.stack(code))
        )
        text = (
            f"type: {code}\nname: {display[code].name_zh}\n"
            f"description: {display[code].one_line_zh}\nquadra: {quadra}\nmodel_a_stack:\n{stack_lines}"
        )
        passages.append(Passage(f"type:{code}", TYPE_DISPLAY, f"Type {code} {display[code].name_zh}", text))
    return passages


def _probe_passages() -> list[Passage]:
    passages: list[Passage] = []
    for item in load_probe_bank().items:
        # Allowlisted fields only: no prompt_zh, no source.* text.
        parts = [f"item_id: {item.item_id}", f"element: {item.element}", f"role: {item.role}"]
        if item.contrast_key:
            parts.append(f"contrast: {item.contrast_key}")
        if item.attitude_contrast:
            parts.append(f"attitude_contrast: {dict(item.attitude_contrast)}")
        if item.dimension_contrast:
            parts.append(f"dimension_contrast: {dict(item.dimension_contrast)}")
        markers = probe_item_markers(item) if item.role == "element_probe" else []
        if markers:
            parts.append("expected_markers: " + ", ".join(markers))
        passages.append(Passage(f"probe:{item.item_id}", PROBES, f"Probe {item.item_id} ({item.element})", "\n".join(parts)))
    return passages


def build_corpus() -> tuple[Passage, ...]:
    """Build the full corpus for the active language from the project docs, rules tables, type profiles and probe texts."""
    passages: list[Passage] = []
    for relative, slug, levels in locale.pick(DOC_SOURCES_BY_LANGUAGE):
        passages += _doc_passages(relative, slug, levels)
    passages += _information_theory_rules()
    passages += _model_a_rules()
    passages += _quadra_rules()
    passages += _type_profiles()
    passages += _probe_passages()
    return tuple(passages)


@functools.lru_cache(maxsize=None)
def _corpus_for(lang: str) -> tuple[Passage, ...]:
    with locale.use(lang):
        return build_corpus()


def get_corpus() -> tuple[Passage, ...]:
    """Corpus in the current language (cached per language)."""
    return _corpus_for(locale.language())


def corpus_digest(passages: tuple[Passage, ...] | None = None) -> str:
    """SHA-256 over passage ids and texts, so a run can record exactly which corpus version it used."""
    digest = hashlib.sha256()
    for passage in passages if passages is not None else get_corpus():
        digest.update(passage.id.encode("utf-8") + b"\0" + passage.text.encode("utf-8") + b"\0")
    return digest.hexdigest()
