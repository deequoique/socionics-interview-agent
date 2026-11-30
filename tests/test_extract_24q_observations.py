"""``scripts/extract_24q_observations.py``: fake-provider request/response contract (PRD R9, AC8)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent.adapters import AdapterError
from socionics_agent.calibration.corpus import NormalizedAnswer, NormalizedRecord
from socionics_agent.errors import SchemaError
from socionics_agent.theory_metadata import load_theory_metadata

from scripts.extract_24q_observations import (
    DeterministicCorpusObservationExtractor,
    build_extraction_request,
    cache_path,
    extract_respondent_observations,
    load_cached,
    run_extraction,
    save_cache,
)

_METADATA = load_theory_metadata()


class APITimeoutError(Exception):
    """A same-named double for ``openai.APITimeoutError``: recognized by
    ``_is_timeout_error`` on class name alone, never message text."""


def _record(respondent_id: str = "r_test") -> NormalizedRecord:
    return NormalizedRecord(
        respondent_id=respondent_id,
        reference_label="EIE",
        quality_status="core_24q",
        is_retest=False,
        answers=(
            NormalizedAnswer(question_id="q01", text="我自己做主处理了这件事。"),
            NormalizedAnswer(question_id="q02", text="随便找了个理由搪塞过去。"),
        ),
    )


class BuildExtractionRequestTests(unittest.TestCase):
    def test_request_carries_respondent_and_tagged_answers(self) -> None:
        request = build_extraction_request(
            "r_test", [("q01", ("Se", "Si"), "文本一"), ("q02", ("Ti",), "文本二")]
        )
        self.assertEqual(request["respondent_id"], "r_test")
        self.assertEqual(
            request["answers"],
            [
                {"question_id": "q01", "primary_elements": ["Se", "Si"], "text": "文本一"},
                {"question_id": "q02", "primary_elements": ["Ti"], "text": "文本二"},
            ],
        )
        self.assertIn("output_schema", request)
        self.assertIn("contract", request)


class ExtractRespondentObservationsTests(unittest.TestCase):
    def test_verbatim_span_is_kept(self) -> None:
        extractor = DeterministicCorpusObservationExtractor(
            [
                {
                    "observations": [
                        {
                            "question_id": "q01",
                            "element": "Se",
                            "attitude": "acted_with",
                            "dimension_marker": "unknown",
                            "evidence_span": "我自己做主处理了",
                            "confidence": 0.7,
                        }
                    ]
                }
            ]
        )
        result = extract_respondent_observations(extractor, _record(), _METADATA)
        self.assertEqual(result["respondent_id"], "r_test")
        self.assertEqual(result["reference_label"], "EIE")
        self.assertEqual(len(result["observations"]), 1)
        self.assertEqual(result["observations"][0]["question_id"], "q01")
        self.assertEqual(result["dropped_non_verbatim"], 0)

    def test_non_verbatim_span_is_dropped_and_counted(self) -> None:
        extractor = DeterministicCorpusObservationExtractor(
            [
                {
                    "observations": [
                        {
                            "question_id": "q02",
                            "element": "Ti",
                            "attitude": "avoided",
                            "dimension_marker": "unknown",
                            "evidence_span": "这段文字并不在原文里",
                            "confidence": 0.6,
                        }
                    ]
                }
            ]
        )
        result = extract_respondent_observations(extractor, _record(), _METADATA)
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["dropped_non_verbatim"], 1)

    def test_span_matching_only_after_normalization_is_rewritten_verbatim(self) -> None:
        record = NormalizedRecord(
            respondent_id="r_punct",
            reference_label="ILI",
            quality_status="core_24q",
            is_retest=False,
            answers=(NormalizedAnswer(question_id="q01", text="我，自己做主，处理了。"),),
        )
        extractor = DeterministicCorpusObservationExtractor(
            [
                {
                    "observations": [
                        {
                            "question_id": "q01",
                            "element": "Se",
                            "attitude": "acted_with",
                            "dimension_marker": "unknown",
                            "evidence_span": "我自己做主处理了",
                            "confidence": 0.7,
                        }
                    ]
                }
            ]
        )
        result = extract_respondent_observations(extractor, record, _METADATA)
        self.assertEqual(result["dropped_non_verbatim"], 0)
        self.assertEqual(result["observations"][0]["evidence_span"], "我，自己做主，处理了")

    def test_unknown_question_id_raises(self) -> None:
        extractor = DeterministicCorpusObservationExtractor(
            [
                {
                    "observations": [
                        {
                            "question_id": "q99",
                            "element": "Se",
                            "attitude": "acted_with",
                            "dimension_marker": "unknown",
                            "evidence_span": "无所谓",
                            "confidence": 0.5,
                        }
                    ]
                }
            ]
        )
        with self.assertRaises(SchemaError):
            extract_respondent_observations(extractor, _record(), _METADATA)

    def test_function_extractor_is_consulted_per_call(self) -> None:
        seen_respondents = []

        def _function(request):
            seen_respondents.append(request["respondent_id"])
            return {"observations": []}

        extractor = DeterministicCorpusObservationExtractor(function=_function)
        extract_respondent_observations(extractor, _record("r_1"), _METADATA)
        extract_respondent_observations(extractor, _record("r_2"), _METADATA)
        self.assertEqual(seen_respondents, ["r_1", "r_2"])


class CacheTests(unittest.TestCase):
    def test_save_and_load_round_trip(self) -> None:
        with TemporaryDirectory() as root:
            payload = {"respondent_id": "r_cache", "observations": [], "dropped_non_verbatim": 0}
            path = save_cache(root, payload)
            self.assertEqual(path, cache_path(root, "r_cache"))
            self.assertTrue(Path(path).exists())
            loaded = load_cached(root, "r_cache")
            self.assertEqual(loaded, payload)

    def test_missing_cache_returns_none(self) -> None:
        with TemporaryDirectory() as root:
            self.assertIsNone(load_cached(root, "r_missing"))


def _multi_answer_record(count: int, respondent_id: str = "r_multi") -> NormalizedRecord:
    return NormalizedRecord(
        respondent_id=respondent_id,
        reference_label="EIE",
        quality_status="core_24q",
        is_retest=False,
        answers=tuple(
            NormalizedAnswer(question_id=f"q{index + 1:02d}", text=f"这是第{index + 1}题的回答文本。")
            for index in range(count)
        ),
    )


class ChunkingTests(unittest.TestCase):
    def test_24_answers_split_into_3_chunks_of_8_and_merge_by_question_id(self) -> None:
        record = _multi_answer_record(24)
        seen_chunk_sizes = []

        def _function(request):
            seen_chunk_sizes.append(len(request["answers"]))
            return {
                "observations": [
                    {
                        "question_id": answer["question_id"],
                        "element": "Se",
                        "attitude": "acted_with",
                        "dimension_marker": "unknown",
                        "evidence_span": f"第{answer['question_id'][1:].lstrip('0')}题",
                        "confidence": 0.5,
                    }
                    for answer in request["answers"]
                ]
            }

        extractor = DeterministicCorpusObservationExtractor(function=_function)
        chunk_sizes: list[int] = []
        result = extract_respondent_observations(
            extractor, record, _METADATA, chunk_answers=8, chunk_sizes=chunk_sizes,
        )
        self.assertEqual(seen_chunk_sizes, [8, 8, 8])
        self.assertEqual(chunk_sizes, [8, 8, 8])
        self.assertEqual(len(result["observations"]), 24)
        self.assertEqual(
            {obs["question_id"] for obs in result["observations"]},
            {f"q{i:02d}" for i in range(1, 25)},
        )

    def test_timeout_halves_the_chunk_and_retries_until_it_succeeds(self) -> None:
        record = _multi_answer_record(8)

        def _function(request):
            if len(request["answers"]) > 4:
                raise APITimeoutError("simulated provider timeout")
            return {
                "observations": [
                    {
                        "question_id": request["answers"][0]["question_id"],
                        "element": "Ti",
                        "attitude": "acted_with",
                        "dimension_marker": "unknown",
                        "evidence_span": "回答文本",
                        "confidence": 0.6,
                    }
                ]
            }

        extractor = DeterministicCorpusObservationExtractor(function=_function)
        chunk_sizes: list[int] = []
        result = extract_respondent_observations(
            extractor, record, _METADATA, chunk_answers=8, chunk_sizes=chunk_sizes,
        )
        # One failed attempt at size 8, then two successful attempts at size 4.
        self.assertEqual(chunk_sizes, [8, 4, 4])
        self.assertEqual(len(result["observations"]), 2)

    def test_timeout_at_a_single_answer_still_fails_the_respondent(self) -> None:
        record = _multi_answer_record(2)

        def _function(request):
            raise APITimeoutError("simulated provider timeout")

        extractor = DeterministicCorpusObservationExtractor(function=_function)
        chunk_sizes: list[int] = []
        # The fake extractor raises the timeout directly (unwrapped); a real
        # ``ProviderCorpusObservationExtractor`` would instead surface this
        # as an ``AdapterError`` with the timeout as its ``__cause__`` --
        # ``_is_timeout_error`` recognizes both shapes.
        with self.assertRaises(APITimeoutError):
            extract_respondent_observations(
                extractor, record, _METADATA, chunk_answers=8, chunk_sizes=chunk_sizes,
            )
        # 2 -> halved to 1 + 1; the first half's size-1 attempt still times
        # out and can no longer be halved, so it raises immediately without
        # ever attempting the second half.
        self.assertEqual(chunk_sizes, [2, 1])


class RunExtractionTests(unittest.TestCase):
    def test_worker_pool_of_2_yields_the_same_cache_as_1_worker(self) -> None:
        records = [_multi_answer_record(2, respondent_id=f"r_{i}") for i in range(6)]

        def _function(request):
            return {
                "observations": [
                    {
                        "question_id": answer["question_id"],
                        "element": "Se",
                        "attitude": "acted_with",
                        "dimension_marker": "unknown",
                        "evidence_span": "回答文本",
                        "confidence": 0.5,
                    }
                    for answer in request["answers"]
                ]
            }

        results = {}
        for workers in (1, 2):
            with TemporaryDirectory() as root:
                extractor = DeterministicCorpusObservationExtractor(function=_function)
                stream = io.StringIO()
                summary = run_extraction(
                    extractor, records, _METADATA,
                    calibration_dir=root, chunk_answers=8, workers=workers, stream=stream,
                )
                self.assertEqual(summary, {"total": 6, "processed": 6, "skipped_cached": 0, "failed": 0})
                results[workers] = {
                    record.respondent_id: load_cached(root, record.respondent_id) for record in records
                }
        self.assertEqual(results[1], results[2])

    def test_failed_respondent_is_counted_and_logged_without_respondent_text(self) -> None:
        record = _multi_answer_record(2, respondent_id="r_fail")

        def _function(request):
            raise AdapterError("boom", code="corpus_observation_provider_error")

        extractor = DeterministicCorpusObservationExtractor(function=_function)
        with TemporaryDirectory() as root:
            stream = io.StringIO()
            summary = run_extraction(
                extractor, [record], _METADATA,
                calibration_dir=root, chunk_answers=8, workers=1, stream=stream,
            )
            self.assertEqual(summary, {"total": 1, "processed": 0, "skipped_cached": 0, "failed": 1})
            self.assertIsNone(load_cached(root, "r_fail"))
            output = stream.getvalue()
            self.assertIn("r_fail", output)
            self.assertIn("FAIL", output)
            self.assertIn("corpus_observation_provider_error", output)

            failure_log_path = Path(root) / "24q" / "_failures.jsonl"
            self.assertTrue(failure_log_path.exists())
            lines = failure_log_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            entry = json.loads(lines[0])
            self.assertEqual(entry["respondent_id"], "r_fail")
            self.assertEqual(entry["code"], "corpus_observation_provider_error")
            self.assertIn("chunk_sizes", entry)
            self.assertIn("elapsed_seconds", entry)
            self.assertNotIn("这", output)  # no respondent text ever reaches the progress stream


class StartBannerTests(unittest.TestCase):
    def test_main_prints_effective_model_effort_timeout_chunk_size_and_workers(self) -> None:
        from scripts import extract_24q_observations as module

        record = _multi_answer_record(1, respondent_id="r_banner")

        def _function(request):
            return {"observations": []}

        fake_extractor = DeterministicCorpusObservationExtractor(function=_function)
        fake_extractor.model = "fake-model"
        fake_extractor.reasoning_effort = "low"

        with TemporaryDirectory() as root, patch.object(
            module, "load_theory_metadata", return_value=_METADATA
        ), patch.object(
            module, "load_partitions", return_value={"development": (record,), "frozen": ()}
        ), patch.object(
            module.ProviderCorpusObservationExtractor, "from_env", return_value=fake_extractor,
        ):
            with patch("sys.stderr", new_callable=io.StringIO) as fake_stderr:
                module.main(["--calibration-dir", root])
            banner = fake_stderr.getvalue()
        self.assertIn("model=fake-model", banner)
        self.assertIn("effort=low", banner)
        self.assertIn("chunk_answers=", banner)
        self.assertIn("workers=", banner)
        self.assertIn("timeout=", banner)


if __name__ == "__main__":
    unittest.main()
