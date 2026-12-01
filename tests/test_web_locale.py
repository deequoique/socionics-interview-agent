"""Request language reaches worker threads and report generation
(``12-01-en-locale-web`` chunk 1)."""

from __future__ import annotations

import threading
from unittest.mock import patch

from socionics_agent import locale
from socionics_agent.report.document_typer import DeterministicDocumentTyper
from socionics_agent.web import db as web_db
from socionics_agent.web.run_registry import RunRegistry
from tests.test_questionnaire_parse import questionnaire_text
from tests.test_web_reports import _ReportsTestCase, _valid_response
from tests.test_web_runs import _CSRF, _WebRunsTestCase, _wait_until

_LANG = "X-Socionics-Language"


class RequestLanguageTests(_WebRunsTestCase):
    def _record_turn_languages(self) -> list[str]:
        seen: list[str] = []
        original = RunRegistry._process_turn

        def recording(registry, handle, run_id, seq, text, answer_kind):
            seen.append(locale.language())
            return original(registry, handle, run_id, seq, text, answer_kind)

        patcher = patch.object(RunRegistry, "_process_turn", recording)
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen

    def _post_turn(self, client, run_id, name, headers):
        resp = client.post(
            f"/api/runs/{run_id}/turns", json={"text": "hello", "client_turn_id": name},
            headers={**_CSRF, **headers},
        )
        self.assertEqual(resp.status_code, 202, resp.text)
        self.assertTrue(_wait_until(lambda: not client.get(f"/api/runs/{run_id}").json()["busy"]))

    def test_header_decides_turn_thread_language_and_switch_mid_run(self):
        seen = self._record_turn_languages()
        _app, client, _sender, _settings = self._app_and_client(contact="loc@example.com")
        run_id = client.post("/api/runs", headers={**_CSRF, _LANG: "en"}).json()["run_id"]
        self._post_turn(client, run_id, "t1", {_LANG: "en"})
        self._post_turn(client, run_id, "t2", {_LANG: "zh"})
        self._post_turn(client, run_id, "t3", {})
        self._post_turn(client, run_id, "t4", {_LANG: "fr"})
        self._post_turn(client, run_id, "t5", {_LANG: "en"})
        # A missing or unsupported header sets nothing: the fallback applies,
        # which conftest pins to zh for the suite (production falls back to en).
        self.assertEqual(seen, ["en", "zh", "zh", "zh", "en"])

    def test_missing_header_falls_back_to_en_without_the_test_pin(self):
        seen = self._record_turn_languages()
        _app, client, _sender, _settings = self._app_and_client(contact="nohdr@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        with patch.dict("os.environ", {"SOCIONICS_LANGUAGE": ""}):
            self._post_turn(client, run_id, "t1", {})
        self.assertEqual(seen, ["en"])

    def test_background_job_runs_under_submitting_request_language(self):
        app, client, _sender, _settings = self._app_and_client(contact="bg@example.com")
        done = threading.Event()
        seen: list[str] = []

        def job() -> None:
            seen.append(locale.language())
            done.set()

        with locale.use("en"):
            app.state.run_registry.schedule_background(job)
        self.assertTrue(done.wait(2.0))
        self.assertEqual(seen, ["en"])


class ReportLanguageTests(_ReportsTestCase):
    def _run_report(self, header: dict, contact: str):
        seen: list[str] = []

        def typer_fn(_request):
            seen.append(locale.language())
            return _valid_response()

        typer = DeterministicDocumentTyper(function=typer_fn)
        app, client, _sender, settings = self._app_and_client(contact=contact, document_typer=typer)
        run_id = client.post(
            "/api/runs", data={"import_text": questionnaire_text()}, headers={**_CSRF, **header},
        ).json()["run_id"]
        client.post(f"/api/runs/{run_id}/finish", headers={**_CSRF, **header})
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["status"] == "completed"))
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=5.0))
        return app, settings, run_id, seen

    def _stored(self, settings, run_id):
        conn = web_db.connect(settings.db_path)
        try:
            return conn.execute("SELECT language FROM reports WHERE run_id = ?", (run_id,)).fetchone()["language"]
        finally:
            conn.close()

    def _status(self, settings, run_id):
        conn = web_db.connect(settings.db_path)
        try:
            return conn.execute("SELECT status FROM reports WHERE run_id = ?", (run_id,)).fetchone()["status"]
        finally:
            conn.close()

    def test_report_records_and_generates_in_request_language(self):
        _app, settings, run_id, seen = self._run_report({_LANG: "en"}, "rep-en@example.com")
        self.assertEqual(self._stored(settings, run_id), "en")
        self.assertTrue(seen)
        self.assertEqual(set(seen), {"en"})

    def test_null_language_generates_in_chinese_and_resume_uses_stored_value(self):
        app, settings, run_id, seen = self._run_report({_LANG: "en"}, "rep-null@example.com")
        runner = app.state.report_runner
        for stored, expected in ((None, "zh"), ("en", "en")):
            conn = web_db.connect(settings.db_path)
            try:
                with web_db.transaction(conn):
                    conn.execute(
                        "UPDATE reports SET status='pending', attempts=0, language=? WHERE run_id=?",
                        (stored, run_id),
                    )
            finally:
                conn.close()
            seen.clear()
            runner.resume_pending()
            self.assertTrue(_wait_until(lambda: bool(seen), timeout=5.0))
            self.assertEqual(set(seen), {expected})
            self.assertTrue(_wait_until(lambda: self._status(settings, run_id) == "ready", timeout=5.0))
