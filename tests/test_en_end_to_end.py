"""One process, two request languages: the whole free-conversation web flow
(create run, turns, finish, review, report) driven with an explicit
``X-Socionics-Language`` header while the suite fallback stays zh.

A thread or entry point that fails to carry the request language falls back
to zh, so any leak shows up here as CJK in an assistant-authored field.
"""

from __future__ import annotations

import re
import unittest

from socionics_agent.report.panel.fake import FakePanelist
from socionics_agent.report.scribe import FakeScribe
from socionics_agent.report.scribe import loop as scribe_loop
from tests.test_web_reports import _ReportsTestCase
from tests.test_web_runs import _CSRF, _wait_until

_LANG = "X-Socionics-Language"
_CJK = re.compile(r"[一-鿿]")
USER_1 = "Last month I rebuilt our team's release plan because the old schedule kept slipping."
USER_2 = "When the venue cancelled on me, I improvised a new route and told everyone the same evening."
CLAIM = "Adjusts plans on the fly when conditions change"


def _strings(value, path=""):
    """Yield (path, text) for every string in a JSON-like structure."""

    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, f"{path}[{index}]")


def _panel():
    top3 = [{"type": "ILE", "probability": 0.6}, {"type": "EII", "probability": 0.2}, {"type": "SEE", "probability": 0.1}]
    r0 = {"top3": top3, "reasons": [{"type": "ILE", "claim_zh": CLAIM, "quotes": [USER_1]}], "notes_zh": ""}
    keep = {"decision": "keep", "top3": top3, "changed_because": {"reason_ref": None, "quote": None},
            "rebuttals": [], "reasons": r0["reasons"]}
    return [FakePanelist(v, m, [r0, keep]) for v, m in
            (("gpt", "gpt-6.1-sol"), ("claude", "claude-sonnet-4-6"), ("gemini", "gemini-3.8-flash"))]


class _FlowTestCase(_ReportsTestCase):
    def _drive(self, language: str, contact: str, *, scribe=False):
        headers = {**_CSRF, _LANG: language}
        panel = _panel()
        _app, client, _sender, _settings = self._app_and_client(
            contact=contact, document_typer=None, panelists=panel, scribe=scribe,
        )
        run_id = client.post("/api/runs", headers=headers).json()["run_id"]

        def transcript():
            return client.get(f"/api/runs/{run_id}/transcript", headers=headers).json()

        def post(text, name):
            before = len(transcript()["turns"])
            resp = client.post(f"/api/runs/{run_id}/turns", json={"text": text, "client_turn_id": name}, headers=headers)
            self.assertEqual(resp.status_code, 202, resp.text)
            _wait_until(lambda: len(transcript()["turns"]) > before, timeout=5.0)
            _wait_until(lambda: not client.get(f"/api/runs/{run_id}", headers=headers).json()["busy"], timeout=5.0)

        post(USER_1, "c1")
        post(USER_2, "c2")
        client.post(f"/api/runs/{run_id}/finish", headers=headers)
        self.assertTrue(_wait_until(
            lambda: client.get(f"/api/runs/{run_id}", headers=headers).json()["runtime_status"] == "awaiting_final_review",
            timeout=5.0))
        _wait_until(lambda: not client.get(f"/api/runs/{run_id}", headers=headers).json()["busy"], timeout=5.0)
        review_view = transcript()
        post(":review_confirm", "confirm")
        self.assertTrue(_wait_until(
            lambda: client.get(f"/api/runs/{run_id}/report", headers=headers).status_code == 200, timeout=15.0))
        report = client.get(f"/api/runs/{run_id}/report", headers=headers).json()
        trace = client.get(f"/api/runs/{run_id}/trace", headers=headers).json()
        return {"transcript": review_view, "report": report, "trace": trace, "panel": panel}


class EnglishEndToEndTests(_FlowTestCase):
    def test_en_request_language_reaches_every_authored_text(self):
        flow = self._drive("en", "e2e-en@example.com")
        view = flow["transcript"]
        assistant = [t for t in view["turns"] if t["speaker"] == "assistant"]
        self.assertGreaterEqual(len(assistant), 3)
        for turn in assistant:
            self.assertIsNone(_CJK.search(turn["text"]), turn["text"])
        self.assertTrue(view["review"]["items"])
        leaks = [(p, s) for p, s in _strings(view["review"]) if _CJK.search(s)]
        self.assertEqual(leaks, [])

        report = flow["report"]
        authored = {k: v for k, v in report.items() if k not in ("reasons",)}
        reasons_wo_quotes = [{k: v for k, v in r.items() if k != "quotes"} for r in report["reasons"]]
        leaks = [(p, s) for p, s in _strings([authored, reasons_wo_quotes]) if _CJK.search(s)]
        self.assertEqual(leaks, [], leaks)

        # The notebook payload: everything the server authored for each turn.
        # Verbatim user text (quotes, anchors) is excluded by construction
        # because the user's turns here are English too.
        leaks = [(p, s) for p, s in _strings(flow["trace"]) if _CJK.search(s)]
        self.assertEqual(leaks, [], leaks[:5])

        # What the panelists were asked: instructions and document labels.
        for panelist in flow["panel"]:
            for system, user in panelist.prompts:
                self.assertIsNone(_CJK.search(system), system[:200])
                self.assertIsNone(_CJK.search(user), user[:200])

    def test_zh_request_language_gives_chinese_fixed_texts_in_same_process(self):
        flow = self._drive("zh", "e2e-zh@example.com")
        assistant = [t["text"] for t in flow["transcript"]["turns"] if t["speaker"] == "assistant"]
        self.assertTrue(any(_CJK.search(text) for text in assistant), assistant)
        self.assertTrue(any(_CJK.search(s) for _p, s in _strings(flow["report"]["caveats_zh"])))
        for panelist in flow["panel"]:
            self.assertTrue(any(_CJK.search(system) for system, _user in panelist.prompts))

    @unittest.skipUnless(scribe_loop.mcp_available(), "mcp not installed")
    def test_en_scribe_through_mcp_subprocess_carries_language(self):
        flow = self._drive("en", "e2e-scribe@example.com", scribe=FakeScribe())
        scribe = flow["report"]["scribe"]
        self.assertEqual(scribe["status"], "ok", scribe)
        leaks = [(p, s) for p, s in _strings(scribe) if _CJK.search(s)]
        self.assertEqual(leaks, [], leaks)


if __name__ == "__main__":
    unittest.main()
