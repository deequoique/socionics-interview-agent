"""``scripts/label_element_signals.py``: unit selection, caching/resume, and
request-shape privacy guarantees (``10-06-element-signal-labeler`` PRD R1,
R5-R7, AC4, AC6).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent.adapters import AdapterError
from socionics_agent.calibration import signal_cache
from socionics_agent.calibration.corpus import NormalizedRecord
from socionics_agent.errors import SchemaError
from socionics_agent.theory_metadata import load_theory_metadata

import scripts.label_element_signals as les

_METADATA = load_theory_metadata()

_DEFAULT_LABEL_RESPONSE = {
    "strength": {"judgement": "unclear", "evidence": None},
    "value": {"judgement": "unclear", "evidence": None},
    "parameters": {name: {"present": False, "evidence": None} for name in ("EX", "NR", "ST", "TM")},
}


def _record(respondent_id: str, reference_label: str, *, n_questions: int = 4, secret: str | None = None) -> dict:
    marker = secret or "dev text"
    answers = [
        {"question_id": f"q{str(j).zfill(2)}", "text": f"{respondent_id} answer {j} {marker}"}
        for j in range(1, n_questions + 1)
    ]
    return {
        "respondent_id": respondent_id,
        "reference_label": reference_label,
        "quality_status": "ok",
        "is_retest": False,
        "answers": answers,
    }


def _write_corpus(
    directory: Path,
    records: list[dict],
    *,
    frozen_ids: tuple[str, ...] = (),
    excluded_ids: tuple[str, ...] = (),
) -> tuple[Path, Path, Path]:
    normalized = directory / "normalized.jsonl"
    with normalized.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")
    freeze = directory / "freeze.json"
    freeze.write_text(
        json.dumps({"entries": [{"partition": "frozen", "respondent_id": rid} for rid in frozen_ids]}),
        encoding="utf-8",
    )
    exclusions = directory / "exclusions.json"
    exclusions.write_text(
        json.dumps(
            {"entries": [{"partition": "development_excluded", "respondent_id": rid} for rid in excluded_ids]}
        ),
        encoding="utf-8",
    )
    return normalized, freeze, exclusions


class _FixedFunctionLabeler(les.DeterministicSignalLabeler):
    """A ``DeterministicSignalLabeler`` whose constructor takes no fixtures,
    so it can be swapped in via ``patch.object`` and still be invoked the
    same way ``_build_labelers`` constructs the real deterministic labeler."""


class SelectPilotRespondentsTests(unittest.TestCase):
    def _records(self, n: int) -> list[NormalizedRecord]:
        labels = [f"TYPE{i % 4}" for i in range(n)]
        return [
            NormalizedRecord(respondent_id=f"r{i}", reference_label=labels[i], quality_status="ok", is_retest=False, answers=())
            for i in range(n)
        ]

    def test_deterministic_and_at_most_one_per_label(self) -> None:
        records = self._records(20)
        first = les.select_pilot_respondents(records, size=4)
        second = les.select_pilot_respondents(records, size=4)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 4)
        chosen_labels = [next(r.reference_label for r in records if r.respondent_id == rid) for rid in first]
        self.assertEqual(len(chosen_labels), len(set(chosen_labels)))

    def test_stops_at_available_labels_when_fewer_than_size(self) -> None:
        records = self._records(20)  # only 4 distinct labels
        chosen = les.select_pilot_respondents(records, size=10)
        self.assertEqual(len(chosen), 4)

    def test_different_seed_gives_different_order(self) -> None:
        records = self._records(20)
        a = les.select_pilot_respondents(records, seed="seed-a", size=4)
        b = les.select_pilot_respondents(records, seed="seed-b", size=4)
        self.assertNotEqual(a, b)


class SelectPerturbUnitsTests(unittest.TestCase):
    def _units(self, respondents_per_question: int, n_questions: int = 24) -> list[les.AnswerUnit]:
        units = []
        for q in range(n_questions):
            question_id = f"q{str(q + 1).zfill(2)}"
            for r in range(respondents_per_question):
                units.append(
                    les.AnswerUnit(
                        respondent_id=f"r{r}", question_id=question_id, element="Ti", explicit_demands=(),
                        text=f"answer {r} {question_id}", reference_label="ILE",
                    )
                )
        return units

    def test_total_300_with_12_13_split_across_24_questions(self) -> None:
        units = self._units(respondents_per_question=20, n_questions=24)
        selected = les.select_perturb_units(units, total=300)
        self.assertEqual(len(selected), 300)
        by_question: dict[str, int] = {}
        for unit in selected:
            by_question[unit.question_id] = by_question.get(unit.question_id, 0) + 1
        counts = sorted(by_question.values(), reverse=True)
        self.assertEqual(counts[:12], [13] * 12)
        self.assertEqual(counts[12:], [12] * 12)

    def test_deterministic(self) -> None:
        units = self._units(respondents_per_question=20)
        first = les.select_perturb_units(units)
        second = les.select_perturb_units(units)
        self.assertEqual(first, second)

    def test_capped_by_available_candidates(self) -> None:
        units = self._units(respondents_per_question=3, n_questions=24)
        selected = les.select_perturb_units(units, total=300)
        self.assertEqual(len(selected), 3 * 24)


class CollectUnitsTests(unittest.TestCase):
    def test_skips_blank_answers_and_counts_them(self) -> None:
        record = NormalizedRecord(
            respondent_id="r1", reference_label="ILE", quality_status="ok", is_retest=False,
            answers=(
                _answer("q01", "real text here"),
                _answer("q02", "   "),
            ),
        )
        units, skipped = les.collect_units([record], _METADATA)
        self.assertEqual(len(units), 1)
        self.assertEqual(skipped, 1)
        self.assertEqual(units[0].element, _METADATA.question("q01").primary_elements[0])

    def test_unknown_question_id_skipped(self) -> None:
        record = NormalizedRecord(
            respondent_id="r1", reference_label="ILE", quality_status="ok", is_retest=False,
            answers=(_answer("q99", "text"),),
        )
        units, skipped = les.collect_units([record], _METADATA)
        self.assertEqual(units, ())
        self.assertEqual(skipped, 0)


def _answer(question_id: str, text: str):
    from socionics_agent.calibration.corpus import NormalizedAnswer

    return NormalizedAnswer(question_id=question_id, text=text)


class RunStagePrivacyTests(unittest.TestCase):
    """AC6/AC1-style request-shape guarantees at the runner level."""

    def test_frozen_and_excluded_never_reach_a_request(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [
                _record("r0", "ILE"),
                _record("r1", "SEI"),
                _record("r2", "ESE"),
                _record("r3", "LII"),
                _record("r4", "EIE", secret="FROZEN_SECRET_TEXT"),
                _record("r5", "LSI", secret="EXCLUDED_SECRET_TEXT"),
            ]
            normalized, freeze, exclusions = _write_corpus(
                directory, records, frozen_ids=("r4",), excluded_ids=("r5",),
            )

            seen_requests: list[dict] = []

            def _capture(request):
                seen_requests.append(request)
                return dict(_DEFAULT_LABEL_RESPONSE)

            fixed = _FixedFunctionLabeler(function=_capture)
            with patch.object(les, "DeterministicSignalLabeler", lambda: fixed), \
                 patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                summary = les.run_stage(
                    "full", calibration_dir=directory / "calib", fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            self.assertEqual(summary["units"], 4 * 4)  # r0..r3, 4 answers each
            serialized = json.dumps(seen_requests, ensure_ascii=False)
            self.assertNotIn("FROZEN_SECRET_TEXT", serialized)
            self.assertNotIn("EXCLUDED_SECRET_TEXT", serialized)
            self.assertNotIn("r4", serialized)
            self.assertNotIn("r5", serialized)

    def test_requests_never_carry_respondent_id_or_type_label(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            # The answer text itself must not embed the respondent id (unlike
            # the shared ``_record`` fixture) -- this test is about what the
            # *runner* adds to a request, not what a respondent happened to
            # type in their own free-text answer.
            records = [
                {
                    "respondent_id": "r_secret_respondent",
                    "reference_label": "ILE",
                    "quality_status": "ok",
                    "is_retest": False,
                    "answers": [{"question_id": "q01", "text": "a neutral answer with no identifying text"}],
                }
            ]
            normalized, freeze, exclusions = _write_corpus(directory, records)

            seen_requests: list[dict] = []

            def _capture(request):
                seen_requests.append(request)
                return dict(_DEFAULT_LABEL_RESPONSE)

            fixed = _FixedFunctionLabeler(function=_capture)
            with patch.object(les, "DeterministicSignalLabeler", lambda: fixed), \
                 patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                les.run_stage(
                    "full", calibration_dir=directory / "calib", fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            serialized = json.dumps(seen_requests, ensure_ascii=False)
            self.assertNotIn("r_secret_respondent", serialized)
            self.assertNotIn("ILE", serialized)


class RunStageResumeTests(unittest.TestCase):
    def test_rerun_makes_no_new_calls(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE"), _record("r1", "SEI")]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "2"}):
                first = les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=2,
                )
                second = les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=2,
                )

            self.assertGreater(first["completed"], 0)
            self.assertEqual(second["completed"], 0)
            self.assertEqual(second["planned"], 0)
            self.assertEqual(second["cached"], first["completed"])

    def test_interrupted_run_resumes_and_fills_only_missing(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record(f"r{i}", f"TYPE{i}") for i in range(3)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            call_count = {"n": 0}

            def _flaky(request):
                call_count["n"] += 1
                if call_count["n"] % 3 == 0:
                    raise AdapterError("boom", code="signal_label_provider_error")
                return dict(_DEFAULT_LABEL_RESPONSE)

            with patch.object(les, "DeterministicSignalLabeler", lambda: _FixedFunctionLabeler(function=_flaky)), \
                 patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                first = les.run_stage(
                    "full", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )
            self.assertGreater(first["failed"], 0)

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                second = les.run_stage(
                    "full", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            self.assertEqual(second["planned"], first["failed"])
            self.assertEqual(second["failed"], 0)
            self.assertEqual(second["cached"], first["completed"])

    def test_digest_mismatch_on_cached_run_raises(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            path = signal_cache.run_path(calibration_dir, "0.1", "base", "r0", "q01", 0)
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["rubric_digest"] = "tampered-digest"
            path.write_text(json.dumps(payload), encoding="utf-8")

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                with self.assertRaises(SchemaError):
                    les.run_stage(
                        "pilot", calibration_dir=calibration_dir, fake=True,
                        normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                        workers=1,
                    )

    def test_validation_failure_writes_failure_log_without_text_and_no_run_file(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            def _malformed(request):
                return {"not": "a valid signal label payload"}

            with patch.object(les, "DeterministicSignalLabeler", lambda: _FixedFunctionLabeler(function=_malformed)), \
                 patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                summary = les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            self.assertEqual(summary["failed"], 1)
            self.assertFalse(signal_cache.run_exists(calibration_dir, "0.1", "base", "r0", "q01", 0))
            lines = signal_cache.failures_path(calibration_dir).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            entry = json.loads(lines[0])
            self.assertEqual(set(entry), signal_cache.FAILURE_LOG_FIELDS)
            self.assertEqual(entry["respondent_id"], "r0")
            self.assertEqual(entry["question_id"], "q01")


class RunStagePayloadShapeTests(unittest.TestCase):
    def test_run_payload_has_dimension_and_usage_fields(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            runs = list(signal_cache.iter_runs(calibration_dir, "0.1", "base"))
            self.assertEqual(len(runs), 1)
            run = runs[0]
            self.assertIn("dimension_raw", run)
            self.assertIn("dimension_strict", run)
            self.assertIn("usage", run)
            self.assertIsNone(run["usage"])  # fake labeler reports no usage
            self.assertIn("label", run)
            self.assertIn("explicit_demands", run)


class _DummyRealLabeler:
    """Stand-in for ``ProviderSignalLabeler`` that never touches the network,
    used to exercise the ``fake=False`` path of ``_build_labelers``/
    ``_process_job`` without a real provider call."""

    def __init__(self, model_version: str) -> None:
        self.model_version = model_version
        self.requests: list[dict] = []

    @classmethod
    def from_env(cls, *, system_prompt, model=None):
        return cls(model)

    def label_with_usage(self, request):
        self.requests.append(request)
        return dict(_DEFAULT_LABEL_RESPONSE), None


class FakeFlagStampingTests(unittest.TestCase):
    """Known defect: a ``--fake`` run was indistinguishable from a real one --
    the run payload's ``model`` field stamped the *configured* model name
    even though a deterministic stub, not the provider, produced the label.
    Every run payload now carries an explicit ``fake`` boolean, and ``model``
    always reflects the labeler that actually ran (the fake labeler's own
    ``model_version`` under ``--fake``, the real provider's otherwise)."""

    def test_fake_run_stamps_fake_true_and_the_fake_model_version(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            run = next(iter(signal_cache.iter_runs(calibration_dir, "0.1", "base")))
            self.assertIs(run["fake"], True)
            self.assertEqual(run["model"], les.DeterministicSignalLabeler.model_version)
            # Never the configured provider model name -- that would make a
            # fake run look like it called a real model.
            self.assertNotEqual(run["model"], les.config.model(None))

    def test_real_run_stamps_fake_false_and_the_configured_model(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            # ``configured_model`` must be read through the same accessor the
            # product path uses (``config.signal_model()``, which may differ
            # from ``config.model(None)`` whenever ``SOCIONICS_SIGNAL_MODEL``
            # is set -- e.g. a real ``.env`` pinning the probe to its own
            # model), evaluated inside the same patched environment so a
            # leaked real ``.env`` value is read consistently rather than
            # assumed to match the general product model.
            with patch.object(les, "ProviderSignalLabeler", _DummyRealLabeler), \
                 patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                configured_model = les.config.signal_model()
                les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=False,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            run = next(iter(signal_cache.iter_runs(calibration_dir, "0.1", "base")))
            self.assertIs(run["fake"], False)
            self.assertEqual(run["model"], configured_model)

    def test_paraphrase_cache_payload_stamps_fake_flag(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_ALT_MODEL": ""}):
                les.run_stage(
                    "perturb", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            paraphrase = signal_cache.load_paraphrase(calibration_dir, "r0", "q01")
            self.assertIsNotNone(paraphrase)
            self.assertIs(paraphrase["fake"], True)


class _TrackingDummyRealLabeler(_DummyRealLabeler):
    """``_DummyRealLabeler`` that also tracks every constructed instance, so a
    test can assert zero requests were made against a run's own labeler (as
    opposed to one built by an earlier, unrelated ``run_stage`` call)."""

    instances: list["_TrackingDummyRealLabeler"] = []

    @classmethod
    def from_env(cls, *, system_prompt, model=None):
        instance = cls(model)
        cls.instances.append(instance)
        return instance


class _DummyRealParaphraser:
    """Stand-in for ``ProviderAnswerParaphraser`` that never touches the
    network, mirroring ``_DummyRealLabeler``."""

    def __init__(self, model_version: str | None) -> None:
        self.model_version = model_version
        self.requests: list[dict] = []

    @classmethod
    def from_env(cls, *, model=None):
        return cls(model)

    def paraphrase_with_usage(self, request):
        self.requests.append(request)
        return {"paraphrase": f"[paraphrase] {request['answer_text']}"}, None


class SignalModelConfigurationTests(unittest.TestCase):
    """Owner decision (2026-10-06): the pilot runs under a dedicated
    ``SOCIONICS_SIGNAL_MODEL`` while the rest of the product keeps
    ``SOCIONICS_OPENAI_MODEL``; a cache must never mix runs from different
    models (or fake vs. real) under one rubric version."""

    def test_base_variants_and_paraphraser_use_signal_model_alt_model_uses_its_own(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=2)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            _TrackingDummyRealLabeler.instances.clear()
            with patch.object(les, "ProviderSignalLabeler", _TrackingDummyRealLabeler), \
                 patch.object(les, "ProviderAnswerParaphraser", _DummyRealParaphraser), \
                 patch.dict(
                     "os.environ",
                     {"SOCIONICS_SIGNAL_MODEL": "signal-model-x", "SOCIONICS_SIGNAL_ALT_MODEL": "alt-model-y"},
                 ):
                les.run_stage(
                    "perturb", calibration_dir=calibration_dir, fake=False,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            # "base" is not one of the perturb stage's variants (PERTURB_VARIANTS);
            # it is covered by SignalModelConfigTests.test_signal_model_overrides_the_product_model_when_set
            # (config-level) and the FakeFlagStampingTests real-run case above (pilot/full stage).
            for variant in ("alt_wording", "reordered", "paraphrased"):
                runs = list(signal_cache.iter_runs(calibration_dir, "0.1", variant))
                self.assertGreater(len(runs), 0)
                self.assertTrue(all(run["model"] == "signal-model-x" for run in runs))

            alt_runs = list(signal_cache.iter_runs(calibration_dir, "0.1", "alt_model"))
            self.assertGreater(len(alt_runs), 0)
            self.assertTrue(all(run["model"] == "alt-model-y" for run in alt_runs))

            paraphrase = signal_cache.load_paraphrase(calibration_dir, "r0", "q01")
            self.assertIsNotNone(paraphrase)
            self.assertEqual(paraphrase["model"], "signal-model-x")

            # "base" is produced by pilot/full, not perturb; cover it separately
            # against a fresh calibration dir with the same patched labeler.
            base_calibration_dir = directory / "calib-base"
            _TrackingDummyRealLabeler.instances.clear()
            with patch.object(les, "ProviderSignalLabeler", _TrackingDummyRealLabeler), \
                 patch.dict(
                     "os.environ", {"SOCIONICS_SIGNAL_MODEL": "signal-model-x", "SOCIONICS_SIGNAL_REPEATS": "1"},
                 ):
                les.run_stage(
                    "pilot", calibration_dir=base_calibration_dir, fake=False,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )
            base_runs = list(signal_cache.iter_runs(base_calibration_dir, "0.1", "base"))
            self.assertGreater(len(base_runs), 0)
            self.assertTrue(all(run["model"] == "signal-model-x" for run in base_runs))

    def test_rerun_with_different_signal_model_raises_before_any_new_call(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            _TrackingDummyRealLabeler.instances.clear()
            with patch.object(les, "ProviderSignalLabeler", _TrackingDummyRealLabeler), \
                 patch.dict("os.environ", {"SOCIONICS_SIGNAL_MODEL": "model-a", "SOCIONICS_SIGNAL_REPEATS": "1"}):
                les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=False,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            _TrackingDummyRealLabeler.instances.clear()
            with patch.object(les, "ProviderSignalLabeler", _TrackingDummyRealLabeler), \
                 patch.dict("os.environ", {"SOCIONICS_SIGNAL_MODEL": "model-b", "SOCIONICS_SIGNAL_REPEATS": "1"}):
                with self.assertRaises(SchemaError):
                    les.run_stage(
                        "pilot", calibration_dir=calibration_dir, fake=False,
                        normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                        workers=1,
                    )

            self.assertEqual(
                sum(len(instance.requests) for instance in _TrackingDummyRealLabeler.instances), 0,
            )

    def test_rerun_fake_vs_real_mismatch_raises_before_any_new_call(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            _TrackingDummyRealLabeler.instances.clear()
            with patch.object(les, "ProviderSignalLabeler", _TrackingDummyRealLabeler), \
                 patch.dict("os.environ", {"SOCIONICS_SIGNAL_REPEATS": "1"}):
                with self.assertRaises(SchemaError):
                    les.run_stage(
                        "pilot", calibration_dir=calibration_dir, fake=False,
                        normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                        workers=1,
                    )

            self.assertEqual(
                sum(len(instance.requests) for instance in _TrackingDummyRealLabeler.instances), 0,
            )

    def test_rerun_with_same_signal_model_reuses_cache_with_zero_new_calls(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.object(les, "ProviderSignalLabeler", _TrackingDummyRealLabeler), \
                 patch.dict("os.environ", {"SOCIONICS_SIGNAL_MODEL": "model-a", "SOCIONICS_SIGNAL_REPEATS": "1"}):
                _TrackingDummyRealLabeler.instances.clear()
                first = les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=False,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )
                _TrackingDummyRealLabeler.instances.clear()
                second = les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=False,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            self.assertGreater(first["completed"], 0)
            self.assertEqual(second["completed"], 0)
            self.assertEqual(second["planned"], 0)
            self.assertEqual(
                sum(len(instance.requests) for instance in _TrackingDummyRealLabeler.instances), 0,
            )

    def test_rerun_with_different_reasoning_effort_raises_before_any_new_call(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            _TrackingDummyRealLabeler.instances.clear()
            with patch.object(les, "ProviderSignalLabeler", _TrackingDummyRealLabeler), \
                 patch.dict(
                     "os.environ",
                     {"SOCIONICS_SIGNAL_REASONING_EFFORT": "low", "SOCIONICS_SIGNAL_REPEATS": "1"},
                 ):
                les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=False,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            _TrackingDummyRealLabeler.instances.clear()
            with patch.object(les, "ProviderSignalLabeler", _TrackingDummyRealLabeler), \
                 patch.dict(
                     "os.environ",
                     {"SOCIONICS_SIGNAL_REASONING_EFFORT": "high", "SOCIONICS_SIGNAL_REPEATS": "1"},
                 ):
                with self.assertRaises(SchemaError):
                    les.run_stage(
                        "pilot", calibration_dir=calibration_dir, fake=False,
                        normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                        workers=1,
                    )

            self.assertEqual(
                sum(len(instance.requests) for instance in _TrackingDummyRealLabeler.instances), 0,
            )

    def test_rerun_with_same_reasoning_effort_reuses_cache_with_zero_new_calls(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.object(les, "ProviderSignalLabeler", _TrackingDummyRealLabeler), \
                 patch.dict(
                     "os.environ",
                     {"SOCIONICS_SIGNAL_REASONING_EFFORT": "low", "SOCIONICS_SIGNAL_REPEATS": "1"},
                 ):
                _TrackingDummyRealLabeler.instances.clear()
                first = les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=False,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )
                _TrackingDummyRealLabeler.instances.clear()
                second = les.run_stage(
                    "pilot", calibration_dir=calibration_dir, fake=False,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            self.assertGreater(first["completed"], 0)
            self.assertEqual(second["completed"], 0)
            self.assertEqual(second["planned"], 0)
            self.assertEqual(
                sum(len(instance.requests) for instance in _TrackingDummyRealLabeler.instances), 0,
            )


class PerturbVariantTests(unittest.TestCase):
    def test_paraphrased_variant_validates_against_paraphrase_text(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record(f"r{i}", f"TYPE{i}", n_questions=2) for i in range(2)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_ALT_MODEL": ""}):
                les.run_stage(
                    "perturb", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=2,
                )

            runs = list(signal_cache.iter_runs(calibration_dir, "0.1", "paraphrased"))
            self.assertGreater(len(runs), 0)
            for run in runs:
                paraphrase = signal_cache.load_paraphrase(calibration_dir, run["respondent_id"], run["question_id"])
                self.assertIsNotNone(paraphrase)
                # The deterministic paraphraser prefixes the original text; the
                # labeled text recorded here must be that paraphrase, not the
                # bare original answer.
                self.assertTrue(paraphrase["paraphrase"].startswith("[paraphrase]"))

    def test_alt_model_skipped_when_unset(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=2)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_ALT_MODEL": ""}):
                summary = les.run_stage(
                    "perturb", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            self.assertIn("alt_model", summary["skipped_variants"])
            self.assertEqual(list(signal_cache.iter_runs(calibration_dir, "0.1", "alt_model")), [])

    def test_alt_model_runs_when_configured(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=2)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            with patch.dict("os.environ", {"SOCIONICS_SIGNAL_ALT_MODEL": "alt-model-x"}):
                summary = les.run_stage(
                    "perturb", calibration_dir=calibration_dir, fake=True,
                    normalized_path=normalized, freeze_manifest_path=freeze, exclusions_path=exclusions,
                    workers=1,
                )

            self.assertNotIn("alt_model", summary["skipped_variants"])
            runs = list(signal_cache.iter_runs(calibration_dir, "0.1", "alt_model"))
            self.assertGreater(len(runs), 0)
            # This run is still fake (no provider call), so its payload
            # reports the fake labeler's own model_version, never the
            # configured "alt-model-x" -- see FakeFlagStampingTests.
            self.assertEqual(runs[0]["model"], les.DeterministicSignalLabeler.model_version)
            self.assertTrue(runs[0]["fake"])

    def test_perturb_repeats_constant(self) -> None:
        self.assertEqual(les.PERTURB_REPEATS, 3)


class MainCliTests(unittest.TestCase):
    def test_main_runs_pilot_with_fake_flag(self) -> None:
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [_record("r0", "ILE", n_questions=1)]
            normalized, freeze, exclusions = _write_corpus(directory, records)
            calibration_dir = directory / "calib"

            # main() always loads the real project corpus paths; exercise the
            # thin CLI wrapper's argument parsing and exit code using the
            # underlying run_stage directly patched in would require
            # reaching into argparse, so this test instead checks main()'s
            # plumbing via a monkeypatched run_stage.
            captured = {}

            def _fake_run_stage(stage, *, calibration_dir, fake):
                captured["stage"] = stage
                captured["fake"] = fake
                captured["calibration_dir"] = calibration_dir
                return {"stage": stage, "fake": fake}

            with patch.object(les, "run_stage", _fake_run_stage), \
                 patch.object(les.config, "calibration_dir", lambda: calibration_dir):
                exit_code = les.main(["pilot", "--fake"])

            self.assertEqual(exit_code, 0)
            self.assertEqual(captured["stage"], "pilot")
            self.assertTrue(captured["fake"])

    def test_main_rejects_unknown_stage(self) -> None:
        with self.assertRaises(SystemExit):
            les.main(["not-a-stage"])


class MainLoadsLocalEnvFirstTests(unittest.TestCase):
    """Latent bug fix: ``main()`` used to read ``config.calibration_dir()`` (and,
    inside ``run_stage``, ``config.signal_model()``/``reasoning_effort("signal")``/
    ``corpus_workers()``) before any ``.env`` file was loaded -- a value set only
    in ``.env`` (never exported in the shell) was silently ignored. ``main()``
    must call ``config.load_local_env()`` as its first statement."""

    def test_main_loads_local_env_before_reading_calibration_dir(self) -> None:
        captured: dict[str, object] = {}

        def _fake_run_stage(stage, *, calibration_dir, fake):
            captured["calibration_dir"] = calibration_dir
            return {"stage": stage, "fake": fake}

        def _fake_load_local_env() -> None:
            # Stands in for a real ``.env`` file: a value that was never
            # exported in the shell environment, made visible only once
            # ``load_local_env`` runs.
            os.environ["SOCIONICS_CALIBRATION_DIR"] = "from-dotenv-calibration-dir"

        with patch.dict("os.environ", {}, clear=False):
            os.environ.pop("SOCIONICS_CALIBRATION_DIR", None)
            with patch.object(les, "run_stage", _fake_run_stage), \
                 patch.object(les.config, "load_local_env", _fake_load_local_env):
                exit_code = les.main(["pilot", "--fake"])

        self.assertEqual(exit_code, 0)
        self.assertEqual(str(captured["calibration_dir"]), "from-dotenv-calibration-dir")

    def test_main_calls_load_local_env_before_any_config_read(self) -> None:
        call_order: list[str] = []
        real_calibration_dir = les.config.calibration_dir

        def _recording_load_local_env() -> None:
            call_order.append("load_local_env")

        def _recording_calibration_dir():
            call_order.append("calibration_dir")
            return real_calibration_dir()

        def _fake_run_stage(stage, *, calibration_dir, fake):
            return {"stage": stage, "fake": fake}

        with patch.object(les.config, "load_local_env", _recording_load_local_env), \
             patch.object(les.config, "calibration_dir", _recording_calibration_dir), \
             patch.object(les, "run_stage", _fake_run_stage):
            les.main(["pilot", "--fake"])

        self.assertEqual(call_order, ["load_local_env", "calibration_dir"])


if __name__ == "__main__":
    unittest.main()
