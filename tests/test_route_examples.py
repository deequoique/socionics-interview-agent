"""Dynamic few-shot for the intent router: bank, selection, request shape, trace, evaluation script."""

from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from socionics_agent.guardrails import check as guardrail_check
from socionics_agent.interview.conversation import RouteKind
from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.route_examples import (
    DEFAULT_EVAL_PATH, DEFAULT_EXAMPLES_PATH, FEWSHOT_K, MAX_PER_KIND, RouteExampleBank, load_records, tokens,
)
from socionics_agent.interview.trace import TurnTrace
from scripts.evaluate_route_fewshot import FakeClient, build_report, build_state, main as evaluate_main
from typing import get_args
from socionics_agent.prompt_roles import DATA_NOTICE_ZH

# sha256 of the route instruction before few-shot existed (zero-shot must not drift).
_ZERO_SHOT_INSTRUCTION_SHA256 = "98e3c75f85a22349a1b70045f70bcada8f5ec11350b66e1041eda3b1a3f40ad9"


class BankTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.examples = load_records(DEFAULT_EXAMPLES_PATH)
        cls.cases = load_records(DEFAULT_EVAL_PATH)

    def test_counts_per_kind(self):
        kinds = set(get_args(RouteKind))
        self.assertEqual(Counter(e.kind for e in self.examples), {k: 10 for k in kinds})
        self.assertEqual(Counter(e.kind for e in self.cases), {k: 8 for k in kinds})

    def test_examples_and_eval_are_disjoint(self):
        self.assertFalse({e.id for e in self.examples} & {e.id for e in self.cases})
        self.assertFalse({e.user_text for e in self.examples} & {e.user_text for e in self.cases})
        self.assertEqual(len({e.user_text for e in self.cases}), len(self.cases))
        self.assertTrue(all(e.id.startswith("ev.") for e in self.cases))

    def test_no_text_is_blocked_by_the_guardrail(self):
        # A blocked or redacted message never reaches the router in production.
        for record in (*self.examples, *self.cases):
            decision = guardrail_check(record.user_text)
            self.assertEqual((decision.action, decision.text), ("pass", record.user_text), record.id)

    def test_selection_is_deterministic_and_capped(self):
        bank = RouteExampleBank.load()
        first = bank.select("不对，其实是我同事先提的方案")
        self.assertEqual(first, bank.select("不对，其实是我同事先提的方案"))
        self.assertEqual(len(first), FEWSHOT_K)
        for text in ("没问题", "我想聊聊最近看的电影", "上周我把报告提前交了"):
            kinds = Counter(e.kind for e in bank.select(text))
            self.assertLessEqual(max(kinds.values()), MAX_PER_KIND)

    def test_empty_token_query_returns_k_by_id_order(self):
        selected = RouteExampleBank.load().select("???")
        self.assertEqual(len(selected), FEWSHOT_K)
        self.assertEqual([e.id for e in selected], sorted(e.id for e in selected))

    def test_tokens_mix_cjk_bigrams_and_ascii_words(self):
        self.assertEqual(tokens("我同事 Said ok"), {"我同", "同事", "said", "ok"})


class _Recorder:
    def __init__(self, route):
        self.requests, self._route = [], route

    def conversation(self, request):
        self.requests.append(request)
        return dict(self._route)


_CONVERSATION = dict(kind="conversation", new_event=False, correction_field=None, correction_value=None,
                     factual_text=None, conversation_text=None, target_index=None)


class RequestShapeTests(unittest.TestCase):
    def state(self):
        return build_state(load_records(DEFAULT_EVAL_PATH)[0])

    def test_few_shot_request_has_exactly_k_examples_and_sentence(self):
        client = _Recorder(_CONVERSATION)
        policy = ProviderConversationPolicy(client, model="m")
        policy.route("这个访谈大概要多久呢", self.state())
        request = client.requests[0]
        self.assertEqual(len(request["examples"]), FEWSHOT_K)
        self.assertEqual(set(request["examples"][0]), {"id", "user_text", "context", "route"})
        self.assertIn("labelled references", request["instruction"])
        self.assertEqual(policy.last_example_ids, tuple(e["id"] for e in request["examples"]))

    def test_zero_shot_request_is_unchanged(self):
        client = _Recorder(_CONVERSATION)
        policy = ProviderConversationPolicy(client, model="m", examples=None)
        policy.route("你好", self.state())
        request = client.requests[0]
        self.assertNotIn("examples", request)
        self.assertEqual(set(request), {"operation", "instruction", "context", "user_text", "output_schema"})
        self.assertEqual(hashlib.sha256(request["instruction"].encode()).hexdigest(), _ZERO_SHOT_INSTRUCTION_SHA256)
        self.assertEqual(policy.last_example_ids, ())

    def test_zero_shot_model_messages_keep_the_pinned_instruction(self):
        # After role separation the instruction lives only in the system message.
        class _Responses:
            calls = []

            def create(self, **kwargs):
                self.calls.append(kwargs)
                raise RuntimeError("captured")

        class _Client:
            responses = _Responses()

        policy = ProviderConversationPolicy(_Client(), model="m", examples=None)
        with self.assertRaises(Exception):
            policy.route("你好", self.state())
        system, user = _Client.responses.calls[0]["input"]
        instruction = system["content"].removesuffix("\n\n" + DATA_NOTICE_ZH)
        self.assertEqual(hashlib.sha256(instruction.encode()).hexdigest(), _ZERO_SHOT_INSTRUCTION_SHA256)
        self.assertEqual(list(json.loads(user["content"])), ["operation", "context", "user_text"])

    def test_failed_route_leaves_no_example_ids(self):
        client = _Recorder({**_CONVERSATION, "kind": "bogus"})
        policy = ProviderConversationPolicy(client, model="m")
        with self.assertRaises(ValueError):
            policy.route("你好", self.state())
        self.assertEqual(policy.last_example_ids, ())


class TraceTests(unittest.TestCase):
    def test_snapshot_carries_example_ids_only(self):
        with TemporaryDirectory() as root:
            trace = TurnTrace("route-examples")
            policy = ProviderConversationPolicy(_Recorder(_CONVERSATION), model="m")
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="route-examples", conversation_policy=policy,
                on_route_examples=trace.record_route_examples)
            before = coordinator.state
            with trace.activate(1, thread_role="turn"):
                result = coordinator.handle_user_input("这个访谈大概要多久呢")
            ids = trace.snapshot(before, coordinator.state, result)["route_examples"]
            self.assertEqual(ids, list(policy.last_example_ids))
            self.assertEqual(len(ids), FEWSHOT_K)
            self.assertTrue(any(r.stage == "routing" and r.reason == f"fewshot:{FEWSHOT_K}" for r in trace.drain()))

    def test_snapshot_carries_route_kind_only(self):
        with TemporaryDirectory() as root:
            trace = TurnTrace("route-kind")
            policy = ProviderConversationPolicy(_Recorder(_CONVERSATION), model="m")
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="route-kind", conversation_policy=policy,
                on_route_kind=trace.record_route_kind)
            before = coordinator.state
            with trace.activate(1, thread_role="turn"):
                result = coordinator.handle_user_input("这个访谈大概要多久呢")
            self.assertEqual(trace.snapshot(before, coordinator.state, result)["route_kind"], "conversation")
            with trace.activate(2, thread_role="turn"):
                self.assertIsNone(trace.snapshot(before, before, None)["route_kind"])

    def test_absent_without_examples(self):
        with TemporaryDirectory() as root:
            trace = TurnTrace("route-none")
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="route-none",
                                               on_route_examples=trace.record_route_examples)
            before = coordinator.state
            with trace.activate(1, thread_role="turn"):
                result = coordinator.handle_user_input("你好")
            self.assertIsNone(trace.snapshot(before, coordinator.state, result)["route_examples"])


class EvaluationScriptTests(unittest.TestCase):
    def test_fake_run_writes_aggregates_without_case_text(self):
        with TemporaryDirectory() as out:
            self.assertEqual(evaluate_main(["--fake", "--out", out]), 0)
            raw = (Path(out) / "route-fewshot.v1.json").read_text(encoding="utf-8")
            markdown = (Path(out) / "route-fewshot.v1.md").read_text(encoding="utf-8")
        report = json.loads(raw)
        self.assertEqual(report["cases"], 88)
        self.assertEqual(report["model"], "fake")
        self.assertIn("Mode: fake; model: fake; cases: 88", markdown)
        for arm in ("zero_shot", "few_shot"):
            self.assertEqual(report[arm]["calls"], 88)
            self.assertEqual(set(report[arm]["per_kind"]), set(get_args(RouteKind)))
            self.assertIn("confusion", report[arm])
        self.assertGreater(report["few_shot"]["kind_accuracy"], report["zero_shot"]["kind_accuracy"])
        for case in load_records(DEFAULT_EVAL_PATH):
            self.assertNotIn(case.user_text, raw)
            self.assertNotIn(case.user_text, markdown)

    def test_invalid_output_is_scored_wrong(self):
        cases = load_records(DEFAULT_EVAL_PATH)[:2]

        class Broken:
            def conversation(self, request):
                return {"kind": "bogus"}

        report = build_report(cases, Broken(), "m", "fake")
        self.assertEqual(report["few_shot"]["kind_accuracy"], 0.0)
        self.assertEqual(report["few_shot"]["invalid_outputs"], {"ValueError": 2})


if __name__ == "__main__":
    unittest.main()
