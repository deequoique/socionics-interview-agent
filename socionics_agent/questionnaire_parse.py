"""Questionnaire text parsing core: paragraphs, question-marker detection,
and answer-segment extraction.

Moved out of ``scripts/normalize_questionnaires.py`` (R1,
``09-26-questionnaire-import``; that script now imports from here) so the
product's live import step (``socionics_agent/web/imports.py``) can reuse
the exact same marker-detection and answer-splitting logic the 98-record
corpus was normalized with, instead of duplicating it. This module never
touches the filesystem beyond reading exactly the bytes/path it is given;
corpus-specific concerns (respondent grouping, quality-status
classification, freeze manifests) stay in the script.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import io
from pathlib import Path
from typing import Any, Mapping, Sequence
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

from .constants import QUESTION_IDS
from .schemas import QuestionBank

__all__ = [
    "ParsedQuestionnaire",
    "Paragraph",
    "QuestionHit",
    "paragraphs_from_docx_bytes",
    "paragraphs_from_text",
    "parse_questionnaire",
    "read_docx_paragraphs",
    "read_txt_paragraphs",
]


W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


def _normalize(value: str) -> str:
    """Normalize only layout/punctuation, never alter answer semantics."""

    value = unicodedata.normalize("NFKC", value).replace("\u00a0", " ")
    value = (
        value.replace("？", "?")
        .replace("：", ":")
        .replace("，", ",")
        .replace("。", ".")
        .replace("；", ";")
        .replace("、", ",")
    )
    return "".join(char for char in value if not char.isspace() and char not in "\u200b\ufeff")


def _normalize_with_map(value: str) -> tuple[str, tuple[int, ...]]:
    """Return normalized text plus the source index for each normalized char."""

    normalized: list[str] = []
    positions: list[int] = []
    punctuation = {"？": "?", "：": ":", "，": ",", "。": ".", "；": ";", "、": ","}
    for index, char in enumerate(value):
        expanded = unicodedata.normalize("NFKC", char).replace("\u00a0", " ")
        expanded = "".join(punctuation.get(item, item) for item in expanded)
        for item in expanded:
            if item.isspace() or item in "\u200b\ufeff":
                continue
            normalized.append(item)
            positions.append(index)
    return "".join(normalized), tuple(positions)


@dataclass(frozen=True, slots=True)
class Paragraph:
    index: int
    text: str
    normalized: str
    normalized_map: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class QuestionHit:
    paragraph_index: int
    question_id: str
    start: int
    end: int
    variant: str
    exact: bool


def _xml_paragraph_text(paragraph: ET.Element) -> str:
    pieces: list[str] = []
    for node in paragraph.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag == "t":
            pieces.append(node.text or "")
        elif tag == "tab":
            pieces.append("\t")
        elif tag in {"br", "cr"}:
            pieces.append("\n")
    return "".join(pieces)


def _docx_paragraphs_from_source(source: Any) -> tuple[Paragraph, ...]:
    """Shared core for :func:`read_docx_paragraphs`/:func:`paragraphs_from_docx_bytes`.

    ``source`` is anything ``zipfile.ZipFile`` accepts: a path, or a
    file-like object (``io.BytesIO`` for an in-memory upload).
    """

    with zipfile.ZipFile(source) as archive:
        xml = ET.fromstring(archive.read("word/document.xml"))
    body = xml.find("w:body", NS)
    if body is None:
        return ()
    result: list[Paragraph] = []
    for body_index, element in enumerate(body.iter()):
        if element.tag.rsplit("}", 1)[-1] != "p":
            continue
        text = _xml_paragraph_text(element)
        if not text.strip():
            continue
        normalized, index_map = _normalize_with_map(text)
        result.append(Paragraph(body_index, text, normalized, index_map))
    return tuple(result)


def read_docx_paragraphs(path: Path) -> tuple[Paragraph, ...]:
    """Read visible body paragraphs without modifying the DOCX."""

    return _docx_paragraphs_from_source(path)


def _paragraphs_from_lines(raw: str) -> tuple[Paragraph, ...]:
    """Shared core for :func:`read_txt_paragraphs`/:func:`paragraphs_from_text`.

    A TXT export uses blank lines as separators; retain non-empty logical
    lines so the same boundary logic works as it does for DOCX paragraphs.
    """

    result: list[Paragraph] = []
    for index, text in enumerate(raw.splitlines()):
        if not text.strip():
            continue
        normalized, index_map = _normalize_with_map(text)
        result.append(Paragraph(index, text, normalized, index_map))
    return tuple(result)


def read_txt_paragraphs(path: Path) -> tuple[Paragraph, ...]:
    return _paragraphs_from_lines(path.read_text(encoding="utf-8", errors="replace"))


def _question_variants(bank: QuestionBank) -> dict[str, tuple[str, ...]]:
    variants: dict[str, list[str]] = {question.question_id: [_normalize(question.text)] for question in bank.questions}
    # These are the source variants recorded by the题库审计.  They remain
    # variants and never get silently rewritten into the frozen question bank.
    variants["q01"].append(_normalize("你觉得可以侵占他人的空间吗？你能意识到侵占行为吗"))
    variants["q02"].append(_normalize("你如何得到想要的东西？如果必须努力才能得到想要的东西，你会怎么做？"))
    variants["q08"].append(_normalize("你在什么情况下会察觉别人的感受？举例说明，哪p些时候你会想改善他人的心情？"))
    variants["q16"].append(_normalize("人会发生很大的改变吗？你曾经发现过其他人的改变吗？是在一个人改变之后发现，还是会突然意识到件事会改变一个人？"))
    variants["q22"].append(_normalize("你如何衡量工作的质量？又如何衡量买到的品质量？你有注意过这些吗？"))
    return {key: tuple(dict.fromkeys(values)) for key, values in variants.items()}


def _find_hits(paragraphs: Sequence[Paragraph], variants: Mapping[str, Sequence[str]]) -> tuple[QuestionHit, ...]:
    hits: list[QuestionHit] = []
    for paragraph in paragraphs:
        for question_id, choices in variants.items():
            found: list[tuple[int, str, bool]] = []
            for variant_index, variant in enumerate(choices):
                start = paragraph.normalized.find(variant)
                if start >= 0:
                    found.append((start, variant, variant_index == 0))
            # Prefer the earliest/longest match.  The later duplicate q16-like
            # occurrence inside an answer is dealt with by sequence selection.
            if not found:
                continue
            start, variant, exact = min(found, key=lambda item: (item[0], -len(item[1]), not item[2]))
            end = start + len(variant)
            hits.append(QuestionHit(paragraph.index, question_id, start, end, variant, exact))
    return tuple(sorted(hits, key=lambda hit: (hit.paragraph_index, hit.start, hit.question_id)))


def _near_start(hit: QuestionHit) -> bool:
    # Numbering markers such as `1.`/`1、` and a small amount of layout noise
    # are allowed.  A question phrase deep inside an answer is not a marker.
    return hit.start <= 4


def _cut_after_normalized(paragraph: Paragraph, normalized_end: int) -> str:
    if normalized_end <= 0:
        return paragraph.text
    if normalized_end > len(paragraph.normalized_map):
        return ""
    raw_end = paragraph.normalized_map[normalized_end - 1] + 1
    return paragraph.text[raw_end:]


def _select_hits(paragraphs: Sequence[Paragraph], hits: Sequence[QuestionHit]) -> tuple[QuestionHit, ...]:
    """Select one near-start hit per qID, preserving document order.

    All-in-one paragraphs have many hits at distinct positions.  Normal forms
    have one hit per paragraph.  A later occurrence of an identical question
    phrase is treated as answer text and reported by the caller.
    """

    selected: list[QuestionHit] = []
    seen: set[str] = set()
    for hit in hits:
        if hit.question_id in seen:
            continue
        if not _near_start(hit):
            continue
        selected.append(hit)
        seen.add(hit.question_id)
    return tuple(selected)


def _extract_answers(paragraphs: Sequence[Paragraph], selected: Sequence[QuestionHit]) -> tuple[dict[str, str], tuple[str, ...]]:
    """Split question segments into answers while recording boundary risks."""

    if not selected:
        return {}, ("no_question_markers",)
    by_paragraph: dict[int, list[QuestionHit]] = defaultdict(list)
    for hit in selected:
        by_paragraph[hit.paragraph_index].append(hit)
    paragraph_positions = {paragraph.index: position for position, paragraph in enumerate(paragraphs)}
    answers: dict[str, list[str]] = defaultdict(list)
    flags: set[str] = set()
    for hit_index, hit in enumerate(selected):
        start_pos = paragraph_positions.get(hit.paragraph_index)
        if start_pos is None:
            flags.add("question_position_unresolved")
            continue
        # The next selected marker is the hard segment boundary.  For markers
        # in one paragraph, use its normalized start; otherwise include all
        # intervening paragraphs.
        next_hit = selected[hit_index + 1] if hit_index + 1 < len(selected) else None
        fragment = _cut_after_normalized(paragraphs[start_pos], hit.end)
        same_paragraph_next = next_hit is not None and next_hit.paragraph_index == hit.paragraph_index
        if same_paragraph_next:
            next_start = next_hit.start
            start_raw = paragraphs[start_pos].normalized_map[hit.end - 1] + 1 if hit.end else 0
            if next_start < len(paragraphs[start_pos].normalized_map):
                end_raw = paragraphs[start_pos].normalized_map[next_start]
                fragment = paragraphs[start_pos].text[start_raw:end_raw]
            else:
                fragment = ""
        parts = [fragment]
        end_pos = start_pos if same_paragraph_next else (paragraph_positions.get(next_hit.paragraph_index, len(paragraphs)) - 1 if next_hit else len(paragraphs) - 1)
        # When a question is a stand-alone paragraph, its answer is in later
        # paragraphs until the next question.  When the question and answer are
        # inline, the first fragment already contains the full answer.
        if not same_paragraph_next:
            for position in range(start_pos + 1, end_pos + 1):
                parts.append(paragraphs[position].text)
        answer = "\n\n".join(part.strip() for part in parts if part.strip()).strip()
        if not answer:
            flags.add("empty_answer_boundary")
        answers[hit.question_id].append(answer)
    merged: dict[str, str] = {}
    for question_id, values in answers.items():
        # Multiple selected occurrences should not normally happen, but retain
        # them as one answer with an explicit issue rather than dropping data.
        nonempty = [value for value in values if value]
        merged[question_id] = "\n\n".join(nonempty).strip()
        if len(values) > 1:
            flags.add("duplicate_question_marker")
    return merged, tuple(sorted(flags))


@dataclass(frozen=True, slots=True)
class ParsedQuestionnaire:
    """One respondent's questionnaire, parsed and split into per-question answers.

    ``question_count`` counts distinct questions with a genuinely non-empty
    answer (not merely a detected marker with nothing after it) -- the
    signal ``socionics_agent.web.imports`` classifies full/partial/
    unrecognized from (PRD ``09-26-questionnaire-import`` R3). ``issue_codes``
    is a small, generic subset of ``scripts/normalize_questionnaires.py``'s
    own per-source issue codes: only the ones that make sense without a
    respondent label, a source file path, or a quality-status classification,
    none of which exist for a live product import.
    """

    answers: dict[str, str]
    hits: tuple[QuestionHit, ...]
    flags: tuple[str, ...]
    issue_codes: tuple[str, ...]
    question_count: int


def parse_questionnaire(paragraphs: Sequence[Paragraph], bank: QuestionBank) -> ParsedQuestionnaire:
    """Detect question markers in ``paragraphs`` and split out each answer.

    Runs the same pipeline ``scripts/normalize_questionnaires.py``'s own
    ``_parse_source`` does (``_question_variants`` -> ``_find_hits`` ->
    ``_select_hits`` -> ``_extract_answers``), without any of that script's
    file/label/hash/grouping bookkeeping.
    """

    variants = _question_variants(bank)
    hits = _find_hits(paragraphs, variants)
    selected = _select_hits(paragraphs, hits)
    answers, flags = _extract_answers(paragraphs, selected)
    selected_ids = [hit.question_id for hit in selected]
    issue_codes: set[str] = set()
    if not paragraphs:
        issue_codes.add("empty_text")
    if set(selected_ids) != set(QUESTION_IDS):
        issue_codes.add("not_all_24_question_markers")
    if any(not answers.get(question_id) for question_id in selected_ids):
        issue_codes.add("missing_or_empty_answer")
    question_count = sum(1 for text in answers.values() if text.strip())
    return ParsedQuestionnaire(
        answers=answers,
        hits=selected,
        flags=flags,
        issue_codes=tuple(sorted(issue_codes)),
        question_count=question_count,
    )


def paragraphs_from_docx_bytes(data: bytes) -> tuple[Paragraph, ...]:
    """Same splitting rule as :func:`read_docx_paragraphs`, from in-memory bytes.

    Used by the web import step, which parses an uploaded file in memory and
    never writes the raw upload to disk.
    """

    return _docx_paragraphs_from_source(io.BytesIO(data))


def map_paragraph_text(paragraphs, transform) -> tuple[Paragraph, ...]:
    """Rebuild paragraphs with ``transform(text)`` applied, recomputing normalization maps."""

    rebuilt = []
    for paragraph in paragraphs:
        text = transform(paragraph.text)
        normalized, mapping = _normalize_with_map(text)
        rebuilt.append(Paragraph(paragraph.index, text, normalized, mapping))
    return tuple(rebuilt)


def paragraphs_from_text(text: str) -> tuple[Paragraph, ...]:
    """Same splitting rule as :func:`read_txt_paragraphs`, from an in-memory string."""

    return _paragraphs_from_lines(text)

