"""Static frontend coverage (``.trellis/tasks/09-26-web-frontend/prd.md``).

AC1: the three client-side routes serve the same shell, and every local
asset reference in the served HTML/CSS/JS resolves to a real file under
``socionics_agent/web/static/`` with nothing pointing at an external host.
Also covers two narrower, easy-to-regress contracts read directly off the
source rather than through the app: ``strings.js`` has a fixed Chinese
message for every ``error_code`` the backend can raise, and ``api.js`` sets
the CSRF header every unsafe request needs (``web/security.py``).

Manual-only per the task's own dispatch notes (a real browser, not this
suite): AC2-AC4, AC6 (visual layout/keyboard behaviour at 375px/1280px) and
AC5 (thinking-panel visibility modes, already covered server-side by
``tests.test_web_trace``).
"""

from __future__ import annotations

from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from socionics_agent.web import create_app
from socionics_agent.web.settings import WebSettings

_REPO_ROOT = Path(__file__).resolve().parents[1]
_STATIC_DIR = _REPO_ROOT / "socionics_agent" / "web" / "static"
_WEB_PACKAGE_DIR = _REPO_ROOT / "socionics_agent" / "web"
_REPORT_PACKAGE_DIR = _REPO_ROOT / "socionics_agent" / "report"

_ROUTES = ("/", "/interview", "/history", "/report/run_20261130_0123456789ab")

_SCRIPT_SRC_RE = re.compile(r'<script[^>]*\ssrc="([^"]+)"')
_LINK_HREF_RE = re.compile(r'<link[^>]*\shref="([^"]+)"')
_CSS_URL_RE = re.compile(r"url\(([^)]+)\)")
_IMPORT_FROM_RE = re.compile(r'''from\s+["']([^"']+)["']''')


def _settings(root: Path) -> WebSettings:
    web_dir = root / "web"
    return WebSettings(host="127.0.0.1", port=8000, web_dir=web_dir, db_path=web_dir / "app.sqlite3")


def _assert_local_static_reference(case: unittest.TestCase, ref: str) -> None:
    case.assertFalse(ref.startswith("http://"), ref)
    case.assertFalse(ref.startswith("https://"), ref)
    case.assertFalse(ref.startswith("//"), ref)
    case.assertTrue(ref.startswith("/static/"), f"expected a /static/... reference, got {ref!r}")
    resolved = _STATIC_DIR / ref[len("/static/") :]
    case.assertTrue(resolved.is_file(), f"{ref} does not resolve to a file under static/")


class PanelAndConsentStringsTests(unittest.TestCase):
    def _read(self, relative: str) -> str:
        return (_STATIC_DIR / relative).read_text(encoding="utf-8")

    def test_report_panel_strings_exist_and_are_used_by_the_card(self):
        strings = self._read("strings.js")
        report_js = self._read("components/report.js")
        names = re.findall(r"STRINGS\.report\.(panel\w+)", report_js)
        self.assertTrue(names)
        for name in set(names):
            self.assertIn(f"{name}:", strings)
        for vendor in ("gpt", "claude", "gemini"):
            self.assertIn(f"{vendor}:", strings)
        self.assertIn('"single_model_vote"', report_js)

    def test_consent_notice_and_version_match_server_default(self):
        from socionics_agent import config

        strings = self._read("strings.js")
        self.assertIn(f'CONSENT_VERSION = "{config.DEFAULT_CONSENT_VERSION}"', strings)
        self.assertIn("你的回答会发送给多家模型服务商（如 DeepSeek、阿里通义千问、智谱 GLM，经硅基流动平台中转）进行分析。", strings)
        for name in ("DeepSeek", "通义千问"):
            self.assertIn(name, strings)
        self.assertIn("consentProviderNotice", self._read("pages/login.js"))


class StaticRoutesTests(unittest.TestCase):
    """AC1: the three entry routes serve the same HTML shell."""

    def test_each_route_serves_the_html_shell(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))
            client = TestClient(app, raise_server_exceptions=False)
            for route in _ROUTES:
                response = client.get(route)
                self.assertEqual(response.status_code, 200, route)
                self.assertIn("text/html", response.headers["content-type"], route)
                self.assertIn('id="app"', response.text, route)


class StaticAssetReferencesTests(unittest.TestCase):
    """AC1: every ``<script>``/``<link>``/``url(...)`` reference resolves to
    a real file under ``static/``, and every JS module import resolves too."""

    def test_index_html_script_and_link_references_resolve_locally(self):
        text = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
        script_refs = _SCRIPT_SRC_RE.findall(text)
        link_refs = _LINK_HREF_RE.findall(text)
        self.assertTrue(script_refs, "expected index.html to load app.js")
        self.assertTrue(link_refs, "expected index.html to load styles.css")
        for ref in (*script_refs, *link_refs):
            _assert_local_static_reference(self, ref)

    def test_styles_css_has_no_external_url_references(self):
        text = (_STATIC_DIR / "styles.css").read_text(encoding="utf-8")
        for raw_ref in _CSS_URL_RE.findall(text):
            _assert_local_static_reference(self, raw_ref.strip("'\" "))

    def test_every_js_module_import_resolves_to_an_existing_local_file(self):
        js_files = list(_STATIC_DIR.rglob("*.js"))
        self.assertTrue(js_files, "expected at least one JS module under static/")
        for js_file in js_files:
            text = js_file.read_text(encoding="utf-8")
            for ref in _IMPORT_FROM_RE.findall(text):
                self.assertFalse(ref.startswith("http"), f"{js_file.name}: external import {ref!r}")
                resolved = (js_file.parent / ref).resolve()
                self.assertTrue(
                    resolved.is_file(), f"{js_file.relative_to(_STATIC_DIR)}: missing import {ref!r} -> {resolved}"
                )


class ErrorMessageCoverageTests(unittest.TestCase):
    """``strings.js`` has a fixed Chinese message for every ``error_code``
    string the backend can raise. Codes are extracted with two patterns
    covering how every call site spells it: a ``WebError("<code>", ...,
    (texts.)?MSG_...)``/``error_response("<code>", ..., (texts.)?MSG_...)``
    literal-plus-constant argument pair, and the inline-Chinese-string form
    ``app.py``'s own two catch-all exception handlers use directly (no
    ``texts.MSG_*`` constant involved for those two)."""

    _CODE_PATTERNS = (
        re.compile(r'"([a-z_]+)"\s*,\s*(?:texts\.)?MSG_'),
        re.compile(r'"([a-z_]+)"\s*,\s*"[^"]*"\s*,\s*status_code='),
    )

    def _grep_error_codes(self) -> set[str]:
        codes: set[str] = set()
        for directory in (_WEB_PACKAGE_DIR, _REPORT_PACKAGE_DIR):
            for path in directory.glob("*.py"):
                text = path.read_text(encoding="utf-8")
                for pattern in self._CODE_PATTERNS:
                    codes.update(pattern.findall(text))
        return codes

    def test_every_backend_error_code_has_a_strings_js_entry(self):
        codes = self._grep_error_codes()
        # Sanity check on the extraction itself: catches a silent regression
        # (e.g. a refactor away from the ``MSG_`` naming convention) that
        # would otherwise make this test vacuously pass with zero codes.
        self.assertGreaterEqual(len(codes), 20, codes)

        strings_js = (_STATIC_DIR / "strings.js").read_text(encoding="utf-8")
        missing = sorted(code for code in codes if f'"{code}"' not in strings_js)
        self.assertEqual(missing, [], f"strings.js is missing an entry for: {missing}")


class DemoFlowFrontendTests(unittest.TestCase):
    """Source-level pins for the finish and support-resume controls."""

    def _interview_js(self) -> str:
        return (_STATIC_DIR / "pages" / "interview.js").read_text(encoding="utf-8")

    def test_enter_handler_ignores_ime_composition(self) -> None:
        js = self._interview_js()
        start = js.index('textarea.addEventListener("keydown"')
        handler = js[start : js.index("finishButton.addEventListener", start)]
        self.assertIn("event.isComposing", handler)
        self.assertIn("229", handler)
        self.assertIn('textarea.addEventListener("compositionstart"', js)
        self.assertIn('textarea.addEventListener("compositionend"', js)

    def test_finish_button_stays_disabled_after_a_successful_post(self):
        source = self._interview_js()
        body = source[source.index('finishButton.addEventListener("click"'):source.index("resumeButton.addEventListener")]
        self.assertIn("finishRequested = true", body)
        # Re-enabled (finishRequested reset) only inside the catch, never in finally.
        catch_part = body[body.index("catch (error)"):body.index("finally")]
        self.assertIn("finishRequested = false", catch_part)
        finally_part = body[body.index("finally"):]
        self.assertNotIn("finishRequested = false", finally_part)
        self.assertNotIn("finishButton.disabled = false", body)

    def test_continue_button_is_gated_on_paused_for_support_and_sends_the_continue_command(self):
        source = self._interview_js()
        self.assertIn('resumeBar.hidden = !(runStatus === "active" && runtimeStatus === "paused_for_support")', source)
        body = source[source.index("resumeButton.addEventListener"):]
        self.assertIn('text: ":continue"', body)
        strings = (_STATIC_DIR / "strings.js").read_text(encoding="utf-8")
        self.assertIn("我现在好些了，继续访谈", strings)
        self.assertIn("STRINGS.interview.resumeAfterSupport", source)
        self.assertIn('"support_pause_active"', strings)


class HiddenToggleCssTests(unittest.TestCase):
    def test_support_resume_display_rule_is_overridden_when_hidden(self):
        css = (_STATIC_DIR / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".support-resume {", css)
        self.assertIn(".support-resume[hidden]", css)
        override = css[css.index(".support-resume[hidden]"):]
        self.assertIn("display: none", override.split("}")[0])


def _static(relative: str) -> str:
    return (_STATIC_DIR / relative).read_text(encoding="utf-8")


class RedesignStyleTests(unittest.TestCase):
    """11-30 redesign: plain grey tokens, system fonts, no colour, reduced motion."""

    def test_palette_is_the_chosen_plain_grey_in_both_schemes(self):
        css = _static("styles.css")
        for token in ("#f2f2f0", "#f9f9f8", "#1f1f22", "#6e6e6a", "#dededa", "#2a2a2e", "#e6e6e3",
                      "#18191b", "#202124", "#e8e8e6", "#a0a09b", "#333437", "#d8d8d4", "#2c2c2e"):
            self.assertIn(token, css.lower(), token)

    def test_no_colour_values_other_than_greys_and_no_special_fonts(self):
        css = _static("styles.css")
        for hex_value in re.findall(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", css):
            full = hex_value if len(hex_value) == 6 else "".join(ch * 2 for ch in hex_value)
            red, green, blue = (int(full[i:i + 2], 16) for i in (0, 2, 4))
            self.assertLessEqual(max(red, green, blue) - min(red, green, blue), 6, f"coloured value #{hex_value}")
        self.assertNotRegex(css, r"(?i)kai|楷|monospace|ui-mono|menlo|consolas|courier")
        self.assertIn("PingFang SC", css)

    def test_reduced_motion_and_focus_and_hidden_rules(self):
        css = _static("styles.css")
        self.assertIn("prefers-reduced-motion: reduce", css)
        self.assertIn(":focus-visible", css)
        for selector in (".chat-busy[hidden]", ".notebook__latest[hidden]", ".composer[hidden]"):
            self.assertIn(selector, css)

    def test_closed_drawer_handle_reserves_space_above_it_on_phones(self):
        css = _static("styles.css")
        phone = css[css.index("@media (max-width: 767px)"):css.index("@media (min-width: 768px)")]
        self.assertIn("--soc-handle-height", css)
        layout = phone[phone.index(".interview-layout {"):].split("}")[0]
        self.assertIn("var(--soc-handle-height) + env(safe-area-inset-bottom)", layout)
        composer = phone[phone.index(".composer {"):].split("}")[0]
        self.assertIn("var(--soc-handle-height)", composer)
        self.assertIn("env(safe-area-inset-bottom)", composer)

    def test_drawer_rules_exist_below_768px(self):
        css = _static("styles.css")
        self.assertIn("@media (max-width: 767px)", css)
        self.assertIn(".thinking-drawer.is-open .notebook", css)


class AgentNotebookTests(unittest.TestCase):
    """Four notebook sections, fed from the trace's `internals`/`summary`."""

    def test_four_sections_have_chinese_titles_and_english_terms(self):
        strings = _static("strings.js")
        for zh, en in (("感知", "Perceive"), ("推理", "Reason"), ("行动", "Act"), ("学习", "Learn")):
            self.assertIn(f'zh: "{zh}"', strings)
            self.assertIn(f'en: "{en}"', strings)
        thinking = _static("components/thinking.js")
        for lane in ("perceive", "reason", "act", "learn"):
            self.assertIn(f'laneElement("{lane}")', thinking)

    def test_sections_read_the_documented_trace_fields(self):
        thinking = _static("components/thinking.js")
        for field in ("internals.guardrail", "guardrail.judge", "route_kind", "pii_counts", "accepted_facts",
                      "withdrawn_facts", "new_observations", "planner_decision", "internals.gate",
                      "response_kind", "route_examples", "summary.provider_calls"):
            self.assertIn(field, thinking, field)

    def test_technical_details_are_collapsed_and_hold_the_timings_table(self):
        thinking = _static("components/thinking.js")
        body = thinking[thinking.index("const tech = "):]
        self.assertIn('el("details", "notebook__tech")', body)
        self.assertNotIn("tech.open", thinking)
        self.assertIn("renderThinkingBody(traceTurn)", body)

    def test_every_notebook_string_used_exists(self):
        strings = _static("strings.js")
        thinking = _static("components/thinking.js")
        for name in set(re.findall(r"\bNB\.(\w+)", thinking)):
            self.assertIn(f"{name}:", strings, name)

    def test_internals_are_not_shown_without_the_server_sending_them(self):
        thinking = _static("components/thinking.js")
        self.assertIn("if (!internals)", thinking)
        self.assertIn("noInternals", thinking)

    def test_route_kind_labels_cover_every_route_kind(self):
        from typing import get_args

        from socionics_agent.interview.conversation import RouteKind

        strings = _static("strings.js")
        block = strings[strings.index("routeKinds:"):strings.index("piiLabel")]
        for kind in get_args(RouteKind):
            self.assertIn(f"{kind}:", block, kind)

    def test_message_trace_button_switches_the_notebook_instead_of_expanding(self):
        source = _static("pages/interview.js")
        self.assertIn("selectedTraceSeq = traceTurn.seq", source)
        self.assertNotIn("renderThinkingDisclosure", source)
        self.assertIn("notebookLatest", source)
        self.assertIn("notebook.turn(traceTurn.seq)", source)
        self.assertIn("setDrawerOpen", source)


class CareCardTests(unittest.TestCase):
    def test_care_card_only_when_paused_and_numbers_come_from_the_reply_text(self):
        source = _static("pages/interview.js")
        self.assertIn('runStatus === "active" && runtimeStatus === "paused_for_support"', source)
        self.assertIn("renderCareCard(turn)", source)
        self.assertIn("careCard.appendChild(resumeBar)", source)
        self.assertIn("`tel:${digits}`", source)
        # The numbers appear only inside the recognising pattern, never as content.
        outside = source.replace(source[source.index("const HELPLINE_NUMBER_RE"):].split("\n", 1)[0], "")
        for number in ("1767", "12356", "995", "9151"):
            self.assertNotIn(number, outside, number)

    def test_paused_composer_placeholder_and_disabled_send(self):
        source = _static("pages/interview.js")
        self.assertIn("composerPausedPlaceholder", source)
        self.assertIn("const disabled = Boolean(draft) || runStatus !== \"active\" || paused", source)
        self.assertIn("访谈已暂停，准备好后点上面的按钮继续", _static("strings.js"))

    def test_care_card_splits_clauses_and_emphasises_inline_numbers(self):
        source = _static("pages/interview.js")
        self.assertIn("[^；。\\n]+[；。]?", source)
        self.assertIn("care-card__clause", source)
        self.assertNotIn("care-card__lines", source)
        css = _static("styles.css")
        block = css[css.index(".care-card__inline {"):].split("}")[0]
        self.assertIn("font-size: 18px", block)
        self.assertIn("font-weight: 600", block)
        self.assertIn(".care-card__inline:hover", css)


class InterviewLayoutTests(unittest.TestCase):
    def test_desktop_layout_is_app_height_with_independent_scrolling(self):
        css = _static("styles.css")
        desktop = css[css.index("@media (min-width: 1024px)"):css.index("@media (prefers-reduced-motion")]
        self.assertIn("height: calc(100dvh - var(--soc-header-height)", desktop)
        messages = desktop[desktop.index(".chat-messages {"):].split("}")[0]
        self.assertIn("overflow-y: auto", messages)
        composer = desktop[desktop.index(".composer {"):].split("}")[0]
        self.assertIn("position: static", composer)
        notebook = desktop[desktop.index(".thinking-drawer .notebook {"):].split("}")[0]
        self.assertIn("overflow-y: auto", notebook)

    def test_chat_follows_newest_message_unless_scrolled_up(self):
        source = _static("pages/interview.js")
        self.assertIn("stickToBottom", source)
        self.assertIn("messageList.scrollTop = messageList.scrollHeight", source)
        self.assertIn('messageList.addEventListener("scroll"', source)

    def test_busy_line_is_one_fixed_string_without_a_timer(self):
        source = _static("pages/interview.js")
        strings = _static("strings.js")
        self.assertIn('busy: "正在处理你的回答…"', strings)
        self.assertNotIn("busyStages", strings + source)
        self.assertNotIn("setInterval", source)
        self.assertNotIn("正在核对事实", strings)

    def test_reason_lane_says_no_content_analysis_for_blocked_turns(self):
        thinking = _static("components/thinking.js")
        self.assertIn('guardAction === "block" || guardAction === "pause"', thinking)
        self.assertIn("本轮不做内容分析", _static("strings.js"))

    def test_example_kind_labels_are_full_words_for_every_route_kind(self):
        from typing import get_args

        from socionics_agent.interview.conversation import RouteKind

        strings = _static("strings.js")
        block = strings[strings.index("exampleKinds:"):strings.index("examplesNone")]
        for kind in get_args(RouteKind):
            self.assertIn(f"{kind}:", block, kind)
        self.assertIn("讲述事件", block)
        self.assertNotIn("讲事", block)


class ReportCardRedesignTests(unittest.TestCase):
    def test_candidates_drop_zero_rows_and_single_path_uses_counts(self):
        source = _static("components/report.js")
        body = source[source.index("export function candidateRows"):source.index("export function panelGridRows")]
        self.assertIn("candidate.share > 0", body)
        self.assertIn("row.count > 0", body)
        self.assertIn("candidateCount(row.count, total)", body)
        self.assertNotIn("100%", body)

    def test_discussion_grid_models_rows_rounds_changes_and_abstentions(self):
        source = _static("components/report.js")
        body = source[source.index("export function panelGridRows"):source.index("function becauseLabel")]
        for token in ('"absent"', '"ended"', '"position"', "panel.changes", "round.round"):
            self.assertIn(token, body)
        strings = _static("strings.js")
        self.assertIn("未给出有效意见", strings)

    def test_header_shows_code_name_verdict_and_agreement(self):
        source = _static("components/report.js")
        head = source[source.index("function renderHead"):source.index("function renderGridCell")]
        for token in ("report-card__code", "name_zh", "panelShareSentence", "singleShareSentence", "verdictLabel"):
            self.assertIn(token, head)
        self.assertIn("次独立判定中", _static("strings.js"))

    def test_quotes_are_rendered_without_internal_segment_ids(self):
        source = _static("components/report.js")
        self.assertNotIn("segment_ref", source.replace("// segment_ref", ""))

    def test_changed_cells_use_an_arrow_and_a_vendor_name_label_never_a_raw_id(self):
        source = _static("components/report.js")
        self.assertIn("panel-grid__arrow", source)
        self.assertIn("gridBecauseReason(vendorName(panel", source)
        self.assertIn("gridBecauseQuote", source)
        self.assertNotIn("gridReasonBecause", source)
        self.assertIn("panel-grid__arrow::after", _static("styles.css"))

    def test_early_stop_note_is_one_cell_spanning_all_rows(self):
        source = _static("components/report.js")
        self.assertIn("`2 / span ${rows.length}`", source)
        self.assertEqual(source.count("STRINGS.report.gridEnded"), 1)

    def test_header_reads_short_verdict_then_agreement(self):
        source = _static("components/report.js")
        self.assertIn("verdictShort[verdict.kind]", source)
        strings = _static("strings.js")
        self.assertIn('judged: "判定"', strings)
        self.assertIn('leaning: "倾向"', strings)

    def test_dedupe_quotes_is_a_pure_containment_rule_used_by_evidence(self):
        source = _static("components/report.js")
        body = source[source.index("export function dedupeQuotes"):source.index("function section(")]
        self.assertIn("other.includes(norm)", body)
        self.assertIn("[\\s。，！？.,!?；;、…]+$", source)
        self.assertIn("dedupeQuotes(reason.quotes)", source)

    def test_scribe_passages_show_titles_with_raw_ids_only_in_tooltips(self):
        source = _static("components/report.js")
        self.assertIn("span.title = passage.id", source)
        self.assertIn("el(\"span\", null, passage.title)", source)
        self.assertNotIn("scribePassageLabel", source + _static("strings.js"))

    def test_phones_get_a_compact_chain_instead_of_the_grid(self):
        source = _static("components/report.js")
        self.assertIn('" → "', source)
        css = _static("styles.css")
        mobile = css[css.index("@media (max-width: 599px)"):].split("\n}\n")[0]
        self.assertIn(".panel-grid {\n    display: none", mobile)
        self.assertIn(".panel-chain {\n    display: grid", mobile)

    def test_report_sections_have_a_fallback_note_for_single_model_cards(self):
        source = _static("components/report.js")
        self.assertIn("panelFallbackNote", source)
        self.assertIn("isPanelCard(report)) card.appendChild(renderPanelGrid(report))", source)


class ApiCsrfHeaderTests(unittest.TestCase):
    """design.md §2 / web-service.md "CSRF": every unsafe request must carry
    ``X-Requested-With: soc-web`` or the backend answers 403
    ``csrf_header_missing`` (web/security.py:csrf_violation)."""

    def test_draft_echo_survives_server_side_redaction(self):
        source = (_STATIC_DIR / "pages" / "interview.js").read_text(encoding="utf-8")
        body = source[source.index("function isDraftEchoed"):source.index("function submitDraft")]
        self.assertIn("pendingDraft.seq !== null", body)
        self.assertIn("redacts PII", body)

    def test_api_js_sets_the_csrf_header_on_unsafe_requests(self):
        text = (_STATIC_DIR / "api.js").read_text(encoding="utf-8")
        self.assertIn("X-Requested-With", text)
        self.assertIn("soc-web", text)


if __name__ == "__main__":
    unittest.main()


class CacheControlTests(unittest.TestCase):
    """The shell and every static asset must revalidate on each load (walkthrough finding)."""

    def test_shell_and_static_assets_send_no_cache(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from fastapi.testclient import TestClient

        from socionics_agent.web import create_app
        from socionics_agent.web.settings import WebSettings

        with TemporaryDirectory() as root:
            web_dir = Path(root) / "web"
            app = create_app(WebSettings(host="127.0.0.1", port=8000, web_dir=web_dir, db_path=web_dir / "app.sqlite3"))
            client = TestClient(app)
            for path in ("/", "/interview", "/history", "/report/run_20261130_0123456789ab", "/static/app.js", "/static/styles.css"):
                response = client.get(path)
                self.assertEqual(response.status_code, 200, path)
                self.assertEqual(response.headers.get("cache-control"), "no-cache", path)
            self.assertIsNone(client.get("/api/health").headers.get("cache-control"))



class AnalystNotebookAndReviewTests(unittest.TestCase):
    """Free-conversation notebook rows and the end-of-interview review UI."""

    def test_reason_and_act_lanes_read_the_analyst_and_interviewer_fields(self):
        thinking = _static("components/thinking.js")
        for field in ("analyst.unresolved", "analyst.learn", "kind_of_experience", "anchor_quote", "analyst.status",
                      "analyst.tool_calls", "interviewer.reply_kind", "interviewer.used_intent", "enough_to_type"):
            self.assertIn(field, thinking, field)

    def test_leaning_only_appears_inside_technical_details(self):
        thinking = _static("components/thinking.js")
        self.assertIn("appendLeaningBlock(container, internals.analyst)", thinking)
        lane_source = thinking[thinking.index("function analystRows"):thinking.index("function reasonLane")]
        self.assertNotIn("leaning", lane_source)

    def test_reply_kinds_cover_the_interviewer_kinds(self):
        strings = _static("strings.js")
        block = strings[strings.index("replyKinds:"):strings.index("intentUsed")]
        for kind, label in (("follow_up", "接着问"), ("new_story", "请你讲一件新事"), ("acknowledge", "回应"),
                            ("wrap_up_offer", "提议结束"), ("review", "复核")):
            self.assertIn(f'{kind}: "{label}"', block)

    def test_review_strings_exist(self):
        strings = _static("strings.js")
        for text in ("我记下的几件事", "删掉", "确认，生成报告", "哪里不对，直接告诉我"):
            self.assertIn(text, strings)

    def test_review_card_is_gated_on_status_and_sends_the_commands(self):
        source = _static("pages/interview.js")
        self.assertIn('runtimeStatus === "awaiting_final_review" && Array.isArray(reviewItems)', source)
        self.assertIn("`:review_remove ${item.item_id}`", source)
        self.assertIn('postCommand(":review_confirm")', source)
        self.assertIn("client_turn_id: cryptoRandomId()", source)
        self.assertIn("review.composerPlaceholder", source)

    def test_review_card_restates_hidden(self):
        css = _static("styles.css")
        self.assertIn(".review-card[hidden]", css)
        self.assertRegex(css, r"\.review-item\.is-removed \{[^}]*line-through")


class ReportPathFrontendTests(unittest.TestCase):
    """11-30-report-path: report route, auto-navigation, history links."""

    def test_app_routes_report_path_and_survives_login_redirect(self):
        source = _static("app.js")
        self.assertIn("const REPORT_ROUTE", source)
        self.assertIn("renderReportPage(APP_ROOT, { requireLogin: pageRequireLogin, runId })", source)
        self.assertIn("isKnownRoute(intendedPath)", source)
        self.assertIn("requireLogin: pageRequireLogin,", source)
        self.assertIn("navigate: pageNavigate,", source)

    def test_app_scopes_page_callbacks_to_the_page_lifetime(self):
        source = _static("app.js")
        self.assertIn("pageGeneration += 1;", source)
        self.assertIn("if (generation === pageGeneration) requireLogin(...args);", source)
        self.assertIn("if (generation === pageGeneration) navigate(...args);", source)
        # Pages never receive the module-level functions directly.
        self.assertNotIn("{ requireLogin, navigate }", source)
        self.assertNotIn("{ requireLogin })", source)
        self.assertNotIn("{ requireLogin, runId }", source)

    def test_interview_navigates_to_report_on_completed_and_has_no_history_banner(self):
        source = _static("pages/interview.js")
        self.assertIn("navigate(`/report/${runId}`, { replace: true })", source)
        self.assertIn('if (runStatus === "completed")', source)
        self.assertNotIn("completedLink", source)
        self.assertIn("findLastReport", source)
        self.assertIn("lastReportReady", source)

    def test_history_links_to_report_page_without_inline_cards(self):
        source = _static("pages/history.js")
        self.assertIn("`/report/${run.run_id}`", source)
        self.assertNotIn("renderReportCard", source)
        self.assertNotIn("createPollLoop", source)
        self.assertNotIn("<details", source)

    def test_report_page_loading_view_and_footer(self):
        source = _static("pages/report.js")
        self.assertIn("renderReportCard(data)", source)
        self.assertIn("/api/runs/${runId}/report", source)
        self.assertIn('"/interview", STRINGS.reportPage.again', source)
        self.assertIn('"/history", STRINGS.reportPage.history', source)
        strings = _static("strings.js")
        for text in ("大约需要 1～2 分钟，可以先离开，稍后在历史记录里查看。", "整理访谈材料", "再测一次", "上次的报告已生成"):
            self.assertIn(text, strings)
        for key in ("document", "panel", "scribe"):
            self.assertIn(f'key: "{key}"', strings)
