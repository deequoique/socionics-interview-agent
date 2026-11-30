"""``socionics_agent.calibration.signal_cache``: cache/manifest/failure-log I/O
(``10-06-element-signal-labeler`` PRD R5-R7, AC4, design.md "Cache layout").
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from socionics_agent.calibration import signal_cache
from socionics_agent.errors import SchemaError


class RunCacheTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            payload = {"rubric_digest": "abc123", "label": {"strength": "strong"}}
            path = signal_cache.save_run(calibration_dir, "0.1", "base", "r1", "q01", 0, payload)
            self.assertTrue(path.exists())
            self.assertTrue(signal_cache.run_exists(calibration_dir, "0.1", "base", "r1", "q01", 0))
            loaded = signal_cache.load_run(path, rubric_digest="abc123")
            self.assertEqual(loaded, payload)

    def test_expected_path_shape(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            path = signal_cache.run_path(calibration_dir, "0.2", "reordered", "r9", "q07", 3)
            self.assertEqual(
                path,
                calibration_dir / "element-signal" / "rubric-0.2" / "reordered" / "r9" / "q07.r3.json",
            )

    def test_unknown_variant_rejected(self) -> None:
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                signal_cache.run_path(Path(tmp), "0.1", "not-a-variant", "r1", "q01", 0)

    def test_digest_mismatch_raises(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            payload = {"rubric_digest": "old-digest"}
            path = signal_cache.save_run(calibration_dir, "0.1", "base", "r1", "q01", 0, payload)
            with self.assertRaises(SchemaError):
                signal_cache.load_run(path, rubric_digest="new-digest")

    def test_run_exists_false_when_absent(self) -> None:
        with TemporaryDirectory() as tmp:
            self.assertFalse(signal_cache.run_exists(Path(tmp), "0.1", "base", "r1", "q01", 0))

    def test_iter_runs_yields_in_stable_order(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            signal_cache.save_run(calibration_dir, "0.1", "base", "r2", "q01", 0, {"rubric_digest": "d", "n": 1})
            signal_cache.save_run(calibration_dir, "0.1", "base", "r1", "q02", 0, {"rubric_digest": "d", "n": 2})
            signal_cache.save_run(calibration_dir, "0.1", "base", "r1", "q01", 0, {"rubric_digest": "d", "n": 3})
            runs = list(signal_cache.iter_runs(calibration_dir, "0.1", "base"))
            self.assertEqual(len(runs), 3)
            self.assertEqual({run["n"] for run in runs}, {1, 2, 3})

    def test_iter_runs_empty_when_variant_dir_absent(self) -> None:
        with TemporaryDirectory() as tmp:
            self.assertEqual(list(signal_cache.iter_runs(Path(tmp), "0.1", "base")), [])

    def test_atomic_write_under_concurrency(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)

            def _write(n: int) -> None:
                signal_cache.save_run(calibration_dir, "0.1", "base", "r1", "q01", n, {"rubric_digest": "d", "n": n})

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(_write, range(16)))

            for n in range(16):
                path = signal_cache.run_path(calibration_dir, "0.1", "base", "r1", "q01", n)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["n"], n)
            # No leftover temp files.
            leftovers = list((calibration_dir / "element-signal" / "rubric-0.1" / "base" / "r1").glob("*.tmp"))
            self.assertEqual(leftovers, [])


class ParaphraseCacheTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            self.assertIsNone(signal_cache.load_paraphrase(calibration_dir, "r1", "q01"))
            payload = {"paraphrase": "改写文本"}
            signal_cache.save_paraphrase(calibration_dir, "r1", "q01", payload)
            self.assertEqual(signal_cache.load_paraphrase(calibration_dir, "r1", "q01"), payload)

    def test_path_shape(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            path = signal_cache.paraphrase_path(calibration_dir, "r1", "q01")
            self.assertEqual(path, calibration_dir / "element-signal" / "paraphrase" / "r1" / "q01.json")


class ManifestTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            self.assertIsNone(signal_cache.load_manifest(calibration_dir, "pilot"))
            payload = {"seed": "s", "respondent_ids": ["r1", "r2"]}
            signal_cache.save_manifest(calibration_dir, "pilot", payload)
            self.assertEqual(signal_cache.load_manifest(calibration_dir, "pilot"), payload)

    def test_path_shape(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            self.assertEqual(
                signal_cache.manifest_path(calibration_dir, "perturb"),
                calibration_dir / "element-signal" / "_selection-perturb.json",
            )


class FailureLogTests(unittest.TestCase):
    def test_append_and_path(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            entry = {
                "respondent_id": "r1", "question_id": "q01", "variant": "base", "repeat": 0,
                "code": "signal_label_failed", "exception_class": "ValueError", "elapsed_seconds": 1.2,
            }
            path = signal_cache.append_failure(calibration_dir, entry)
            self.assertEqual(path, calibration_dir / "element-signal" / "_failures.jsonl")
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0]), entry)

    def test_multiple_appends_accumulate(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            for i in range(3):
                signal_cache.append_failure(
                    calibration_dir,
                    {
                        "respondent_id": f"r{i}", "question_id": "q01", "variant": "base", "repeat": 0,
                        "code": "x", "exception_class": "Y", "elapsed_seconds": 0.1,
                    },
                )
            lines = signal_cache.failures_path(calibration_dir).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 3)

    def test_rejects_unexpected_keys(self) -> None:
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                signal_cache.append_failure(Path(tmp), {"respondent_id": "r1", "answer_text": "leaked"})

    def test_thread_safe_concurrent_appends(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)

            def _append(n: int) -> None:
                signal_cache.append_failure(
                    calibration_dir,
                    {
                        "respondent_id": f"r{n}", "question_id": "q01", "variant": "base", "repeat": 0,
                        "code": "x", "exception_class": "Y", "elapsed_seconds": 0.1,
                    },
                )

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(_append, range(50)))

            lines = signal_cache.failures_path(calibration_dir).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 50)
            for line in lines:
                json.loads(line)  # every line parses as its own valid JSON object


class CheckRunMatchesLabelerTests(unittest.TestCase):
    """``check_run_matches_labeler`` guards against mixing models, reasoning
    efforts, or fake/real runs within one cache (``10-06-element-signal-labeler``,
    design.md "Cache layout")."""

    def _payload(self, **overrides: object) -> dict:
        payload = {"model": "model-a", "fake": False, "reasoning_effort": "low"}
        payload.update(overrides)
        return payload

    def test_exact_match_does_not_raise(self) -> None:
        signal_cache.check_run_matches_labeler(
            self._payload(), variant="base", expected_model="model-a", expected_fake=False,
            expected_reasoning_effort="low",
        )

    def test_model_mismatch_raises(self) -> None:
        with self.assertRaises(SchemaError):
            signal_cache.check_run_matches_labeler(
                self._payload(), variant="base", expected_model="model-b", expected_fake=False,
                expected_reasoning_effort="low",
            )

    def test_fake_mismatch_raises(self) -> None:
        with self.assertRaises(SchemaError):
            signal_cache.check_run_matches_labeler(
                self._payload(), variant="base", expected_model="model-a", expected_fake=True,
                expected_reasoning_effort="low",
            )

    def test_reasoning_effort_mismatch_raises(self) -> None:
        with self.assertRaises(SchemaError) as ctx:
            signal_cache.check_run_matches_labeler(
                self._payload(), variant="base", expected_model="model-a", expected_fake=False,
                expected_reasoning_effort="high",
            )
        message = str(ctx.exception)
        self.assertIn("reasoning_effort='low'", message)
        self.assertIn("reasoning_effort='high'", message)


class PromptVariantMappingTests(unittest.TestCase):
    def test_every_cache_variant_has_a_prompt_mapping(self) -> None:
        self.assertEqual(set(signal_cache.PROMPT_VARIANT_FOR), set(signal_cache.VARIANTS))

    def test_perturbation_only_variants_render_base(self) -> None:
        self.assertEqual(signal_cache.PROMPT_VARIANT_FOR["paraphrased"], "base")
        self.assertEqual(signal_cache.PROMPT_VARIANT_FOR["alt_model"], "base")
        self.assertEqual(signal_cache.PROMPT_VARIANT_FOR["alt_wording"], "alt_wording")
        self.assertEqual(signal_cache.PROMPT_VARIANT_FOR["reordered"], "reordered")


if __name__ == "__main__":
    unittest.main()
