"""R10-R16: get-to-know phase, known background, interest map, short-reply rule,
life-status caveat, choice options and their evidence handling, pending-report label."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from socionics_agent.context.build_interview import from_interview_state
from socionics_agent.context.render import render_panel
from socionics_agent.interview.analyst import build_analyst_request, normalize_analysis, request_user_texts
from socionics_agent.interview.free_coordinator import FreeInterviewCoordinator
from socionics_agent.interview.free_flow import GET_TO_KNOW_TURNS, interview_phase, replies_are_short
from socionics_agent.interview.interviewer import SYSTEM_PROMPT as INTERVIEWER_PROMPT, compose_reply
from socionics_agent.probe_bank import load_probe_bank
from socionics_agent.report.panel.evidence import filter_evidence_quotes
from socionics_agent.report.panel.protocol import DISCUSSION_SYSTEM, ROUND0_SYSTEM
from socionics_agent.web.runs import TurnCreate
from socionics_agent.web.transcript import project
from tests.test_free_conversation import (
    RecordingInterviewer, ScriptedAnalyst, analysis_payload, build, wait_for_analysis,
)

STATIC = Path(__file__).resolve().parents[1] / "socionics_agent" / "web" / "static"
CAVEAT = "生活状况（年龄、职业、家庭、地区等）只是背景，本身不能作为类型证据"


class PhaseTests(unittest.TestCase):
    def test_phase_ends_after_n_turns_or_when_an_episode_is_told(self):
        self.assertEqual(interview_phase(None, 1), "getting_to_know")
        self.assertEqual(interview_phase(None, GET_TO_KNOW_TURNS), "getting_to_know")
        self.assertEqual(interview_phase(None, GET_TO_KNOW_TURNS + 1), "deepen")
        self.assertEqual(interview_phase({"episode_told": True}, 1), "deepen")

    def test_phase_and_interest_map_reach_the_interviewer_request(self):
        with TemporaryDirectory() as root:
            interviewer = RecordingInterviewer()
            payload = analysis_payload(
                life_domains=[{"domain": "羽毛球", "engagement": "high", "note": "聊得起劲"}], main_thread="羽毛球",
            )
            coordinator = build(root, analyst=ScriptedAnalyst(payload), interviewer=interviewer)
            coordinator.handle_user_input("在读研。")
            self.assertEqual(interviewer.requests[-1]["context"]["phase"], "getting_to_know")
            wait_for_analysis(coordinator)
            coordinator.handle_user_input("平时打羽毛球。")
            context = interviewer.requests[-1]["context"]
            self.assertEqual(context["interest_map"]["main_thread"], "羽毛球")
            self.assertNotIn("leaning", json.dumps(context, ensure_ascii=False))
            coordinator.close()

    def test_short_reply_flag(self):
        with TemporaryDirectory() as root:
            interviewer = RecordingInterviewer()
            coordinator = build(root, analyst=ScriptedAnalyst(), interviewer=interviewer)
            for text in ("嗯", "还行", "没啥"):
                coordinator.handle_user_input(text)
            self.assertFalse(interviewer.requests[0]["context"]["replies_short"])
            self.assertTrue(interviewer.requests[-1]["context"]["replies_short"])
            coordinator.close()
        self.assertFalse(replies_are_short(type("S", (), {"turns": []})()))


class KnownBackgroundTests(unittest.TestCase):
    def test_background_reaches_interviewer_and_analyst_without_gender_or_region(self):
        with TemporaryDirectory() as root:
            interviewer, analyst = RecordingInterviewer(), ScriptedAnalyst()
            coordinator = FreeInterviewCoordinator(
                checkpoint_dir=root, run_id="bg_run", analyst=analyst, interviewer=interviewer,
                known_background={"age_band": "18-24", "occupation": "学生"},
            )
            coordinator.start(persist_opening=True)
            coordinator.handle_user_input("你好")
            wait_for_analysis(coordinator)
            self.assertEqual(interviewer.requests[0]["context"]["known_background"],
                             {"age_band": "18-24", "occupation": "学生"})
            self.assertEqual(analyst.requests[0]["known_background"], {"age_band": "18-24", "occupation": "学生"})
            self.assertNotIn("gender", json.dumps(interviewer.requests[-1]))
            coordinator.close()

    def test_known_background_helper_keeps_only_age_and_occupation(self):
        import sqlite3
        from socionics_agent.web import users

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE profiles (user_id, age_band, gender, occupation, region)")
        conn.execute("INSERT INTO profiles VALUES (1, '25-34', 'f', '工程师', '上海')")
        self.assertEqual(users.known_background(conn, 1), {"age_band": "25-34", "occupation": "工程师"})


class AnalystShapeTests(unittest.TestCase):
    def test_schema_and_normalisation_carry_life_domains_and_main_thread(self):
        out = normalize_analysis({
            "next_intent": {"learn": "了解用户最近的实习", "kind_of_experience": "一次面试", "anchor": None},
            "life_domains": [{"domain": "实习", "engagement": "high", "note": "焦虑"},
                             {"domain": "Ne", "engagement": "high"}, {"domain": "x", "engagement": "bad"}],
            "main_thread": "找实习", "episode_told": True,
        }, ["最近在找实习"])
        self.assertEqual([d["domain"] for d in out["life_domains"]], ["实习"])
        self.assertEqual(out["main_thread"], "找实习")
        self.assertTrue(out["episode_told"])
        from socionics_agent.interview.analyst import _submit_tool
        props = _submit_tool()["function"]["parameters"]["properties"]
        for key in ("life_domains", "main_thread", "episode_told"):
            self.assertIn(key, props)

    def test_choice_turns_are_never_verbatim_sources_for_the_analyst(self):
        request = {"dialogue": [{"speaker": "user", "text": "工作", "answer_kind": "choice"},
                                {"speaker": "user", "text": "在做后端"}]}
        self.assertEqual(request_user_texts(request), ("在做后端",))


class PromptPinTests(unittest.TestCase):
    def test_interviewer_instruction_fragments(self):
        for fragment in ("getting_to_know", "known_background", "interest_map", "replies_short",
                         "不要硬造话题或场景", "wrap_up_offer", "options", "敏感话题和对方拒绝过的话题绝不给"):
            self.assertIn(fragment, INTERVIEWER_PROMPT)

    def test_life_circumstances_are_not_evidence_in_analyst_and_panel_prompts(self):
        from socionics_agent.interview.analyst import SYSTEM_PROMPT as ANALYST_PROMPT

        for prompt in (ANALYST_PROMPT, ROUND0_SYSTEM, DISCUSSION_SYSTEM):
            self.assertIn(CAVEAT, prompt)
        self.assertIn("answer_kind=choice", ANALYST_PROMPT)


class OptionsAndChoiceTests(unittest.TestCase):
    def _offer(self, root):
        interviewer = RecordingInterviewer()
        coordinator = build(root, analyst=ScriptedAnalyst(), interviewer=interviewer)
        interviewer.replies.append(
            {"reply": "你现在是上学还是工作？", "used_intent": False, "reply_kind": "new_story",
             "options": ["上学", "工作", "其他"]})
        coordinator.handle_user_input("你好")
        return coordinator

    def test_options_validated_in_compose_and_projected_in_transcript(self):
        with TemporaryDirectory() as root:
            coordinator = self._offer(root)
            last = project(coordinator.state)[-1]
            self.assertEqual(last.options, ("上学", "工作", "其他"))
            self.assertEqual(last.to_dict()["options"], ["上学", "工作", "其他"])
            coordinator.close()
        state = type("S", (), {})()
        for bad in (["只有一个"], ["一", "二", "三", "四", "五"], ["这个选项实在是太长太长太长了"], ["ILE", "好"], ["好", "好"]):
            out = compose_reply(
                RecordingInterviewer([{"reply": "选哪个？", "used_intent": False, "reply_kind": "acknowledge",
                                       "options": bad}]),
                {"context": {}}, _FakeState(),
            )
            self.assertEqual(out["options"], [], bad)
        no_question = compose_reply(
            RecordingInterviewer([{"reply": "好的。", "used_intent": False, "reply_kind": "acknowledge",
                                   "options": ["甲", "乙"]}]), {"context": {}}, _FakeState())
        self.assertEqual(no_question["options"], [])

    def test_choice_accepted_only_when_text_matches_an_offered_option(self):
        with TemporaryDirectory() as root:
            coordinator = self._offer(root)
            coordinator.handle_user_input("随便说说", answer_kind="choice")
            self.assertEqual(coordinator._answer_kind, "free")
            self.assertEqual(coordinator.state.progress.turn_meta.get(coordinator.state.turns[-2].turn_id), None)
            coordinator.close()
        with TemporaryDirectory() as root:
            coordinator = self._offer(root)
            interviewer = coordinator.interviewer
            coordinator.handle_user_input("工作", answer_kind="choice")
            user_turn = next(t for t in coordinator.state.turns if t.text == "工作")
            self.assertEqual(coordinator.state.progress.turn_meta[user_turn.turn_id]["answer_kind"], "choice")
            self.assertEqual(interviewer.requests[-1]["user_text"], "工作")
            coordinator.close()

    def test_turn_create_validates_answer_kind(self):
        self.assertEqual(TurnCreate(text="工作").answer_kind, "free")
        self.assertEqual(TurnCreate(text="工作", answer_kind="choice").answer_kind, "choice")
        with self.assertRaises(ValueError):
            TurnCreate(text="工作", answer_kind="other")

    def test_panel_renders_choice_and_evidence_rejects_choice_only_quotes(self):
        with TemporaryDirectory() as root:
            coordinator = self._offer(root)
            coordinator.handle_user_input("工作", answer_kind="choice")
            coordinator.handle_user_input("最近在赶一个项目的上线。")
            document = from_interview_state(coordinator.state, probe_bank=load_probe_bank())
            text = render_panel(document, budget_chars=10000).text
            self.assertIn("（选择）在「上学 / 工作 / 其他」中选了「工作」", text)
            self.assertEqual(filter_evidence_quotes(["工作"], document), ())
            self.assertEqual(filter_evidence_quotes(["赶一个项目的上线"], document), ("赶一个项目的上线",))
            coordinator.close()

    def test_choice_marked_in_analyst_request(self):
        with TemporaryDirectory() as root:
            coordinator = self._offer(root)
            coordinator.handle_user_input("工作", answer_kind="choice")
            ids = frozenset(k for k, v in coordinator.state.progress.turn_meta.items() if v.get("answer_kind") == "choice")
            request = build_analyst_request(coordinator.state.turns, None, None, choice_turn_ids=ids)
            self.assertEqual([m for m in request["dialogue"] if m.get("answer_kind")][0]["text"], "工作")
            coordinator.close()


class FollowUpFixesTests(unittest.TestCase):
    def test_stale_analysis_intent_is_not_passed(self):
        with TemporaryDirectory() as root:
            interviewer = RecordingInterviewer()
            analyst = ScriptedAnalyst()
            coordinator = build(root, analyst=analyst, interviewer=interviewer)
            coordinator.handle_user_input("第一句")
            wait_for_analysis(coordinator)
            coordinator.handle_user_input("第二句")  # analysis (1 turn) is ok: intent passed
            self.assertIsNotNone(interviewer.requests[-1]["context"]["intent"])
            coordinator._analyst_runner.poll()
            wait_for_analysis(coordinator)
            progress = coordinator.state.progress
            stale = dict(progress.analysis, analyzed_user_turns=0)
            from dataclasses import replace
            coordinator.state = replace(coordinator.state, progress=replace(progress, analysis=stale))
            coordinator.handle_user_input("第三句")
            coordinator.handle_user_input("第四句")
            self.assertIsNone(interviewer.requests[-1]["context"]["intent"])
            coordinator.close()

    def test_new_story_rule_is_in_the_prompt(self):
        self.assertIn("用户刚讲出新的具体经历时，先顺着它问一个点；不要跳去别的话题", INTERVIEWER_PROMPT)

    def test_options_are_rate_limited(self):
        with TemporaryDirectory() as root:
            offer = {"reply": "是哪个？", "used_intent": False, "reply_kind": "new_story", "options": ["甲", "乙"]}
            interviewer = RecordingInterviewer()
            coordinator = build(root, analyst=ScriptedAnalyst(), interviewer=interviewer)
            seen = []
            for i in range(6):
                interviewer.replies.append(dict(offer))
                coordinator.handle_user_input(f"说点什么{i}")
                seen.append(len(project(coordinator.state)[-1].options))
            self.assertEqual(seen, [2, 0, 0, 2, 0, 0])
            coordinator.close()
        self.assertIn("程序会限制频率", INTERVIEWER_PROMPT)
        self.assertIn("选项必须直接回答你问的那个问题", INTERVIEWER_PROMPT)

    def test_option_guard_drops_filler_echo_and_duplicates(self):
        def options_for(options, user_text):
            payload = {"reply": "是哪个？", "used_intent": False, "reply_kind": "new_story", "options": options}
            out = compose_reply(RecordingInterviewer([payload]), {"context": {}, "user_text": user_text}, _FakeState())
            return out["options"]

        self.assertEqual(options_for(["读研", "计算机方向", "嗯嗯", "不想聊这个"], "在读研，计算机方向"), [])
        self.assertEqual(options_for(["上学", "工作", "嗯", "其他"], "你好"), ["上学", "工作", "其他"])
        self.assertEqual(options_for(["上学", "上学", "好"], "你好"), [])
        self.assertEqual(options_for(["在读研！", "工作", "其他"], "在读研"), ["工作", "其他"])
        self.assertEqual(options_for(["不知道", "随便", "都行"], "x"), [])

    def test_opening_builds_on_known_background(self):
        from socionics_agent.interview.interviewer import DeterministicInterviewer
        request = {"context": {"is_opening": True, "known_background": {"occupation": "学生"}}}
        reply = DeterministicInterviewer().reply(request)["reply"]
        self.assertIn("学生", reply)
        self.assertNotIn("工作还是上学", reply)
        self.assertIn("不要再问上学还是工作", INTERVIEWER_PROMPT)


class FrontendPinTests(unittest.TestCase):
    def test_option_buttons_and_gating(self):
        js = (STATIC / "pages" / "interview.js").read_text(encoding="utf-8")
        self.assertIn("export function visibleOptions", js)
        self.assertIn('answer_kind: draft.answerKind === "choice" ? "choice" : "free"', js)
        self.assertIn('draft.answerKind = "choice"', js)
        gate = js[js.index("export function visibleOptions"):js.index("function saveDraft")]
        for fragment in ("if (draft ||", "paused_for_support", "awaiting_final_review", "last.speaker !== \"assistant\""):
            self.assertIn(fragment, gate)
        css = (STATIC / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".message-options[hidden] { display: none; }", css)
        self.assertIn("min-height: var(--soc-touch)", css[css.index(".message-option {"):])
        strings = (STATIC / "strings.js").read_text(encoding="utf-8")
        self.assertIn("optionsHint", strings)


class _FakeState:
    class conversation_context:  # noqa: N801
        style = "warm"
    turns = ()
    candidates = ()


if __name__ == "__main__":
    unittest.main()
