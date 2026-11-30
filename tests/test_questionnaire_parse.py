"""Parser core moved out of ``scripts/normalize_questionnaires.py`` (09-26-questionnaire-import R1, AC1).

Synthetic questionnaires only: the private corpus under ``data/normalized`` is never read.
"""

from __future__ import annotations

import io
import unittest
import zipfile
from xml.sax.saxutils import escape

from socionics_agent.constants import QUESTION_IDS
from socionics_agent.context.build_questionnaire import load_question_bank
from socionics_agent.questionnaire_parse import (
    W_NS,
    parse_questionnaire,
    paragraphs_from_docx_bytes,
    paragraphs_from_text,
)

_BANK = load_question_bank()
_QUESTION_TEXT = {question.question_id: question.text for question in _BANK.questions}


def answer_for(question_id: str) -> str:
    number = int(question_id[1:])
    return f"这是第{number}题的回答，我当时自己决定了怎么做，后来也没有后悔。"


def questionnaire_lines(question_ids: tuple[str, ...]) -> list[str]:
    """``N. <question text>`` marker line, answer line, blank line -- the txt export shape."""

    lines: list[str] = []
    for question_id in question_ids:
        number = int(question_id[1:])
        lines.append(f"{number}. {_QUESTION_TEXT[question_id]}")
        lines.append(answer_for(question_id))
        lines.append("")
    return lines


def questionnaire_text(question_ids: tuple[str, ...] = QUESTION_IDS) -> str:
    return "\n".join(questionnaire_lines(question_ids))


def questionnaire_docx(question_ids: tuple[str, ...] = QUESTION_IDS) -> bytes:
    """A minimal ``word/document.xml`` with one ``w:p`` per line."""

    paragraphs = "".join(
        f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>"
        for line in questionnaire_lines(question_ids)
        if line
    )
    document = (
        f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W_NS}"><w:body>'
        f"{paragraphs}</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


class ParagraphReadersTests(unittest.TestCase):
    def test_text_reader_keeps_non_blank_lines_in_order(self) -> None:
        paragraphs = paragraphs_from_text("第一段\n\n  \n第二段\n")
        self.assertEqual([item.text for item in paragraphs], ["第一段", "第二段"])

    def test_docx_reader_matches_text_reader_paragraph_for_paragraph(self) -> None:
        from_text = paragraphs_from_text(questionnaire_text())
        from_docx = paragraphs_from_docx_bytes(questionnaire_docx())
        self.assertEqual([item.text for item in from_docx], [item.text for item in from_text])

    def test_docx_reader_rejects_a_non_docx_payload(self) -> None:
        with self.assertRaises(zipfile.BadZipFile):
            paragraphs_from_docx_bytes(b"not a zip archive")


class ParseQuestionnaireTests(unittest.TestCase):
    def test_full_24_answers_parse_in_question_order(self) -> None:
        parsed = parse_questionnaire(paragraphs_from_text(questionnaire_text()), _BANK)
        self.assertEqual(tuple(parsed.answers), QUESTION_IDS)
        self.assertEqual(parsed.question_count, 24)
        for question_id in QUESTION_IDS:
            self.assertEqual(parsed.answers[question_id].strip(), answer_for(question_id))
        self.assertNotIn("no_question_markers", parsed.flags)

    def test_docx_and_text_parse_to_the_same_answers(self) -> None:
        from_text = parse_questionnaire(paragraphs_from_text(questionnaire_text()), _BANK)
        from_docx = parse_questionnaire(paragraphs_from_docx_bytes(questionnaire_docx()), _BANK)
        self.assertEqual(from_docx.answers, from_text.answers)
        self.assertEqual(from_docx.question_count, from_text.question_count)

    def test_ten_answers_are_a_partial_questionnaire(self) -> None:
        subset = QUESTION_IDS[:10]
        parsed = parse_questionnaire(paragraphs_from_text(questionnaire_text(subset)), _BANK)
        self.assertEqual(tuple(parsed.answers), subset)
        self.assertEqual(parsed.question_count, 10)

    def test_prose_without_markers_yields_no_answers(self) -> None:
        prose = "我最近换了工作，搬到了新的城市。\n生活节奏和以前完全不一样。\n"
        parsed = parse_questionnaire(paragraphs_from_text(prose), _BANK)
        self.assertEqual(parsed.answers, {})
        self.assertEqual(parsed.question_count, 0)
        self.assertIn("no_question_markers", parsed.flags)

    def test_a_marker_with_no_answer_does_not_count(self) -> None:
        lines = questionnaire_lines(QUESTION_IDS[:2])
        # Drop q02's answer line: the marker is detected but nothing follows it.
        lines = lines[:3] + [lines[3]]
        parsed = parse_questionnaire(paragraphs_from_text("\n".join(lines)), _BANK)
        self.assertEqual(parsed.answers.get("q01", "").strip(), answer_for("q01"))
        self.assertEqual(parsed.question_count, 1)


if __name__ == "__main__":
    unittest.main()
