"""LLM-assisted: draft situational ``contrast_probe`` items for all 32 keys.

Embeds the 32-key table (parent design SS4: 8 elements x 4 contrasts --
vulnerable_vs_suggestive, mobilising_vs_demonstrative, role_vs_ignoring,
leading_vs_creative) and the confusable-relations table from
``external-methods.md`` SS2.1 as prompt context, and asks the model for >= 3
situational Chinese items per key with ``expected_observations`` for both
poles in the ledger attitude vocabulary. Writes
``data/question-banks/sources/generated/contrast_drafted.json``.

Structurally identical to ``translate_augusta_probes.py`` / the
``ProviderFactExtractor.from_env`` pattern. Never called from tests or CI --
a human runs this locally, reviews the ``needs_review`` output, then runs
``build_probe_bank.py``.

If no ``OPENAI_API_KEY`` is configured, this script raises immediately
rather than silently falling back; a hand-authored fallback file may be
placed at the same output path out-of-band (see this task's implement
report for how the committed fallback was produced).

Contrast classification (Finding B): ``leading`` and ``creative`` are both
strong (mental, valued) Model A positions, so the 5-value attitude
vocabulary cannot reliably separate them -- a prior draft had 19/30 items
with ``attitude_contrast.a == .b``. Each of the four position contrasts is
now classified as ``attitude``-discriminated, ``dimension``-discriminated,
or ``either``, and the model is told (and its output cross-checked against)
the fixed, theory-derived contrast values for its key rather than being
asked to invent them -- only ``prompt_zh`` and ``expected_observations`` are
genuinely the model's drafting job.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
import json
from pathlib import Path
from typing import Any

from socionics_agent.probe_bank import CONTRAST_POSITION_PAIRS, _validate_marker_shape
from socionics_agent.theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS

DEFAULT_OUTPUT_PATH = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "question-banks"
    / "sources"
    / "generated"
    / "contrast_drafted.json"
)

# Confusable-relation targets per contrast, frozen once at ingestion time
# (parent design SS4/SS9; derived from external-methods.md SS2.1 and the
# Model A leading/creative swap that defines the mirror relation).
_TARGETS_RELATIONS: dict[tuple[str, str], tuple[str, ...]] = {
    ("vulnerable", "suggestive"): ("quasi_identical", "kindred"),
    ("mobilising", "demonstrative"): ("kindred", "mirror"),
    ("role", "ignoring"): ("semi_dual", "mirage"),
    ("leading", "creative"): ("mirror",),
}

# Which contrast axis (or axes) separates each position pair (Finding B).
# "attitude" -> only attitude_contrast is required; "dimension" -> only
# dimension_contrast is required (and must match the fixed value below, per
# probe_bank.py's leading_vs_creative rule); "either" -> both axes are
# populated with their fixed values.
_CONTRAST_MODE: dict[tuple[str, str], str] = {
    ("vulnerable", "suggestive"): "attitude",
    ("mobilising", "demonstrative"): "attitude",
    ("role", "ignoring"): "either",
    ("leading", "creative"): "dimension",
}

# Fixed, theory-derived attitude_contrast values per key (external-methods.md
# SS1.2/SS2.1): position_a's attitude vs position_b's, in
# CONTRAST_POSITION_PAIRS order.
_ATTITUDE_CONTRAST_VALUES: dict[tuple[str, str], tuple[str, str]] = {
    ("vulnerable", "suggestive"): ("avoided", "sought_from_others"),
    ("mobilising", "demonstrative"): ("sought_from_others", "silent_competent"),
    ("role", "ignoring"): ("acted_with", "silent_competent"),
}

# Fixed, theory-derived dimension_contrast values per key: leading is 4D
# (temporal framing), creative is 3D (situational adaptation); role is 2D
# (cites norms), ignoring is 3D (situational adaptation) but applied
# automatically/silently (external-methods.md SS1.1).
_DIMENSION_CONTRAST_VALUES: dict[tuple[str, str], tuple[str, str]] = {
    ("leading", "creative"): ("temporal_framing", "situational_adaptation"),
    ("role", "ignoring"): ("cites_norms", "situational_adaptation"),
}


def _expected_contrast_fields(
    position_a: str, position_b: str
) -> tuple[dict[str, str] | None, dict[str, str] | None]:
    """The fixed ``(attitude_contrast, dimension_contrast)`` pair for a key."""

    mode = _CONTRAST_MODE[(position_a, position_b)]
    attitude_values = _ATTITUDE_CONTRAST_VALUES.get((position_a, position_b))
    dimension_values = _DIMENSION_CONTRAST_VALUES.get((position_a, position_b))
    attitude_contrast = {"a": attitude_values[0], "b": attitude_values[1]} if attitude_values else None
    dimension_contrast = {"a": dimension_values[0], "b": dimension_values[1]} if dimension_values else None
    if mode == "attitude":
        return attitude_contrast, None
    if mode == "dimension":
        return None, dimension_contrast
    return attitude_contrast, dimension_contrast


_NULLABLE_ATTITUDE_CONTRAST_SCHEMA = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "required": ["a", "b"],
    "properties": {
        "a": {"type": "string", "enum": list(ATTITUDES)},
        "b": {"type": "string", "enum": list(ATTITUDES)},
    },
}
_NULLABLE_DIMENSION_CONTRAST_SCHEMA = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "required": ["a", "b"],
    "properties": {
        "a": {"type": "string", "enum": list(DIMENSION_MARKERS)},
        "b": {"type": "string", "enum": list(DIMENSION_MARKERS)},
    },
}
_ITEM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "prompt_zh",
        "attitude_contrast",
        "dimension_contrast",
        "expected_observations_a",
        "expected_observations_b",
    ],
    "properties": {
        "prompt_zh": {"type": "string"},
        "attitude_contrast": _NULLABLE_ATTITUDE_CONTRAST_SCHEMA,
        "dimension_contrast": _NULLABLE_DIMENSION_CONTRAST_SCHEMA,
        "expected_observations_a": {
            "type": "object",
            "additionalProperties": False,
            "required": ["attitude", "markers"],
            "properties": {
                "attitude": {"type": "string", "enum": list(ATTITUDES)},
                "markers": {"type": "array", "items": {"type": "string"}},
            },
        },
        "expected_observations_b": {
            "type": "object",
            "additionalProperties": False,
            "required": ["attitude", "markers"],
            "properties": {
                "attitude": {"type": "string", "enum": list(ATTITUDES)},
                "markers": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
}
CONTRAST_DRAFT_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items"],
    "properties": {"items": {"type": "array", "items": _ITEM_SCHEMA}},
}

_INSTRUCTION = (
    "You are drafting situational Simplified Chinese interview probes for a socionics "
    "element-position contrast. For each (element, position_a, position_b) key, write at "
    "least 3 open, situational prompts (Gulenko: no either/or, no taste questions) that ask "
    "about a real past event and can distinguish someone who relates to that element the way "
    "position_a does from someone who relates to it the way position_b does. Never mention "
    "type codes, element abbreviations (Ti/Te/Fi/Fe/Ni/Ne/Si/Se), position names, "
    "'内向'/'外向', '类型'/'功能位', or '逻辑'/'伦理'/'直觉'/'感觉' as a named function -- this "
    "applies to prompt_zh and to every marker string. The contrast classification for this "
    "key is fixed by theory and given to you as required_attitude_contrast and/or "
    "required_dimension_contrast in the user message: copy the given value(s) verbatim into "
    "attitude_contrast/dimension_contrast, and set the other field to null if only one is "
    "given. For each item, also give expected_observations for both poles (a = position_a's "
    "expected attitude and markers, b = position_b's) using only the attitude vocabulary "
    "provided; these may repeat the same attitude for both poles when the two positions are "
    "both strong (e.g. leading vs creative) -- the discriminating signal for such keys lives "
    "in dimension_contrast and in how the markers describe 4D temporal framing versus 3D "
    "situational adaptation, not in the attitude field."
)


def _build_client() -> Any:
    from socionics_agent.openai_adapter import DEFAULT_OPENAI_MODEL, _base_url_from_env, _load_local_env
    from socionics_agent.errors import ValidationError

    _load_local_env()
    try:
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ValidationError("OpenAI SDK is required for draft_contrast_probes.py") from exc
    from socionics_agent import config

    api_key = config.api_key()
    if not api_key:
        raise ValidationError("OPENAI_API_KEY is required for draft_contrast_probes.py")
    kwargs: dict[str, Any] = {"api_key": api_key}
    base_url = _base_url_from_env()
    if base_url is not None:
        kwargs["base_url"] = base_url
    model = os.getenv("SOCIONICS_OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
    return OpenAI(**kwargs), model


def _draft_one_key(client: Any, model: str, element: str, position_a: str, position_b: str) -> list[dict[str, Any]]:
    required_attitude_contrast, required_dimension_contrast = _expected_contrast_fields(position_a, position_b)
    user_context = {
        "element": element,
        "position_a": position_a,
        "position_b": position_b,
        "attitude_vocabulary": list(ATTITUDES),
        "dimension_vocabulary": list(DIMENSION_MARKERS),
        "required_attitude_contrast": required_attitude_contrast,
        "required_dimension_contrast": required_dimension_contrast,
        "minimum_items": 3,
    }
    response = client.responses.create(
        model=model,
        input=[
            {"role": "system", "content": _INSTRUCTION},
            {"role": "user", "content": json.dumps(user_context, ensure_ascii=False)},
        ],
        text={
            "format": {
                "type": "json_schema",
                "name": "contrast_probe_draft",
                "strict": True,
                "schema": CONTRAST_DRAFT_JSON_SCHEMA,
            }
        },
    )
    parsed = json.loads(response.output_text)
    items = parsed["items"]
    # A marker that reads like a full probe (long, question-shaped, or a
    # duplicate of the prompt it's attached to) is the exact shape of defect
    # B4 (``probe_authored_ti_leading_vs_creative_01``); catch a re-draft
    # that reintroduces it before it ever reaches ``build_probe_bank.py``.
    prompts_in_key = {item["prompt_zh"] for item in items}
    for item in items:
        if item["attitude_contrast"] != required_attitude_contrast:
            raise ValueError(
                f"{element}:{position_a}_vs_{position_b}: attitude_contrast "
                f"{item['attitude_contrast']!r} != required {required_attitude_contrast!r}"
            )
        if item["dimension_contrast"] != required_dimension_contrast:
            raise ValueError(
                f"{element}:{position_a}_vs_{position_b}: dimension_contrast "
                f"{item['dimension_contrast']!r} != required {required_dimension_contrast!r}"
            )
        item_label = f"{element}:{position_a}_vs_{position_b} (drafted, not yet an item_id)"
        for pole in ("a", "b"):
            for marker in item[f"expected_observations_{pole}"]["markers"]:
                _validate_marker_shape(marker, item_id=item_label, prompts=prompts_in_key)
    return items


def draft_all(
    *, min_per_key: int = 3, keys: set[tuple[str, str]] | None = None
) -> list[dict[str, Any]]:
    """Draft items for every (element, position_pair) key, or only ``keys`` if given.

    ``keys`` is a set of ``(position_a, position_b)`` pairs (contrast-only,
    not per-element) -- when given, only those contrasts are (re)drafted, for
    all 8 elements.
    """

    client, model = _build_client()
    fragments: list[dict[str, Any]] = []
    for element in ELEMENTS:
        for position_a, position_b in CONTRAST_POSITION_PAIRS:
            if keys is not None and (position_a, position_b) not in keys:
                continue
            drafted = _draft_one_key(client, model, element, position_a, position_b)
            if len(drafted) < min_per_key:
                raise ValueError(f"model returned fewer than {min_per_key} items for {element}:{position_a}_vs_{position_b}")
            targets_relations = list(_TARGETS_RELATIONS[(position_a, position_b)])
            for index, drafted_item in enumerate(drafted):
                fragments.append(
                    {
                        "item_id": f"probe_authored_{element.lower()}_{position_a}_vs_{position_b}_{index + 1:02d}",
                        "role": "contrast_probe",
                        "element": element,
                        "contrast": {"position_a": position_a, "position_b": position_b},
                        "attitude_contrast": drafted_item["attitude_contrast"],
                        "dimension_contrast": drafted_item["dimension_contrast"],
                        "dimension_note": None,
                        "prompt_zh": drafted_item["prompt_zh"],
                        "prompt_style": "situational_open",
                        "expected_observations": {
                            "a": drafted_item["expected_observations_a"],
                            "b": drafted_item["expected_observations_b"],
                        },
                        "demands": [],
                        "targets_relations": targets_relations,
                        "source": {
                            "origin": "authored",
                            "original_id": None,
                            "original_lang": "zh",
                            "original_text_en": None,
                            "licence": "internal",
                            "adapted": False,
                        },
                        "review": {"status": "needs_review", "reviewer": None, "notes": None},
                    }
                )
    return fragments


def _parse_keys_arg(keys_arg: str | None) -> set[tuple[str, str]] | None:
    """Parse ``--keys leading_vs_creative,role_vs_ignoring`` into position pairs."""

    if not keys_arg:
        return None
    valid_pairs = set(CONTRAST_POSITION_PAIRS)
    keys: set[tuple[str, str]] = set()
    for raw in keys_arg.split(","):
        raw = raw.strip()
        if not raw:
            continue
        position_a, separator, position_b = raw.partition("_vs_")
        if not separator:
            raise ValueError(f"invalid --keys entry {raw!r}: expected '<position_a>_vs_<position_b>'")
        pair = (position_a, position_b)
        if pair not in valid_pairs:
            raise ValueError(f"invalid --keys entry {raw!r}: not one of {sorted(valid_pairs)}")
        keys.add(pair)
    return keys or None


def merge_redraft(
    existing_fragments: list[dict[str, Any]],
    redrafted_fragments: list[dict[str, Any]],
    keys: set[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Replace fragments whose contrast pair is in ``keys``; keep everything else untouched."""

    kept = [
        fragment
        for fragment in existing_fragments
        if (fragment["contrast"]["position_a"], fragment["contrast"]["position_b"]) not in keys
    ]
    return kept + redrafted_fragments


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--min-per-key", type=int, default=3)
    parser.add_argument(
        "--keys",
        type=str,
        default=None,
        help=(
            "Comma-separated contrast keys to (re)draft, e.g. "
            "'leading_vs_creative,role_vs_ignoring'. When given, only these "
            "contrasts (across all 8 elements) are drafted and merged into "
            "the existing --output file, replacing their items and leaving "
            "every other item byte-identical. Omit to draft all 32 keys."
        ),
    )
    args = parser.parse_args()
    keys = _parse_keys_arg(args.keys)
    fragments = draft_all(min_per_key=args.min_per_key, keys=keys)

    if keys is not None and args.output.exists():
        existing_fragments = json.loads(args.output.read_text(encoding="utf-8"))
        fragments = merge_redraft(existing_fragments, fragments, keys)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(fragments, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"drafted {len(fragments)} contrast_probe items -> {args.output}")


if __name__ == "__main__":
    main()
