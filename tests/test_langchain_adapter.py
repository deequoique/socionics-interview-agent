"""Offline contract tests for the LangChain A1 adapter seam."""

from __future__ import annotations

import os
import sys
import types
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import Runnable, RunnableLambda

from socionics_agent.graph.langchain_adapter import (
    LangChainToolCallingAdapter,
    messages_for_request,
    parse_langchain_response,
    strict_tool_definitions,
)
from socionics_agent.graph.live import _live_components
from socionics_agent.graph.replay import _replay_components, replay_graph_identity
from socionics_agent.loop import ToolAgentResponse, ToolLoopRequest
from socionics_agent.policy import SingleTurnThresholdStopPolicy
from socionics_agent.schemas import QuestionBank
from socionics_agent.tools import ToolCall
from tests.helpers import complete_case


def _request(*, tools=None, tool_results=()) -> ToolLoopRequest:
    if tools is None:
        tools = (SingleTurnThresholdStopPolicy().tool_definitions()[0],)
    return ToolLoopRequest(
        run_id="run-langchain-test",
        respondent_id="respondent-langchain-test",
        protocol_version="a1-tools.single-turn-system-scoring.v5",
        protocol_text="Use only the policy-owned tools.",
        state_summary={
            "phase": "selecting_seed",
            "remaining_questions": [{"question_id": "q01", "text": "Synthetic question."}],
        },
        tools=tuple(tools),
        tool_results=tuple(tool_results),
    )


class _BindableFake(Runnable):
    """A deterministic chat-model-shaped Runnable with tool binding."""

    def __init__(self) -> None:
        self.bound_tools = None
        self.bind_kwargs = None
        self.inputs: list[list[BaseMessage]] = []

    def bind_tools(self, tools, **kwargs):
        self.bound_tools = tools
        self.bind_kwargs = kwargs
        return self

    def invoke(self, input, config=None, **kwargs):
        self.inputs.append(input)
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "lc-call-1",
                    "name": "select_question",
                    "args": {
                        "question_id": "q01",
                        "discrimination_intent": {
                            "target": "synthetic",
                            "reason": "exercise adapter",
                        },
                    },
                }
            ],
        )


class LangChainAdapterTests(unittest.TestCase):
    def test_strict_tools_preserve_responses_api_top_level_name(self) -> None:
        definitions = SingleTurnThresholdStopPolicy().tool_definitions()

        normalized = strict_tool_definitions(definitions)

        self.assertEqual(
            [tool["name"] for tool in normalized],
            [tool["name"] for tool in definitions],
        )
        self.assertTrue(all(tool["type"] == "function" for tool in normalized))
        self.assertTrue(all(tool["strict"] is True for tool in normalized))
        self.assertTrue(all("function" not in tool for tool in normalized))
        self.assertTrue(all("name" in tool for tool in normalized))

    def test_source_quote_is_required_but_nullable_for_strict_observation_schema(self) -> None:
        submit = next(
            tool for tool in SingleTurnThresholdStopPolicy().tool_definitions()
            if tool["name"] == "submit_turn_decision"
        )
        observation = submit["parameters"]["properties"]["observations"]["items"]

        self.assertIn("source_quote", observation["required"])
        self.assertEqual(observation["properties"]["source_quote"]["type"], ["string", "null"])

    def test_phase_specific_strict_tools_are_bound_and_output_is_provider_neutral(self) -> None:
        policy = SingleTurnThresholdStopPolicy()
        definitions = policy.tool_definitions()
        selecting = definitions[:1]
        fake = _BindableFake()
        adapter = LangChainToolCallingAdapter(fake, model_version="fake-langchain")

        response = adapter.respond(_request(tools=selecting))

        self.assertIsInstance(response, ToolAgentResponse)
        self.assertEqual(response.tool_calls[0], ToolCall(
            call_id="lc-call-1",
            name="select_question",
            arguments={
                "question_id": "q01",
                "discrimination_intent": {
                    "target": "synthetic",
                    "reason": "exercise adapter",
                },
            },
        ))
        self.assertEqual([tool["name"] for tool in fake.bound_tools], ["select_question"])
        self.assertEqual(fake.bind_kwargs["strict"], True)
        self.assertEqual(fake.bind_kwargs["tool_choice"], "required")
        self.assertEqual(fake.bind_kwargs["parallel_tool_calls"], False)
        self.assertTrue(fake.bound_tools[0]["strict"])
        self.assertEqual(fake.inputs[0][0].type, "system")
        self.assertEqual(fake.inputs[0][1].type, "human")
        self.assertTrue(all(isinstance(message, BaseMessage) for message in fake.inputs[0]))
        # The normalized response contains only provider-neutral values.
        self.assertEqual(
            [call.to_dict() for call in response.tool_calls],
            [{
                "call_id": "lc-call-1",
                "name": "select_question",
                "arguments": {
                    "question_id": "q01",
                    "discrimination_intent": {
                        "target": "synthetic",
                        "reason": "exercise adapter",
                    },
                },
            }],
        )

    def test_runnable_lambda_fake_is_offline_and_receives_messages(self) -> None:
        seen: list[list[BaseMessage]] = []

        def respond(messages):
            seen.append(messages)
            return AIMessage(content="no tool", tool_calls=[])

        adapter = LangChainToolCallingAdapter(
            RunnableLambda(respond),
            model_version="deterministic-runnable-fake",
        )
        response = adapter.respond(_request())

        self.assertEqual(response.message, "no tool")
        self.assertEqual(response.tool_calls, ())
        self.assertEqual(len(seen), 1)
        self.assertIsInstance(seen[0][0], SystemMessage)
        self.assertIsInstance(seen[0][1], HumanMessage)
        self.assertFalse(any(isinstance(item, dict) for item in seen[0]))

    def test_mapping_with_message_and_tool_calls_keeps_both_fields(self) -> None:
        response = parse_langchain_response({
            "message": "a tool is next",
            "tool_calls": [{
                "id": "mapping-call-1",
                "name": "select_question",
                "args": {"question_id": "q01"},
            }],
        })

        self.assertEqual(response.message, "a tool is next")
        self.assertEqual(response.tool_calls[0].call_id, "mapping-call-1")
        self.assertEqual(response.tool_calls[0].name, "select_question")

    def test_prior_tool_results_use_standard_ai_and_tool_messages(self) -> None:
        call = ToolCall(
            call_id="prior-1",
            name="select_question",
            arguments={
                "question_id": "q01",
                "discrimination_intent": {"target": "synthetic", "reason": "test"},
            },
        )
        raw_result = {
            "call_id": call.call_id,
            "name": call.name,
            "ok": True,
            "result": {"question_ids": ["q01"]},
            "_function_call": call.to_dict(),
        }

        messages = messages_for_request(_request(tool_results=(raw_result,)))

        self.assertIsInstance(messages[-2], type(AIMessage(content="", tool_calls=[])))
        self.assertEqual(messages[-2].tool_calls[0]["id"], "prior-1")
        self.assertEqual(messages[-2].tool_calls[0]["name"], "select_question")
        self.assertIsInstance(messages[-1], ToolMessage)
        self.assertEqual(messages[-1].tool_call_id, "prior-1")
        self.assertIn('"question_ids":["q01"]', messages[-1].content)

    def test_stream_is_accumulated_and_normalized_without_network(self) -> None:
        model = RunnableLambda(
            lambda _messages: AIMessage(
                content="",
                tool_calls=[{"id": "stream-1", "name": "select_question", "args": {"question_id": "q01"}}],
            )
        )
        adapter = LangChainToolCallingAdapter(model)

        responses = list(adapter.stream(_request()))

        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0].tool_calls[0].call_id, "stream-1")
        self.assertEqual(responses[0].tool_calls[0].arguments, {"question_id": "q01"})

    def test_usage_and_request_id_are_safe_runtime_telemetry(self) -> None:
        model = RunnableLambda(
            lambda _messages: AIMessage(
                content="",
                tool_calls=[{"id": "telemetry-1", "name": "select_question", "args": {"question_id": "q01"}}],
                usage_metadata={"input_tokens": 11, "output_tokens": 7, "total_tokens": 18},
                response_metadata={"request_id": "req-safe-1", "provider_private": {"answer": "must not persist"}},
            )
        )
        adapter = LangChainToolCallingAdapter(model)

        adapter.respond(_request())

        self.assertEqual(adapter.last_usage, {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18})
        self.assertEqual(adapter.last_request_id, "req-safe-1")
        self.assertNotIn("provider_private", str(adapter.last_usage))

    def test_streamed_usage_and_request_id_are_read_from_final_chunk(self) -> None:
        from langchain_core.messages import AIMessageChunk

        class StreamingRunnable(Runnable):
            def invoke(self, input, config=None, **kwargs):  # pragma: no cover - unused
                raise AssertionError("stream should be used")

            def stream(self, input, config=None, **kwargs):
                yield AIMessageChunk(
                    content="",
                    tool_call_chunks=[{"id": "stream-telemetry", "name": "select_question", "args": '{"question_id":', "index": 0}],
                    response_metadata={"request_id": "req-stream-1", "token_usage": {"prompt_tokens": 3}},
                )
                yield AIMessageChunk(
                    content="",
                    tool_call_chunks=[{"id": "stream-telemetry", "name": None, "args": '"q01"}', "index": 0}],
                    response_metadata={"token_usage": {"completion_tokens": 2}},
                )

        adapter = LangChainToolCallingAdapter(StreamingRunnable())
        responses = list(adapter.stream(_request()))

        self.assertEqual(responses[0].tool_calls[0].call_id, "stream-telemetry")
        self.assertEqual(adapter.last_usage, {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5})
        self.assertEqual(adapter.last_request_id, "req-stream-1")

    def test_invalid_non_strict_definition_fails_closed(self) -> None:
        definition = dict(_request().tools[0])
        definition["strict"] = False

        with self.assertRaisesRegex(Exception, "strict"):
            strict_tool_definitions((definition,))

    def test_invalid_tool_call_id_is_safe_adapter_error(self) -> None:
        with self.assertRaisesRegex(Exception, "invalid LangChain tool response"):
            parse_langchain_response(
                {
                    "tool_calls": [
                        {"name": "select_question", "args": {"question_id": "q01"}}
                    ]
                }
            )

    def test_chat_openai_factory_is_lazy_and_constructor_is_network_free(self) -> None:
        captured = {}

        class FakeChatOpenAI(Runnable):
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def invoke(self, input, config=None, **kwargs):  # pragma: no cover - construction only
                return AIMessage(content="")

            def bind_tools(self, tools, **kwargs):
                return self

        fake_module = types.ModuleType("langchain_openai")
        fake_module.ChatOpenAI = FakeChatOpenAI
        with patch.dict(os.environ, {
            "OPENAI_API_KEY": "test-only-key",
            "SOCIONICS_OPENAI_MODEL": "test-chat-model",
        }, clear=False), patch.dict(sys.modules, {"langchain_openai": fake_module}):
            adapter = LangChainToolCallingAdapter.from_env(max_output_tokens=123)

        self.assertEqual(adapter.model_version, "test-chat-model")
        self.assertEqual(captured["model"], "test-chat-model")
        self.assertEqual(captured["max_tokens"], 123)
        self.assertEqual(captured["max_retries"], 0)
        self.assertTrue(captured["use_responses_api"])

    def test_live_graph_openai_path_uses_langchain_factory(self) -> None:
        fake = types.SimpleNamespace(model_version="chat-openai-test")
        request = {
            "adapter": "openai",
            "model": "chat-model",
            "reasoning_effort": "medium",
            "respondent_id": "respondent-live-wiring",
        }
        with patch(
            "socionics_agent.graph.live.LangChainToolCallingAdapter.from_env",
            return_value=fake,
        ) as factory:
            _bank, adapter, _policy, identity_model = _live_components(request)

        self.assertIs(adapter, fake)
        factory.assert_called_once_with(model="chat-model", reasoning_effort="medium")
        self.assertEqual(identity_model, "chat-openai-test@reasoning=medium")

    def test_replay_graph_openai_path_uses_langchain_factory_and_identity(self) -> None:
        case = complete_case("respondent-replay-wiring")
        request = {
            "adapter": "openai",
            "model": "chat-replay-model",
            "reasoning_effort": "high",
            "case": case.to_public_dict(include_text=True),
            "question_bank": QuestionBank.default().to_dict(),
        }
        fake = types.SimpleNamespace(model_version="chat-replay-test")
        with patch(
            "socionics_agent.graph.replay.LangChainToolCallingAdapter.from_env",
            return_value=fake,
        ) as factory:
            _parsed_case, _bank, adapter, identity_model = _replay_components(request)
            identity = replay_graph_identity(request, run_id="run-replay-wiring")

        self.assertIs(adapter, fake)
        self.assertEqual(identity_model, "chat-replay-test@reasoning=high")
        self.assertEqual(identity.model_version, "chat-replay-test@reasoning=high")
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(
            factory.call_args_list[0].args,
            (),
        )
        self.assertEqual(
            factory.call_args_list[0].kwargs,
            {"model": "chat-replay-model", "reasoning_effort": "high"},
        )


if __name__ == "__main__":
    unittest.main()
