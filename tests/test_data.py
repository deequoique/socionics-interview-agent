from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from socionics_agent.constants import QUESTION_IDS, SOCIONICS_TYPES
from socionics_agent.data import (
    CoreDataset,
    DatasetRecord,
    anonymous_id,
    group_records,
    load_visible_cases,
)
from socionics_agent.errors import LeakageError
from socionics_agent.schemas import Answer, derive_answer_id

from tests.helpers import digest


def record(
    index: int,
    candidate_type: str,
    *,
    group: str | None = None,
    respondent: str | None = None,
    retest: bool = False,
) -> DatasetRecord:
    respondent_id = respondent or anonymous_id(f"respondent-{index}")
    group_id = group or anonymous_id(f"group-{index}", prefix="g")
    answers = tuple(
        Answer(
            answer_id=derive_answer_id(respondent_id, question_id),
            question_id=question_id,
            text=f"answer {index} {question_id}",
        )
        for question_id in QUESTION_IDS
    )
    return DatasetRecord(
        respondent_id=respondent_id,
        respondent_group_id=group_id,
        questionnaire_version="core_24q.v1",
        answers=answers,
        final_type=candidate_type,
        source_sha256=digest(f"source-{index}-{retest}"),
        quality_status="core_24q",
        is_retest=retest,
    )


class DataTests(unittest.TestCase):
    def test_incomplete_record_is_not_admitted_to_core_24q(self) -> None:
        incomplete = record(1, "IEE")
        incomplete = DatasetRecord(
            respondent_id=incomplete.respondent_id,
            respondent_group_id=incomplete.respondent_group_id,
            questionnaire_version=incomplete.questionnaire_version,
            answers=incomplete.answers[:-1],
            final_type=incomplete.final_type,
            source_sha256=incomplete.source_sha256,
        )
        dataset = CoreDataset.from_records([incomplete], min_answers=22)
        self.assertEqual(dataset.records, ())
        self.assertEqual(dataset.issues[0].code, "incomplete_core_24q")

    def test_same_respondent_cannot_be_split_across_groups(self) -> None:
        first = record(1, "IEE")
        second = record(2, "IEE", respondent=first.respondent_id)
        with self.assertRaisesRegex(ValueError, "multiple respondent groups"):
            group_records([first, second])

    def test_group_keeps_retest_attached_without_merging_versions(self) -> None:
        first = record(1, "IEE", group=anonymous_id("same", prefix="g"))
        retest = record(2, "IEE", group=first.respondent_group_id, respondent=first.respondent_id, retest=True)
        grouped = group_records([first, retest])
        self.assertEqual(len(grouped), 1)
        self.assertEqual(len(grouped[0].records), 2)
        self.assertEqual(grouped[0].question_count, 24)
        self.assertEqual(len(grouped[0].source_hashes), 2)

        dataset = CoreDataset.from_records([first, retest])
        with tempfile.TemporaryDirectory() as temp_dir:
            labels_path = Path(temp_dir) / "labels.jsonl"
            dataset.export_labels(labels_path)
            label = json.loads(labels_path.read_text(encoding="utf-8"))
            self.assertEqual(label["source_sha256"], grouped[0].source_sha256)

    def test_freeze_is_stratified_and_manifest_has_no_labels(self) -> None:
        records = [record(index, candidate_type) for index, candidate_type in enumerate(SOCIONICS_TYPES)]
        records.extend(record(100 + index, "IEE") for index in range(6))
        dataset = CoreDataset.from_records(records)
        split = dataset.freeze()
        frozen_types = [item.final_type for item in split.frozen]
        self.assertEqual(len(frozen_types), 17)  # 1 for each type + a second IEE
        self.assertEqual(frozen_types.count("IEE"), 2)
        self.assertEqual(len(split.development), 5)
        manifest_text = json.dumps(split.manifest.to_dict())
        self.assertNotIn("final_type", manifest_text)
        self.assertNotIn("IEE", manifest_text)

    def test_visible_export_removes_internal_label_and_loader_rejects_leak(self) -> None:
        dataset = CoreDataset.from_records([record(1, "IEE")])
        with tempfile.TemporaryDirectory() as temp_dir:
            visible_path = Path(temp_dir) / "visible.jsonl"
            dataset.export_visible(visible_path)
            visible_text = visible_path.read_text(encoding="utf-8")
            self.assertNotIn("final_type", visible_text)
            self.assertNotIn("source_sha256", visible_text)
            self.assertEqual(len(load_visible_cases(visible_path)), 1)

            leaked_path = Path(temp_dir) / "leaked.jsonl"
            leaked_path.write_text(
                json.dumps(
                    {
                        "respondent_id": "r_0123456789abcdef0123",
                        "questionnaire_version": "core_24q.v1",
                        "final_type": "IEE",
                        "answers": [{"question_id": "q01", "text": "private"}],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(LeakageError):
                load_visible_cases(leaked_path)


if __name__ == "__main__":
    unittest.main()
