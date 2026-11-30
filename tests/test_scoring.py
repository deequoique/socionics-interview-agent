from __future__ import annotations

import json
import unittest

from socionics_agent.constants import SCORING_TOOL_PROTOCOL_VERSION, SOCIONICS_TYPES
from socionics_agent.errors import SchemaError, ValidationError
from socionics_agent.loop import (
    DeterministicScoringToolCallingAdapter,
    ToolLoop,
)
from socionics_agent.policy import (
    ScoredFullReplayPolicy,
)
from socionics_agent.schemas import (
    QuestionBank,
    RunState,
)
from socionics_agent.scoring import EvidenceScoringConfig, EvidenceScoringRules
from socionics_agent.state_store import InMemoryCheckpointStore
from socionics_agent.tools import ReplayAnswerSource, ToolCall, ToolExecutor

from tests.helpers import complete_case


def _executor(policy=None, *, batch_size: int = 1):
    case = complete_case("r_scoring_tests_0123456789")
    state = RunState.new(
        run_id="run_scoring_tests",
        protocol_version=SCORING_TOOL_PROTOCOL_VERSION,
        model_version="scoring-test-model",
        mode="adaptive_24q_tools",
    )
    resolved = policy or ScoredFullReplayPolicy(
        initial_batch_size=batch_size,
        max_batch_size=batch_size,
    )
    return ToolExecutor(
        question_bank=QuestionBank.default(),
        state=state,
        answer_source=ReplayAnswerSource(case),
        checkpoint_store=InMemoryCheckpointStore(),
        initial_batch_size=batch_size,
        max_batch_size=batch_size,
        policy=resolved,
    )


def _ranking(leader: str) -> list[str]:
    return [leader] + [candidate for candidate in SOCIONICS_TYPES if candidate != leader]


def _stability_state() -> RunState:
    config = EvidenceScoringConfig(
        min_leader_score=3,
        min_margin=2,
        min_stable_batches=2,
    )
    return _executor(
        ScoredFullReplayPolicy(
            initial_batch_size=1,
            max_batch_size=1,
            scoring_config=config,
        ),
    ).state


def _set_leader(
    state: RunState,
    *,
    leader_score: float = 4,
    runner_score: float = 1,
    status: str = "active",
    aligned: bool = True,
) -> None:
    state.candidate_ledger["IEE"].score = leader_score
    state.candidate_ledger["IEE"].status = status
    state.candidate_ledger["ILI"].score = runner_score
    state.candidate_ledger["ILI"].status = "active"
    state.candidate_ranking = _ranking("IEE" if aligned else "ILI")


class EvidenceScoringRulesTests(unittest.TestCase):
    def test_config_is_frozen_and_validated(self) -> None:
        config = EvidenceScoringConfig(min_leader_score=4, min_margin=1, min_stable_batches=3)
        self.assertEqual(config.to_dict()["min_leader_score"], 4)
        with self.assertRaises(ValueError):
            EvidenceScoringConfig(min_leader_score=0)
        with self.assertRaises(ValueError):
            EvidenceScoringConfig(score_deltas=(1, 1))

    def test_scoring_checkpoint_rejects_nonzero_score_without_history(self) -> None:
        state = RunState.new(
            run_id="run_empty_score_history",
            protocol_version=SCORING_TOOL_PROTOCOL_VERSION,
            model_version="scoring-test-model",
            mode="adaptive_24q_tools",
        )
        state.candidate_ledger["IEE"].score = 999
        payload = state.to_dict(include_reasoning=True)
        with self.assertRaises(ValidationError):
            RunState.from_dict(payload)

    def test_support_score_is_persisted_with_answer_and_evidence_ids(self) -> None:
        executor = _executor()
        self.assertTrue(executor.execute(ToolCall(
            "score-ask", "ask_questions", {
                "question_ids": ["q01"],
                "discrimination_intent": {"candidate_scope": ["IEE"], "observation_target": "fixture"},
            },
        )).ok)
        answer_id = executor.state.answered_answer_ids[0]
        observed = executor.execute(ToolCall(
            "score-observe", "record_observations", {"observations": [{
                "answer_id": answer_id,
                "observation": "synthetic support",
                "effect": "supports",
                "candidate_scope": ["IEE"],
            }]},
        ))
        evidence_id = observed.result["evidence_ids"][0]
        scored = executor.execute(ToolCall(
            "score-revise", "revise_candidates", {"changes": [{
                "candidate_type": "IEE",
                "score_delta": 2,
                "support_evidence_ids": [evidence_id],
                "reason": "synthetic fixture evidence",
            }]},
        ))
        self.assertTrue(scored.ok)
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 2)
        application = executor.state.score_application_history[0]
        self.assertEqual(application["candidate_type"], "IEE")
        self.assertEqual(application["answer_ids"], [answer_id])
        self.assertEqual(application["evidence_ids"], [evidence_id])
        restored = RunState.from_dict(executor.state.to_dict(include_reasoning=True))
        self.assertEqual(restored.score_application_history, executor.state.score_application_history)

    def test_multiple_observations_from_one_answer_form_one_score_application(self) -> None:
        executor = _executor()
        executor.execute(ToolCall(
            "multi-evidence-ask", "ask_questions", {
                "question_ids": ["q01"],
                "discrimination_intent": {
                    "candidate_scope": ["IEE"],
                    "observation_target": "fixture",
                },
            },
        ))
        answer_id = executor.state.answered_answer_ids[0]
        observed = executor.execute(ToolCall(
            "multi-evidence-observe", "record_observations", {"observations": [
                {
                    "answer_id": answer_id,
                    "observation": "first support",
                    "effect": "supports",
                    "candidate_scope": ["IEE"],
                },
                {
                    "answer_id": answer_id,
                    "observation": "second support",
                    "effect": "supports",
                    "candidate_scope": ["IEE"],
                },
            ]},
        ))
        evidence_ids = observed.result["evidence_ids"]
        scored = executor.execute(ToolCall(
            "multi-evidence-score", "revise_candidates", {"changes": [{
                "candidate_type": "IEE",
                "score_delta": 2,
                "support_evidence_ids": evidence_ids,
                "reason": "two observations ground one score",
            }]},
        ))
        self.assertTrue(scored.ok)
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 2)
        self.assertEqual(len(executor.state.score_application_history), 1)
        application = executor.state.score_application_history[0]
        self.assertEqual(application.answer_ids, (answer_id,))
        self.assertEqual(set(application.evidence_ids), set(evidence_ids))

    def test_direction_and_reason_validation_are_safe(self) -> None:
        executor = _executor()
        executor.execute(ToolCall(
            "direction-ask", "ask_questions", {
                "question_ids": ["q01"],
                "discrimination_intent": {"candidate_scope": ["IEE"], "observation_target": "fixture"},
            },
        ))
        answer_id = executor.state.answered_answer_ids[0]
        ambiguous = executor.execute(ToolCall(
            "ambiguous-observe", "record_observations", {"observations": [{
                "answer_id": answer_id,
                "observation": "synthetic ambiguity",
                "effect": "ambiguous",
                "candidate_scope": ["IEE"],
            }]},
        ))
        evidence_id = ambiguous.result["evidence_ids"][0]
        invalid = executor.execute(ToolCall(
            "ambiguous-score", "revise_candidates", {"changes": [{
                "candidate_type": "IEE",
                "score_delta": 1,
                "support_evidence_ids": [evidence_id],
                "reason": "must be rejected",
            }]},
        ))
        self.assertFalse(invalid.ok)
        self.assertEqual(invalid.error_code, "evidence_effect_mismatch")
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 0)

        # No evidence and no reason must not become a hidden score mutation.
        no_reason = executor.execute(ToolCall(
            "no-reason-score", "revise_candidates", {"changes": [{
                "candidate_type": "IEE", "score_delta": 1,
            }]},
        ))
        self.assertFalse(no_reason.ok)
        self.assertEqual(no_reason.error_code, "score_evidence_mismatch")

    def test_new_evidence_for_an_old_answer_cannot_score_twice(self) -> None:
        executor = _executor()
        executor.execute(ToolCall(
            "dedup-ask", "ask_questions", {
                "question_ids": ["q01"],
                "discrimination_intent": {"candidate_scope": ["IEE"], "observation_target": "fixture"},
            },
        ))
        answer_id = executor.state.answered_answer_ids[0]
        first = executor.execute(ToolCall(
            "dedup-observe-1", "record_observations", {"observations": [{
                "answer_id": answer_id, "observation": "first", "effect": "supports", "candidate_scope": ["IEE"],
            }]},
        ))
        evidence_one = first.result["evidence_ids"][0]
        executor.execute(ToolCall(
            "dedup-score-1", "revise_candidates", {"changes": [{
                "candidate_type": "IEE", "score_delta": 1,
                "support_evidence_ids": [evidence_one], "reason": "first score",
            }]},
        ))
        second = executor.execute(ToolCall(
            "dedup-observe-2", "record_observations", {"observations": [{
                "answer_id": answer_id, "observation": "regenerated", "effect": "supports", "candidate_scope": ["IEE"],
            }]},
        ))
        evidence_two = second.result["evidence_ids"][0]
        duplicate = executor.execute(ToolCall(
            "dedup-score-2", "revise_candidates", {"changes": [{
                "candidate_type": "IEE", "score_delta": 2,
                "support_evidence_ids": [evidence_two], "reason": "must not score again",
            }]},
        ))
        self.assertFalse(duplicate.ok)
        self.assertEqual(duplicate.error_code, "already_scored_answer")
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 1)
        self.assertEqual(len(executor.state.score_application_history), 1)

    def test_invalid_second_update_rolls_back_first_update(self) -> None:
        executor = _executor()
        executor.execute(ToolCall(
            "atomic-ask", "ask_questions", {
                "question_ids": ["q01"],
                "discrimination_intent": {"candidate_scope": ["IEE", "IEI"], "observation_target": "fixture"},
            },
        ))
        answer_id = executor.state.answered_answer_ids[0]
        observed = executor.execute(ToolCall(
            "atomic-observe", "record_observations", {"observations": [{
                "answer_id": answer_id, "observation": "support", "effect": "supports", "candidate_scope": ["IEE"],
            }]},
        ))
        evidence_id = observed.result["evidence_ids"][0]
        invalid = executor.execute(ToolCall(
            "atomic-score", "revise_candidates", {"changes": [
                {
                    "candidate_type": "IEE", "score_delta": 2,
                    "support_evidence_ids": [evidence_id], "reason": "first update",
                },
                {
                    "candidate_type": "IEI", "score_delta": 1,
                    "support_evidence_ids": ["unknown-evidence"], "reason": "invalid second update",
                },
            ]},
        ))
        self.assertFalse(invalid.ok)
        self.assertEqual(invalid.error_code, "unknown_evidence")
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 0)
        self.assertEqual(executor.state.score_application_history, [])

    def test_idempotent_score_replay_does_not_append_application(self) -> None:
        executor = _executor()
        self.assertTrue(executor.execute(ToolCall(
            "replay-ask", "ask_questions", {
                "question_ids": ["q01"],
                "discrimination_intent": {"candidate_scope": ["IEE"], "observation_target": "fixture"},
            },
        )).ok)
        answer_id = executor.state.answered_answer_ids[0]
        observed = executor.execute(ToolCall(
            "replay-observe", "record_observations", {"observations": [{
                "answer_id": answer_id,
                "observation": "synthetic support",
                "effect": "supports",
                "candidate_scope": ["IEE"],
            }]},
        ))
        evidence_id = observed.result["evidence_ids"][0]
        score_call = ToolCall(
            "replay-score", "revise_candidates", {"changes": [{
                "candidate_type": "IEE",
                "score_delta": 2,
                "support_evidence_ids": [evidence_id],
                "reason": "synthetic idempotency fixture",
            }]},
        )
        first = executor.execute(score_call)
        replay = executor.execute(score_call)
        self.assertTrue(first.ok)
        self.assertTrue(replay.ok)
        self.assertEqual(replay.result, first.result)
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 2)
        self.assertEqual(len(executor.state.score_application_history), 1)

    def test_checkpoint_rejects_malformed_score_and_ledger_history(self) -> None:
        executor = _executor()
        self.assertTrue(executor.execute(ToolCall(
            "checkpoint-ask", "ask_questions", {
                "question_ids": ["q01"],
                "discrimination_intent": {"candidate_scope": ["IEE"], "observation_target": "fixture"},
            },
        )).ok)
        answer_id = executor.state.answered_answer_ids[0]
        observed = executor.execute(ToolCall(
            "checkpoint-observe", "record_observations", {"observations": [{
                "answer_id": answer_id,
                "observation": "synthetic support",
                "effect": "supports",
                "candidate_scope": ["IEE"],
            }]},
        ))
        evidence_id = observed.result["evidence_ids"][0]
        self.assertTrue(executor.execute(ToolCall(
            "checkpoint-score", "revise_candidates", {"changes": [{
                "candidate_type": "IEE",
                "score_delta": 2,
                "support_evidence_ids": [evidence_id],
                "reason": "synthetic checkpoint fixture",
            }]},
        )).ok)
        payload = executor.state.to_dict(include_reasoning=True)

        malformed_delta = json.loads(json.dumps(payload))
        malformed_delta["score_application_history"][0]["score_delta"] = 99
        with self.assertRaises((SchemaError, ValidationError)):
            RunState.from_dict(malformed_delta)

        inconsistent_total = json.loads(json.dumps(payload))
        inconsistent_total["candidate_ledger"]["IEE"]["score"] = 999
        with self.assertRaises((SchemaError, ValidationError)):
            RunState.from_dict(inconsistent_total)

        inconsistent_answers = json.loads(json.dumps(payload))
        inconsistent_answers["candidate_ledger"]["IEE"]["scored_answer_ids"] = []
        with self.assertRaises((SchemaError, ValidationError)):
            RunState.from_dict(inconsistent_answers)

        unknown_evidence = json.loads(json.dumps(payload))
        unknown_evidence["score_application_history"][0]["evidence_ids"] = ["ev_missing"]
        with self.assertRaises((SchemaError, ValidationError)):
            RunState.from_dict(unknown_evidence)

    def test_checkpoint_rejects_first_convergence_not_in_history(self) -> None:
        result = ToolLoop(
            QuestionBank.default(),
            DeterministicScoringToolCallingAdapter(batch_size=3, scenario="steady_convergence"),
            checkpoint_store=InMemoryCheckpointStore(),
            initial_batch_size=3,
            max_batch_size=3,
            policy=ScoredFullReplayPolicy(),
        ).run(complete_case("r_first_convergence_checkpoint_012345"))
        payload = result.state.to_dict(include_reasoning=True)
        self.assertTrue(payload["convergence_history"])

        missing_first = json.loads(json.dumps(payload))
        missing_first["first_convergence"] = None
        with self.assertRaises((SchemaError, ValidationError)):
            RunState.from_dict(missing_first)

        wrong_first = json.loads(json.dumps(payload))
        wrong_first["first_convergence"] = dict(wrong_first["convergence_history"][-1])
        with self.assertRaises((SchemaError, ValidationError)):
            RunState.from_dict(wrong_first)

    def test_stability_resets_for_mismatch_exclusion_reintroduction_and_tie(self) -> None:
        cases = ("ranking mismatch", "soft exclusion", "reintroduction", "tie")
        for case in cases:
            with self.subTest(case=case):
                state = _stability_state()
                rules = EvidenceScoringRules(
                    EvidenceScoringConfig(min_leader_score=3, min_margin=2, min_stable_batches=2)
                )
                _set_leader(state)
                first = rules.record_convergence(state, batch_id=f"batch_{case.replace(' ', '_')}_1")
                self.assertEqual(first["stable_leader_batches"], 1)

                if case == "ranking mismatch":
                    _set_leader(state, aligned=False)
                elif case == "soft exclusion":
                    _set_leader(state, status="soft_excluded")
                elif case == "reintroduction":
                    _set_leader(state, status="reintroduced")
                else:
                    _set_leader(state, leader_score=4, runner_score=4)
                broken = rules.record_convergence(state, batch_id=f"batch_{case.replace(' ', '_')}_2")

                self.assertEqual(broken["stable_leader_batches"], 0)
                if case == "ranking mismatch":
                    self.assertIn("ranking_top1_mismatch", broken["blockers"])
                elif case == "soft exclusion":
                    self.assertIn("leader_excluded", broken["blockers"])
                elif case == "tie":
                    self.assertIsNone(broken["leader_type"])
                    self.assertEqual(broken["tied_leaders"], ["IEE", "ILI"])
                    self.assertEqual(broken["runner_up_score"], 4.0)
                    self.assertEqual(broken["margin"], 0.0)
                elif case == "reintroduction":
                    self.assertIn("leader_not_active", broken["blockers"])



if __name__ == "__main__":
    unittest.main()
