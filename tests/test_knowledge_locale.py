"""Language-selected theory corpus and MCP tools (English locale, D6)."""

from __future__ import annotations

import asyncio
import os
import re
import sys
import unittest

from socionics_agent import locale
from socionics_agent.knowledge import corpus, tools
from socionics_agent.knowledge.corpus import probe_item_markers
from socionics_agent.probe_bank import load_probe_bank
from socionics_agent.report.type_display import get_display, load_type_display

CJK = re.compile(r"[一-鿿　-〿＀-￯]")

# Chinese ids archived reports may cite; they must never change (measured before the refactor).
ZH_DOC_IDS = (
    "doc:information-theory/01-分层原则",
    "doc:information-theory/02-信息元素",
    "doc:information-theory/02-信息元素/Ti",
    "doc:information-theory/02-信息元素/Se",
    "doc:information-theory/03-1D–4D（当前不由-runtime-自动判定）",
    "doc:quadra-language/04-1.-功能与模型位置",
    "doc:quadra-language/17-信号卡：民主-/-贵族（runtime-内部信号）",
    "doc:quadra-language/29-v0.2-已冻结边界",
    "doc:type-display/01-Why-these-names-exist",
)
ZH_CORPUS_DIGEST = "1a39517095d627f2dd290800fcf957d2e3fe6a54deeafe22e14e7abc1ccbfe40"


def _has_cjk(value: object) -> bool:
    return bool(CJK.search(repr(value)))


class ZhIdsUnchangedTests(unittest.TestCase):
    def test_pinned_zh_doc_ids_and_digest(self) -> None:
        with locale.use("zh"):
            passages = corpus.get_corpus()
            ids = {p.id for p in passages}
            self.assertEqual(len(passages), 276)
            self.assertEqual(corpus.corpus_digest(passages), ZH_CORPUS_DIGEST)
        for pinned in ZH_DOC_IDS:
            self.assertIn(pinned, ids)


class EnCorpusTests(unittest.TestCase):
    def setUp(self) -> None:
        with locale.use("zh"):
            self.zh = corpus.get_corpus()
        with locale.use("en"):
            self.en = corpus.get_corpus()

    def test_en_ids_have_no_cjk_and_cover_same_ids_shape(self) -> None:
        for passage in self.en:
            self.assertFalse(CJK.search(passage.id), passage.id)
            self.assertFalse(CJK.search(passage.title), passage.id)
            self.assertFalse(CJK.search(passage.text), passage.id)
            self.assertIn(passage.source, corpus.ALLOWED_SOURCES)
        self.assertEqual(len(self.en), len(self.zh))

    def test_non_doc_ids_identical_and_doc_ordinals_aligned(self) -> None:
        def non_doc(ps):
            return [p.id for p in ps if not p.id.startswith("doc:")]

        self.assertEqual(non_doc(self.en), non_doc(self.zh))

        def doc_prefixes(ps):
            return [re.match(r"doc:[^/]+/\d\d-", p.id).group(0) for p in ps if p.id.startswith("doc:")]

        self.assertEqual(doc_prefixes(self.en), doc_prefixes(self.zh))

    def test_element_row_passage_ids_use_english_heading(self) -> None:
        ids = {p.id for p in self.en}
        self.assertIn("doc:information-theory/02-Information-Elements/Ti", ids)

    def test_cache_is_keyed_by_language(self) -> None:
        self.assertIsNot(self.en, self.zh)
        with locale.use("en"):
            self.assertIs(corpus.get_corpus(), self.en)


class EnToolsTests(unittest.TestCase):
    def test_all_tools_return_english_only(self) -> None:
        with locale.use("en"):
            results = [
                tools.search_theory("suggestive function"),
                tools.get_element("Ne"),
                tools.get_model_a_position("suggestive"),
                tools.get_type_profile("EIE"),
                tools.probe_intents(element="Ne", limit=10),
                tools.probe_intents(limit=10),
            ]
        for result in results:
            self.assertNotIn("error", result)
            self.assertFalse(_has_cjk(result), result)
        self.assertEqual(len(results[1]["passages"]), 2)  # rules + doc row

    def test_search_finds_relevant_english_passage(self) -> None:
        with locale.use("en"):
            hits = tools.search_theory("suggestive function", k=5)["passages"]
        self.assertTrue(any("suggestive" in h["text"].lower() for h in hits))

    def test_zh_tools_still_chinese(self) -> None:
        with locale.use("zh"):
            passages = tools.get_element("Ti")["passages"]
            self.assertEqual(len(passages), 2)
            self.assertTrue(_has_cjk(passages[1]))
            self.assertTrue(_has_cjk(tools.get_type_profile("EIE")))

    def test_model_a_position_names(self) -> None:
        with locale.use("en"):
            profile = tools.get_type_profile("EIE")["passages"][0]["text"]
        self.assertIn("leading: Fe", profile)
        self.assertIn("name: Inspiring–Foreseeing type", profile)


class ProbeMarkerAlignmentTests(unittest.TestCase):
    def test_every_zh_marker_has_en_marker_at_same_position(self) -> None:
        with locale.use("zh"):
            zh = {i["item_id"]: i["markers"] for i in tools.probe_intents(limit=10)["intents"]}
        # compare through the bank directly (probe_intents is limited)
        bank = load_probe_bank().items
        with locale.use("en"):
            en_markers = {item.item_id: probe_item_markers(item) for item in bank}
        for item in bank:
            with locale.use("zh"):
                zh_markers = probe_item_markers(item)
            self.assertEqual(len(zh_markers), len(en_markers[item.item_id]), item.item_id)
        self.assertTrue(zh)  # sanity: zh path still works


class TypeDisplayTests(unittest.TestCase):
    def test_names_by_language(self) -> None:
        with locale.use("zh"):
            self.assertEqual(get_display("EIE").name_zh, "感染洞察型")
        with locale.use("en"):
            display = get_display("EIE")
            self.assertFalse(CJK.search(display.name_zh + display.one_line_zh))
            self.assertEqual(display.to_dict()["name_zh"], display.name_zh)
            for code, entry in load_type_display().items():
                self.assertFalse(CJK.search(entry.name_zh + entry.one_line_zh), code)


class McpServerEnglishTests(unittest.TestCase):
    def test_server_subprocess_in_english(self) -> None:
        from mcp import Client, StdioServerParameters

        env = {**os.environ, "SOCIONICS_LANGUAGE": "en"}
        params = StdioServerParameters(command=sys.executable, args=["-m", "socionics_agent.knowledge.mcp_server"], env=env)

        async def run() -> str:
            async with Client(params) as client:
                result = await client.call_tool("get_element", {"element": "Ne"})
                return repr(result.content)

        text = asyncio.run(run())
        self.assertFalse(CJK.search(text), text)
        self.assertIn("Ne", text)


if __name__ == "__main__":
    unittest.main()
