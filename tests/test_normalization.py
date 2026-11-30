from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from scripts.normalize_questionnaires import run
from socionics_agent.schemas import QuestionBank


class NormalizationContractTests(unittest.TestCase):
    def _fixture_source(self, root: Path, bank: QuestionBank) -> None:
        questions = bank.questions
        for label in ("IEE", "IEI"):
            source_dir = root / f"已判 {label}"
            source_dir.mkdir(parents=True)
            content = "\n".join(
                [item for question in questions for item in (question.text, f"fixture {label} answer for {question.question_id}")]
            ) + "\n"
            source_dir.joinpath("respondent.txt").write_text(content, encoding="utf-8")

    def test_temp_normalization_emits_safe_metadata_and_consistent_projections(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            output = root / "output"
            bank_path = Path("data/question-banks/core_24q.v1.json")
            bank = QuestionBank.from_dict(json.loads(bank_path.read_text(encoding="utf-8")))
            self._fixture_source(source, bank)
            summary = run(source, output, bank_path)

            self.assertEqual(summary["parsed"], 2)
            self.assertEqual(summary["core_records"], 2)
            metadata = json.loads((output / "freeze-metadata.core_24q.iee-smoke-excluded.json").read_text())
            self.assertEqual(metadata["normalizer_version"], "questionnaire-normalizer.v1")
            self.assertEqual(metadata["grouping_policy_version"], "respondent-grouping.v1")
            self.assertEqual(metadata["freeze_policy_version"], "available-type-stratified.v1")
            self.assertEqual(metadata["frozen_records"], 1)
            self.assertEqual(metadata["frozen_type_coverage_count"], 1)
            self.assertEqual(len(metadata["source_inventory_digest"]), 64)
            self.assertEqual(len(metadata["question_bank_digest"]), 64)

            visible = json.loads(
                (output / "agent-visible.core_24q.iee-smoke-excluded.frozen.jsonl").read_text().splitlines()[0]
            )
            self.assertEqual(set(visible), {"respondent_id", "questionnaire_version", "answers"})
            self.assertEqual(set(visible["answers"][0]), {"answer_id", "question_id", "text"})
            self.assertNotIn("final_type", json.dumps(visible))
            self.assertNotIn("source_sha256", json.dumps(visible))

            label = json.loads(
                (output / "evaluator-labels.core_24q.iee-smoke-excluded.frozen.jsonl").read_text().splitlines()[0]
            )
            self.assertEqual(set(label), {
                "respondent_id",
                "respondent_group_id",
                "final_type",
                "source_sha256",
                "questionnaire_version",
                "quality_status",
            })
            manifest = json.loads(
                (output / "freeze-manifest.core_24q.iee-smoke-excluded.json").read_text()
            )
            self.assertEqual(set(manifest["entries"][0]), {
                "respondent_id",
                "respondent_group_id",
                "partition",
                "source_sha256",
            })
            self.assertNotIn("final_type", json.dumps(manifest))

    def test_same_source_is_reproducible_across_output_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            bank_path = Path("data/question-banks/core_24q.v1.json")
            bank = QuestionBank.from_dict(json.loads(bank_path.read_text(encoding="utf-8")))
            self._fixture_source(source, bank)
            first = root / "first"
            second = root / "second"
            run(source, first, bank_path)
            run(source, second, bank_path)
            for name in (
                "freeze-manifest.core_24q.iee-smoke-excluded.json",
                "freeze-metadata.core_24q.iee-smoke-excluded.json",
                "iee-smoke-selection.json",
            ):
                self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())

    def test_failed_validation_preserves_existing_output_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            output = root / "output"
            bank_path = Path("data/question-banks/core_24q.v1.json")
            bank = QuestionBank.from_dict(json.loads(bank_path.read_text(encoding="utf-8")))
            self._fixture_source(source, bank)
            run(source, output, bank_path)
            before = {
                path.name: path.read_bytes()
                for path in output.iterdir()
                if path.is_file()
            }

            with mock.patch(
                "scripts.normalize_questionnaires._validate_public_outputs",
                side_effect=RuntimeError("injected validation failure"),
            ):
                with self.assertRaisesRegex(RuntimeError, "injected validation failure"):
                    run(source, output, bank_path)

            after = {path.name: path.read_bytes() for path in output.iterdir() if path.is_file()}
            self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
