import json
import unittest

from socionics_agent.interview.extractor import ProviderFactExtractor, _deterministic_payload
from socionics_agent.interview.models import ConversationTurn, Dialogue
from tests.test_fact_interview import NARRATIVE

INVENTED = ["time_context", "location", "emotional_state", "motivation_source"]


def _payload(**candidate_overrides):
    payload = _deterministic_payload(NARRATIVE, "user", "conv")
    payload["candidates"][0].update(candidate_overrides)
    return json.loads(json.dumps(payload))


class _Client:
    def __init__(self, *payloads):
        self.payloads, self.calls = list(payloads), 0

    def extract(self, request):
        self.calls += 1
        return self.payloads.pop(0)


def _extract(client):
    turn = ConversationTurn("user", "user", NARRATIVE, 1, "conv")
    return ProviderFactExtractor(client).extract(Dialogue("conv", (turn,)))


class UnknownMetadataNamesTests(unittest.TestCase):
    def test_invented_missing_field_names_are_dropped_without_a_retry(self):
        client = _Client(_payload(missing_fields=INVENTED))
        result = _extract(client)
        self.assertEqual(client.calls, 1)
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].missing_fields, ())

    def test_real_missing_field_survives_alongside_invented_names(self):
        payload = _payload(missing_fields=INVENTED + ["outcome"])
        payload["candidates"][0]["fact"]["outcome"] = None
        result = _extract(_Client(payload))
        self.assertEqual(len(result.drafts), 1)
        self.assertIsNone(result.drafts[0].outcome)

    def test_unknown_field_confidence_names_are_dropped(self):
        client = _Client(_payload(field_confidence=[{"field": "location", "confidence": 0.5}]))
        self.assertEqual(len(_extract(client).candidates), 1)
        self.assertEqual(client.calls, 1)

    def test_still_invalid_output_is_rejected_and_code_is_structural(self):
        bad = _payload(missing_fields=INVENTED)
        bad["candidates"][0]["fact"].pop("source_turns")
        client = _Client(bad, bad)
        with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
            with self.assertRaises(Exception):
                _extract(client)
        self.assertEqual(client.calls, 2)
        joined = "\n".join(logs.output)
        self.assertIn("schema_retry:", joined)
        self.assertNotIn(NARRATIVE[:10], joined)

    def test_jsonschema_failure_names_path_and_rule_only(self):
        bad = _payload()
        bad["candidates"][0]["candidate_kind"] = "bogus"
        client = _Client(bad, bad)
        with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
            with self.assertRaises(Exception):
                _extract(client)
        self.assertIn("candidates.0.candidate_kind:enum", "\n".join(logs.output))
