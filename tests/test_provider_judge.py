"""``ProviderJudge`` request/response contract and coordinator wiring.

Closes the gap noted in ``.trellis/tasks/09-19-deferred-judge-planner``:
``--adapter openai`` previously had no provider-backed judge, so the judge
never ran outside deterministic fixtures. See ``judge.py``'s ``ProviderJudge``
and ``orchestrator.py``'s judge default-selection rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from tempfile import TemporaryDirectory
import unittest

from socionics_agent import model_a
from socionics_agent.adapters import AdapterError
from socionics_agent.facts import ConfirmedFacts
from socionics_agent.interview.extractor import DeterministicFactExtractor, ProviderFactExtractor
from socionics_agent.interview.judge import (
    JUDGE_OUTPUT_JSON_SCHEMA,
    DeterministicJudge,
    ProviderJudge,
    _validate_judgement,
    build_request,
)
from socionics_agent.interview.observations import build_profile
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.theory import DeterministicTheoryAdapter

from tests.test_deferred_judge_planner import (
    _EVENT_PLAN,
    _audit_types,
    _coordinator,
    _EventDriver,
)
from tests.test_reasoning_effort_config import _RecordingClient


@dataclass(frozen=True, slots=True)
class _StubState:
    element_observations: tuple
    confirmed_facts: ConfirmedFacts


def _empty_request() -> dict:
    state = _StubState(element_observations=(), confirmed_facts=ConfirmedFacts())
    profile = build_profile(state.element_observations, state.confirmed_facts, {})
    return build_request(state, profile, None)


def _pairwise_dict(a: str, b: str) -> dict:
    element, pos_a, pos_b = model_a.contrast(a, b)[0]
    return {
        "a": a, "b": b, "distinguishing_element": element,
        "contrast": {"pos_a": pos_a, "pos_b": pos_b}, "evidence_observation_ids": ["obs-1"],
    }


_VALID_RESPONSE = {
    "top3": [{"type": "ILE", "score": 0.7}, {"type": "LII", "score": 0.5}, {"type": "ESE", "score": 0.3}],
    "pairwise": [_pairwise_dict("ILE", "LII"), _pairwise_dict("LII", "ESE")],
    "confidence": 0.6,
    "undecided_between": None,
    "cited_observation_ids": ["obs-1"],
    "notes_zh": "示例判断",
}


class ProviderJudgeRequestTests(unittest.TestCase):
    def test_request_uses_strict_json_schema_and_orders_theory_tables_first(self) -> None:
        client = _RecordingClient(_VALID_RESPONSE)
        judge = ProviderJudge(client, model="fixture-judge")
        judge.infer(_empty_request())
        kwargs = client.responses.calls[-1]

        text_format = kwargs["text"]["format"]
        self.assertEqual(text_format["type"], "json_schema")
        self.assertTrue(text_format["strict"])
        self.assertEqual(text_format["schema"], JUDGE_OUTPUT_JSON_SCHEMA)

        messages = kwargs["input"]
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")
        serialized = messages[1]["content"]
        self.assertIsInstance(serialized, str)
        self.assertLess(serialized.index('"theory_tables"'), serialized.index('"element_profile"'))

    def test_model_kwarg_is_forwarded(self) -> None:
        client = _RecordingClient(_VALID_RESPONSE)
        judge = ProviderJudge(client, model="fixture-judge")
        judge.infer(_empty_request())
        self.assertEqual(client.responses.calls[-1]["model"], "fixture-judge")


class ProviderJudgeResponseParsingTests(unittest.TestCase):
    def test_valid_response_parses_into_a_judgement(self) -> None:
        client = _RecordingClient(_VALID_RESPONSE)
        judge = ProviderJudge(client, model="fixture-judge")
        raw = judge.infer(_empty_request())
        judgement = _validate_judgement(raw, live_observation_ids={"obs-1"}, source_profile_digest="digest-1")
        self.assertEqual(judgement.top1, "ILE")
        self.assertEqual(judgement.top2, "LII")

    def test_sdk_exception_becomes_a_judge_provider_error(self) -> None:
        class _RaisingResponses:
            def create(self, **kwargs):
                raise RuntimeError("boom")

        class _RaisingClient:
            responses = _RaisingResponses()

        judge = ProviderJudge(_RaisingClient(), model="fixture-judge")
        with self.assertRaises(AdapterError) as ctx:
            judge.infer(_empty_request())
        self.assertEqual(ctx.exception.code, "judge_provider_error")


class ProviderJudgeFailureAuditTests(unittest.TestCase):
    def test_provider_judge_failure_is_audited_with_its_own_safe_code(self) -> None:
        class _RaisingResponses:
            def create(self, **kwargs):
                raise RuntimeError("boom")

        class _RaisingClient:
            responses = _RaisingResponses()

        judge = ProviderJudge(_RaisingClient(), model="fixture-judge")
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, judge=judge, run_id="provider-judge-failure")
            self.addCleanup(coordinator.close)
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            after_failure = driver.submit(life_domain="other", elements=())
            self.assertIn("judgement_failed", _audit_types(after_failure.state))
            audit = next(
                event for event in after_failure.state.audit_events if event.event_type == "judgement_failed"
            )
            self.assertEqual(audit.error_code, "judge_provider_error")


class CoordinatorDefaultJudgeSelectionTests(unittest.TestCase):
    def test_provider_backed_extractor_defaults_the_judge_to_a_provider_call(self) -> None:
        client = _RecordingClient(_VALID_RESPONSE)
        extractor = ProviderFactExtractor(client, model="fixture-extractor")
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(
                extractor=extractor,
                theory_adapter=DeterministicTheoryAdapter(),
                checkpoint_dir=root,
                run_id="default-judge-provider",
            )
            self.addCleanup(coordinator.close)
            self.assertIsInstance(coordinator.judge, ProviderJudge)
            self.assertIs(coordinator.judge.client, client)
            self.assertEqual(coordinator.judge.model, "fixture-extractor")

    def test_deterministic_extractor_defaults_the_judge_to_deterministic(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(
                extractor=DeterministicFactExtractor(),
                checkpoint_dir=root,
                run_id="default-judge-deterministic",
            )
            self.addCleanup(coordinator.close)
            self.assertIsInstance(coordinator.judge, DeterministicJudge)

    def test_explicit_judge_argument_always_wins(self) -> None:
        client = _RecordingClient(_VALID_RESPONSE)
        extractor = ProviderFactExtractor(client, model="fixture-extractor")
        explicit_judge = DeterministicJudge()
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(
                extractor=extractor,
                theory_adapter=DeterministicTheoryAdapter(),
                judge=explicit_judge,
                checkpoint_dir=root,
                run_id="default-judge-explicit",
            )
            self.addCleanup(coordinator.close)
            self.assertIs(coordinator.judge, explicit_judge)


class AdapterIdentityResumeCompatibilityTests(unittest.TestCase):
    def test_adapter_identity_gains_a_judge_key_without_breaking_resume(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(
                extractor=DeterministicFactExtractor(),
                checkpoint_dir=root,
                run_id="adapter-identity-compat",
            )
            self.assertIn("judge", coordinator.state.adapter_identity)
            coordinator.close()

            # Simulate a checkpoint written before "judge" existed on
            # adapter_identity: identity comparison only ever checked
            # extractor/theory (orchestrator._check_identity), so dropping
            # the key must not block resume.
            from socionics_agent.interview.store import PrivateInterviewStore

            store = PrivateInterviewStore(root, "adapter-identity-compat")
            state = store.load()
            old_identity = {key: value for key, value in state.adapter_identity.items() if key != "judge"}
            from dataclasses import replace

            store.save(replace(state, adapter_identity=old_identity))

            # Resuming must not raise despite the missing "judge" key: only
            # extractor/theory are ever compared (orchestrator._check_identity).
            resumed = InterviewCoordinator.resume(
                checkpoint_dir=root,
                run_id="adapter-identity-compat",
                extractor=DeterministicFactExtractor(),
            )
            self.addCleanup(resumed.close)
            self.assertNotIn("judge", resumed.state.adapter_identity)
            self.assertIn("judge", resumed._adapter_identity())


if __name__ == "__main__":
    unittest.main()
