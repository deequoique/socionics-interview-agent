import os
import unittest
from types import SimpleNamespace
from unittest import mock

from socionics_agent import config
from socionics_agent.openai_structured import ChatModeClient, ToolModeClient, build_openai_client


class _Responses:
    def __init__(self, response):
        self.response = response
        self.calls = []
        self.marker = "responses-attr"

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def _schema_kwargs(**extra):
    kwargs = {
        "model": "m",
        "input": "hi",
        "store": False,
        "text": {"format": {"type": "json_schema", "name": "out", "strict": True, "schema": {"type": "object"}}},
    }
    kwargs.update(extra)
    return kwargs


def _client(response):
    responses = _Responses(response)
    return ToolModeClient(SimpleNamespace(responses=responses, other="client-attr")), responses


class ToolModeTranslationTests(unittest.TestCase):
    def test_format_becomes_forced_tool_and_other_kwargs_pass_through(self):
        response = SimpleNamespace(
            output=[
                SimpleNamespace(type="message", name="out", arguments="no"),
                SimpleNamespace(type="function_call", name="out", arguments='{"a": 1}'),
            ],
            output_text="prose",
            usage="u",
        )
        client, responses = _client(response)
        result = client.responses.create(**_schema_kwargs(reasoning={"effort": "low"}, max_output_tokens=9))
        sent = responses.calls[0]
        self.assertNotIn("text", sent)
        self.assertEqual(sent["model"], "m")
        self.assertEqual(sent["reasoning"], {"effort": "low"})
        self.assertEqual(sent["max_output_tokens"], 9)
        self.assertIs(sent["store"], False)
        self.assertEqual(sent["tool_choice"], {"type": "function", "name": "out"})
        (tool,) = sent["tools"]
        self.assertEqual((tool["type"], tool["name"], tool["strict"]), ("function", "out", True))
        self.assertEqual(tool["parameters"], {"type": "object"})
        self.assertTrue(tool["description"])
        self.assertEqual(result.output_text, '{"a": 1}')
        self.assertEqual(result.usage, "u")

    def test_other_text_keys_are_kept(self):
        client, responses = _client(SimpleNamespace(output=[], output_text="x"))
        kwargs = _schema_kwargs()
        kwargs["text"]["verbosity"] = "low"
        client.responses.create(**kwargs)
        self.assertEqual(responses.calls[0]["text"], {"verbosity": "low"})

    def test_dict_shaped_output_items(self):
        response = SimpleNamespace(output=[{"type": "function_call", "name": "out", "arguments": "{}"}], output_text="p")
        client, _ = _client(response)
        self.assertEqual(client.responses.create(**_schema_kwargs()).output_text, "{}")

    def test_falls_back_to_output_text_without_function_call(self):
        response = SimpleNamespace(output=[SimpleNamespace(type="message")], output_text="prose")
        client, _ = _client(response)
        self.assertEqual(client.responses.create(**_schema_kwargs()).output_text, "prose")

    def test_passthrough_cases(self):
        response = SimpleNamespace(output=[], output_text="r")
        cases = [
            {"model": "m", "input": "x"},
            {"model": "m", "text": {"format": {"type": "text"}}},
            _schema_kwargs(tools=[{"type": "function", "name": "t"}]),
            _schema_kwargs(stream=True),
        ]
        for kwargs in cases:
            client, responses = _client(response)
            self.assertIs(client.responses.create(**kwargs), response)
            self.assertEqual(responses.calls, [kwargs])

    def test_attribute_delegation(self):
        client, _ = _client(SimpleNamespace())
        self.assertEqual(client.other, "client-attr")
        self.assertEqual(client.responses.marker, "responses-attr")


class StructuredOutputConfigTests(unittest.TestCase):
    def _mode(self, value):
        env = {} if value is None else {"SOCIONICS_OPENAI_STRUCTURED_OUTPUT": value}
        with mock.patch.dict(os.environ, env):
            if value is None:
                os.environ.pop("SOCIONICS_OPENAI_STRUCTURED_OUTPUT", None)
            return config.structured_output_mode()

    def test_default_and_valid_values(self):
        self.assertEqual(self._mode(None), "json_schema")
        self.assertEqual(self._mode(""), "json_schema")
        self.assertEqual(self._mode("json_schema"), "json_schema")
        self.assertEqual(self._mode("tool"), "tool")
        self.assertEqual(self._mode("chat"), "chat")

    def test_invalid_value_rejected(self):
        with self.assertRaises(config.ConfigurationError):
            self._mode("bogus")

    def test_registered_for_describe(self):
        self.assertIn("SOCIONICS_OPENAI_STRUCTURED_OUTPUT", config._VARIABLE_DEFAULTS)


class FromEnvWrappingTests(unittest.TestCase):
    def _constructors(self):
        from socionics_agent.interview.extractor import ProviderFactExtractor
        from socionics_agent.interview.judge import ProviderJudge
        from socionics_agent.interview.observation_extractor import ProviderObservationExtractor
        from socionics_agent.interview.theory import RegistryTheoryAdapter
        from socionics_agent.report.document_typer import ProviderDocumentTyper

        return [ProviderFactExtractor, ProviderObservationExtractor, ProviderJudge, RegistryTheoryAdapter, ProviderDocumentTyper]

    def _build(self, mode):
        env = {"OPENAI_API_KEY": "test-key", "OPENAI_BASE_URL": "", "SOCIONICS_OPENAI_STRUCTURED_OUTPUT": mode}
        built = []
        with mock.patch.dict(os.environ, env), \
                mock.patch("socionics_agent.openai_adapter._load_local_env"), \
                mock.patch("socionics_agent.interview.extractor._load_local_env"):
            for cls in self._constructors():
                built.append(cls.from_env())
        return built

    def test_tool_mode_wraps_every_client(self):
        for adapter in self._build("tool"):
            self.assertIsInstance(adapter.client, ToolModeClient)

    def test_default_mode_returns_plain_client(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "k", "SOCIONICS_OPENAI_STRUCTURED_OUTPUT": "json_schema"}):
            self.assertNotIsInstance(build_openai_client(api_key="k"), ToolModeClient)

    def test_chat_mode_wraps_every_client(self):
        for adapter in self._build("chat"):
            self.assertIsInstance(adapter.client, ChatModeClient)


class _Completions:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def _chat_client(chat_response=None):
    responses = _Responses("responses-result")
    completions = _Completions(chat_response)
    real = SimpleNamespace(responses=responses, chat=SimpleNamespace(completions=completions), other="client-attr")
    return ChatModeClient(real), responses, completions


def _chat_completion(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class ChatModeTranslationTests(unittest.TestCase):
    def test_full_translation(self):
        completion = _chat_completion("{}")
        client, responses, completions = _chat_client(completion)
        result = client.responses.create(
            model="m",
            input=[
                {"role": "system", "content": "sys"},
                {"role": "user", "content": [
                    {"type": "input_text", "text": "a"},
                    {"type": "text", "text": "b"},
                    {"type": "image", "text": "ignored"},
                ]},
            ],
            store=False,
            reasoning={"effort": "low"},
            max_output_tokens=50,
            temperature=0.2,
            text={"format": {"type": "json_schema", "name": "out", "strict": False, "schema": {"type": "object"}}},
        )
        self.assertIs(result, completion)
        self.assertEqual(responses.calls, [])
        self.assertEqual(completions.calls, [{
            "model": "m",
            "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "a\nb"}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "out", "strict": False, "schema": {"type": "object"}},
            },
            "reasoning_effort": "low",
            "max_completion_tokens": 50,
            "temperature": 0.2,
        }])

    def test_string_input_and_no_reasoning(self):
        client, _, completions = _chat_client("x")
        client.responses.create(**_schema_kwargs(input="hello"))
        call = completions.calls[0]
        self.assertEqual(call["messages"], [{"role": "user", "content": "hello"}])
        self.assertNotIn("reasoning_effort", call)
        self.assertNotIn("store", call)
        self.assertNotIn("text", call)
        self.assertNotIn("input", call)

    def test_passthrough_cases(self):
        plain = {"model": "m", "input": "hi", "store": False}
        tools = _schema_kwargs(tools=[{"type": "function"}])
        stream = _schema_kwargs(stream=True)
        for kwargs in (plain, tools, stream):
            client, responses, completions = _chat_client()
            self.assertEqual(client.responses.create(**kwargs), "responses-result")
            self.assertEqual(responses.calls, [kwargs])
            self.assertEqual(completions.calls, [])

    def test_attribute_delegation(self):
        client, _, _ = _chat_client()
        self.assertEqual(client.other, "client-attr")
        self.assertEqual(client.responses.marker, "responses-attr")


class ChatResponseParsingTests(unittest.TestCase):
    """Each product provider must accept a raw Chat Completions response."""

    PAYLOAD = '{"observations": []}'

    def test_extract_response_text_helper(self):
        from socionics_agent.interview.extractor import _extract_response_text

        self.assertEqual(_extract_response_text(_chat_completion("{}")), "{}")

    def test_observation_extractor(self):
        from socionics_agent.interview.observation_extractor import _parse_observation_result
        from socionics_agent.interview.extractor import _extract_response_text

        self.assertEqual(_parse_observation_result(_extract_response_text(_chat_completion(self.PAYLOAD))), ())

    def test_judge_and_document_typer_read_via_extract_response_text(self):
        # Both providers return ``_extract_response_text(response)`` from ``infer``.
        from socionics_agent.interview.judge import ProviderJudge
        from socionics_agent.report.document_typer import ProviderDocumentTyper

        for cls in (ProviderJudge, ProviderDocumentTyper):
            client, _, completions = _chat_client(_chat_completion("{}"))
            provider = cls(client, model="m", model_version="m")
            with mock.patch.dict(os.environ, {"SOCIONICS_OPENAI_STRUCTURED_OUTPUT": "chat"}):
                self.assertEqual(provider.infer({}), "{}")
            self.assertEqual(len(completions.calls), 1)
            self.assertIn("response_format", completions.calls[0])

    def test_theory_adapter_accepts_chat_completion(self):
        from socionics_agent.interview.theory import RegistryTheoryAdapter

        client, _, completions = _chat_client(_chat_completion("{}"))
        adapter = RegistryTheoryAdapter(client, model="m", model_version="m")
        with mock.patch.dict(os.environ, {"SOCIONICS_OPENAI_STRUCTURED_OUTPUT": "chat"}):
            result = adapter.infer([])
        self.assertEqual(len(completions.calls), 1)
        self.assertIn("response_format", completions.calls[0])
        self.assertIsNotNone(result)


if __name__ == "__main__":
    unittest.main()


class SiliconFlowClientTests(unittest.TestCase):
    def _sf_client(self):
        completions = _Completions("chat-result")
        real = SimpleNamespace(responses=_Responses("r"), chat=SimpleNamespace(completions=completions))
        return ChatModeClient(real, siliconflow=True), completions

    def test_siliconflow_base_url_forces_chat_mode_whatever_the_env_says(self):
        for url in ("https://api.siliconflow.cn/v1", "https://api.siliconflow.cn/v1/"):
            with mock.patch.dict(os.environ, {"SOCIONICS_OPENAI_STRUCTURED_OUTPUT": "json_schema"}):
                client = build_openai_client(api_key="k", base_url=url)
            self.assertIsInstance(client, ChatModeClient)

    def test_other_base_url_unchanged(self):
        with mock.patch.dict(os.environ, {"SOCIONICS_OPENAI_STRUCTURED_OUTPUT": "json_schema"}):
            client = build_openai_client(api_key="k", base_url="https://relay.example/v1")
        self.assertNotIsInstance(client, (ChatModeClient, ToolModeClient))

    def test_translated_request_is_thinking_off(self):
        client, completions = self._sf_client()
        client.responses.create(
            **_schema_kwargs(reasoning={"effort": "low"}, max_output_tokens=50, extra_body={"x": 1})
        )
        call = completions.calls[0]
        self.assertEqual(call["extra_body"], {"x": 1, "enable_thinking": False})
        self.assertNotIn("reasoning_effort", call)
        self.assertEqual(call["max_tokens"], 50)
        self.assertNotIn("max_completion_tokens", call)

    def test_plain_chat_mode_request_is_unchanged(self):
        completions = _Completions("c")
        real = SimpleNamespace(responses=_Responses("r"), chat=SimpleNamespace(completions=completions))
        ChatModeClient(real).responses.create(**_schema_kwargs(reasoning={"effort": "low"}, max_output_tokens=50))
        call = completions.calls[0]
        self.assertEqual(call["reasoning_effort"], "low")
        self.assertEqual(call["max_completion_tokens"], 50)
        self.assertNotIn("extra_body", call)


class SiliconFlowApiKeyTests(unittest.TestCase):
    def test_api_key_rule_both_directions(self):
        both = {"OPENAI_API_KEY": "relay", "SOCIONICS_SILICONFLOW_API_KEY": "sf"}
        with mock.patch.dict(os.environ, {**both, "OPENAI_BASE_URL": "https://api.siliconflow.cn/v1/"}), \
                mock.patch("socionics_agent.config._raw", side_effect=os.environ.get):
            self.assertEqual(config.api_key(), "sf")
        with mock.patch.dict(os.environ, {**both, "OPENAI_BASE_URL": "https://relay.example/v1"}), \
                mock.patch("socionics_agent.config._raw", side_effect=os.environ.get):
            self.assertEqual(config.api_key(), "relay")


class ApiKeyAccessTests(unittest.TestCase):
    def test_no_module_reads_openai_api_key_directly(self):
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        pattern = re.compile(r"""(getenv\(\s*|environ\.get\(\s*|environ\[\s*)["']OPENAI_API_KEY["']""")
        offenders = []
        for folder in ("socionics_agent", "scripts"):
            for path in (root / folder).rglob("*.py"):
                if path == root / "socionics_agent" / "config.py":
                    continue
                if pattern.search(path.read_text(encoding="utf-8")):
                    offenders.append(str(path.relative_to(root)))
        self.assertEqual(offenders, [], "read the key through config.api_key()")

    def test_fact_extractor_uses_siliconflow_key_on_siliconflow(self):
        from socionics_agent.interview.extractor import ProviderFactExtractor

        env = {
            "OPENAI_BASE_URL": "https://api.siliconflow.cn/v1",
            "OPENAI_API_KEY": "relay",
            "SOCIONICS_SILICONFLOW_API_KEY": "sf",
        }
        captured = {}
        with mock.patch.dict(os.environ, env), \
                mock.patch("socionics_agent.config._raw", side_effect=os.environ.get), \
                mock.patch("socionics_agent.interview.extractor._load_local_env"), \
                mock.patch("socionics_agent.interview.extractor.build_openai_client",
                           side_effect=lambda **kw: captured.update(kw) or object()):
            ProviderFactExtractor.from_env()
        self.assertEqual(captured["api_key"], "sf")
        self.assertEqual(captured["base_url"], "https://api.siliconflow.cn/v1")
