"""LLM-assisted: translate + adapt the 40 extracted Augusta SCS items to Chinese.

Reads ``data/question-banks/sources/augusta_scs_2016.extracted.json`` (English
fragments, no network) and writes
``data/question-banks/sources/generated/augusta_scs_2016.translated.json``:
one ``element_probe`` fragment per item, with ``prompt_zh`` translated and
adapted (``situational_open`` where the item can be re-anchored to a real
past event, else ``reflective_open``), ``review.status = "needs_review"``.

Structurally identical to ``ProviderFactExtractor.from_env``
(``socionics_agent/interview/extractor.py``): loads ``.env``, requires
``OPENAI_API_KEY``, builds an ``OpenAI`` client, calls ``responses.create``
with a strict ``json_schema`` output. Never called from tests or CI -- a
human runs this locally, reviews the output, then runs
``build_probe_bank.py``.

If no ``OPENAI_API_KEY`` is configured, this script raises immediately
rather than silently falling back; a hand-authored fallback file may be
placed at the same output path out-of-band (see this task's implement
report for how the committed fallback was produced).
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

from socionics_agent.label_safety import contains_probe_label_leak

DEFAULT_INPUT_PATH = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "question-banks"
    / "sources"
    / "augusta_scs_2016.extracted.json"
)
DEFAULT_OUTPUT_PATH = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "question-banks"
    / "sources"
    / "generated"
    / "augusta_scs_2016.translated.json"
)

_ITEM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["item_id", "prompt_zh", "prompt_style", "markers"],
    "properties": {
        "item_id": {"type": "string"},
        "prompt_zh": {"type": "string"},
        "prompt_style": {"type": "string", "enum": ["situational_open", "reflective_open"]},
        "markers": {
            "type": "array",
            "minItems": 2,
            "maxItems": 4,
            "items": {"type": "string"},
        },
    },
}
TRANSLATION_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items"],
    "properties": {"items": {"type": "array", "items": _ITEM_SCHEMA}},
}

_INSTRUCTION = (
    "Translate and adapt each English socionics questionnaire item into natural, "
    "conversational Simplified Chinese, written as something one adult would ask "
    "another in conversation. Where the item can be re-anchored to a real, specific "
    "past event in the person's own life, rewrite it as prompt_style=situational_open "
    "(e.g. '有没有一次...' / '想一次你...'); otherwise keep it open and reflective as "
    "prompt_style=reflective_open. Also write 2-4 short Chinese observable-behavior "
    "statements (markers) describing what a genuine answer to this prompt would let a "
    "listener see about how this person handles this element -- ledger-facing wording "
    "such as '会主动比较不同做法的实际效果', not restating the question. Never mention "
    "Socionics, MBTI, cognitive functions, type codes, element abbreviations "
    "(Ti/Te/Fi/Fe/Ni/Ne/Si/Se), or words like '内向'/'外向' (introversion/extraversion), "
    "'逻辑'/'伦理'/'直觉'/'感觉' used as a named function, or '类型'/'功能位' anywhere in "
    "either prompt_zh or the markers. Keep each prompt concrete, open-ended, and under "
    "100 Chinese characters where possible; keep each marker short (under 30 Chinese "
    "characters)."
)


def _build_client() -> Any:
    from socionics_agent.openai_adapter import DEFAULT_OPENAI_MODEL, _base_url_from_env, _load_local_env
    from socionics_agent.errors import ValidationError

    _load_local_env()
    try:
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ValidationError("OpenAI SDK is required for translate_augusta_probes.py") from exc
    from socionics_agent import config

    api_key = config.api_key()
    if not api_key:
        raise ValidationError("OPENAI_API_KEY is required for translate_augusta_probes.py")
    kwargs: dict[str, Any] = {"api_key": api_key}
    base_url = _base_url_from_env()
    if base_url is not None:
        kwargs["base_url"] = base_url
    model = os.getenv("SOCIONICS_OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
    return OpenAI(**kwargs), model


def translate_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    client, model = _build_client()
    payload = [{"item_id": item["item_id"], "text_en": item["original_text_en"]} for item in items]
    response = client.responses.create(
        model=model,
        input=[
            {"role": "system", "content": _INSTRUCTION},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        text={
            "format": {
                "type": "json_schema",
                "name": "augusta_translation",
                "strict": True,
                "schema": TRANSLATION_JSON_SCHEMA,
            }
        },
    )
    parsed = json.loads(response.output_text)
    translations = {entry["item_id"]: entry for entry in parsed["items"]}

    by_id = {item["item_id"]: item for item in items}
    fragments: list[dict[str, Any]] = []
    for item_id, source_item in by_id.items():
        translation = translations[item_id]
        markers = translation["markers"]
        if not (2 <= len(markers) <= 4) or any(not marker.strip() for marker in markers):
            raise ValueError(f"{item_id}: markers must be 2-4 non-empty strings, got {markers!r}")
        for marker in markers:
            if contains_probe_label_leak(marker):
                raise ValueError(f"{item_id}: marker {marker!r} leaks a type/element/function label")
        fragments.append(
            {
                "item_id": f"probe_augusta_{item_id.removeprefix('augusta_')}",
                "role": "element_probe",
                "element": source_item["element"],
                "contrast": None,
                "attitude_contrast": None,
                "dimension_note": None,
                "prompt_zh": translation["prompt_zh"],
                "prompt_style": translation["prompt_style"],
                "expected_observations": {"markers": list(markers)},
                "demands": [],
                "targets_relations": [],
                "source": {
                    "origin": "augusta_scs_2016",
                    "original_id": f"{source_item['element']}-{source_item['section_letter']}",
                    "original_lang": "en",
                    "original_text_en": source_item["original_text_en"],
                    "licence": "unstated",
                    "adapted": True,
                },
                "review": {"status": "needs_review", "reviewer": None, "notes": None},
            }
        )
    return fragments


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    args = parser.parse_args()
    extracted = json.loads(args.input.read_text(encoding="utf-8"))
    fragments = translate_items(extracted["items"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(fragments, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"translated {len(fragments)} Augusta items -> {args.output}")


if __name__ == "__main__":
    main()
