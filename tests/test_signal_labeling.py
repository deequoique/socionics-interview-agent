"""``socionics_agent.calibration.signal_labeling``/``signal_paraphrase``:
request/response contract, verbatim-or-missing resolution, dimension
derivation, and the provider/deterministic labelers
(``10-06-element-signal-labeler`` PRD R1-R2/R7, AC1-AC3).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import unittest

from socionics_agent.calibration.signal_labeling import (
    SIGNAL_LABEL_JSON_SCHEMA,
    SIGNAL_LABELING_CONTRACT_VERSION,
    DeterministicSignalLabeler,
    ProviderSignalLabeler,
    SignalLabel,
    build_labeling_request,
    derive_dimension,
    request_id_for,
    usage_from_result,
    validate_labeling_response,
)
from socionics_agent.calibration.signal_paraphrase import (
    ANSWER_PARAPHRASE_CONTRACT_VERSION,
    DeterministicAnswerParaphraser,
    ProviderAnswerParaphraser,
    build_paraphrase_request,
    paraphrase_request_id_for,
    validate_paraphrase,
)
from socionics_agent.errors import SchemaError

_ANSWER_TEXT = "我自己做主处理了这件事，没有求助别人，后来证明这么做是对的。"


def _full_payload(**overrides):
    base = {
        "strength": {"judgement": "strong", "evidence": "自己做主处理了这件事"},
        "value": {"judgement": "unclear", "evidence": None},
        "parameters": {
            "EX": {"present": True, "evidence": "证明这么做是对的"},
            "NR": {"present": False, "evidence": None},
            "ST": {"present": False, "evidence": None},
            "TM": {"present": False, "evidence": None},
        },
    }
    base.update(overrides)
    return base


class SignalLabelTests(unittest.TestCase):
    def test_equality_and_to_dict(self) -> None:
        label = SignalLabel(
            strength="strong", value="unclear", parameters={"EX": "absent", "NR": "absent", "ST": "absent", "TM": "absent"},
            evidence={"strength": "x"}, non_verbatim=0,
        )
        same = SignalLabel(
            strength="strong", value="unclear", parameters={"EX": "absent", "NR": "absent", "ST": "absent", "TM": "absent"},
            evidence={"strength": "x"}, non_verbatim=0,
        )
        self.assertEqual(label, same)
        self.assertEqual(
            label.to_dict(),
            {
                "strength": "strong",
                "value": "unclear",
                "parameters": {"EX": "absent", "NR": "absent", "ST": "absent", "TM": "absent"},
                "evidence": {"strength": "x"},
                "non_verbatim": 0,
            },
        )


class RequestIdTests(unittest.TestCase):
    def test_opaque_and_deterministic(self) -> None:
        rid = request_id_for("respondent_42", "q01", "base", 0)
        self.assertEqual(len(rid), 16)
        self.assertNotIn("respondent_42", rid)
        self.assertEqual(rid, request_id_for("respondent_42", "q01", "base", 0))

    def test_differs_by_any_component(self) -> None:
        base = request_id_for("r1", "q01", "base", 0)
        self.assertNotEqual(base, request_id_for("r2", "q01", "base", 0))
        self.assertNotEqual(base, request_id_for("r1", "q02", "base", 0))
        self.assertNotEqual(base, request_id_for("r1", "q01", "alt_wording", 0))
        self.assertNotEqual(base, request_id_for("r1", "q01", "base", 1))


class BuildLabelingRequestTests(unittest.TestCase):
    def test_request_shape_and_no_leakage(self) -> None:
        rid = request_id_for("respondent_secret", "q01", "base", 0)
        request = build_labeling_request(rid, "question text", "Ti", _ANSWER_TEXT)
        self.assertEqual(
            request,
            {
                "contract": SIGNAL_LABELING_CONTRACT_VERSION,
                "request_id": rid,
                "question": {"text": "question text", "element": "Ti"},
                "answer_text": _ANSWER_TEXT,
            },
        )
        serialized = json.dumps(request, ensure_ascii=False)
        # AC1: no respondent id, no type code, no other answer text.
        self.assertNotIn("respondent_secret", serialized)
        self.assertNotIn("LII", serialized)
        self.assertNotIn("这是另一个人的回答", serialized)

    def test_invalid_element_rejected(self) -> None:
        with self.assertRaises(SchemaError):
            build_labeling_request("rid", "q", "NotAnElement", "text")


class ValidateLabelingResponseTests(unittest.TestCase):
    def test_happy_path_keeps_verbatim_evidence(self) -> None:
        label = validate_labeling_response(_full_payload(), _ANSWER_TEXT)
        self.assertEqual(label.strength, "strong")
        self.assertEqual(label.value, "unclear")
        self.assertEqual(label.parameters["EX"], "present")
        self.assertEqual(label.parameters["NR"], "absent")
        self.assertEqual(label.non_verbatim, 0)
        self.assertEqual(label.evidence["strength"], "自己做主处理了这件事")
        self.assertEqual(label.evidence["EX"], "证明这么做是对的")
        self.assertNotIn("value", label.evidence)
        self.assertEqual(label.to_dict()["strength"], "strong")

    def test_non_verbatim_strength_becomes_missing(self) -> None:
        payload = _full_payload(strength={"judgement": "weak", "evidence": "完全不在原文里的句子"})
        label = validate_labeling_response(payload, _ANSWER_TEXT)
        self.assertEqual(label.strength, "missing")
        self.assertEqual(label.non_verbatim, 1)
        self.assertNotIn("strength", label.evidence)

    def test_null_evidence_on_non_unclear_judgement_becomes_missing(self) -> None:
        payload = _full_payload(strength={"judgement": "weak", "evidence": None})
        label = validate_labeling_response(payload, _ANSWER_TEXT)
        self.assertEqual(label.strength, "missing")
        self.assertEqual(label.non_verbatim, 1)

    def test_empty_string_evidence_becomes_missing(self) -> None:
        payload = _full_payload(value={"judgement": "valued", "evidence": "   "})
        label = validate_labeling_response(payload, _ANSWER_TEXT)
        self.assertEqual(label.value, "missing")
        self.assertEqual(label.non_verbatim, 1)

    def test_evidence_rewritten_when_it_matches_only_after_normalization(self) -> None:
        payload = _full_payload(strength={"judgement": "strong", "evidence": "自己做主，处理了这件事"})
        label = validate_labeling_response(payload, _ANSWER_TEXT)
        self.assertEqual(label.strength, "strong")
        self.assertEqual(label.evidence["strength"], "自己做主处理了这件事")
        self.assertEqual(label.non_verbatim, 0)

    def test_evidence_on_unclear_judgement_is_ignored_not_an_error(self) -> None:
        payload = _full_payload(value={"judgement": "unclear", "evidence": "完全不在原文里的句子"})
        label = validate_labeling_response(payload, _ANSWER_TEXT)
        self.assertEqual(label.value, "unclear")
        self.assertEqual(label.non_verbatim, 0)
        self.assertNotIn("value", label.evidence)

    def test_evidence_on_absent_parameter_is_ignored_not_an_error(self) -> None:
        payload = _full_payload(
            parameters={
                "EX": {"present": False, "evidence": "完全不在原文里的句子"},
                "NR": {"present": False, "evidence": None},
                "ST": {"present": False, "evidence": None},
                "TM": {"present": False, "evidence": None},
            }
        )
        label = validate_labeling_response(payload, _ANSWER_TEXT)
        self.assertEqual(label.parameters["EX"], "absent")
        self.assertEqual(label.non_verbatim, 0)
        self.assertNotIn("EX", label.evidence)

    def test_non_verbatim_parameter_becomes_missing(self) -> None:
        payload = _full_payload(
            parameters={
                "EX": {"present": True, "evidence": "完全不在原文里的句子"},
                "NR": {"present": False, "evidence": None},
                "ST": {"present": False, "evidence": None},
                "TM": {"present": False, "evidence": None},
            }
        )
        label = validate_labeling_response(payload, _ANSWER_TEXT)
        self.assertEqual(label.parameters["EX"], "missing")
        self.assertEqual(label.non_verbatim, 1)

    def test_accepts_json_string_payload(self) -> None:
        label = validate_labeling_response(json.dumps(_full_payload()), _ANSWER_TEXT)
        self.assertEqual(label.strength, "strong")

    # --- fail-closed schema violations (AC2) ---

    def test_invalid_strength_judgement_rejected(self) -> None:
        payload = _full_payload(strength={"judgement": "medium", "evidence": None})
        with self.assertRaises(SchemaError):
            validate_labeling_response(payload, _ANSWER_TEXT)

    def test_invalid_value_judgement_rejected(self) -> None:
        payload = _full_payload(value={"judgement": "neutral", "evidence": None})
        with self.assertRaises(SchemaError):
            validate_labeling_response(payload, _ANSWER_TEXT)

    def test_missing_top_level_key_rejected(self) -> None:
        payload = _full_payload()
        del payload["value"]
        with self.assertRaises(SchemaError):
            validate_labeling_response(payload, _ANSWER_TEXT)

    def test_extra_top_level_key_rejected(self) -> None:
        payload = _full_payload()
        payload["extra"] = 1
        with self.assertRaises(SchemaError):
            validate_labeling_response(payload, _ANSWER_TEXT)

    def test_missing_parameter_rejected(self) -> None:
        payload = _full_payload()
        del payload["parameters"]["TM"]
        with self.assertRaises(SchemaError):
            validate_labeling_response(payload, _ANSWER_TEXT)

    def test_extra_parameter_rejected(self) -> None:
        payload = _full_payload()
        payload["parameters"]["XX"] = {"present": False, "evidence": None}
        with self.assertRaises(SchemaError):
            validate_labeling_response(payload, _ANSWER_TEXT)

    def test_non_boolean_present_rejected(self) -> None:
        payload = _full_payload()
        payload["parameters"]["EX"] = {"present": "yes", "evidence": None}
        with self.assertRaises(SchemaError):
            validate_labeling_response(payload, _ANSWER_TEXT)

    def test_malformed_json_string_rejected(self) -> None:
        with self.assertRaises(SchemaError):
            validate_labeling_response("{not json", _ANSWER_TEXT)

    def test_non_mapping_payload_rejected(self) -> None:
        with self.assertRaises(SchemaError):
            validate_labeling_response(["not", "a", "mapping"], _ANSWER_TEXT)


class DeriveDimensionTests(unittest.TestCase):
    def test_each_highest_parameter_case(self) -> None:
        self.assertEqual(
            derive_dimension({"EX": "absent", "NR": "absent", "ST": "absent", "TM": "present"}), 4
        )
        self.assertEqual(
            derive_dimension({"EX": "absent", "NR": "absent", "ST": "present", "TM": "absent"}), 3
        )
        self.assertEqual(
            derive_dimension({"EX": "absent", "NR": "present", "ST": "absent", "TM": "absent"}), 2
        )
        self.assertEqual(
            derive_dimension({"EX": "present", "NR": "absent", "ST": "absent", "TM": "absent"}), 1
        )

    def test_highest_wins_when_several_present(self) -> None:
        self.assertEqual(
            derive_dimension({"EX": "present", "NR": "present", "ST": "present", "TM": "absent"}), 3
        )

    def test_empty_case_is_none(self) -> None:
        self.assertIsNone(derive_dimension({"EX": "absent", "NR": "absent", "ST": "absent", "TM": "absent"}))

    def test_any_missing_parameter_is_none(self) -> None:
        self.assertIsNone(
            derive_dimension({"EX": "present", "NR": "missing", "ST": "absent", "TM": "absent"})
        )
        # Even when the missing one would itself have been ignored/irrelevant.
        self.assertIsNone(
            derive_dimension(
                {"EX": "present", "NR": "absent", "ST": "absent", "TM": "missing"}, ignore=("TM",)
            )
        )

    def test_strict_variant_ignores_explicit_demands(self) -> None:
        parameters = {"EX": "present", "NR": "present", "ST": "absent", "TM": "absent"}
        self.assertEqual(derive_dimension(parameters), 2)  # raw: NR is highest present
        self.assertEqual(derive_dimension(parameters, ignore=("NR",)), 1)  # strict: EX remains


class ProviderSignalLabelerTests(unittest.TestCase):
    class _FakeResponse:
        def __init__(self, text: str) -> None:
            self.output_text = text

    class _FakeResponses:
        def __init__(self, text: str) -> None:
            self._text = text
            self.calls: list[dict] = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return ProviderSignalLabelerTests._FakeResponse(self._text)

    class _FakeClient:
        def __init__(self, text: str) -> None:
            self.responses = ProviderSignalLabelerTests._FakeResponses(text)
            self.model_version = "fake-client-v0"

    def test_builds_expected_create_kwargs(self) -> None:
        response_text = json.dumps(_full_payload(), ensure_ascii=False)
        client = self._FakeClient(response_text)
        labeler = ProviderSignalLabeler(
            client, system_prompt="SYSTEM PROMPT", model="gpt-test", reasoning_effort="low",
        )
        request = build_labeling_request(request_id_for("r1", "q01", "base", 0), "q text", "Ti", _ANSWER_TEXT)
        result = labeler.label(request)
        self.assertEqual(result, response_text)
        self.assertEqual(labeler.requests, [request])

        call = client.responses.calls[0]
        self.assertEqual(call["model"], "gpt-test")
        self.assertEqual(call["reasoning"], {"effort": "low"})
        self.assertFalse(call["store"])
        self.assertEqual(call["input"][0], {"role": "system", "content": "SYSTEM PROMPT"})
        user_text = call["input"][1]["content"][0]["text"]
        self.assertEqual(json.loads(user_text), request)
        self.assertEqual(call["text"]["format"]["type"], "json_schema")
        self.assertEqual(call["text"]["format"]["name"], "socionics_element_signal_label")
        self.assertTrue(call["text"]["format"]["strict"])
        self.assertEqual(call["text"]["format"]["schema"], SIGNAL_LABEL_JSON_SCHEMA)

    def test_rejects_mapping_as_client(self) -> None:
        with self.assertRaises(SchemaError):
            ProviderSignalLabeler({}, system_prompt="x")


class DeterministicSignalLabelerTests(unittest.TestCase):
    def test_default_response_is_all_unclear_absent(self) -> None:
        fake = DeterministicSignalLabeler()
        request = build_labeling_request(request_id_for("r1", "q01", "base", 0), "q", "Ti", _ANSWER_TEXT)
        label = validate_labeling_response(fake.label(request), _ANSWER_TEXT)
        self.assertEqual(label.strength, "unclear")
        self.assertEqual(label.value, "unclear")
        self.assertTrue(all(state == "absent" for state in label.parameters.values()))
        self.assertEqual(fake.requests, [request])

    def test_fixtures_are_consumed_in_order(self) -> None:
        fake = DeterministicSignalLabeler([{"a": 1}, {"b": 2}])
        self.assertEqual(fake.label({"x": 1}), {"a": 1})
        self.assertEqual(fake.label({"x": 2}), {"b": 2})

    def test_thread_safe_across_a_worker_pool(self) -> None:
        fake = DeterministicSignalLabeler(function=lambda request: {"echo": request["i"]})
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: fake.label({"i": i}), range(64)))
        self.assertEqual(sorted(results, key=lambda item: item["echo"]), [{"echo": i} for i in range(64)])
        self.assertEqual(len(fake.requests), 64)


class ParaphraseRequestIdTests(unittest.TestCase):
    def test_opaque_and_deterministic(self) -> None:
        rid = paraphrase_request_id_for("respondent_42", "q01")
        self.assertEqual(len(rid), 16)
        self.assertNotIn("respondent_42", rid)
        self.assertEqual(rid, paraphrase_request_id_for("respondent_42", "q01"))
        self.assertNotEqual(rid, paraphrase_request_id_for("respondent_42", "q02"))


class BuildParaphraseRequestTests(unittest.TestCase):
    def test_request_shape_and_no_leakage(self) -> None:
        rid = paraphrase_request_id_for("respondent_secret", "q01")
        request = build_paraphrase_request(rid, _ANSWER_TEXT)
        self.assertEqual(
            request,
            {"contract": ANSWER_PARAPHRASE_CONTRACT_VERSION, "request_id": rid, "answer_text": _ANSWER_TEXT},
        )
        self.assertNotIn("respondent_secret", json.dumps(request, ensure_ascii=False))


class ValidateParaphraseTests(unittest.TestCase):
    def test_happy_path(self) -> None:
        self.assertEqual(validate_paraphrase({"paraphrase": "改写后的文本"}), "改写后的文本")

    def test_accepts_json_string(self) -> None:
        self.assertEqual(validate_paraphrase(json.dumps({"paraphrase": "x"})), "x")

    def test_empty_paraphrase_rejected(self) -> None:
        with self.assertRaises(SchemaError):
            validate_paraphrase({"paraphrase": "   "})

    def test_extra_key_rejected(self) -> None:
        with self.assertRaises(SchemaError):
            validate_paraphrase({"paraphrase": "x", "extra": 1})

    def test_missing_key_rejected(self) -> None:
        with self.assertRaises(SchemaError):
            validate_paraphrase({})


class DeterministicAnswerParaphraserTests(unittest.TestCase):
    def test_default_function_marks_output_clearly(self) -> None:
        fake = DeterministicAnswerParaphraser()
        request = build_paraphrase_request(paraphrase_request_id_for("r1", "q01"), _ANSWER_TEXT)
        result = fake.paraphrase(request)
        paraphrase = validate_paraphrase(result)
        self.assertNotEqual(paraphrase, _ANSWER_TEXT)
        self.assertIn(_ANSWER_TEXT, paraphrase)

    def test_thread_safe_across_a_worker_pool(self) -> None:
        fake = DeterministicAnswerParaphraser(function=lambda request: {"paraphrase": f"p{request['i']}"})
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: fake.paraphrase({"i": i}), range(64)))
        self.assertEqual(len(fake.requests), 64)
        self.assertEqual(sorted(item["paraphrase"] for item in results), sorted(f"p{i}" for i in range(64)))


class ProviderAnswerParaphraserTests(unittest.TestCase):
    class _FakeResponse:
        def __init__(self, text: str) -> None:
            self.output_text = text

    class _FakeResponses:
        def __init__(self, text: str) -> None:
            self._text = text
            self.calls: list[dict] = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return ProviderAnswerParaphraserTests._FakeResponse(self._text)

    class _FakeClient:
        def __init__(self, text: str) -> None:
            self.responses = ProviderAnswerParaphraserTests._FakeResponses(text)
            self.model_version = "fake-client-v0"

    def test_builds_expected_create_kwargs(self) -> None:
        response_text = json.dumps({"paraphrase": "改写后的文本"}, ensure_ascii=False)
        client = self._FakeClient(response_text)
        paraphraser = ProviderAnswerParaphraser(client, model="gpt-test", reasoning_effort="low")
        request = build_paraphrase_request(paraphrase_request_id_for("r1", "q01"), _ANSWER_TEXT)
        result = paraphraser.paraphrase(request)
        self.assertEqual(result, response_text)
        call = client.responses.calls[0]
        self.assertEqual(call["text"]["format"]["name"], "socionics_answer_paraphrase")
        self.assertTrue(call["text"]["format"]["strict"])

    def test_rejects_mapping_as_client(self) -> None:
        with self.assertRaises(SchemaError):
            ProviderAnswerParaphraser({})


class _FakeUsageDetails:
    def __init__(self, **fields) -> None:
        for key, value in fields.items():
            setattr(self, key, value)


class _FakeUsage:
    def __init__(
        self,
        *,
        input_tokens=None,
        output_tokens=None,
        cached_tokens=None,
        reasoning_tokens=None,
    ) -> None:
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.input_tokens_details = _FakeUsageDetails(cached_tokens=cached_tokens)
        self.output_tokens_details = _FakeUsageDetails(reasoning_tokens=reasoning_tokens)


class _FakeResultWithUsage:
    def __init__(self, text: str, usage: _FakeUsage | None) -> None:
        self.output_text = text
        self.usage = usage


class UsageFromResultTests(unittest.TestCase):
    def test_full_usage_extracted(self) -> None:
        result = _FakeResultWithUsage(
            "x", _FakeUsage(input_tokens=100, output_tokens=20, cached_tokens=40, reasoning_tokens=5)
        )
        self.assertEqual(
            usage_from_result(result),
            {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 40, "reasoning_tokens": 5},
        )

    def test_no_usage_attribute_is_none(self) -> None:
        self.assertIsNone(usage_from_result("plain string result"))
        self.assertIsNone(usage_from_result({"strength": {}}))

    def test_missing_sub_fields_become_none(self) -> None:
        result = _FakeResultWithUsage("x", _FakeUsage())
        self.assertEqual(
            usage_from_result(result),
            {"input_tokens": None, "output_tokens": None, "cached_input_tokens": None, "reasoning_tokens": None},
        )

    def test_usage_without_details_objects(self) -> None:
        class _BareUsage:
            input_tokens = 7
            output_tokens = 3

        result = _FakeResultWithUsage("x", _BareUsage())
        self.assertEqual(
            usage_from_result(result),
            {"input_tokens": 7, "output_tokens": 3, "cached_input_tokens": None, "reasoning_tokens": None},
        )


class ProviderSignalLabelerUsageTests(unittest.TestCase):
    class _FakeResponses:
        def __init__(self, result) -> None:
            self._result = result
            self.calls: list[dict] = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return self._result

    class _FakeClient:
        def __init__(self, result) -> None:
            self.responses = ProviderSignalLabelerUsageTests._FakeResponses(result)
            self.model_version = "fake-client-v0"

    def test_label_with_usage_returns_text_and_usage(self) -> None:
        response_text = json.dumps(_full_payload(), ensure_ascii=False)
        result = _FakeResultWithUsage(
            response_text, _FakeUsage(input_tokens=50, output_tokens=10, cached_tokens=0, reasoning_tokens=2)
        )
        client = self._FakeClient(result)
        labeler = ProviderSignalLabeler(client, system_prompt="SYSTEM PROMPT", model="gpt-test")
        request = build_labeling_request(request_id_for("r1", "q01", "base", 0), "q text", "Ti", _ANSWER_TEXT)

        text, usage = labeler.label_with_usage(request)

        self.assertEqual(text, response_text)
        self.assertEqual(
            usage, {"input_tokens": 50, "output_tokens": 10, "cached_input_tokens": 0, "reasoning_tokens": 2}
        )
        self.assertEqual(labeler.requests, [request])

    def test_label_still_works_after_adding_label_with_usage(self) -> None:
        response_text = json.dumps(_full_payload(), ensure_ascii=False)
        client = self._FakeClient(_FakeResultWithUsage(response_text, None))
        labeler = ProviderSignalLabeler(client, system_prompt="SYSTEM PROMPT")
        request = build_labeling_request(request_id_for("r1", "q01", "base", 0), "q text", "Ti", _ANSWER_TEXT)
        self.assertEqual(labeler.label(request), response_text)


class DeterministicSignalLabelerUsageTests(unittest.TestCase):
    def test_label_with_usage_returns_none_usage(self) -> None:
        fake = DeterministicSignalLabeler()
        request = build_labeling_request(request_id_for("r1", "q01", "base", 0), "q", "Ti", _ANSWER_TEXT)
        result, usage = fake.label_with_usage(request)
        self.assertIsNone(usage)
        label = validate_labeling_response(result, _ANSWER_TEXT)
        self.assertEqual(label.strength, "unclear")


class ProviderAnswerParaphraserUsageTests(unittest.TestCase):
    class _FakeResponses:
        def __init__(self, result) -> None:
            self._result = result
            self.calls: list[dict] = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return self._result

    class _FakeClient:
        def __init__(self, result) -> None:
            self.responses = ProviderAnswerParaphraserUsageTests._FakeResponses(result)
            self.model_version = "fake-client-v0"

    def test_paraphrase_with_usage_returns_text_and_usage(self) -> None:
        response_text = json.dumps({"paraphrase": "改写后的文本"}, ensure_ascii=False)
        result = _FakeResultWithUsage(
            response_text, _FakeUsage(input_tokens=30, output_tokens=15, cached_tokens=5, reasoning_tokens=1)
        )
        client = self._FakeClient(result)
        paraphraser = ProviderAnswerParaphraser(client, model="gpt-test")
        request = build_paraphrase_request(paraphrase_request_id_for("r1", "q01"), _ANSWER_TEXT)

        text, usage = paraphraser.paraphrase_with_usage(request)

        self.assertEqual(text, response_text)
        self.assertEqual(
            usage, {"input_tokens": 30, "output_tokens": 15, "cached_input_tokens": 5, "reasoning_tokens": 1}
        )


class DeterministicAnswerParaphraserUsageTests(unittest.TestCase):
    def test_paraphrase_with_usage_returns_none_usage(self) -> None:
        fake = DeterministicAnswerParaphraser()
        request = build_paraphrase_request(paraphrase_request_id_for("r1", "q01"), _ANSWER_TEXT)
        result, usage = fake.paraphrase_with_usage(request)
        self.assertIsNone(usage)
        self.assertEqual(validate_paraphrase(result), f"[paraphrase] {_ANSWER_TEXT}")


if __name__ == "__main__":
    unittest.main()
