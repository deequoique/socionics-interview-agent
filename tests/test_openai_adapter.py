from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from socionics_agent.adapters import AdapterError
from socionics_agent.constants import SOCIONICS_TYPES
from socionics_agent.openai_adapter import (
    OpenAIResponsesAdapter,
    OpenAIResponsesBaselineAdapter,
    _base_url_from_env,
    agent_response_json_schema,
    baseline_response_json_schema,
)
from socionics_agent.baselines import run_baseline
from socionics_agent.protocol import frozen_protocol
from socionics_agent.schemas import AdapterRequest, QuestionBank, RunState
from tests.helpers import complete_case


class _Response:
    def __init__(self, value):
        self.output_text = json.dumps(value)
        self.usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
        self.id = "response_fixture"


class _Responses:
    def __init__(self, value):
        self.value = value
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return _Response(self.value)


class _Client:
    def __init__(self, value):
        self.responses = _Responses(value)


class _ProviderStatusError(Exception):
    status_code = 502


def _request() -> AdapterRequest:
    bank = QuestionBank.default()
    state = RunState.new(
        run_id="run_openai_test",
        protocol_version="a1-skeleton.v0.1",
        model_version="test-model",
    )
    return AdapterRequest(
        run_id=state.run_id,
        respondent_id="r_openai_test",
        protocol_version=state.protocol_version,
        protocol_text=frozen_protocol(),
        question_bank=bank,
        available_questions=bank.questions,
        known_answers=(),
        candidate_ledger=tuple(state.candidate_ledger.values()),
        candidate_ranking=(),
        evidence_ledger=(),
        open_discriminations=(),
        last_answer=None,
    )


class OpenAIAdapterTests(unittest.TestCase):
    def test_full_responses_path_is_normalized(self) -> None:
        with patch.dict(os.environ, {"OPENAI_BASE_URL": "https://proxy.example/v1/responses"}, clear=True):
            self.assertEqual(_base_url_from_env(), "https://proxy.example/v1")

    def test_api_url_alias_is_no_longer_read(self) -> None:
        # C4: API_URL was folded into OPENAI_BASE_URL; the removed alias must
        # never be consulted, even when OPENAI_BASE_URL is unset.
        with patch.dict(os.environ, {"API_URL": "https://proxy.example/v1"}, clear=True):
            self.assertIsNone(_base_url_from_env())

    def test_schema_requires_complete_candidate_ranking(self) -> None:
        ranking = agent_response_json_schema()["properties"]["candidate_ranking"]
        self.assertEqual(ranking["minItems"], 16)
        self.assertEqual(ranking["maxItems"], 16)
        self.assertEqual(set(ranking["items"]["enum"]), set(SOCIONICS_TYPES))

    def test_adapter_uses_structured_outputs_and_disables_storage(self) -> None:
        value = {
            "selected_question_id": "q03",
            "discrimination_intent": {
                "candidate_scope": ["IEE", "ILI"],
                "observation_target": "compare",
            },
            "candidate_ranking": list(reversed(SOCIONICS_TYPES)),
            "evidence": [],
            "candidate_updates": [],
            "open_discriminations": [],
            "agent_would_stop": False,
            "stop_rationale": None,
        }
        client = _Client(value)
        adapter = OpenAIResponsesAdapter(client=client, model="test-model")
        response = adapter.step(_request())
        call = client.responses.calls[0]

        self.assertEqual(response.selected_question_id, "q03")
        self.assertEqual(response.candidate_ranking, tuple(reversed(SOCIONICS_TYPES)))
        self.assertFalse(call["store"])
        self.assertEqual(call["text"]["format"]["type"], "json_schema")
        self.assertTrue(call["text"]["format"]["strict"])
        self.assertNotIn("OPENAI_API_KEY", call["input"])

    def test_provider_status_is_classified_without_exposing_provider_body(self) -> None:
        class FailingResponses:
            def create(self, **kwargs):
                raise _ProviderStatusError("provider body may contain request metadata")

        class FailingClient:
            responses = FailingResponses()

        adapter = OpenAIResponsesAdapter(client=FailingClient(), model="test-model")
        with self.assertRaisesRegex(AdapterError, "HTTP 502") as context:
            adapter.step(_request())
        self.assertEqual(getattr(context.exception, "code", None), "provider_http_502")
        self.assertNotIn("provider body", str(context.exception))

    def test_b0_adapter_is_one_shot_label_free_and_has_no_b1_protocol(self) -> None:
        client = _Client({"candidate_ranking": list(SOCIONICS_TYPES)})
        adapter = OpenAIResponsesBaselineAdapter(client=client, model="test-model", reasoning_effort="low")
        result = run_baseline(
            complete_case(),
            adapter,
            QuestionBank.default(),
            baseline_id="B0",
        )
        call = client.responses.calls[0]
        payload = call["input"]
        self.assertEqual(result.response.candidate_ranking, tuple(SOCIONICS_TYPES))
        self.assertEqual(len(client.responses.calls), 1)
        self.assertFalse(call["store"])
        self.assertNotIn("final_type", payload)
        self.assertNotIn("reference", payload)
        self.assertNotIn("protocol", payload)
        self.assertEqual(adapter.last_usage["total_tokens"], 120)
        self.assertEqual(adapter.last_request_id, "response_fixture")
        schema = baseline_response_json_schema()["properties"]["candidate_ranking"]
        self.assertEqual(schema["minItems"], 16)
        self.assertNotIn("uniqueItems", schema)


if __name__ == "__main__":
    unittest.main()
