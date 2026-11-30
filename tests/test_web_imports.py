"""Questionnaire import at run creation (09-26-questionnaire-import AC2-AC6).

Fake adapters, temporary directories, no network, no corpus file.
"""

from __future__ import annotations

import json
import stat
import unittest
from unittest.mock import patch

from socionics_agent import config
from socionics_agent.calibration.questionnaire_observations import DeterministicCorpusObservationExtractor
from socionics_agent.constants import QUESTION_IDS
from socionics_agent.interview.store import PrivateInterviewStore
from socionics_agent.label_safety import contains_type_label
from socionics_agent.web import db as web_db
from socionics_agent.web import texts
from socionics_agent.web.settings import WebSettings
from tests.test_questionnaire_parse import answer_for, questionnaire_text
from tests.test_web_runs import _CSRF, _WebRunsTestCase, _wait_until

_EXTRACTOR_FACTORY = "socionics_agent.web.imports.questionnaire_extractor_from_env"


def _extraction_status(settings: WebSettings, run_id: str) -> str | None:
    conn = web_db.connect(settings.db_path)
    try:
        row = conn.execute("SELECT extraction_status FROM imports WHERE run_id = ?", (run_id,)).fetchone()
        return None if row is None else row["extraction_status"]
    finally:
        conn.close()


def _import_json(run_id: str) -> dict:
    path = PrivateInterviewStore(config.checkpoint_dir(), run_id).directory / "import.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _mixed_span_extractor() -> DeterministicCorpusObservationExtractor:
    """Verbatim, whitespace-variant and non-verbatim spans for q01 of each request."""

    def respond(request):
        first = request["answers"][0]["question_id"]
        return {
            "observations": [
                {
                    "question_id": first,
                    "element": "Se",
                    "attitude": "acted_with",
                    "dimension_marker": "unknown",
                    "evidence_span": "自己决定了怎么做",
                    "confidence": 0.8,
                },
                {
                    "question_id": first,
                    "element": "Te",
                    "attitude": "unclear",
                    "dimension_marker": "unknown",
                    "evidence_span": "后来 也 没有后悔",
                    "confidence": 0.6,
                },
                {
                    "question_id": first,
                    "element": "Fi",
                    "attitude": "avoided",
                    "dimension_marker": "unknown",
                    "evidence_span": "这句话不在任何回答里",
                    "confidence": 0.5,
                },
            ]
        }

    return DeterministicCorpusObservationExtractor(function=respond)


class ImportOutcomeTests(_WebRunsTestCase):
    """AC2."""

    def test_full_questionnaire_text(self) -> None:
        app, client, _sender, settings = self._app_and_client(contact="full@example.com")
        response = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF)
        self.assertEqual(response.status_code, 201, response.text)
        run_id = response.json()["run_id"]
        detail = client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(detail["import"], {"outcome": "full", "question_count": 24})
        history = client.get("/api/runs").json()["runs"]
        self.assertTrue(history[0]["has_import"])
        payload = _import_json(run_id)
        self.assertEqual(payload["subject_key"], run_id)
        self.assertEqual([item["question_id"] for item in payload["answers"]], list(QUESTION_IDS))
        self.assertIsNone(payload["free_text"])
        self.assertTrue(_wait_until(lambda: _extraction_status(settings, run_id) in {"done", "failed"}, timeout=5.0))

    def test_partial_questionnaire_text(self) -> None:
        _app, client, _sender, _settings = self._app_and_client(contact="partial@example.com")
        response = client.post(
            "/api/runs", data={"import_text": questionnaire_text(QUESTION_IDS[:10])}, headers=_CSRF
        )
        self.assertEqual(response.status_code, 201, response.text)
        detail = client.get(f"/api/runs/{response.json()['run_id']}").json()
        self.assertEqual(detail["import"], {"outcome": "partial", "question_count": 10})

    def test_prose_is_unrecognized_and_skips_extraction(self) -> None:
        _app, client, _sender, settings = self._app_and_client(contact="prose@example.com")
        prose = "我最近换了工作，搬到了新的城市。生活节奏和以前完全不一样。"
        response = client.post("/api/runs", data={"import_text": prose}, headers=_CSRF)
        self.assertEqual(response.status_code, 201, response.text)
        run_id = response.json()["run_id"]
        detail = client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(detail["import"], {"outcome": "unrecognized", "question_count": 0})
        self.assertEqual(_extraction_status(settings, run_id), "skipped")
        payload = _import_json(run_id)
        self.assertEqual(payload["answers"], [])
        self.assertIn("换了工作", payload["free_text"])

    def test_txt_upload_works_and_other_types_are_refused(self) -> None:
        _app, client, _sender, _settings = self._app_and_client(contact="upload@example.com")
        refused = client.post(
            "/api/runs", files={"import_file": ("q.pdf", b"%PDF-1.4", "application/pdf")}, headers=_CSRF
        )
        self.assertEqual(refused.status_code, 422)
        self.assertEqual(refused.json()["error_code"], "import_file_type_unsupported")

        accepted = client.post(
            "/api/runs",
            files={"import_file": ("q.txt", questionnaire_text().encode("utf-8"), "text/plain")},
            headers=_CSRF,
        )
        self.assertEqual(accepted.status_code, 201, accepted.text)
        detail = client.get(f"/api/runs/{accepted.json()['run_id']}").json()
        self.assertEqual(detail["import"]["outcome"], "full")

    def test_file_and_text_together_is_refused_and_creates_nothing(self) -> None:
        _app, client, _sender, _settings = self._app_and_client(contact="both@example.com")
        response = client.post(
            "/api/runs",
            data={"import_text": questionnaire_text()},
            files={"import_file": ("q.txt", b"1. text", "text/plain")},
            headers=_CSRF,
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error_code"], "import_conflicting_fields")
        self.assertEqual(client.get("/api/runs").json()["runs"], [])

    def test_oversize_text_is_413(self) -> None:
        _app, client, _sender, _settings = self._app_and_client(contact="big@example.com")
        response = client.post("/api/runs", data={"import_text": "x" * 60_001}, headers=_CSRF)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["error_code"], "import_text_too_long")

    def test_no_body_still_creates_a_run_without_import(self) -> None:
        _app, client, _sender, _settings = self._app_and_client(contact="nobody@example.com")
        response = client.post("/api/runs", headers=_CSRF)
        self.assertEqual(response.status_code, 201, response.text)
        detail = client.get(f"/api/runs/{response.json()['run_id']}").json()
        self.assertIsNone(detail["import"])
        self.assertFalse(client.get("/api/runs").json()["runs"][0]["has_import"])


class LedgerFeedTests(_WebRunsTestCase):
    """AC3 and AC4."""

    def test_extracted_observations_reach_the_ledger_with_verbatim_spans_only(self) -> None:
        with patch(_EXTRACTOR_FACTORY, return_value=_mixed_span_extractor()):
            app, client, _sender, settings = self._app_and_client(contact="ledger@example.com")
            response = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF)
            self.assertEqual(response.status_code, 201, response.text)
            run_id = response.json()["run_id"]
            self.assertTrue(_wait_until(lambda: _extraction_status(settings, run_id) == "done", timeout=5.0))

        handle = app.state.run_registry.peek(run_id)
        self.assertIsNotNone(handle)
        rows = [item for item in handle.coordinator.state.element_observations if item.source_kind == "questionnaire"]
        self.assertGreater(len(rows), 0)
        spans = {item.evidence_span for item in rows}
        self.assertIn("自己决定了怎么做", spans)
        self.assertIn("后来也没有后悔", spans)  # rewritten to the exact source substring
        self.assertNotIn("这句话不在任何回答里", spans)
        self.assertTrue(all(item.anchor_turn_id in QUESTION_IDS for item in rows))

        summary = handle.coordinator.safe_summary()
        by_element = summary["element_profile"]["by_element"]
        # The Se row carries attitude acted_with; the Te row is unclear. Both count in the profile.
        self.assertGreaterEqual(by_element["Se"]["attitude_counts"].get("acted_with", 0), 1)
        self.assertGreaterEqual(sum(by_element["Te"]["attitude_counts"].values()), 1)
        self.assertIn("questionnaire_observations_recorded", [event.event_type for event in handle.coordinator.state.audit_events])
        self.assertNotIn("Se", summary["sufficiency_gate"]["next_probe_targets"])

    def test_questionnaire_rows_survive_eviction_and_resume(self) -> None:
        with patch(_EXTRACTOR_FACTORY, return_value=_mixed_span_extractor()):
            app, client, _sender, settings = self._app_and_client(contact="resume@example.com")
            response = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF)
            self.assertEqual(response.status_code, 201, response.text)
            run_id = response.json()["run_id"]
            self.assertTrue(_wait_until(lambda: _extraction_status(settings, run_id) == "done", timeout=5.0))

        registry = app.state.run_registry
        self.assertTrue(registry.evict(run_id))
        self.assertIsNone(registry.peek(run_id))
        # The next read rebuilds from the private store: questionnaire rows must restore
        # even though their anchor names a question id rather than a live turn.
        detail = client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(detail["status"], "active")
        handle = registry.peek(run_id)
        rows = [item for item in handle.coordinator.state.element_observations if item.source_kind == "questionnaire"]
        self.assertGreater(len(rows), 0)
        self.assertIsNotNone(handle.coordinator.context.opening_notice)

    def test_failed_extraction_never_blocks_the_interview(self) -> None:
        def explode(request):
            raise RuntimeError("provider down")

        broken = DeterministicCorpusObservationExtractor(function=explode)
        with patch(_EXTRACTOR_FACTORY, return_value=broken):
            _app, client, _sender, settings = self._app_and_client(contact="broken@example.com")
            response = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF)
            self.assertEqual(response.status_code, 201, response.text)
            run_id = response.json()["run_id"]
            self.assertTrue(_wait_until(lambda: _extraction_status(settings, run_id) == "failed", timeout=5.0))

        turn = client.post(f"/api/runs/{run_id}/turns", json={"text": "我上周自己修好了家里的水管"}, headers=_CSRF)
        self.assertEqual(turn.status_code, 202, turn.text)
        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) >= 3, timeout=5.0)
        )
        trace_path = PrivateInterviewStore(config.checkpoint_dir(), run_id).directory / "trace.jsonl"
        self.assertTrue(trace_path.exists())
        stages = [json.loads(line)["stage"] for line in trace_path.read_text(encoding="utf-8").splitlines()]
        self.assertIn("questionnaire_extraction", stages)


class OpeningAndPrivacyTests(_WebRunsTestCase):
    """AC5 and AC6."""

    def test_opening_acknowledges_the_import_without_labels(self) -> None:
        _app, client, _sender, _settings = self._app_and_client(contact="opening@example.com")
        response = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF)
        run_id = response.json()["run_id"]
        turns = client.get(f"/api/runs/{run_id}/transcript").json()["turns"]
        self.assertGreaterEqual(len(turns), 1)
        opening = turns[0]
        self.assertEqual(opening["speaker"], "assistant")
        self.assertIn(texts.MSG_IMPORT_OPENING_NOTICE, opening["text"])
        self.assertFalse(contains_type_label(opening["text"]))

    def test_import_file_is_private_and_the_database_holds_no_answer_text(self) -> None:
        _app, client, _sender, settings = self._app_and_client(contact="privacy@example.com")
        response = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF)
        run_id = response.json()["run_id"]
        self.assertTrue(_wait_until(lambda: _extraction_status(settings, run_id) in {"done", "failed"}, timeout=5.0))
        directory = PrivateInterviewStore(config.checkpoint_dir(), run_id).directory
        import_path = directory / "import.json"
        self.assertEqual(stat.S_IMODE(import_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        blob = settings.db_path.read_bytes()
        self.assertNotIn(answer_for("q07").encode("utf-8"), blob)


class ProfileAndSelfReportOnCreateTests(_WebRunsTestCase):
    def test_fields_are_stored_through_the_users_code_paths(self) -> None:
        _app, client, _sender, _settings = self._app_and_client(contact="fields@example.com")
        response = client.post(
            "/api/runs",
            data={
                "self_report": json.dumps({"claimed_type": "ILE", "source_kind": "self", "note": "自测"}),
                "profile": json.dumps({"age_band": "25_34", "gender": "prefer_not"}),
            },
            headers=_CSRF,
        )
        self.assertEqual(response.status_code, 201, response.text)
        me = client.get("/api/me").json()
        self.assertEqual(me["profile"]["age_band"], "25_34")
        self.assertEqual(me["self_reports"][0]["claimed_type"], "ILE")

    def test_invalid_self_report_creates_nothing(self) -> None:
        _app, client, _sender, _settings = self._app_and_client(contact="badfields@example.com")
        response = client.post(
            "/api/runs",
            data={"self_report": json.dumps({"claimed_type": "XYZ", "source_kind": "self"})},
            headers=_CSRF,
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(client.get("/api/runs").json()["runs"], [])
        self.assertEqual(client.get("/api/me").json()["self_reports"], [])


if __name__ == "__main__":
    unittest.main()


class ImportRedactionTests(_WebRunsTestCase):
    def test_pasted_answer_with_email_is_stored_redacted(self) -> None:
        _app, client, _sender, settings = self._app_and_client(contact="redact@example.com")
        text = questionnaire_text() + "\n补充：联系我 leak.me@example.com"
        response = client.post("/api/runs", data={"import_text": text}, headers=_CSRF)
        self.assertEqual(response.status_code, 201, response.text)
        run_id = response.json()["run_id"]
        self.assertTrue(_wait_until(lambda: _extraction_status(settings, run_id) in {"done", "failed"}, timeout=5.0))
        blob = json.dumps(_import_json(run_id), ensure_ascii=False)
        self.assertNotIn("leak.me@example.com", blob)
        self.assertIn("[邮箱]", blob)
