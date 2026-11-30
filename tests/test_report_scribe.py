"""Report scribe: MCP tool loop, citation validation, runner integration (11-27-report-scribe)."""

from __future__ import annotations

import json
import re
import unittest
from types import SimpleNamespace

from socionics_agent.report.document_typer import DeterministicDocumentTyper
from socionics_agent.report.panel.fake import FakePanelist
from socionics_agent.report.reasons import Quote, Reason
from socionics_agent.report.sampling import Verdict
from socionics_agent.report.scribe import FakeScribe, LiveScribe, ScribeResult, build_scribe_input
from socionics_agent.report.scribe import loop as scribe_loop
from socionics_agent.report.scribe import result as scribe_result
from socionics_agent.report.scribe.fake import ScriptedCompletions, text_response, tool_call_response
from socionics_agent.report.scribe.schema import SUBMIT_TOOL_NAME
from tests.test_questionnaire_parse import questionnaire_text
from tests.test_web_reports import (
    _CSRF, _ReportsTestCase, _finish_and_wait_completed, _run_directory, _valid_response, _wait_until,
)
from tests.test_web_reports_panel import _two_one_panel

needs_mcp = unittest.skipUnless(scribe_loop.mcp_available(), "mcp not installed")

REASONS = (Reason("先写计划再行动", (Quote("我先把计划写下来", None),)),)
INPUT = build_scribe_input(Verdict(kind="judged", type_code="ILE", share=0.6), REASONS)


class ScriptedModel:
    """Completions double returning a fixed list of responses (or callables of the request)."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.requests = []

    def create(self, **request):
        self.requests.append({"tools": request["tools"], "messages": list(request["messages"])})
        entry = self._responses[len(self.requests) - 1]
        return entry(request) if callable(entry) else entry


def _submit(ids, *, summary="", refs=()):
    return tool_call_response((SUBMIT_TOOL_NAME, {
        "theory_basis": [{"claim_zh": "理论论断", "passage_ids": ids}], "discussion_summary_zh": summary,
        **({"checked_claims": [{"ref": r, "status": "consistent", "passage_ids": ids, "note_zh": "一致"} for r in refs]} if refs else {}),
    }))


class InputTests(unittest.TestCase):
    def test_input_has_no_vendor_and_only_verified_quotes(self):
        text = json.dumps(INPUT, ensure_ascii=False)
        self.assertTrue(INPUT["verdict"]["name_zh"])
        self.assertEqual(INPUT["reasons"][0]["quotes"], ["我先把计划写下来"])
        for vendor in ("gpt", "claude", "gemini"):
            self.assertNotIn(vendor, text.lower())
        self.assertEqual(INPUT["changes"], [])


@needs_mcp
class LoopTests(unittest.TestCase):
    def test_fake_scribe_against_real_server(self):
        scribe = FakeScribe()
        result = scribe.run(INPUT)
        self.assertEqual(result.status, "ok", result.reason)
        self.assertEqual([c["name"] for c in result.tool_calls], ["get_type_profile", "search_theory"])
        self.assertEqual(result.tool_calls[0]["passage_ids"], ["type:ILE"])
        seen = {i for c in result.tool_calls for i in c["passage_ids"]}
        for item in result.output["theory_basis"]:
            self.assertTrue(set(item["passage_ids"]) <= seen)
        block = result.card_block()
        self.assertEqual(block["theory_basis"][0]["passages"][0]["id"], "type:ILE")
        self.assertTrue(block["theory_basis"][0]["passages"][0]["title"])
        # Tools as the model sees them: four MCP tools plus the local submit tool.
        tools = scribe.completions.requests[0]["tools"]
        self.assertEqual({t["function"]["name"] for t in tools},
                         {"search_theory", "get_element", "get_model_a_position", "get_type_profile", SUBMIT_TOOL_NAME})
        self.assertTrue(all(t["type"] == "function" and t["function"]["parameters"] for t in tools))

    def _run(self, *responses):
        model = ScriptedModel(*responses)
        return model, scribe_loop.ScribeLoop(model, "claude", "m").run(INPUT)

    def test_plain_text_gets_one_nudge_then_submit(self):
        model, result = self._run(
            tool_call_response(("get_type_profile", {"type": "ILE"})), text_response("好的"), _submit(["type:ILE"]),
        )
        self.assertEqual(result.status, "ok", result.reason)
        self.assertIn(SUBMIT_TOOL_NAME, model.requests[2]["messages"][-1]["content"])

    def test_second_plain_text_reply_fails(self):
        _, result = self._run(text_response("a"), text_response("b"))
        self.assertEqual((result.status, result.reason), ("failed", "no_submit"))

    def test_budget_exhausted_offers_submit_only(self):
        calls = [tool_call_response(("get_element", {"element": "Ni"})) for _ in range(scribe_loop.MAX_TOOL_CALLS)]
        model, result = self._run(*calls, tool_call_response(("get_element", {"element": "Ne"})), _submit(["rules:information-theory/element/Ni"]))
        self.assertEqual(result.status, "ok", result.reason)
        self.assertEqual(len(result.tool_calls), scribe_loop.MAX_TOOL_CALLS)
        last = model.requests[scribe_loop.MAX_TOOL_CALLS]
        self.assertEqual([t["function"]["name"] for t in last["tools"]], [SUBMIT_TOOL_NAME])
        # The over-budget call (a 7th) got a refusal, not execution.
        self.assertIn("已用完", model.requests[-1]["messages"][-1]["content"])

    def test_fabricated_id_is_repaired(self):
        model, result = self._run(
            tool_call_response(("get_type_profile", {"type": "ILE"})), _submit(["type:ZZZ"]), _submit(["type:ILE"]),
        )
        self.assertEqual(result.status, "ok", result.reason)
        self.assertIn("type:ZZZ", model.requests[2]["messages"][-1]["content"])

    def test_failed_repair_omits_sections(self):
        _, result = self._run(
            tool_call_response(("get_type_profile", {"type": "ILE"})), _submit(["type:ZZZ"]), _submit(["type:YYY"]),
        )
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.reason.startswith("validation_failed"))
        self.assertEqual(result.card_block()["theory_basis"], [])

    def test_id_not_returned_in_session_is_rejected_even_if_real(self):
        # type:LII exists in the corpus but no tool returned it in this session.
        _, result = self._run(tool_call_response(("get_type_profile", {"type": "ILE"})), _submit(["type:LII"]), _submit(["type:LII"]))
        self.assertEqual(result.status, "failed")

    def test_tool_error_is_reported_to_model_and_recorded(self):
        _, result = self._run(
            tool_call_response(("get_element", {"element": "Xx"})), tool_call_response(("get_type_profile", {"type": "ILE"})),
            _submit(["type:ILE"]),
        )
        self.assertEqual(result.status, "ok", result.reason)
        self.assertTrue(result.tool_calls[0]["is_error"])
        self.assertEqual(result.tool_calls[0]["passage_ids"], [])

    def test_provider_exception_fails_cleanly(self):
        class Boom:
            def create(self, **_):
                raise RuntimeError("secret detail")

        result = scribe_loop.ScribeLoop(Boom(), "claude", "m").run(INPUT)
        self.assertEqual((result.status, result.reason), ("failed", "provider_error:RuntimeError"))
        self.assertNotIn("secret", json.dumps(result.to_dict()))

    def test_invalid_checked_claims_are_dropped_not_fatal(self):
        panel_input = {**INPUT, "panel_theory_claims": [{"ref": "A-r0-1", "claim_zh": "x"}], "changes": []}
        model = ScriptedModel(
            tool_call_response(("get_type_profile", {"type": "ILE"})),
            _submit(["type:ILE"], summary="纪要", refs=["reasons[0]", "A-r0-1"]),
        )
        result = scribe_loop.ScribeLoop(model, "claude", "m").run(panel_input)
        self.assertEqual(result.status, "ok", result.reason)
        self.assertEqual([c["ref"] for c in result.output["checked_claims"]], ["A-r0-1"])
        self.assertEqual(len(result.dropped_checked_claims), 1)
        self.assertIn("reasons[0]", result.dropped_checked_claims[0]["reason"])
        self.assertEqual(result.to_dict()["dropped_checked_claims"][0]["item"]["ref"], "reasons[0]")
        # theory_basis stays strict: a bad citation there still fails.
        bad = scribe_loop.ScribeLoop(
            ScriptedModel(_submit(["type:NOPE"], summary="纪要"), _submit(["type:NOPE"], summary="纪要")), "claude", "m"
        ).run(panel_input)
        self.assertEqual(bad.status, "failed")

    def test_submit_schema_enumerates_valid_refs(self):
        panel_input = {**INPUT, "panel_theory_claims": [{"ref": "A-r0-1", "claim_zh": "x"}, {"ref": "B-r0-1", "claim_zh": "y"}], "changes": []}
        model = ScriptedModel(_submit(["x"]), _submit(["x"]))
        scribe_loop.ScribeLoop(model, "claude", "m").run(panel_input)
        first = model.requests[0]
        submit = [t for t in first["tools"] if t["function"]["name"] == SUBMIT_TOOL_NAME][0]
        ref = submit["function"]["parameters"]["properties"]["checked_claims"]["items"]["properties"]["ref"]
        self.assertEqual(ref["enum"], ["A-r0-1", "B-r0-1"])
        self.assertIn("A-r0-1, B-r0-1", first["messages"][0]["content"])
        # No refs in the input: the property is omitted and the prompt says so.
        model = ScriptedModel(_submit(["x"]), _submit(["x"]))
        scribe_loop.ScribeLoop(model, "claude", "m").run(INPUT)
        submit = [t for t in model.requests[0]["tools"] if t["function"]["name"] == SUBMIT_TOOL_NAME][0]
        self.assertNotIn("checked_claims", submit["function"]["parameters"]["properties"])

    def test_model_request_has_bounded_timeout(self):
        seen = []

        class Recorder:
            def create(self, **request):
                seen.append(request)
                return text_response("x")

        scribe_loop.ScribeLoop(Recorder(), "claude", "m").run(INPUT)
        self.assertTrue(0 < seen[0]["timeout"] <= scribe_loop.config.timeout_seconds())

    def test_model_request_sends_explicit_completion_budget(self):
        seen = []

        class Recorder:
            def create(self, **request):
                seen.append(request)
                return text_response("x")

        scribe_loop.ScribeLoop(Recorder(), "claude", "m").run(INPUT)
        scribe_loop.ScribeLoop(Recorder(), "gpt", "m").run(INPUT)
        self.assertEqual(seen[0]["max_tokens"], 4096)
        self.assertEqual(seen[-1]["max_completion_tokens"], 4096)
        self.assertNotIn("max_tokens", seen[-1])

    def test_hard_deadline_beats_a_blocking_model_call(self):
        import threading
        import time
        from unittest import mock

        release = threading.Event()

        class Stuck:
            def create(self, **_):
                release.wait(30)
                return text_response("late")

        with mock.patch.object(scribe_loop, "SCRIBE_TIMEOUT_SECONDS", 1.0):
            started = time.monotonic()
            result = scribe_loop.ScribeLoop(Stuck(), "claude", "m").run(INPUT)
            elapsed = time.monotonic() - started
        release.set()
        self.assertEqual((result.status, result.reason), ("failed", "timeout"))
        self.assertLess(elapsed, 3.0)

    def test_checked_claims_ref_must_exist(self):
        panel_input = {**INPUT, "panel_theory_claims": [{"ref": "A-r0-1", "claim_zh": "x"}], "changes": []}
        good = scribe_loop.ScribeLoop(
            ScriptedModel(tool_call_response(("get_type_profile", {"type": "ILE"})), _submit(["type:ILE"], summary="纪要", refs=["A-r0-1"])),
            "claude", "m").run(panel_input)
        self.assertEqual(good.status, "ok", good.reason)
        self.assertEqual(good.card_block()["checked_claims"][0]["passages"][0]["id"], "type:ILE")
        bad = scribe_loop.ScribeLoop(
            ScriptedModel(tool_call_response(("get_type_profile", {"type": "ILE"})), _submit(["type:ILE"], summary="纪要", refs=["Z-r9-9"])),
            "claude", "m").run(panel_input)
        self.assertEqual(bad.status, "ok")
        self.assertEqual(bad.output["checked_claims"], [])
        self.assertEqual(len(bad.dropped_checked_claims), 1)


class LiveScribeTests(unittest.TestCase):
    def test_no_slot_is_skipped(self):
        from unittest import mock

        with mock.patch.dict("os.environ", {}, clear=True):
            result = LiveScribe().run(INPUT)
        if scribe_loop.mcp_available():
            self.assertEqual((result.status, result.reason), ("skipped", "scribe_unavailable:no_slot"))

    def test_missing_mcp_is_skipped(self):
        from unittest import mock

        with mock.patch.object(scribe_loop, "mcp_available", return_value=False):
            result = LiveScribe().run(INPUT)
        self.assertEqual((result.status, result.reason), ("skipped", "scribe_unavailable:mcp_missing"))

    def test_deepseek_then_qwen_preferred_and_extra_body_forwarded(self):
        from unittest import mock

        env = {"SOCIONICS_SILICONFLOW_API_KEY": "s", "SOCIONICS_PANEL_CLAUDE_API_KEY": "k1", "OPENAI_API_KEY": "k2"}
        with mock.patch.dict("os.environ", env, clear=True):
            self.assertEqual(LiveScribe()._pick_slot().vendor, "deepseek")

        seen = []

        class Recorder:
            def create(self, **request):
                seen.append(request)
                return text_response("x")

        scribe_loop.ScribeLoop(Recorder(), "deepseek", "m", extra_body={"enable_thinking": False}).run(INPUT)
        self.assertEqual(seen[0]["extra_body"], {"enable_thinking": False})
        scribe_loop.ScribeLoop(Recorder(), "claude", "m").run(INPUT)
        self.assertNotIn("extra_body", seen[-1])

    def test_claude_preferred_over_gpt(self):
        from unittest import mock

        env = {"SOCIONICS_PANEL_CLAUDE_API_KEY": "k1", "OPENAI_API_KEY": "k2"}
        with mock.patch.dict("os.environ", env, clear=True):
            self.assertEqual(LiveScribe()._pick_slot().vendor, "claude")
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": "k2"}, clear=True):
            self.assertEqual(LiveScribe()._pick_slot().vendor, "gpt")


class _Failing:
    def run(self, scribe_input):
        raise RuntimeError("boom")


@needs_mcp
class RunnerScribeTests(_ReportsTestCase):
    def _complete(self, contact, **kwargs):
        app, client, sender, settings = self._app_and_client(contact=contact, **kwargs)
        run_id = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF).json()["run_id"]
        _finish_and_wait_completed(client, run_id)
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=10.0))
        return client, run_id, settings

    def test_fake_scribe_on_panel_card(self):
        client, run_id, _ = self._complete("scribe1@example.com", document_typer=None, panelists=_two_one_panel(), scribe=FakeScribe())
        card = client.get(f"/api/runs/{run_id}/report").json()
        scribe = card["scribe"]
        self.assertEqual(scribe["status"], "ok")
        self.assertTrue(scribe["theory_basis"] and scribe["theory_basis"][0]["passages"])
        self.assertTrue(scribe["discussion_summary_zh"])  # panel path has a change log
        stored = scribe_result.load(_run_directory(run_id))
        self.assertEqual(stored["status"], "ok")
        self.assertEqual([c["name"] for c in stored["tool_calls"]], ["get_type_profile", "search_theory"])
        trace = [json.loads(line) for line in (_run_directory(run_id) / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
        stages = {r.get("stage") for r in trace}
        self.assertTrue({"scribe", "scribe_tool_get_type_profile", "scribe_model"} <= stages, stages)

    def test_blocking_scribe_times_out_and_report_is_still_ready(self):
        import threading
        import time
        from unittest import mock

        release = threading.Event()

        class Stuck:
            def create(self, **_):
                release.wait(30)
                return text_response("late")

        with mock.patch.object(scribe_loop, "SCRIBE_TIMEOUT_SECONDS", 1.0):
            started = time.monotonic()
            client, run_id, _ = self._complete(
                "scribe6@example.com", document_typer=None, panelists=_two_one_panel(),
                scribe=FakeScribe(lambda scribe_input: Stuck()),
            )
            elapsed = time.monotonic() - started
        release.set()
        card = client.get(f"/api/runs/{run_id}/report").json()
        self.assertEqual((card["scribe"]["status"], card["scribe"]["reason"]), ("failed", "timeout"))
        self.assertEqual(card["verdict"]["type_code"], "ILE")
        self.assertEqual(scribe_result.load(_run_directory(run_id))["reason"], "timeout")
        self.assertLess(elapsed, 12.0)

    def test_scribe_exception_leaves_report_ready_with_failed_status(self):
        client, run_id, _ = self._complete("scribe2@example.com", document_typer=None, panelists=_two_one_panel(), scribe=_Failing())
        card = client.get(f"/api/runs/{run_id}/report").json()
        self.assertEqual((card["scribe"]["status"], card["scribe"]["reason"]), ("failed", "scribe_error:RuntimeError"))
        self.assertEqual(card["scribe"]["theory_basis"], [])
        self.assertEqual(card["verdict"]["type_code"], "ILE")

    def test_fabricated_citation_failure_still_ready_without_sections(self):
        def fabricate(scribe_input):
            return ScriptedModel(*[_submit(["type:NOPE"])] * 2)

        client, run_id, _ = self._complete("scribe3@example.com", document_typer=None, panelists=_two_one_panel(),
                                           scribe=FakeScribe(fabricate))
        card = client.get(f"/api/runs/{run_id}/report").json()
        self.assertEqual(card["scribe"]["status"], "failed")
        self.assertEqual(card["scribe"]["theory_basis"], [])

    def test_injected_typer_or_panelists_without_scribe_disable_it(self):
        client, run_id, _ = self._complete("scribe4@example.com", document_typer=None, panelists=_two_one_panel())
        self.assertIsNone(client.get(f"/api/runs/{run_id}/report").json()["scribe"])
        self.assertFalse((_run_directory(run_id) / "scribe.json").exists())

    def test_single_model_path_has_scribe_without_panel_context(self):
        typer = DeterministicDocumentTyper(function=lambda request: _valid_response())
        client, run_id, _ = self._complete("scribe5@example.com", document_typer=typer, scribe=FakeScribe())
        card = client.get(f"/api/runs/{run_id}/report").json()
        self.assertEqual(card["scribe"]["status"], "ok", card["scribe"])
        self.assertEqual(card["scribe"]["discussion_summary_zh"], "")


class CardTests(unittest.TestCase):
    def test_card_block_for_non_ok_has_no_sections(self):
        block = ScribeResult(status="skipped", reason="scribe_unavailable:mcp_missing").card_block()
        self.assertEqual((block["status"], block["theory_basis"], block["discussion_summary_zh"]), ("skipped", [], ""))

    def test_report_card_round_trips_scribe(self):
        from socionics_agent.report import builder

        v1 = {"schema_version": "report-card.v2", "run_id": "r", "generated_at": "t",
              "verdict": {"kind": "undecided", "type_code": None, "share": None}, "scribe": {"status": "ok"},
              "provenance": {"document_digest": "d", "context_digest": "c", "model": "m", "contract": "x"}}
        self.assertEqual(builder.ReportCard.from_dict(v1).to_dict()["scribe"], {"status": "ok"})
        self.assertIsNone(builder.ReportCard.from_dict({**v1, "scribe": None}).scribe)


class FrontendStringsTests(unittest.TestCase):
    def test_scribe_strings_exist_and_are_used(self):
        from tests.test_web_frontend import _STATIC_DIR

        strings = (_STATIC_DIR / "strings.js").read_text(encoding="utf-8")
        report_js = (_STATIC_DIR / "components/report.js").read_text(encoding="utf-8")
        names = set(re.findall(r"STRINGS\.report\.(scribe\w+)", report_js))
        self.assertTrue({"scribeTheoryTitle", "scribeSummaryTitle"} <= names)
        for name in names:
            self.assertIn(f"{name}:", strings)
        self.assertIn('"ok"', report_js)
        self.assertIn("理论依据", strings)
        self.assertIn("讨论纪要", strings)


class SmokeScriptTests(unittest.TestCase):
    @needs_mcp
    def test_fake_smoke_exits_zero(self):
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "scripts" / "scribe_smoke.py"
        spec = importlib.util.spec_from_file_location("scribe_smoke", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.main(["--fake"]), 0)


if __name__ == "__main__":
    unittest.main()
