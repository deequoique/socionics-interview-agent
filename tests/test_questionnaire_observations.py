"""Extraction core moved out of ``scripts/extract_24q_observations.py`` (09-26-questionnaire-import R1/R5).

Deterministic extractor only; no provider, no network, no corpus file.
"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from socionics_agent.calibration.questionnaire_observations import (
    DeterministicCorpusObservationExtractor,
    build_extraction_request,
    extract_tagged_observations,
    questionnaire_extractor_from_env,
)

_ANSWERS = [
    ("q01", ("Se",), "我，自己做主，处理了。别人怎么想我不太在意。"),
    ("q02", ("Se",), "遇到冲突的时候我一般先讲道理，讲不通就算了。"),
    ("q03", ("Se",), "维护利益的方法是先把证据留好。"),
]


def _observation(question_id: str, span: str, element: str = "Se") -> dict:
    return {
        "question_id": question_id,
        "element": element,
        "attitude": "acted_with",
        "dimension_marker": "unknown",
        "evidence_span": span,
        "confidence": 0.7,
    }


class BuildRequestTests(unittest.TestCase):
    def test_request_carries_tagged_answers_and_a_contract(self) -> None:
        request = build_extraction_request("run_x", _ANSWERS)
        self.assertEqual(request["respondent_id"], "run_x")
        self.assertIn("contract", request)
        self.assertIn("output_schema", request)
        self.assertEqual(
            request["answers"][0],
            {"question_id": "q01", "primary_elements": ["Se"], "text": _ANSWERS[0][2]},
        )


class ExtractTaggedObservationsTests(unittest.TestCase):
    def test_verbatim_rewritten_and_non_verbatim_spans(self) -> None:
        extractor = DeterministicCorpusObservationExtractor(
            [
                {
                    "observations": [
                        _observation("q01", "别人怎么想我不太在意"),  # verbatim
                        _observation("q01", "我自己做主处理了"),  # matches only after normalization
                        _observation("q02", "这句话并不在原文里"),  # dropped
                    ]
                }
            ]
        )
        kept, dropped = extract_tagged_observations(extractor, "run_x", _ANSWERS, chunk_answers=24)
        self.assertEqual(dropped, 1)
        self.assertEqual([item["evidence_span"] for item in kept], ["别人怎么想我不太在意", "我，自己做主，处理了"])
        self.assertTrue(all(item["question_id"] == "q01" for item in kept))
        self.assertEqual(kept[0]["element"], "Se")

    def test_answers_are_chunked_one_request_per_chunk(self) -> None:
        extractor = DeterministicCorpusObservationExtractor(
            [{"observations": [_observation("q01", "自己做主")]}, {"observations": []}]
        )
        sizes: list[int] = []
        kept, dropped = extract_tagged_observations(
            extractor, "run_x", _ANSWERS, chunk_answers=2, chunk_sizes=sizes
        )
        self.assertEqual(len(extractor.requests), 2)
        self.assertEqual([len(request["answers"]) for request in extractor.requests], [2, 1])
        self.assertEqual(sizes, [2, 1])
        self.assertEqual(len(kept), 1)
        self.assertEqual(dropped, 0)

    def test_unknown_question_id_is_rejected(self) -> None:
        extractor = DeterministicCorpusObservationExtractor(
            [{"observations": [_observation("q99", "自己做主")]}]
        )
        with self.assertRaises(Exception):
            extract_tagged_observations(extractor, "run_x", _ANSWERS, chunk_answers=24)


class ExtractorFromEnvTests(unittest.TestCase):
    def test_fake_adapter_yields_the_deterministic_extractor(self) -> None:
        self.assertIsInstance(questionnaire_extractor_from_env("fake"), DeterministicCorpusObservationExtractor)

    def test_openai_without_credentials_falls_back_to_the_deterministic_extractor(self) -> None:
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            with patch("socionics_agent.config.api_key", return_value=None):
                extractor = questionnaire_extractor_from_env("openai")
        self.assertIsInstance(extractor, DeterministicCorpusObservationExtractor)


if __name__ == "__main__":
    unittest.main()
