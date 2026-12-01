"""English locale, web layer (``12-01-en-locale-web`` chunk 2).

The two string tables are compared by evaluating them with Node when it is
available (the frontend has no other JS test runner); the rest reads sources
as text, like ``tests.test_web_frontend``.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from socionics_agent import locale
from socionics_agent.report import builder, texts_en, texts_zh
from socionics_agent.web import texts

_STATIC = Path(__file__).resolve().parents[1] / "socionics_agent" / "web" / "static"
_CJK = re.compile("[一-鿿　-〿＀-￯]")
_NODE = shutil.which("node")

# Prints {language: {key.path: arity | "str" | "list:<len>"}} plus, for every
# function, its output when called with 1 and 2 for all arguments.
_NODE_SCRIPT = """
const lang = process.argv[2];
globalThis.window = { localStorage: { getItem: () => lang } };
globalThis.document = { documentElement: {} };
const { STRINGS } = await import(process.argv[1]);
const shape = {}, outputs = {};
function walk(value, path) {
  if (typeof value === "function") {
    shape[path] = "fn:" + value.length;
    for (const arg of [1, 2]) outputs[path + "@" + arg] = value(...Array(value.length).fill(arg));
  } else if (Array.isArray(value)) {
    shape[path] = "list:" + value.length;
    value.forEach((item, i) => walk(item, path + "[" + i + "]"));
  } else if (value && typeof value === "object") {
    for (const [k, v] of Object.entries(value)) walk(v, path ? path + "." + k : k);
  } else {
    shape[path] = typeof value;
    outputs[path] = value;
  }
}
walk(STRINGS, "");
console.log(JSON.stringify({ shape, outputs }));
"""


def _evaluate(language: str) -> dict:
    result = subprocess.run(
        [_NODE, "--input-type=module", "-e", _NODE_SCRIPT, (_STATIC / "strings.js").as_uri(), language],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


@unittest.skipUnless(_NODE, "node is not installed")
class StringTablesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.zh = _evaluate("zh")
        cls.en = _evaluate("en")

    def test_key_paths_and_shapes_match(self) -> None:
        self.assertEqual(self.zh["shape"], self.en["shape"])

    def test_english_table_has_no_cjk(self) -> None:
        offenders = {
            path: value
            for path, value in self.en["outputs"].items()
            if isinstance(value, str) and _CJK.search(value)
        }
        self.assertEqual(offenders, {})

    def test_english_source_file_has_no_cjk(self) -> None:
        source = (_STATIC / "strings.en.js").read_text(encoding="utf-8")
        self.assertIsNone(_CJK.search(source))

    def test_templates_return_strings_and_handle_plurals(self) -> None:
        self.assertEqual(self.en["outputs"]["history.turnCount@1"], "1 turn")
        self.assertEqual(self.en["outputs"]["history.turnCount@2"], "2 turns")
        self.assertEqual(self.en["outputs"]["report.panelShareSentence@2"], "Two judges voted 2")
        self.assertTrue(all(isinstance(v, str) for v in self.en["outputs"].values()))

    def test_resume_button_text_is_fixed(self) -> None:
        self.assertEqual(
            self.en["outputs"]["interview.resumeAfterSupport"],
            "I'm feeling better now — continue the interview",
        )

    def test_default_is_english(self) -> None:
        self.assertEqual(self.en["outputs"]["nav.logout"], "Log out")
        self.assertEqual(self.zh["outputs"]["nav.logout"], "退出登录")


class LanguageSelectionSourceTests(unittest.TestCase):
    def test_strings_js_reads_saved_language_with_english_default(self) -> None:
        source = (_STATIC / "strings.js").read_text(encoding="utf-8")
        self.assertIn('"socionics.language"', source)
        self.assertIn('LANGUAGE === "zh" ? ZH : EN', source)
        self.assertIn("document.documentElement.lang = LANGUAGE", source)
        self.assertIn("try {", source)

    def test_api_sends_language_header(self) -> None:
        source = (_STATIC / "api.js").read_text(encoding="utf-8")
        self.assertIn('"X-Socionics-Language"', source)
        self.assertIn("LANGUAGE", source)

    def test_index_html_has_no_cjk_and_defaults_to_english(self) -> None:
        html = (_STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIsNone(_CJK.search(html))
        self.assertIn('<html lang="en">', html)

    def test_import_file_picker_does_not_use_browser_button_text(self) -> None:
        source = (_STATIC / "pages" / "interview.js").read_text(encoding="utf-8")
        for name in ("strings.js", "strings.en.js"):
            table = (_STATIC / name).read_text(encoding="utf-8")
            self.assertIn("importFileButton:", table)
            self.assertIn("importFileNone:", table)
        self.assertIn("STRINGS.interview.importFileButton", source)
        self.assertIn("STRINGS.interview.importFileNone", source)
        self.assertIn("visually-hidden", source)

    def test_toggle_saves_choice_and_stashes_draft(self) -> None:
        source = (_STATIC / "components" / "language-toggle.js").read_text(encoding="utf-8")
        self.assertIn("LANGUAGE_STORAGE_KEY", source)
        self.assertIn("sessionStorage", source)
        self.assertIn("location.reload()", source)
        self.assertIn("takeStashedDraft", (_STATIC / "pages" / "interview.js").read_text(encoding="utf-8"))

    def test_page_modules_carry_no_hard_coded_chinese_wording(self) -> None:
        # Comments and the punctuation regexes are allowed; string literals are not.
        for name in ("app.js", "api.js", "pages/login.js", "pages/history.js", "pages/report.js", "components/thinking.js", "components/report.js"):
            for number, line in enumerate((_STATIC / name).read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("//")[0].strip()
                if line.lstrip().startswith(("*", "/*")) or "_RE =" in line or not _CJK.search(code):
                    continue
                self.fail(f"{name}:{number} has Chinese outside strings: {line.strip()}")


class BackendWordingTests(unittest.TestCase):
    def test_email_follows_language(self) -> None:
        with locale.use("zh"):
            self.assertEqual(texts.email_subject(), texts.EMAIL_SUBJECT)
            self.assertEqual(texts.email_body("123456"), texts.EMAIL_BODY_TEMPLATE.format(code="123456"))
        with locale.use("en"):
            self.assertEqual(texts.email_subject(), "Your verification code")
            body = texts.email_body("123456")
            self.assertIn("123456", body)
            self.assertIsNone(_CJK.search(body))

    def test_import_opening_notice_follows_language(self) -> None:
        with locale.use("zh"):
            self.assertEqual(texts.import_opening_notice(), texts.MSG_IMPORT_OPENING_NOTICE)
        with locale.use("en"):
            self.assertIsNone(_CJK.search(texts.import_opening_notice()))

    def test_report_card_texts_mirror_each_other(self) -> None:
        self.assertEqual(texts_en.__all__, texts_zh.__all__)
        for name in texts_en.__all__:
            if name != "sample_count_sentence":
                self.assertIsNone(_CJK.search(getattr(texts_en, name)), name)
        self.assertIsNone(_CJK.search(texts_en.sample_count_sentence(5, 4)))

    def test_builder_caveats_follow_language(self) -> None:
        self.assertIs(builder.texts_en, texts_en)
        for lang, module in (("zh", texts_zh), ("en", texts_en)):
            with locale.use(lang):
                card = _build_card()
            self.assertEqual(
                list(card.caveats_zh),
                [module.CAVEAT_NO_REASONS, module.CAVEAT_SELF_REPORT_BASIS, module.CAVEAT_RETEST_STABILITY],
            )


def _build_card():
    from socionics_agent.report.sampling import Verdict

    return builder.build(
        run_id="run_x",
        verdict=Verdict(kind="judged", type_code="LII", share=1.0),
        candidates=[],
        reasons=[],
        samples=[],
        document_digest="d",
        context_digest="c",
        model="m",
        contract="v1",
        runtime_final_report=None,
    )


if __name__ == "__main__":
    unittest.main()


_POLL_SCRIPT = """
globalThis.window = { localStorage: { getItem: () => "en" } };
globalThis.document = { documentElement: {} };
const { createPollLoop } = await import(process.argv[1]);
const settle = process.argv[2];
let release;
const calls = [];
const loop = createPollLoop({
  task: () => new Promise((resolve, reject) => { release = settle === "reject" ? reject : resolve; }),
  onResult: (r) => calls.push("result"),
  onError: (e) => calls.push("error"),
});
loop.stop();
release(settle === "reject" ? new Error("late") : "late");
await new Promise((r) => setTimeout(r, 50));
console.log(JSON.stringify(calls));
"""


@unittest.skipUnless(_NODE, "node is not installed")
class PollLoopStopTests(unittest.TestCase):
    def _run(self, settle: str) -> list:
        result = subprocess.run(
            [_NODE, "--input-type=module", "-e", _POLL_SCRIPT, (_STATIC / "api.js").as_uri(), settle],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(result.stdout)

    def test_stopped_loop_ignores_a_task_that_resolves_late(self) -> None:
        self.assertEqual(self._run("resolve"), [])

    def test_stopped_loop_ignores_a_task_that_rejects_late(self) -> None:
        self.assertEqual(self._run("reject"), [])
