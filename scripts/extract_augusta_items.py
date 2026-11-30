"""Extract the 40 Augusta SCS questionnaire items from the cached HTML page.

Deterministic, no network. Parses ``data/question-banks/sources/augusta_scs_2016.html``
(written by ``fetch_augusta_source.py``) with the stdlib ``html.parser``, in
the same from-scratch-parsing style as ``scripts/normalize_questionnaires.py``,
and writes ``data/question-banks/sources/augusta_scs_2016.extracted.json``:
40 items, ``{section_letter, index, element, original_text_en}``.

The section order was confirmed by reading the fetched page once (2026-09-19):
eight sections, each five sub-items A-E, in this fixed order.
"""

from __future__ import annotations

import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import re

DEFAULT_HTML_PATH = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "question-banks"
    / "sources"
    / "augusta_scs_2016.html"
)
DEFAULT_OUTPUT_PATH = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "question-banks"
    / "sources"
    / "augusta_scs_2016.extracted.json"
)

# Confirmed once, by hand, against the fetched page (2026-09-19): the
# questionnaire lists sections in this order, each with sub-items A-E.
_SECTION_ELEMENT_ORDER: tuple[str, ...] = ("Te", "Fe", "Se", "Ne", "Ti", "Fi", "Si", "Ni")
_LETTERS: tuple[str, ...] = ("A", "B", "C", "D", "E")

_ITEM_RE = re.compile(
    r"(?P<elem>Te|Fe|Se|Ne|Ti|Fi|Si|Ni)-(?P<letter>[A-E])\.\s*(?P<body>.*?)"
    r"(?=(?:Te|Fe|Se|Ne|Ti|Fi|Si|Ni)-[A-E]\.|\Z)",
    re.S,
)
# Trailing example/clarification callouts (e.g. "E ▶ Examples...") and the
# next section's heading line leak into the regex's lazy tail match; cut them.
_TRAILING_NOISE_RE = re.compile(
    r"\n[A-Z]\s*▶.*\Z|\n\s*(?:Te|Fe|Se|Ne|Ti|Fi|Si|Ni)\s+Section\s*\Z",
    re.S,
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []

    def handle_data(self, data: str) -> None:
        self._chunks.append(data)

    @property
    def text(self) -> str:
        return "".join(self._chunks)


def _plain_text(html: str) -> str:
    start = html.find("entry-content")
    if start == -1:
        raise ValueError("augusta page is missing the entry-content section")
    end = html.find("Literature", start)
    if end == -1:
        end = len(html)
    parser = _TextExtractor()
    parser.feed(html[start:end])
    text = parser.text
    return re.sub(r"\n\s*\n+", "\n", text)


def _clean_body(raw: str) -> str:
    cleaned = _TRAILING_NOISE_RE.sub("", raw)
    return cleaned.strip()


def extract_items(html: str) -> list[dict[str, str]]:
    text = _plain_text(html)
    items: list[dict[str, str]] = []
    for match in _ITEM_RE.finditer(text):
        element = match.group("elem")
        letter = match.group("letter")
        body = _clean_body(match.group("body"))
        items.append(
            {
                "element": element,
                "section_letter": letter,
                "original_text_en": body,
            }
        )
    if len(items) != 40:
        raise ValueError(f"expected 40 Augusta items, extracted {len(items)}")
    expected_order = [element for element in _SECTION_ELEMENT_ORDER for _ in _LETTERS]
    actual_order = [item["element"] for item in items]
    if actual_order != expected_order:
        raise ValueError("extracted Augusta section order does not match the confirmed layout")
    for index, item in enumerate(items):
        item["index"] = index
        item["item_id"] = f"augusta_{item['element'].lower()}_{item['section_letter'].lower()}"
    return items


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, default=DEFAULT_HTML_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    args = parser.parse_args()
    html = args.html.read_text(encoding="utf-8")
    items = extract_items(html)
    payload = {"source_url": "https://augustaproject.wordpress.com/questionnaire/", "items": items}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"extracted {len(items)} items -> {args.output}")


if __name__ == "__main__":
    main()
