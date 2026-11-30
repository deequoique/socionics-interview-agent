from __future__ import annotations

import unittest

from socionics_agent.loop import ToolLoopRequest
from socionics_agent.adapters import AdapterError
from socionics_agent.openai_tools_adapter import (
    OpenAIResponsesToolCallingAdapter,
    parse_responses_tool_calls,
    responses_input,
)
from socionics_agent.policy import BaseFullReplayPolicy, SingleTurnThresholdStopPolicy


class _Response:
    def __init__(self, output, usage=None, response_id=None):
        self.output = output
        self.output_text = ""
        self.usage = usage
        self.id = response_id


class _Responses:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


class _Client:
    def __init__(self, response):
        self.responses = _Responses(response)


class _UsageObject:
    input_tokens = 11
    output_tokens = 7
    total_tokens = 18


class _HttpFailure(Exception):
    status_code = 503


class _Event:
    def __init__(self, event_type, response=None, item=None, delta=None):
        self.type = event_type
        self.response = response
        self.item = item
        self.delta = delta


def _request() -> ToolLoopRequest:
    return ToolLoopRequest(
        run_id="run_tool_adapter_test",
        respondent_id="r_tool_adapter_test",
        protocol_version="a1-tools.v0.2",
        protocol_text="Use the tools.",
        state_summary={"phase": "selecting_seed", "remaining_question_ids": ["q01"]},
        tools=BaseFullReplayPolicy().tool_definitions(),
        tool_results=(),
    )


class OpenAIToolsAdapterTests(unittest.TestCase):
    def test_single_turn_observation_schema_is_strict_complete(self) -> None:
        definitions = SingleTurnThresholdStopPolicy().tool_definitions()
        submit = next(item for item in definitions if item["name"] == "submit_turn_decision")
        observation = submit["parameters"]["properties"]["observations"]["items"]
        self.assertEqual(set(observation["required"]), set(observation["properties"]))
        self.assertIn("observable_features", observation["required"])
        self.assertIn("information_features", observation["required"])
        self.assertIn("information_judgment", submit["parameters"]["properties"])
        self.assertNotIn("language_signals", observation["properties"])

    def test_parses_multiple_function_calls_in_provider_order(self) -> None:
        response = _Response(
            [
                {"type": "function_call", "name": "inspect_state", "call_id": "c1", "arguments": "{}"},
                {"type": "function_call", "name": "ask_questions", "call_id": "c2", "arguments": "{}"},
            ]
        )
        parsed = parse_responses_tool_calls(response)
        self.assertEqual(len(parsed.tool_calls), 2)
        self.assertEqual(parsed.tool_calls[0].call_id, "c1")
        self.assertEqual(parsed.tool_calls[1].call_id, "c2")

    def test_uses_responses_function_call_contract(self) -> None:
        client = _Client(
            _Response(
                [{"type": "function_call", "name": "list_remaining_questions", "call_id": "c1", "arguments": "{}"}]
            )
        )
        adapter = OpenAIResponsesToolCallingAdapter(client=client, model="test-model", max_output_tokens=512)
        result = adapter.respond(_request())
        call = client.responses.calls[0]
        self.assertEqual(result.tool_calls[0].name, "list_remaining_questions")
        self.assertFalse(call["store"])
        self.assertEqual(call["tool_choice"], "required")
        self.assertFalse(call["parallel_tool_calls"])
        self.assertEqual(call["input"][0]["role"], "user")

    def test_missing_policy_tools_are_rejected_without_fallback(self) -> None:
        client = _Client(_Response([]))
        adapter = OpenAIResponsesToolCallingAdapter(client=client, model="test-model")
        request = _request()
        request = ToolLoopRequest(**{**request.to_dict(), "tools": ()})
        with self.assertRaises(AdapterError) as raised:
            adapter.respond(request)
        self.assertEqual(raised.exception.code, "invalid_tool_request")
        self.assertEqual(client.responses.calls, [])

    def test_function_call_output_is_sent_as_next_input_item(self) -> None:
        request = _request()
        request = ToolLoopRequest(
            **{**request.to_dict(), "tools": BaseFullReplayPolicy().tool_definitions(), "tool_results": ({"call_id": "c1", "ok": True, "result": {"status": "ok"}, "_function_call": {"name": "inspect_state", "call_id": "c1", "arguments": {}}},)}
        )
        items = responses_input(request)
        self.assertEqual(items[-2]["type"], "function_call")
        self.assertEqual(items[-2]["name"], "inspect_state")
        self.assertEqual(items[-1]["type"], "function_call_output")
        self.assertEqual(items[-1]["call_id"], "c1")

    def test_sdk_usage_object_is_reduced_to_safe_counters(self) -> None:
        client = _Client(
            _Response(
                [{"type": "function_call", "name": "select_question", "call_id": "c1", "arguments": "{}"}],
                usage=_UsageObject(),
                response_id="response-1",
            )
        )
        adapter = OpenAIResponsesToolCallingAdapter(client=client, model="test-model")
        adapter.respond(_request())
        self.assertEqual(
            adapter.last_usage,
            {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18},
        )
        self.assertEqual(adapter.last_request_id, "response-1")

    def test_http_status_survives_adapter_error_without_provider_body(self) -> None:
        class _FailingResponses:
            def create(self, **kwargs):
                raise _HttpFailure("private provider body")

        class _FailingClient:
            responses = _FailingResponses()

        adapter = OpenAIResponsesToolCallingAdapter(client=_FailingClient(), model="test-model")
        with self.assertRaises(AdapterError) as raised:
            adapter.respond(_request())
        self.assertEqual(raised.exception.code, "provider_http_503")
        self.assertEqual(raised.exception.status_code, 503)
        self.assertNotIn("private provider body", str(raised.exception))

    def test_streaming_reports_lifecycle_and_parses_completed_response(self) -> None:
        completed = _Response(
            [
                {
                    "type": "function_call",
                    "name": "select_question",
                    "call_id": "c1",
                    "arguments": "{}",
                }
            ],
            usage=_UsageObject(),
            response_id="response-stream-1",
        )
        events = [
            _Event("response.created"),
            _Event(
                "response.output_item.added",
                item={"type": "function_call", "name": "select_question"},
            ),
            _Event("response.function_call_arguments.delta", delta='{"question_id":"q01"}'),
            _Event("response.function_call_arguments.done"),
            _Event(
                "response.output_item.done",
                item={"type": "function_call", "name": "select_question"},
            ),
            _Event("response.completed", completed),
        ]
        client = _Client(events)
        seen = []
        details_seen = []
        adapter = OpenAIResponsesToolCallingAdapter(
            client=client,
            model="test-model",
            progress_callback=lambda event_type, details: (
                seen.append(event_type), details_seen.append(details)
            ),
        )
        result = adapter.respond(_request())
        self.assertTrue(client.responses.calls[0]["stream"])
        self.assertEqual(result.tool_calls[0].name, "select_question")
        self.assertEqual(seen, [event.type for event in events])
        self.assertEqual(details_seen[2]["delta"], '{"question_id":"q01"}')
        self.assertEqual(adapter.last_request_id, "response-stream-1")


if __name__ == "__main__":
    unittest.main()
