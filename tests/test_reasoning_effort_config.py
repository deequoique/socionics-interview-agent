from __future__ import annotations

from contextlib import contextmanager
import os
import unittest

from socionics_agent import config
from socionics_agent.config import ConfigurationError
from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
from socionics_agent.interview.extractor import (
    ProviderFactExtractor,
    _call_provider as _extraction_call_provider,
    _deterministic_payload,
)
from socionics_agent.facts import ConfirmedFacts
from socionics_agent.interview.models import ConversationTurn, Dialogue
from socionics_agent.interview.theory import RegistryTheoryAdapter


_MISSING = object()


@contextmanager
def _env(**changes):
    """Temporarily set (or, with ``None``, unset) environment variables."""

    saved = {key: os.environ.get(key, _MISSING) for key in changes}
    try:
        for key, value in changes.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in saved.items():
            if value is _MISSING:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class _RecordingResponses:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


class _RecordingClient:
    def __init__(self, result):
        self.responses = _RecordingResponses(result)


def _route_result(**changes):
    return dict(
        kind="conversation", new_event=False, correction_field=None,
        correction_value=None, factual_text=None, conversation_text=None,
    ) | changes


class _FakeProgress:
    topic = None
    confirmation = None
    recent_candidate_id = None
    requested_field = None

    @staticmethod
    def to_dict():
        return {"draft": None}


class _FakeContext:
    @staticmethod
    def to_dict():
        return {}


class _FakeState:
    progress = _FakeProgress()
    conversation_context = _FakeContext()
    turns = ()
    # `_call` also reads recent active facts for route/expression context.
    confirmed_facts = ConfirmedFacts()
    status = "awaiting_narrative"


_ROUTE_SCHEMA = {"type": "object", "properties": {}, "required": []}
_EXPRESSION_SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}


class ConfigReasoningEffortTests(unittest.TestCase):
    """``config.reasoning_effort`` -- the single resolver every stage now uses."""

    def test_unset_stage_inherits_the_general_default(self):
        with _env(SOCIONICS_ROUTE_REASONING_EFFORT=None, SOCIONICS_OPENAI_REASONING_EFFORT=None):
            self.assertEqual(config.reasoning_effort("route"), config.DEFAULT_REASONING_EFFORT)

    def test_unset_stage_inherits_a_configured_general_default(self):
        with _env(SOCIONICS_ROUTE_REASONING_EFFORT=None, SOCIONICS_OPENAI_REASONING_EFFORT="medium"):
            self.assertEqual(config.reasoning_effort("route"), "medium")

    def test_blank_stage_value_inherits_the_default(self):
        with _env(SOCIONICS_ROUTE_REASONING_EFFORT="   ", SOCIONICS_OPENAI_REASONING_EFFORT="high"):
            self.assertEqual(config.reasoning_effort("route"), "high")

    def test_valid_stage_values_are_normalized(self):
        with _env(SOCIONICS_ROUTE_REASONING_EFFORT=" Minimal "):
            self.assertEqual(config.reasoning_effort("route"), "minimal")

    def test_invalid_stage_value_raises_configuration_error(self):
        with _env(SOCIONICS_ROUTE_REASONING_EFFORT="extreme"):
            with self.assertRaises(ConfigurationError):
                config.reasoning_effort("route")

    def test_invalid_general_default_raises_even_for_an_unset_stage(self):
        with _env(SOCIONICS_ROUTE_REASONING_EFFORT=None, SOCIONICS_OPENAI_REASONING_EFFORT="extreme"):
            with self.assertRaises(ConfigurationError):
                config.reasoning_effort("route")

    def test_no_stage_returns_the_general_default(self):
        with _env(SOCIONICS_OPENAI_REASONING_EFFORT=None):
            self.assertEqual(config.reasoning_effort(), config.DEFAULT_REASONING_EFFORT)


class ConversationPolicyReasoningEffortTests(unittest.TestCase):
    def test_defaults_apply_the_general_default_for_route_and_expression(self):
        with _env(
            SOCIONICS_ROUTE_REASONING_EFFORT=None,
            SOCIONICS_RESPONSE_REASONING_EFFORT=None,
            SOCIONICS_OPENAI_REASONING_EFFORT=None,
        ):
            route_client = _RecordingClient(_route_result())
            ProviderConversationPolicy(route_client, model="fixture")._call(
                "conversation_route", "instr", _ROUTE_SCHEMA, "hi", _FakeState()
            )
            self.assertEqual(
                route_client.responses.calls[-1]["reasoning"], {"effort": config.DEFAULT_REASONING_EFFORT}
            )

            expression_client = _RecordingClient({"text": "hello"})
            ProviderConversationPolicy(expression_client, model="fixture")._call(
                "conversation_expression", "instr", _EXPRESSION_SCHEMA, "hi", _FakeState()
            )
            self.assertEqual(
                expression_client.responses.calls[-1]["reasoning"], {"effort": config.DEFAULT_REASONING_EFFORT}
            )

    def test_route_variable_only_affects_route_calls(self):
        with _env(
            SOCIONICS_OPENAI_REASONING_EFFORT="high",
            SOCIONICS_ROUTE_REASONING_EFFORT="minimal",
            SOCIONICS_RESPONSE_REASONING_EFFORT=None,
        ):
            route_client = _RecordingClient(_route_result())
            ProviderConversationPolicy(route_client, model="fixture")._call(
                "conversation_route", "instr", _ROUTE_SCHEMA, "hi", _FakeState()
            )
            self.assertEqual(route_client.responses.calls[-1]["reasoning"], {"effort": "minimal"})

            expression_client = _RecordingClient({"text": "hello"})
            ProviderConversationPolicy(expression_client, model="fixture")._call(
                "conversation_expression", "instr", _EXPRESSION_SCHEMA, "hi", _FakeState()
            )
            # Unset RESPONSE inherits the general default, not the ROUTE value.
            self.assertEqual(expression_client.responses.calls[-1]["reasoning"], {"effort": "high"})

    def test_response_variable_only_affects_expression_calls(self):
        with _env(
            SOCIONICS_OPENAI_REASONING_EFFORT="high",
            SOCIONICS_ROUTE_REASONING_EFFORT=None,
            SOCIONICS_RESPONSE_REASONING_EFFORT="low",
        ):
            route_client = _RecordingClient(_route_result())
            ProviderConversationPolicy(route_client, model="fixture")._call(
                "conversation_route", "instr", _ROUTE_SCHEMA, "hi", _FakeState()
            )
            # Unset ROUTE inherits the general default, not the RESPONSE value.
            self.assertEqual(route_client.responses.calls[-1]["reasoning"], {"effort": "high"})

            expression_client = _RecordingClient({"text": "hello"})
            ProviderConversationPolicy(expression_client, model="fixture")._call(
                "conversation_expression", "instr", _EXPRESSION_SCHEMA, "hi", _FakeState()
            )
            self.assertEqual(expression_client.responses.calls[-1]["reasoning"], {"effort": "low"})

    def test_invalid_route_variable_raises_configuration_error(self):
        with _env(SOCIONICS_ROUTE_REASONING_EFFORT="extreme"):
            client = _RecordingClient(_route_result())
            policy = ProviderConversationPolicy(client, model="fixture")
            with self.assertRaises(ConfigurationError):
                policy._call("conversation_route", "instr", _ROUTE_SCHEMA, "hi", _FakeState())


class ExtractorReasoningEffortTests(unittest.TestCase):
    @staticmethod
    def _dialogue():
        turn = ConversationTurn("turn_1", "user", "I bought a keyboard", 1, "conv")
        return Dialogue("conv", (turn,))

    def test_extract_inherits_the_general_default_when_unset(self):
        # C4 fix: an unset SOCIONICS_EXTRACTION_REASONING_EFFORT now inherits
        # SOCIONICS_OPENAI_REASONING_EFFORT through config.reasoning_effort,
        # the same helper every other stage uses, instead of omitting the
        # reasoning parameter entirely.
        with _env(SOCIONICS_EXTRACTION_REASONING_EFFORT=None, SOCIONICS_OPENAI_REASONING_EFFORT=None):
            payload = _deterministic_payload("I bought a keyboard", "turn_1", "conv")
            client = _RecordingClient(payload)
            ProviderFactExtractor(client, model="fixture").extract(self._dialogue())
            self.assertEqual(
                client.responses.calls[-1]["reasoning"], {"effort": config.DEFAULT_REASONING_EFFORT}
            )

    def test_extract_inherits_a_configured_general_default_when_unset(self):
        with _env(SOCIONICS_EXTRACTION_REASONING_EFFORT=None, SOCIONICS_OPENAI_REASONING_EFFORT="medium"):
            payload = _deterministic_payload("I bought a keyboard", "turn_1", "conv")
            client = _RecordingClient(payload)
            ProviderFactExtractor(client, model="fixture").extract(self._dialogue())
            self.assertEqual(client.responses.calls[-1]["reasoning"], {"effort": "medium"})

    def test_extract_honors_extraction_variable(self):
        with _env(SOCIONICS_EXTRACTION_REASONING_EFFORT="low"):
            payload = _deterministic_payload("I bought a keyboard", "turn_1", "conv")
            client = _RecordingClient(payload)
            ProviderFactExtractor(client, model="fixture").extract(self._dialogue())
            self.assertEqual(client.responses.calls[-1]["reasoning"], {"effort": "low"})

    def test_invalid_extraction_variable_raises_configuration_error(self):
        # Resolved outside extract()'s try/except (like ProviderJudge.infer),
        # so this is config.ConfigurationError, not a wrapped AdapterError.
        with _env(SOCIONICS_EXTRACTION_REASONING_EFFORT="extreme"):
            payload = _deterministic_payload("I bought a keyboard", "turn_1", "conv")
            client = _RecordingClient(payload)
            extractor = ProviderFactExtractor(client, model="fixture")
            with self.assertRaises(ConfigurationError):
                extractor.extract(self._dialogue())

    def test_call_provider_kwargs_are_unchanged_without_reasoning_effort(self):
        client = _RecordingClient(_deterministic_payload("text", "turn_1", "conv"))
        _extraction_call_provider(client, {"a": 1}, model="fixture")
        kwargs = client.responses.calls[-1]
        self.assertNotIn("reasoning", kwargs)
        self.assertEqual(set(kwargs), {"input", "store", "text", "model"})


class TheoryReasoningEffortTests(unittest.TestCase):
    """SOCIONICS_THEORY_REASONING_EFFORT was removed (C4): the legacy theory
    adapter now always reads the general default, and always sends it."""

    FACT = {
        "confirmation_id": "conf_1",
        "candidate_id": "cand_1",
        "event_id": "event_1",
        "situation": "s",
        "actual_action": "a",
        "outcome": "o",
        "source_turns": ["turn_1"],
        "verification_status": "user_confirmed",
    }
    RESULT = {"unresolved_questions": [], "stop_conditions": ["ok"]}

    def test_infer_uses_the_general_default(self):
        with _env(SOCIONICS_OPENAI_REASONING_EFFORT=None):
            client = _RecordingClient(self.RESULT)
            RegistryTheoryAdapter(client=client, model="fixture").infer([self.FACT])
            self.assertEqual(
                client.responses.calls[-1]["reasoning"], {"effort": config.DEFAULT_REASONING_EFFORT}
            )

    def test_infer_honors_the_general_default_variable(self):
        with _env(SOCIONICS_OPENAI_REASONING_EFFORT="medium"):
            client = _RecordingClient(self.RESULT)
            RegistryTheoryAdapter(client=client, model="fixture").infer([self.FACT])
            self.assertEqual(client.responses.calls[-1]["reasoning"], {"effort": "medium"})

    def test_invalid_general_default_raises_configuration_error(self):
        with _env(SOCIONICS_OPENAI_REASONING_EFFORT="extreme"):
            client = _RecordingClient(self.RESULT)
            adapter = RegistryTheoryAdapter(client=client, model="fixture")
            with self.assertRaises(ConfigurationError):
                adapter.infer([self.FACT])

    def test_removed_theory_variable_is_never_read(self):
        with _env(SOCIONICS_THEORY_REASONING_EFFORT="high", SOCIONICS_OPENAI_REASONING_EFFORT="low"):
            client = _RecordingClient(self.RESULT)
            RegistryTheoryAdapter(client=client, model="fixture").infer([self.FACT])
            self.assertEqual(client.responses.calls[-1]["reasoning"], {"effort": "low"})


if __name__ == "__main__":
    unittest.main()
