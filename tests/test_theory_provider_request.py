"""Theory provider request/output contract for socionics type labels (defect 1).

A live run showed the provider returning information elements
(``["Fi", "Te", ...]``) instead of socionics type codes because the request
never told the model the label set. See
``.trellis/tasks/archive/2026-09/09-19-natural-interview-flow/prd.md`` defect 1.
"""

from __future__ import annotations

import json
import unittest

from socionics_agent.constants import SOCIONICS_TYPES
from socionics_agent.errors import SchemaError
from socionics_agent.interview.theory import RegistryTheoryAdapter, THEORY_OUTPUT_JSON_SCHEMA
from tests.test_reasoning_effort_config import _RecordingClient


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


class TheoryOutputSchemaTests(unittest.TestCase):
    def test_candidate_ranking_schema_enumerates_socionics_types(self):
        items = THEORY_OUTPUT_JSON_SCHEMA["properties"]["candidate_ranking"]["items"]
        self.assertEqual(set(items.get("enum", ())), set(SOCIONICS_TYPES))

    def test_information_elements_are_still_rejected(self):
        from socionics_agent.interview.theory import _validate_output

        with self.assertRaises(SchemaError):
            _validate_output({"candidate_ranking": ["Fi", "Te"]}, fact_ids={"conf_1"})

    def test_candidate_scores_tolerate_types_outside_the_ranking(self):
        from socionics_agent.interview.theory import _validate_output

        result = _validate_output(
            {"candidate_ranking": ["EIE"], "candidate_scores": {"EIE": 1.0, "LII": 0.0}},
            fact_ids={"conf_1"},
        )
        self.assertEqual(result["candidate_scores"]["LII"], 0.0)


class TheoryRequestLabelsTests(unittest.TestCase):
    RESULT = {"candidate_ranking": ["EIE"], "candidate_scores": {"EIE": 1.0}}

    def test_request_carries_candidate_labels_and_output_semantics(self):
        client = _RecordingClient(self.RESULT)
        RegistryTheoryAdapter(client=client, model="fixture").infer([FACT])
        kwargs = client.responses.calls[-1]
        payload = json.loads(kwargs["input"][1]["content"][0]["text"])
        self.assertEqual(payload["candidate_labels"], list(SOCIONICS_TYPES))
        self.assertIn("output_semantics", payload)
        self.assertIn("type codes", payload["output_semantics"])

    def test_request_schema_enumerates_socionics_types(self):
        client = _RecordingClient(self.RESULT)
        RegistryTheoryAdapter(client=client, model="fixture").infer([FACT])
        kwargs = client.responses.calls[-1]
        schema = kwargs["text"]["format"]["schema"]
        self.assertEqual(
            set(schema["properties"]["candidate_ranking"]["items"]["enum"]),
            set(SOCIONICS_TYPES),
        )

    def test_information_element_response_still_fails_inference(self):
        client = _RecordingClient({"candidate_ranking": ["Fi", "Te"]})
        adapter = RegistryTheoryAdapter(client=client, model="fixture")
        with self.assertRaises(SchemaError):
            adapter.infer([FACT])


if __name__ == "__main__":
    unittest.main()
