"""``socionics_agent.calibration.corpus``: 24Q calibration corpus reader (PRD R8, AC8).

Synthetic records/manifests only -- never touches the real corpus file except
in the one smoke test asserting the real dataset's documented partition sizes.
"""

from __future__ import annotations

import unittest

from socionics_agent.calibration.corpus import (
    DEFAULT_NORMALIZED_PATH,
    NormalizedAnswer,
    NormalizedRecord,
    load_partitions,
    partition,
    unique_by_respondent,
)
from socionics_agent.errors import SchemaError


def _record(respondent_id: str, *, is_retest: bool = False, reference_label: str | None = "ILI") -> NormalizedRecord:
    return NormalizedRecord(
        respondent_id=respondent_id,
        reference_label=reference_label,
        quality_status="core_24q",
        is_retest=is_retest,
        answers=(NormalizedAnswer(question_id="q01", text=f"{respondent_id} answer"),),
    )


class NormalizedRecordTests(unittest.TestCase):
    def test_from_dict_round_trip(self) -> None:
        raw = {
            "respondent_id": "r_a",
            "reference_label": "EIE",
            "quality_status": "core_24q",
            "is_retest": False,
            "answers": [{"question_id": "q01", "text": "文本"}],
        }
        record = NormalizedRecord.from_dict(raw)
        self.assertEqual(record.respondent_id, "r_a")
        self.assertEqual(record.reference_label, "EIE")
        self.assertEqual(record.answers[0].question_id, "q01")

    def test_missing_respondent_id_rejected(self) -> None:
        with self.assertRaises(SchemaError):
            NormalizedRecord.from_dict({"answers": []})

    def test_non_list_answers_rejected(self) -> None:
        with self.assertRaises(SchemaError):
            NormalizedRecord.from_dict({"respondent_id": "r_a", "answers": "not-a-list"})


class PartitionTests(unittest.TestCase):
    """3 synthetic records + a synthetic manifest (task dispatch instructions item 1)."""

    def setUp(self) -> None:
        self.records = (_record("r_dev"), _record("r_frozen"), _record("r_excluded"))
        self.freeze_manifest = {
            "entries": [
                {"partition": "frozen", "respondent_id": "r_frozen"},
                {"partition": "development", "respondent_id": "r_dev"},
            ]
        }
        self.exclusions = {"entries": [{"partition": "development_excluded", "respondent_id": "r_excluded"}]}

    def test_splits_into_three_partitions(self) -> None:
        result = partition(self.records, self.freeze_manifest, self.exclusions)
        self.assertEqual([r.respondent_id for r in result["development"]], ["r_dev"])
        self.assertEqual([r.respondent_id for r in result["frozen"]], ["r_frozen"])
        self.assertEqual([r.respondent_id for r in result["excluded"]], ["r_excluded"])

    def test_record_absent_from_manifest_defaults_to_development(self) -> None:
        records = self.records + (_record("r_unlisted"),)
        result = partition(records, self.freeze_manifest, self.exclusions)
        self.assertIn("r_unlisted", [r.respondent_id for r in result["development"]])

    def test_frozen_and_excluded_never_appear_in_development(self) -> None:
        result = partition(self.records, self.freeze_manifest, self.exclusions)
        dev_ids = {r.respondent_id for r in result["development"]}
        self.assertNotIn("r_frozen", dev_ids)
        self.assertNotIn("r_excluded", dev_ids)

    def test_empty_manifests_yield_all_development(self) -> None:
        result = partition(self.records, {"entries": []}, {"entries": []})
        self.assertEqual(len(result["development"]), 3)
        self.assertEqual(result["frozen"], ())
        self.assertEqual(result["excluded"], ())


class UniqueByRespondentTests(unittest.TestCase):
    def test_keeps_only_first_record_per_respondent(self) -> None:
        records = (_record("r_a"), _record("r_b"), _record("r_a", is_retest=True))
        unique = unique_by_respondent(records)
        self.assertEqual([r.respondent_id for r in unique], ["r_a", "r_b"])
        self.assertFalse(unique[0].is_retest)


class RealCorpusSmokeTest(unittest.TestCase):
    """Guards the exact partition sizes the PRD documents (R8): 77/20/1 of 98 records."""

    @unittest.skipUnless(DEFAULT_NORMALIZED_PATH.exists(), "private corpus file not present")
    def test_real_corpus_partition_sizes(self) -> None:
        result = load_partitions()
        self.assertEqual(len(result["development"]), 77)
        self.assertEqual(len(result["frozen"]), 20)
        self.assertEqual(len(result["excluded"]), 1)


if __name__ == "__main__":
    unittest.main()
