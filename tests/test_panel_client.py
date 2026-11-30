import json
import unittest
import unittest.mock
from types import SimpleNamespace

from socionics_agent.report.panel.client import PanelistAbstained, PanelistClient
from socionics_agent.report.panel.slots import CLAUDE_SLOT, GEMINI_SLOT, GPT_SLOT

SCHEMA = {
    "type": "object",
    "properties": {"top1": {"type": "string"}, "p": {"type": "number"}},
    "required": ["top1", "p"],
    "additionalProperties": False,
}
GOOD = {"top1": "ILE", "p": 0.6}


def _content(text, usage=(10, 5)):
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]),
    )


def _tool(arguments, usage=(10, 5)):
    call = SimpleNamespace(function=SimpleNamespace(name="submit", arguments=arguments))
    message = SimpleNamespace(content=None, tool_calls=[call])
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]),
    )


class FakeCompletions:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _call(slot, *responses, validator=None):
    fake = FakeCompletions(*responses)
    result = PanelistClient(slot, completions=fake).call(
        "sys", "user", SCHEMA, "submit", semantic_validator=validator
    )
    return result, fake


class RequestShapeTests(unittest.TestCase):
    def test_gpt_uses_response_format(self):
        _, fake = _call(GPT_SLOT, _content(json.dumps(GOOD)))
        request = fake.requests[0]
        self.assertEqual(request["model"], "gpt-6.1-sol")
        self.assertEqual(request["response_format"]["type"], "json_schema")
        self.assertTrue(request["response_format"]["json_schema"]["strict"])
        self.assertNotIn("tools", request)
        self.assertNotIn("tool_choice", request)
        self.assertIn("reasoning_effort", request)

    def test_gemini_uses_forced_tool(self):
        _, fake = _call(GEMINI_SLOT, _tool(json.dumps(GOOD)))
        request = fake.requests[0]
        self.assertEqual(request["tool_choice"], {"type": "function", "function": {"name": "submit"}})
        self.assertEqual(request["tools"][0]["function"]["parameters"], SCHEMA)
        self.assertNotIn("response_format", request)
        self.assertNotIn("reasoning_effort", request)

    def test_claude_uses_auto_tool_with_instruction(self):
        _, fake = _call(CLAUDE_SLOT, _tool(json.dumps(GOOD)))
        request = fake.requests[0]
        self.assertEqual(request["tool_choice"], "auto")
        self.assertIn("submit", request["messages"][-1]["content"])
        self.assertTrue(request["messages"][-1]["content"].startswith("user"))
        self.assertEqual(len(request["tools"]), 1)


class ParsingTests(unittest.TestCase):
    def test_result_metadata(self):
        result, _ = _call(GPT_SLOT, _content(json.dumps(GOOD), usage=(7, 3)))
        self.assertEqual(result.output, GOOD)
        self.assertEqual(result.usage, {"prompt_tokens": 7, "completion_tokens": 3})
        self.assertFalse(result.repaired)
        self.assertGreaterEqual(result.elapsed_ms, 0)

    def test_fenced_content_tolerated(self):
        result, _ = _call(GPT_SLOT, _content("```json\n" + json.dumps(GOOD) + "\n```"))
        self.assertEqual(result.output, GOOD)

    def test_tool_mode_falls_back_to_content(self):
        result, _ = _call(CLAUDE_SLOT, _content(json.dumps(GOOD)))
        self.assertEqual(result.output, GOOD)


class RepairTests(unittest.TestCase):
    def test_repair_success_sends_error_and_raw_output(self):
        bad = json.dumps({"top1": "ILE"})
        result, fake = _call(GPT_SLOT, _content(bad), _content(json.dumps(GOOD), usage=(4, 2)))
        self.assertTrue(result.repaired)
        self.assertEqual(result.output, GOOD)
        self.assertEqual(result.usage, {"prompt_tokens": 14, "completion_tokens": 7})
        second = fake.requests[1]["messages"]
        self.assertEqual(second[-2], {"role": "assistant", "content": bad})
        self.assertEqual(second[-1]["role"], "user")
        self.assertIn("p", second[-1]["content"])

    def test_repair_failure_abstains(self):
        with self.assertRaises(PanelistAbstained) as ctx:
            _call(GPT_SLOT, _content("not json"), _content("still not json"))
        self.assertEqual(ctx.exception.error_code, "invalid_json")

    def test_exactly_one_repair(self):
        fake = FakeCompletions(_content("x"), _content("y"), _content(json.dumps(GOOD)))
        with self.assertRaises(PanelistAbstained):
            PanelistClient(GPT_SLOT, completions=fake).call("s", "u", SCHEMA, "submit")
        self.assertEqual(len(fake.requests), 2)

    def test_semantic_validator_triggers_repair(self):
        def validator(data):
            if data["p"] > 0.5:
                raise ValueError("p too high")

        with self.assertRaises(PanelistAbstained) as ctx:
            _call(GPT_SLOT, _content(json.dumps(GOOD)), _content(json.dumps(GOOD)), validator=validator)
        self.assertEqual(ctx.exception.error_code, "semantic_invalid")

    def test_empty_output_abstains(self):
        with self.assertRaises(PanelistAbstained) as ctx:
            _call(GEMINI_SLOT, _content(""), _content(None))
        self.assertEqual(ctx.exception.error_code, "empty_output")

    def test_provider_error_abstains_without_repair(self):
        fake = FakeCompletions(RuntimeError("boom"))
        with self.assertRaises(PanelistAbstained) as ctx:
            PanelistClient(GPT_SLOT, completions=fake).call("s", "u", SCHEMA, "submit")
        self.assertEqual(ctx.exception.error_code, "provider_error")
        self.assertEqual(len(fake.requests), 1)


def _truncated(usage=(10, 5)):
    response = _tool('{"top1": "IL')
    response.choices[0].finish_reason = "length"
    return response


class BudgetAndTruncationTests(unittest.TestCase):
    def test_every_slot_sends_an_explicit_completion_budget(self):
        for slot, key, other in ((GPT_SLOT, "max_completion_tokens", "max_tokens"),
                                 (CLAUDE_SLOT, "max_tokens", "max_completion_tokens"),
                                 (GEMINI_SLOT, "max_tokens", "max_completion_tokens")):
            request = PanelistClient(slot, completions=FakeCompletions()).build_request(
                [{"role": "user", "content": "x"}], SCHEMA, "submit")
            self.assertEqual(request[key], 4096)
            self.assertNotIn(other, request)

    def test_truncation_then_short_answer_is_repaired(self):
        result, fake = _call(CLAUDE_SLOT, _truncated(), _tool(json.dumps(GOOD)))
        self.assertTrue(result.repaired)
        self.assertIn("更短", fake.requests[1]["messages"][-1]["content"])

    def test_persistent_truncation_abstains_with_distinct_code(self):
        with self.assertRaises(PanelistAbstained) as ctx:
            _call(CLAUDE_SLOT, _truncated(), _truncated())
        self.assertEqual(ctx.exception.error_code, "truncated")

    def test_provider_error_detail_has_status_and_message_without_key(self):
        class Forbidden(Exception):
            status_code = 403

        with unittest.mock.patch.object(type(GEMINI_SLOT), "api_key", lambda self: "sk-secret"):
            with self.assertRaises(PanelistAbstained) as ctx:
                _call(GEMINI_SLOT, Forbidden("Upstream access forbidden sk-secret"))
        self.assertEqual(ctx.exception.error_code, "provider_error")
        self.assertIn("403", ctx.exception.detail)
        self.assertIn("Upstream access forbidden", ctx.exception.detail)
        self.assertNotIn("sk-secret", ctx.exception.detail)


class ExtraBodyTests(unittest.TestCase):
    def test_extra_body_sent_on_first_and_repair_requests(self):
        from socionics_agent.report.panel.slots import DEEPSEEK_SLOT, QWEN_SLOT

        for slot in (DEEPSEEK_SLOT, QWEN_SLOT):
            good = _tool(json.dumps(GOOD)) if slot is DEEPSEEK_SLOT else _content(json.dumps(GOOD))
            bad = _tool("{}") if slot is DEEPSEEK_SLOT else _content("{}")
            _, fake = _call(slot, bad, good)
            self.assertEqual(len(fake.requests), 2)
            for request in fake.requests:
                self.assertEqual(request["extra_body"], {"enable_thinking": False})
                self.assertIn("max_tokens", request)

    def test_slots_without_extra_body_send_none(self):
        _, fake = _call(GPT_SLOT, _content(json.dumps(GOOD)))
        self.assertNotIn("extra_body", fake.requests[0])


class _Transient(Exception):
    status_code = 503


class DeadlineTests(unittest.TestCase):
    def _client(self, completions, **kwargs):
        sleeps = []
        client = PanelistClient(GEMINI_SLOT, completions=completions, sleep=sleeps.append, **kwargs)
        return client, sleeps

    def _run(self, client):
        return client.call("s", "u", SCHEMA, "submit")

    def test_call_that_never_returns_abstains_with_deadline(self):
        import threading
        import time

        release = threading.Event()

        class Hung:
            def create(self, **kwargs):
                release.wait(5)

        client, _ = self._client(Hung(), deadline_seconds=0.2)
        started = time.monotonic()
        with self.assertRaises(PanelistAbstained) as caught:
            self._run(client)
        release.set()
        self.assertEqual(caught.exception.error_code, "deadline")
        self.assertLess(time.monotonic() - started, 2)

    def test_transient_error_then_success_within_budget(self):
        client, sleeps = self._client(FakeCompletions(_Transient("x"), _content(json.dumps(GOOD))))
        result = self._run(client)
        self.assertEqual(result.retries, 1)
        self.assertEqual(sleeps, [2.0])

    def test_no_retry_when_budget_too_small(self):
        fake = FakeCompletions(_Transient("x"), _content(json.dumps(GOOD)))
        client, sleeps = self._client(fake, deadline_seconds=6)  # 6 - 2s backoff < 5s minimum
        with self.assertRaises(PanelistAbstained) as caught:
            self._run(client)
        self.assertEqual(caught.exception.error_code, "deadline")
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(sleeps, [])

    def test_repair_skipped_when_budget_spent(self):
        fake = FakeCompletions(_content("not json"), _content(json.dumps(GOOD)))
        client, _ = self._client(fake, deadline_seconds=4)  # below the 5s minimum
        with self.assertRaises(PanelistAbstained) as caught:
            self._run(client)
        self.assertEqual(caught.exception.error_code, "invalid_json")
        self.assertEqual(len(fake.requests), 1)

    def test_self_built_client_has_no_sdk_retries_and_capped_timeout(self):
        with unittest.mock.patch("socionics_agent.report.panel.client.slot_completions") as built:
            PanelistClient(GEMINI_SLOT, deadline_seconds=60)._get_completions()
        self.assertEqual(built.call_args.kwargs["max_retries"], 0)
        self.assertLessEqual(built.call_args.kwargs["timeout"], 60)


if __name__ == "__main__":
    unittest.main()
