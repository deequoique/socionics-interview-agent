"""Panel material for free-conversation runs: review summary and theory references (batch B)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from socionics_agent.context.build_interview import from_interview_state
from socionics_agent.context.render import render_full, render_panel
from socionics_agent.interview.models import ConversationTurn, InterviewState
from socionics_agent.interview.progress import ConversationProgress
from socionics_agent.probe_bank import load_probe_bank
from socionics_agent.report.panel.evidence import filter_evidence_quotes
from socionics_agent.report.panel.fake import FakePanelist
from tests.test_web_reports import _ReportsTestCase, _wait_until
from tests.test_web_runs import _CSRF

USER_1 = "我周末喜欢去山里露营，计划总是临时改。"
USER_2 = "上次下雨我们直接换成了去朋友家煮火锅。"
KEPT = "他常常临时改变周末安排"
REMOVED = "他不喜欢被安排好的行程"
LEANING_MARK = "ZZLEANING"


def _state(*, analysis, review):
    turns = []
    for sequence, (speaker, text) in enumerate(
        [("assistant", "最近有什么印象深的事吗？"), ("user", USER_1), ("assistant", "后来呢？"), ("user", USER_2)], 1,
    ):
        turns.append(ConversationTurn(
            turn_id=f"t{sequence}", sequence=sequence, speaker=speaker, text=text, conversation_id="c1",
            turn_kind="narrative" if speaker == "user" else "assistant_response",
        ))
    progress = ConversationProgress(analysis=analysis, review=review)
    return InterviewState(conversation_id="c1", run_id="run_x", turns=tuple(turns), progress=progress)


ANALYSIS = {
    "leaning": [{"type": "ILE", "confidence": LEANING_MARK}],
    "next_intent": {"learn": LEANING_MARK, "kind_of_experience": "x", "anchor": None},
    "retrieved_passages": [{"passage_id": "rules:information-theory/element/Ne", "title": "Ne 直觉"}],
}
REVIEW = {
    "items": [
        {"item_id": "r1", "text": KEPT, "removed": False},
        {"item_id": "r2", "text": REMOVED, "removed": True},
    ],
    "confirmed": True,
}


def _render(state):
    document = from_interview_state(state, probe_bank=load_probe_bank())
    return document, render_panel(document, budget_chars=12000)


class PanelMaterialTests(unittest.TestCase):
    def test_summary_and_theory_sections_appear_and_removed_items_do_not(self):
        _, rendered = _render(_state(analysis=ANALYSIS, review=REVIEW))
        self.assertIn("访谈复核摘要（用户确认过的转述，不能作为引文证据）", rendered.text)
        self.assertIn(KEPT, rendered.text)
        self.assertNotIn(REMOVED, rendered.text)
        self.assertIn("理论参考（检索结果）", rendered.text)
        self.assertIn("Ne 直觉（rules:information-theory/element/Ne）", rendered.text)

    def test_analyst_text_and_leaning_never_reach_the_document(self):
        document, rendered = _render(_state(analysis=ANALYSIS, review=REVIEW))
        self.assertNotIn(LEANING_MARK, rendered.text)
        self.assertNotIn(LEANING_MARK, str(document.to_dict()))

    def test_fallback_query_fills_theory_section_deterministically(self):
        analysis = {**ANALYSIS, "retrieved_passages": []}
        _, first = _render(_state(analysis=analysis, review=REVIEW))
        _, second = _render(_state(analysis=analysis, review=REVIEW))
        self.assertEqual(first.text, second.text)
        block = first.text.split("[理论参考（检索结果）]\n", 1)[1]
        lines = [line for line in block.split("\n\n")[0].splitlines() if line.startswith("- ")]
        self.assertTrue(1 <= len(lines) <= 6)

    def test_quote_only_in_summary_or_theory_is_rejected(self):
        document, _ = _render(_state(analysis=ANALYSIS, review=REVIEW))
        self.assertEqual(filter_evidence_quotes([KEPT, "Ne 直觉"], document), ())
        self.assertEqual(filter_evidence_quotes(["山里露营"], document), ("山里露营",))

    def test_sections_are_trimmed_before_user_turns(self):
        document, full = _render(_state(analysis=ANALYSIS, review=REVIEW))
        tight = render_panel(document, budget_chars=len(full.text) - 10)
        self.assertIn(USER_1, tight.text)
        self.assertIn(USER_2, tight.text)
        self.assertNotIn("理论参考", tight.text)

    def test_old_flow_state_has_no_extra_sections(self):
        document, rendered = _render(_state(analysis=None, review=None))
        self.assertEqual({s.role for s in document.segments}, {"user_turn"})
        self.assertNotIn("理论参考", render_full(document, budget_chars=12000).text)


class FreeRunReportTests(_ReportsTestCase):
    def test_free_run_produces_report_card_with_fake_panel(self):
        def r0(top1):
            return {"top3": [{"type": top1, "probability": 0.6}, {"type": "EII", "probability": 0.2},
                             {"type": "SEE", "probability": 0.1}],
                    "reasons": [{"type": top1, "claim_zh": "临时调整计划", "quotes": [USER_1]}], "notes_zh": ""}

        def keep(top1):
            return {"decision": "keep", "top3": r0(top1)["top3"], "changed_because": {"reason_ref": None, "quote": None},
                    "rebuttals": [], "reasons": r0(top1)["reasons"]}

        panel = [FakePanelist(v, m, [r0("ILE"), keep("ILE")]) for v, m in
                 (("gpt", "gpt-6.1-sol"), ("claude", "claude-sonnet-4-6"), ("gemini", "gemini-3.8-flash"))]
        app, client, sender, settings = self._app_and_client(
            contact="free@example.com", document_typer=None, panelists=panel, scribe=False,
        )
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]

        def post(text):
            before = len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"])
            client.post(f"/api/runs/{run_id}/turns", json={"text": text, "client_turn_id": f"c{abs(hash(text))}"}, headers=_CSRF)
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) > before, timeout=5.0)
            _wait_until(lambda: not client.get(f"/api/runs/{run_id}").json()["busy"], timeout=5.0)

        post(USER_1)
        post(USER_2)
        client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        _wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["runtime_status"] == "awaiting_final_review", timeout=5.0)
        _wait_until(lambda: not client.get(f"/api/runs/{run_id}").json()["busy"], timeout=5.0)
        post(":review_confirm")
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=15.0))
        card = client.get(f"/api/runs/{run_id}/report").json()
        self.assertEqual(card["verdict"]["type_code"], "ILE")
        self.assertEqual(card["panel"]["path"], "panel")
        self.assertTrue(any(USER_1 in q["text"] for r in card["reasons"] for q in r["quotes"]) or card["reasons"])


if __name__ == "__main__":
    unittest.main()
