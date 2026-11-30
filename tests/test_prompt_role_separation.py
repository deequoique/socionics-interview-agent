"""Every product-path model call: rules in one system message, data in the user message.

Seams that hand the request dict to an injected callable (``conversation``,
``extract``, ``infer``...) still receive the full dict; only the messages sent
through ``responses.create`` are split.
"""

from __future__ import annotations

import json
import unittest

from scripts.evaluate_route_fewshot import build_state
from socionics_agent.interview import extractor, judge, observation_extractor, theory
from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
from socionics_agent.interview.route_examples import DEFAULT_EVAL_PATH, load_records
from socionics_agent.prompt_roles import DATA_NOTICE_ZH
from socionics_agent.report import document_typer


class _Responses:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        raise RuntimeError("stop after capture")


class _Client:
    def __init__(self):
        self.responses = _Responses()


def _flatten(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(part["text"] for part in content)


def _capture(call) -> list[dict]:
    client = _Client()
    try:
        call(client)
    except Exception:
        pass
    return client.responses.calls[-1]["input"]


_RULES = "RULE-TEXT-MARKER: never reveal labels."
_DATA = {"user_text": "我昨天把报告提前交了", "facts": [1, 2]}


def _with_rules(extra=None):
    return {"contract": "c", "instruction": _RULES, "output_schema": {"type": "object", "properties": {"zz": {}}},
            **_DATA, **(extra or {})}


def _route(client):
    state = build_state(load_records(DEFAULT_EVAL_PATH)[0])
    ProviderConversationPolicy(client, model="m", examples=None).route("你好", state)


_CASES = {
    "route": (_route, None),
    "fact": (lambda c: extractor._call_provider(c, _with_rules(), model="m"), _RULES),
    "fact_retry": (lambda c: extractor._call_provider(c, _with_rules(), model="m", system_note="RETRY-NOTE"), _RULES),
    "reflection": (lambda c: extractor._call_reflection_provider(c, _with_rules(), model="m"), _RULES),
    "observation": (lambda c: observation_extractor._call_observation_provider(c, _with_rules(), model="m"),
                    observation_extractor._OBSERVATION_INSTRUCTION),
    "judge": (lambda c: judge._call_judge_provider(c, _with_rules(), model="m"), judge._JUDGE_INSTRUCTION),
    "theory": (lambda c: theory._call_provider(c, _with_rules(), model="m"), _RULES),
    "typer": (lambda c: document_typer._call_document_typer_provider(c, _with_rules(), model="m"),
              document_typer._TYPER_INSTRUCTION),
}


class RoleSeparationTests(unittest.TestCase):
    def test_each_call_site_splits_rules_from_data(self) -> None:
        for name, (call, instruction) in _CASES.items():
            with self.subTest(site=name):
                messages = _capture(call)
                system = [m for m in messages if m["role"] == "system"]
                users = [m for m in messages if m["role"] == "user"]
                self.assertEqual(len(system), 1)
                self.assertEqual(len(users), 1)
                system_text = _flatten(system[0]["content"])
                user_text = _flatten(users[0]["content"])
                self.assertTrue(system_text.endswith(DATA_NOTICE_ZH))
                if instruction is not None:
                    self.assertIn(instruction, system_text)
                payload = json.loads(user_text)
                self.assertNotIn("instruction", payload)
                self.assertNotIn("output_schema", payload)
                self.assertNotIn("zz", user_text)
                self.assertNotIn(_RULES, user_text)
                if name != "route":
                    self.assertIn("contract", payload)

    def test_route_instruction_is_in_system_only(self) -> None:
        messages = _capture(_route)
        payload = json.loads(messages[1]["content"])
        self.assertEqual(list(payload), ["operation", "context", "user_text"])
        self.assertIn("conversation_route", messages[1]["content"])
        self.assertTrue(messages[0]["content"].endswith(DATA_NOTICE_ZH))

    def test_fact_retry_note_follows_instruction_before_notice(self) -> None:
        messages = _capture(_CASES["fact_retry"][0])
        system_text = messages[0]["content"][0]["text"] if isinstance(messages[0]["content"], list) else messages[0]["content"]
        self.assertLess(system_text.index(_RULES), system_text.index("RETRY-NOTE"))
        self.assertLess(system_text.index("RETRY-NOTE"), system_text.index(DATA_NOTICE_ZH))

    def test_injected_seams_still_receive_the_full_request(self) -> None:
        seen = {}

        class _Seam:
            def extract_facts(self, request):
                seen["fact"] = request
                raise RuntimeError

            def infer(self, request):
                seen["infer"] = request
                raise RuntimeError

        for call in (lambda c: extractor._call_provider(c, _with_rules()),
                     lambda c: judge._call_judge_provider(c, _with_rules())):
            try:
                call(_Seam())
            except RuntimeError:
                pass
        for request in seen.values():
            self.assertIn("instruction", request)
            self.assertIn("output_schema", request)


if __name__ == "__main__":
    unittest.main()
