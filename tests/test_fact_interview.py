from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from socionics_agent.adapters import AdapterError
from socionics_agent.cli import main as cli_main
from socionics_agent.inference import TheoryRulesIdentity
from socionics_agent.facts import FactCandidates
from socionics_agent.interview.extractor import DeterministicFactExtractor
from socionics_agent.interview.models import ConversationContext, ConversationTurn, Dialogue
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.renderer import ConversationRenderer
from socionics_agent.interview.theory import DeterministicTheoryAdapter, RegistryTheoryAdapter
from socionics_agent.facts import QuestionIntent


NARRATIVE = (
    "情境：项目截止日期提前。\n"
    "行动：我重新安排了工作。\n"
    "因素：时间，范围。\n"
    "结果：按时完成。"
)


class _RecordingTheory:
    version = "integration-theory.v1"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0
        self.received: tuple[dict[str, object], ...] = ()
        self.identity = TheoryRulesIdentity(self.version, {"fixture": "integration"})

    def infer(self, facts):
        self.calls += 1
        self.received = tuple(dict(fact) for fact in facts)
        if self.fail:
            raise AdapterError("fixture theory failure", code="fixture_theory_failed")
        fact_id = self.received[0]["confirmation_id"]
        return {
            "candidate_ranking": ["EIE"],
            "candidate_scores": {"EIE": 1.0},
            "supporting_evidence": {"EIE": [fact_id]},
        }


class FactInterviewIntegrationTests(unittest.TestCase):
    def _coordinator(self, root: str, *, theory=None, context=None, run_id="integration"):
        return InterviewCoordinator(
            extractor=DeterministicFactExtractor(),
            theory_adapter=theory or _RecordingTheory(),
            checkpoint_dir=root,
            run_id=run_id,
            context=context,
        )

    def _submit(self, coordinator: InterviewCoordinator, *, turn_id="user-1") -> str:
        """Seed one pending ``event_fact`` candidate without auto-accepting it.

        ``submit_narrative`` now accepts a complete event immediately
        (present-and-continue); the explicit confirm/deny/correct API and
        legacy pending-candidate resume are exercised here against a
        candidate seeded directly through the verifier, bypassing
        acceptance so the pending-candidate contract stays covered.
        """
        turn = ConversationTurn(
            turn_id=turn_id, speaker="user", text=NARRATIVE,
            sequence=coordinator.state.sequence + 1, conversation_id=coordinator.state.conversation_id,
        )
        dialogue = Dialogue(coordinator.state.conversation_id, (turn,))
        extracted = coordinator.extractor.extract(dialogue)
        candidate = extracted.candidates[0]
        verifier = coordinator._verifier_from_state(coordinator.state)
        verifier.add_candidates(FactCandidates(candidates=(candidate,), conversation_id=coordinator.state.conversation_id))
        state = coordinator.state.with_turn(turn)
        state = replace(
            state,
            candidates=verifier.candidates,
            pending_candidate_ids=state.pending_candidate_ids + (candidate.candidate_id,),
            status="awaiting_confirmation",
        )
        coordinator._commit(state, verifier)
        return candidate.candidate_id

    def test_present_and_continue_accepts_a_complete_event_immediately(self) -> None:
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = self._coordinator(root, theory=theory)
            result = coordinator.submit_narrative(NARRATIVE, turn_id="user-1")

            self.assertEqual(result.status, "awaiting_next_narrative")
            self.assertIsNone(result.error_code)
            self.assertEqual(result.response.kind, "question")
            self.assertEqual(result.state.pending_candidate_ids, ())
            self.assertEqual(len(result.state.confirmed_facts.active_facts()), 1)
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(theory.calls, 0)
            self.assertTrue(any(
                event.event_type == "fact_accepted_by_default" for event in result.state.audit_events
            ))

    def test_initial_state_and_unconfirmed_candidate_have_no_inference(self) -> None:
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = self._coordinator(root, theory=theory)
            initial = coordinator.start()
            self.assertIsNone(initial.state.inference_state)
            self.assertEqual(initial.state.inference_status, "not_started")

            candidate_id = self._submit(coordinator)
            self.assertEqual(theory.calls, 0)
            self.assertIn(candidate_id, coordinator.state.pending_candidate_ids)
            safe = json.dumps(coordinator.safe_summary(), ensure_ascii=False)
            self.assertNotIn("项目截止日期提前", safe)
            self.assertNotIn("按时完成", safe)

    def test_persist_opening_commits_greeting_once_and_is_noop_on_resume(self) -> None:
        """``09-26-interview-runs-api``: the web run registry always calls
        ``start(persist_opening=True)`` once per coordinator build (fresh or
        resumed), so the opening line survives as a real transcript turn."""

        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, run_id="persist-opening")
            opening = coordinator.start(persist_opening=True)
            self.assertEqual(len(coordinator.state.turns), 1)
            greeting_turn = coordinator.state.turns[0]
            self.assertEqual(greeting_turn.speaker, "assistant")
            self.assertEqual(greeting_turn.text, opening.response.text)

            # A second call on the very same (still in-memory, not resumed)
            # coordinator must also be a no-op: the registry never does this
            # in practice (one ``start(persist_opening=True)`` per handle
            # build), but the guard's correctness should not depend on that.
            coordinator.start(persist_opening=True)
            self.assertEqual(len(coordinator.state.turns), 1)
            coordinator.close()

            resumed = InterviewCoordinator(
                extractor=DeterministicFactExtractor(),
                theory_adapter=_RecordingTheory(),
                checkpoint_dir=root,
                run_id="persist-opening",
                resume=True,
            )
            # A no-op: the resumed state already has a turn, so the guard
            # (``persist_opening and not self.state.turns``) never re-fires.
            resumed.start(persist_opening=True)
            self.assertEqual(len(resumed.state.turns), 1)
            resumed.close()

    def test_persist_opening_defaults_to_the_unchanged_no_commit_behaviour(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, run_id="default-behaviour")
            coordinator.start()
            self.assertEqual(coordinator.state.turns, ())
            coordinator.close()

    def test_explicit_confirm_enters_inference_and_preserves_turn_boundary(self) -> None:
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = self._coordinator(root, theory=theory)
            candidate_id = self._submit(coordinator)

            result = coordinator.confirm(candidate_id, response_turn_id="response-1")

            self.assertEqual(result.status, "awaiting_next_narrative")
            # The synchronous per-acceptance theory call is retired (PRD R3);
            # judging now runs off the turn path via the (unopened, single
            # event) gate/judge instead of the legacy theory adapter.
            self.assertEqual(result.state.inference_status, "pending")
            self.assertIsNone(result.state.inference_state)
            self.assertEqual(theory.calls, 0)
            verification_turn = next(
                turn for turn in result.state.turns if turn.turn_id == "response-1"
            )
            self.assertEqual(verification_turn.turn_kind, "verification")
            self.assertEqual(result.state.narrative_refs.keys(), {"user-1"})
            self.assertEqual(
                result.state.confirmed_facts.verification_history[-1].response_turn_id,
                "response-1",
            )

    def test_response_turn_id_is_required_unique_and_preserves_request_value(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            candidate_id = self._submit(coordinator)

            missing = coordinator.verify({"action": "confirm", "candidate_id": candidate_id})
            self.assertEqual(missing.error_code, "response_turn_id_required")
            self.assertEqual(coordinator.confirmed_facts.active_facts(), ())

            conflict = coordinator.verify(
                {
                    "action": "confirm",
                    "candidate_id": candidate_id,
                    "response_turn_id": "request-response",
                },
                response_turn_id="argument-response",
            )
            self.assertEqual(conflict.error_code, "response_turn_id_conflict")
            confirmed = coordinator.verify(
                {
                    "action": "confirm",
                    "candidate_id": candidate_id,
                    "response_turn_id": "request-response",
                }
            )
            self.assertEqual(confirmed.state.confirmed_facts.verification_history[-1].response_turn_id, "request-response")

            duplicate = coordinator.deny(candidate_id, response_turn_id="request-response")
            self.assertEqual(duplicate.error_code, "response_turn_id_already_used")
            self.assertEqual(len(coordinator.confirmed_facts.active_facts()), 1)

    def test_deny_pending_and_active_fact_remove_inference_evidence(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            candidate_id = self._submit(coordinator, turn_id="user-2")
            denied_pending = coordinator.deny(candidate_id, response_turn_id="response-1")
            self.assertEqual(denied_pending.state.confirmed_facts.active_facts(), ())
            self.assertIsNone(denied_pending.state.inference_state)

            candidate_id = self._submit(coordinator)
            confirmed = coordinator.confirm(candidate_id, response_turn_id="response-2")
            self.assertEqual(len(confirmed.state.confirmed_facts.active_facts()), 1)
            denied_active = coordinator.deny(candidate_id, response_turn_id="response-3")
            self.assertEqual(denied_active.state.confirmed_facts.active_facts(), ())
            self.assertIsNone(denied_active.state.inference_state)
            self.assertEqual(denied_active.state.inference_status, "not_started")

    def test_correct_creates_auditable_version_and_recomputes(self) -> None:
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = self._coordinator(root, theory=theory)
            candidate_id = self._submit(coordinator)
            result = coordinator.correct(
                candidate_id,
                {"outcome": "提前完成"},
                response_turn_id="response-correct",
            )

            active = result.state.confirmed_facts.active_facts()[0]
            self.assertEqual(active.action, "correct")
            self.assertEqual(active.fact.outcome, "提前完成")
            self.assertEqual(active.fact.source_turns, ("user-1",))
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(result.state.inference_status, "pending")
            self.assertEqual(theory.calls, 0)
            self.assertIn("提前完成", coordinator.store.narrative_path.read_text(encoding="utf-8"))

    def test_structured_verification_operation_is_private_but_safe_summary_is_redacted(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            candidate_id = self._submit(coordinator)
            correction = "只应出现在私有验证审计中的修正"
            result = coordinator.verify(
                {
                    "action": "correct",
                    "candidate_id": candidate_id,
                    "correction": {"outcome": correction},
                    "response_turn_id": "response-structured",
                }
            )

            self.assertIsNone(result.error_code)
            private_text = coordinator.store.narrative_path.read_text(encoding="utf-8")
            self.assertIn("[fact_verification]", private_text)
            self.assertIn(correction, private_text)
            self.assertNotIn(correction, json.dumps(result.to_dict(safe=True), ensure_ascii=False))
            verification_turn = next(
                turn for turn in result.state.turns if turn.turn_id == "response-structured"
            )
            self.assertEqual(verification_turn.turn_kind, "verification")

    def test_confirm_and_retry_never_call_the_legacy_theory_adapter(self) -> None:
        """PRD R3: the synchronous per-acceptance/``:retry`` theory call is retired.

        Judge submit/failure/retry semantics now live in
        ``tests/test_judge_runner.py`` and ``tests/test_deferred_judge_planner.py``;
        this only pins that the legacy theory adapter is never invoked from
        this path any more, and that the confirmed fact and retry both still
        behave normally regardless of what the (unused) theory adapter would do.
        """
        with TemporaryDirectory() as root:
            theory = _RecordingTheory(fail=True)
            coordinator = self._coordinator(root, theory=theory)
            candidate_id = self._submit(coordinator)
            confirmed = coordinator.confirm(candidate_id, response_turn_id="response-1")

            self.assertIsNone(confirmed.error_code)
            self.assertNotEqual(confirmed.response.kind, "error")
            self.assertEqual(confirmed.state.inference_status, "pending")
            self.assertIsNone(confirmed.state.inference_state)
            self.assertEqual(len(confirmed.state.confirmed_facts.active_facts()), 1)
            self.assertEqual(theory.calls, 0)
            restored = coordinator.store.load()
            self.assertEqual(len(restored.confirmed_facts.active_facts()), 1)

            retried = coordinator.retry_inference()
            self.assertIsNone(retried.error_code)
            self.assertEqual(len(retried.state.confirmed_facts.verification_history), 1)
            self.assertEqual(theory.calls, 0)

    def test_theory_provider_request_uses_json_schema_response_format(self) -> None:
        """``RegistryTheoryAdapter`` request-shaping, tested standalone.

        No longer exercised via ``coordinator.confirm(...)`` (PRD R3 retires
        that synchronous call); this adapter and its schema stay importable
        for legacy 24Q/``interactive``/``graph-interactive`` callers.
        """

        class _StrictSchemaResponses:
            def __init__(self, calls: list[dict]) -> None:
                self._calls = calls

            def create(self, **kwargs):
                self._calls.append(kwargs)
                text_format = kwargs.get("text", {}).get("format")
                if not isinstance(text_format, dict) or text_format.get("type") != "json_schema":
                    raise RuntimeError("theory request must send a json_schema response format")
                request = json.loads(kwargs["input"][1]["content"][0]["text"])
                fact_id = request["facts"][0]["confirmation_id"]
                return SimpleNamespace(output_text=json.dumps({
                    "candidate_ranking": ["EIE"],
                    "candidate_scores": {"EIE": 1.0},
                    "supporting_evidence": {"EIE": [fact_id]},
                }))

        class _StrictSchemaClient:
            def __init__(self) -> None:
                self.calls: list[dict] = []
                self.responses = _StrictSchemaResponses(self.calls)

        client = _StrictSchemaClient()
        theory = RegistryTheoryAdapter(client=client, model="theory-test", model_version="theory-test.v1")
        fact_projection = {
            "confirmation_id": "confirmation-1",
            "candidate_id": "candidate-1",
            "event_id": "event-1",
            "revision": 1,
            "situation": "项目截止日期提前",
            "actual_action": "我重新安排了工作",
            "decision_factors": ["时间", "范围"],
            "outcome": "按时完成",
            "source_turns": ["user-1"],
            "conversation_id": "conversation-test",
            "verification_status": "user_confirmed",
        }

        result = theory.infer([fact_projection])

        self.assertEqual(result["candidate_ranking"], ("EIE",))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0]["text"]["format"]["type"], "json_schema")

    def test_confirm_never_invokes_the_legacy_theory_adapter_across_multiple_events(self) -> None:
        class _FlakyTheory:
            version = "flaky-theory.v1"

            def __init__(self) -> None:
                self.calls = 0
                self.should_fail = True

            def infer(self, facts):
                self.calls += 1
                if self.should_fail:
                    raise RuntimeError("theory provider unavailable")
                fact_id = next(iter(facts))["confirmation_id"]
                return {
                    "candidate_ranking": ["EIE"],
                    "candidate_scores": {"EIE": 1.0},
                    "supporting_evidence": {"EIE": [fact_id]},
                }

        with TemporaryDirectory() as root:
            theory = _FlakyTheory()
            coordinator = self._coordinator(root, theory=theory)
            candidate_id = self._submit(coordinator)

            first = coordinator.confirm(candidate_id, response_turn_id="response-1")
            self.assertIsNone(first.error_code)
            self.assertNotEqual(first.response.kind, "error")
            self.assertEqual(first.state.status, "awaiting_next_narrative")
            self.assertEqual(first.state.inference_status, "pending")
            self.assertIsNone(first.state.inference_state)
            self.assertEqual(len(first.state.confirmed_facts.active_facts()), 1)
            self.assertEqual(coordinator.store.load().inference_status, "pending")

            theory.should_fail = False
            second_id = self._submit(
                coordinator,
                turn_id="user-2",
            )
            second = coordinator.confirm(second_id, response_turn_id="response-2")
            self.assertIsNone(second.error_code)
            self.assertEqual(second.state.inference_status, "pending")
            self.assertEqual(theory.calls, 0)

    def test_cli_prints_status_line_only_for_error_responses(self) -> None:
        with TemporaryDirectory() as root:
            stdout = io.StringIO()
            stderr = io.StringIO()
            env = {"SOCIONICS_INTERVIEW_ADAPTER": "fake", "SOCIONICS_CHECKPOINT_DIR": root}
            with patch.dict(os.environ, env), patch("builtins.input", side_effect=["是的", ":quit"]):
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = cli_main([
                        "interview",
                        "--run-id",
                        "cli-status-test",
                    ])
            self.assertEqual(code, 2)
            self.assertNotIn("[状态]", stderr.getvalue())

    def test_resume_restores_pending_candidate_and_context(self) -> None:
        with TemporaryDirectory() as root:
            context = ConversationContext(style="concise", pressure_level="elevated")
            coordinator = self._coordinator(root, context=context, run_id="resume-run")
            candidate_id = self._submit(coordinator)
            resumed = InterviewCoordinator.resume(
                checkpoint_dir=root,
                run_id="resume-run",
                extractor=DeterministicFactExtractor(),
                theory_adapter=_RecordingTheory(),
            )

            self.assertEqual(resumed.pending_candidates[0].candidate_id, candidate_id)
            self.assertEqual(resumed.state.conversation_context.style, "concise")
            self.assertEqual(resumed.state.conversation_context.pressure_level, "elevated")
            self.assertIn(candidate_id, resumed.start().response.candidate_ids)

    def test_context_updates_on_commit_and_resume_uses_checkpoint_context(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, run_id="context-run")
            self._submit(
                coordinator,
            )
            updated = coordinator.submit_narrative(
                "情境：新的项目。行动：调整计划。因素：时间。结果：完成。",
                turn_id="user-2",
                context={"style": "concise", "pressure_level": "elevated"},
            )
            self.assertIsNone(updated.error_code)
            # The manually seeded pending candidate is untouched; the newly
            # submitted complete event accepts immediately instead.
            self.assertEqual(len(coordinator.pending_candidates), 1)
            self.assertEqual(len(coordinator.confirmed_facts.active_facts()), 1)
            self.assertEqual(coordinator.context.style, "concise")
            self.assertEqual(coordinator.state.conversation_context.pressure_level, "elevated")

            resumed = InterviewCoordinator.resume(
                checkpoint_dir=root,
                run_id="context-run",
                extractor=DeterministicFactExtractor(),
                theory_adapter=_RecordingTheory(),
            )
            self.assertEqual(resumed.context.style, "concise")
            self.assertEqual(resumed.context.pressure_level, "elevated")

    def test_renderer_uses_safe_chinese_defaults_and_pauses_crisis_without_diagnosis(self) -> None:
        renderer = ConversationRenderer()
        intent = QuestionIntent(
            goal="obtain a user-confirmed event fact",
            missing_fact="EIE type conclusion",
            preferred_context="a recent comparable situation",
            question_mode="clarify",
            avoid=("personality labels",),
        )
        warm = renderer.render(intent, ConversationContext(style="warm"))
        concise = renderer.render(intent, ConversationContext(style="concise"))
        crisis = renderer.render(intent, ConversationContext(crisis=True))

        self.assertEqual(warm.kind, "question")
        self.assertEqual(concise.kind, "question")
        self.assertNotIn("EIE", warm.text)
        self.assertNotIn("a recent comparable situation", warm.text)
        self.assertEqual(warm.text.count("？"), 1)
        self.assertEqual(concise.text.count("？"), 1)
        self.assertTrue(crisis.paused)
        self.assertEqual(crisis.kind, "support_pause")
        self.assertNotIn("诊断", crisis.text)

        ended = renderer.render(
            QuestionIntent(
                goal="结束访谈",
                missing_fact="不再追问",
                preferred_context="当前",
                question_mode="end",
            ),
            ConversationContext(),
        )
        self.assertEqual(ended.kind, "end")
        self.assertFalse(ended.paused)

    def test_cli_help_identifies_new_and_legacy_paths(self) -> None:
        root = Path(__file__).parents[1]
        new_help = subprocess.run(
            [sys.executable, "-m", "socionics_agent", "interview", "--help"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(new_help.returncode, 0, new_help.stderr)
        # The `interview` command runs the free-conversation coordinator (the graded path).
        self.assertIn("free-conversation interview", " ".join(new_help.stdout.split()).lower())
        self.assertIn("old 24Q checkpoints are not migrated", " ".join(new_help.stdout.split()))

        old_help = subprocess.run(
            [sys.executable, "-m", "socionics_agent", "--help"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(old_help.returncode, 0, old_help.stderr)
        self.assertIn("legacy 24Q compatibility", old_help.stdout)


if __name__ == "__main__":
    unittest.main()
