"""Deterministic ingestion: 24Q -> ``element_probe`` fragments.

Reads ``data/question-banks/core_24q.v1.json`` and its sidecar
``core_24q.theory-metadata.v1.json`` via ``theory_metadata.load_theory_metadata``
(reused, not re-parsed) and writes
``data/question-banks/sources/24q.fragment.json``: one ``element_probe``
fragment per (question, primary_element) pair, so a question with more than
one primary element yields one fragment per element (``_a``/``_b`` suffix),
sharing the question's original text.

No network, no LLM call.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
import json
from pathlib import Path

from socionics_agent.constants import QUESTION_IDS
from socionics_agent.schemas import QuestionBank
from socionics_agent.theory_metadata import DEFAULT_METADATA_PATH, load_theory_metadata

DEFAULT_BANK_PATH = Path(__file__).resolve().parents[1] / "data" / "question-banks" / "core_24q.v1.json"
DEFAULT_OUTPUT_PATH = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "question-banks"
    / "sources"
    / "24q.fragment.json"
)
_SUFFIXES = ("a", "b", "c", "d")

# 24Q items that instruct the respondent to perform a live exercise (e.g. a
# word-association task) rather than recount or describe a past experience.
# q14 ("描述一下你在将下列想法联系起来时的思维过程：游泳、鸡、科学...") asks the
# respondent to free-associate three unrelated words right now. The probe
# bank loader accepts "task" as a prompt_style, and ``ProbeBank.select``
# excludes it by default.
_TASK_QUESTION_IDS = frozenset({"q14"})

# 24Q items whose text explicitly asks the respondent to recount or produce a
# specific instance/example ("举例"/"举个例子"/"曾经...过") rather than describe
# a general tendency. These read naturally as a situated "tell me about a
# time..." question:
#   q04 "...举个例子？你被什么样的感官体验所吸引？"
#   q08 "...举例说明，哪些时候你会想改善他人的心情？"
#   q09 "...举例说明不合适的情绪表达是怎样的。"
#   q16 "你曾经发现过其他人的改变吗？..."
#   q19 "...什么地方需要分类？举例说明。"
#   q20 "等级制度是什么？举例说明。..."
# Every other non-task item asks about a general tendency, judgment, or
# opinion ("你如何...", "你怎么...", "...是什么", "你认为...") with no request
# for a concrete past instance, so it is a reflective (not situational) probe:
#   q01, q02, q03, q05, q06, q07, q10, q11, q12, q13, q15, q17, q18, q21,
#   q22, q23, q24.
_SITUATIONAL_QUESTION_IDS = frozenset({"q04", "q08", "q09", "q16", "q19", "q20"})


def _prompt_style(question_id: str) -> str:
    if question_id in _TASK_QUESTION_IDS:
        return "task"
    if question_id in _SITUATIONAL_QUESTION_IDS:
        return "situational_open"
    return "reflective_open"


def build_fragments(
    *, bank_path: Path = DEFAULT_BANK_PATH, metadata_path: Path = DEFAULT_METADATA_PATH
) -> list[dict]:
    bank = QuestionBank.from_dict(json.loads(bank_path.read_text(encoding="utf-8")))
    metadata = load_theory_metadata(metadata_path, question_bank=bank)
    text_by_id = {question.question_id: question.text for question in bank.questions}

    fragments: list[dict] = []
    for question_id in QUESTION_IDS:
        info = metadata.question(question_id)
        text = text_by_id[question_id]
        for index, element in enumerate(info.primary_elements):
            suffix = _SUFFIXES[index] if len(info.primary_elements) > 1 else None
            item_id = f"probe_core_24q_{question_id}" + (f"_{suffix}" if suffix else "")
            fragments.append(
                {
                    "item_id": item_id,
                    "role": "element_probe",
                    "element": element,
                    "contrast": None,
                    "attitude_contrast": None,
                    "dimension_note": None,
                    "prompt_zh": text,
                    "prompt_style": _prompt_style(question_id),
                    "expected_observations": {"markers": list(info.element_content) or [element]},
                    "demands": list(info.explicit_demands),
                    "targets_relations": [],
                    "source": {
                        "origin": "core_24q",
                        "original_id": question_id,
                        "original_lang": "zh",
                        "original_text_en": None,
                        "licence": "internal",
                        "adapted": False,
                    },
                    "review": {"status": "imported", "reviewer": None, "notes": None},
                }
            )
    return fragments


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--bank", type=Path, default=DEFAULT_BANK_PATH)
    parser.add_argument("--metadata", type=Path, default=DEFAULT_METADATA_PATH)
    args = parser.parse_args()
    fragments = build_fragments(bank_path=args.bank, metadata_path=args.metadata)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(fragments, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {len(fragments)} core_24q element_probe fragments -> {args.output}")


if __name__ == "__main__":
    main()
