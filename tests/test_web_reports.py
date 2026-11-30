"""End-to-end (HTTP) regression tests for report generation (``09-26-report-
generation`` AC3-AC8).

Every app in this file must pass an explicit ``document_typer=`` (or
``document_typer=None`` paired with ``SOCIONICS_REPORT_ENABLED=0``) --
``_ReportsTestCase`` enforces this. Unlike the interview side (which
``_WebRunsTestCase`` already forces to the ``fake`` adapter), there is no
environment-variable "fake mode" for the document typer, and this sandbox's
own local ``.env`` happens to carry a real-looking ``OPENAI_API_KEY`` --
so silently falling through to ``ProviderDocumentTyper.from_env()`` here
would risk a real, network-calling provider request. See
``tests.test_report_generation`` for the pure-unit (no HTTP, no database)
coverage of ``document_typer``/``sampling``/``reasons``/``builder``/
``type_display``.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from socionics_agent import config
from socionics_agent.interview.store import PrivateInterviewStore
from socionics_agent.report import document_typer as document_typer_module
from socionics_agent.report.document_typer import DeterministicDocumentTyper
from socionics_agent.report.type_display import get_display
from socionics_agent.web import db as web_db
from socionics_agent.web.app import create_app
from socionics_agent.web.security import SESSION_COOKIE_NAME
from socionics_agent.web.senders import LogCodeSender

# ``report.runner`` is only ever imported by ``web/app.py`` in production
# (see ``report/__init__.py``'s docstring: deliberately not re-exported
# there, since it requires the optional ``web`` dependency group). This
# import must stay *after* the ``socionics_agent.web`` imports above, which
# already import it transitively (via ``web/app.py``'s own ``from
# ..report.runner import ReportRunner``) -- importing it any earlier would
# make this module the first thing to trigger ``runner.py``'s own ``from
# ..web import db``, which would then circle back into a not-yet-finished
# ``socionics_agent.web.app`` module.
from socionics_agent.report import runner as report_runner

from tests.test_questionnaire_parse import answer_for, questionnaire_text
from tests.test_web_runs import _CSRF, _WebRunsTestCase, _db_blob, _wait_until

_MISSING = object()


class _ReportsTestCase(_WebRunsTestCase):
    """See module docstring: makes the ``document_typer`` seam mandatory.

    ``_WebRunsTestCase.setUp`` now forces ``SOCIONICS_REPORT_ENABLED=0`` by
    default (a safe default for every *other* web test file); this class
    re-enables it so its own tests -- which always pass an explicit
    ``document_typer=`` -- actually exercise generation.
    """

    def setUp(self) -> None:
        super().setUp()
        os.environ["SOCIONICS_REPORT_ENABLED"] = "1"

    def _app_and_client(self, *, contact: str = "user@example.com", document_typer=_MISSING, **create_app_kwargs):
        if document_typer is _MISSING:
            raise AssertionError(
                "every _ReportsTestCase app must pass document_typer=<DeterministicDocumentTyper(...)>, "
                "or document_typer=None with SOCIONICS_REPORT_ENABLED=0 already set"
            )
        return super()._app_and_client(contact=contact, document_typer=document_typer, **create_app_kwargs)


def _run_directory(run_id: str):
    return PrivateInterviewStore(config.checkpoint_dir(), run_id).directory


def _trace_records(run_id: str) -> list[dict]:
    path = _run_directory(run_id) / "trace.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _valid_response(*, top_type: str = "LII", claim_zh: str = "偏好独立决策", quote: str = "这是第1题的回答") -> dict:
    return {
        "top3": [{"type": top_type, "score": 0.9}, {"type": "ILE", "score": 0.4}, {"type": "SLI", "score": 0.1}],
        "reasons": [{"type": top_type, "claim_zh": claim_zh, "quotes": [quote]}],
        "notes_zh": "note",
    }


def _finish_and_wait_completed(client, run_id: str) -> None:
    client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
    assert _wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["status"] == "completed")


class ReportStageTests(_ReportsTestCase):
    """11-30-report-path R3: the 202 body carries the runner's coarse stage."""

    def test_pending_body_carries_stage_as_runner_reports_it(self):
        typer = DeterministicDocumentTyper(function=lambda request: _valid_response())
        app, client, sender, settings = self._app_and_client(contact="stage@example.com", document_typer=typer)
        run_id = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF).json()["run_id"]
        runner = app.state.report_runner

        conn = web_db.connect(settings.db_path)
        try:
            with web_db.transaction(conn):
                conn.execute(
                    "INSERT INTO reports (run_id, status, attempts, created_at, updated_at) "
                    "VALUES (?, 'running', 1, 'x', 'x')", (run_id,),
                )
        finally:
            conn.close()

        self.assertEqual(client.get(f"/api/runs/{run_id}/report").json(), {"status": "running", "attempts": 1})
        for stage in ("document", "panel", "scribe"):
            runner._set_stage(run_id, stage)
            body = client.get(f"/api/runs/{run_id}/report")
            self.assertEqual(body.status_code, 202)
            self.assertEqual(body.json()["stage"], stage)

    def test_runner_reports_stages_in_order_and_ends_done(self):
        typer = DeterministicDocumentTyper(function=lambda request: _valid_response())
        app, client, sender, settings = self._app_and_client(contact="stage2@example.com", document_typer=typer)
        runner = app.state.report_runner
        seen: list[str] = []
        original = runner._set_stage

        def recording(run_id, stage):
            seen.append(stage)
            original(run_id, stage)

        runner._set_stage = recording
        run_id = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF).json()["run_id"]
        _finish_and_wait_completed(client, run_id)
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=5.0))
        self.assertEqual(seen[:2], ["document", "panel"])
        self.assertEqual(seen[-1], "done")
        self.assertEqual(runner.current_stage(run_id), "done")


class ReportLifecycleTests(_ReportsTestCase):
    """AC4: hook -> 202 -> 200, history summary, report.json permissions,
    non-owner 404."""

    def test_hook_generates_report_visible_through_202_then_200_and_history(self):
        typer = DeterministicDocumentTyper(function=lambda request: _valid_response())
        app, client, sender, settings = self._app_and_client(contact="ac4@example.com", document_typer=typer)

        # An import gives the document real, verbatim-locatable content --
        # a fresh run with no turns and no import has nothing for the
        # (deliberately unrealistic, fixed) reason quote below to match.
        create_response = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF)
        run_id = create_response.json()["run_id"]

        # No report has even been enqueued yet: 202 pending/0, no row.
        pre = client.get(f"/api/runs/{run_id}/report")
        self.assertEqual(pre.status_code, 202)
        self.assertEqual(pre.json(), {"status": "pending", "attempts": 0})

        _finish_and_wait_completed(client, run_id)
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=5.0))

        report = client.get(f"/api/runs/{run_id}/report").json()
        self.assertEqual(report["verdict"]["kind"], "judged")
        self.assertEqual(report["verdict"]["type_code"], "LII")
        self.assertAlmostEqual(report["verdict"]["share"], 1.0)
        self.assertEqual(report["verdict"]["display"]["name_zh"], get_display("LII").name_zh)
        self.assertEqual(report["reasons"][0]["claim_zh"], "偏好独立决策")
        self.assertEqual(report["reasons"][0]["quotes"][0]["text"], "这是第1题的回答")
        self.assertEqual(len(report["provenance"]["samples"]), config.report_samples())
        self.assertTrue(all(sample["valid"] for sample in report["provenance"]["samples"]))

        report_path = _run_directory(run_id) / "report.json"
        self.assertEqual(oct(report_path.stat().st_mode & 0o777), "0o600")

        history = client.get("/api/runs").json()["runs"]
        self.assertEqual(
            history[0]["report"], {"status": "ready", "type_code": "LII", "verdict_kind": "judged", "share": 1.0},
        )

        other_client = self._app_and_client(contact="ac4-other@example.com", document_typer=typer)[1]
        self.assertEqual(other_client.get(f"/api/runs/{run_id}/report").status_code, 404)


class SampleValidityTests(_ReportsTestCase):
    """AC3: partial validation failures still generate; too few valid fails.

    ``required = ceil(N/2)`` (PRD R3, ``runner._required_valid_samples``):
    for the default ``N=5`` that is 3, so 3 valid (2 failing) still
    generates and 2 valid (3 failing) does not.
    """

    def test_three_of_five_valid_still_generates(self):
        responses = [_valid_response(), _valid_response(), _valid_response(), "not-json-1", "not-json-2"]
        typer = DeterministicDocumentTyper(responses=responses)
        app, client, sender, settings = self._app_and_client(contact="ac3-three@example.com", document_typer=typer)

        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        _finish_and_wait_completed(client, run_id)
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=5.0))

        # AC3 is about generation succeeding despite invalid samples, not
        # about the resulting wording -- no import/turns exist here, so the
        # fixed reason quote never verifies and the verdict is downgraded to
        # ``undecided`` (covered separately by ``ReportLifecycleTests``).
        report = client.get(f"/api/runs/{run_id}/report").json()
        samples = report["provenance"]["samples"]
        self.assertEqual(sum(1 for sample in samples if sample["valid"]), 3)

    def test_two_of_five_valid_fails_after_three_attempts(self):
        # Every attempt (3 total) draws 5 fresh responses with only 2 valid,
        # so every attempt is individually insufficient (required = 3 for
        # N=5). The module-level backoff is shrunk to 0 for the duration of
        # this test (and restored in ``finally``) so the 3 attempts don't
        # cost the real 1s+3s pauses -- this must happen *before*
        # ``_app_and_client`` builds the app, since ``ReportRunner.__init__``
        # reads the module attribute once at construction time.
        saved_backoff = report_runner._BACKOFF_SECONDS
        report_runner._BACKOFF_SECONDS = (0.0, 0.0)
        try:
            responses = [_valid_response(), _valid_response(), "bad-1", "bad-2", "bad-3"] * 3
            typer = DeterministicDocumentTyper(responses=responses)
            app, client, sender, settings = self._app_and_client(
                contact="ac3-fail@example.com", document_typer=typer,
            )

            run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
            _finish_and_wait_completed(client, run_id)

            self.assertTrue(
                _wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 409, timeout=5.0)
            )
        finally:
            report_runner._BACKOFF_SECONDS = saved_backoff

        response = client.get(f"/api/runs/{run_id}/report")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error_code"], "report_failed")

        conn = web_db.connect(settings.db_path)
        try:
            row = conn.execute(
                "SELECT status, attempts, error_code FROM reports WHERE run_id = ?", (run_id,)
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["attempts"], 3)
        self.assertEqual(row["error_code"], "insufficient_valid_samples")


class ReportDisabledBehaviorTests(_ReportsTestCase):
    """Main-session review fixes #3 and #7: while ``SOCIONICS_REPORT_ENABLED=0``
    the runner must never lazily build a real provider typer, and the report
    endpoint must not tell a caller to keep polling for a report that will
    never exist."""

    def test_disabled_report_never_builds_a_typer_and_endpoint_answers_404(self):
        os.environ["SOCIONICS_REPORT_ENABLED"] = "0"
        with patch.object(
            document_typer_module.ProviderDocumentTyper,
            "from_env",
            side_effect=AssertionError("ProviderDocumentTyper.from_env must not be called while disabled"),
        ) as mock_from_env:
            app, client, sender, settings = self._app_and_client(
                contact="disabled-behavior@example.com", document_typer=None,
            )
            run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
            _finish_and_wait_completed(client, run_id)

            response = client.get(f"/api/runs/{run_id}/report")
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["error_code"], "report_not_found")
            mock_from_env.assert_not_called()

        conn = web_db.connect(settings.db_path)
        try:
            row = conn.execute("SELECT 1 FROM reports WHERE run_id = ?", (run_id,)).fetchone()
        finally:
            conn.close()
        self.assertIsNone(row)


class ResumeAfterRestartTests(_ReportsTestCase):
    """AC5: a ``pending`` row left by a previous process is resumed at the
    next app's startup."""

    def test_pending_row_is_resumed_after_restart(self):
        # First "process": report generation disabled entirely, so no
        # attempt (and no accidental real provider call) is ever made here.
        saved = os.environ.get("SOCIONICS_REPORT_ENABLED")
        os.environ["SOCIONICS_REPORT_ENABLED"] = "0"
        try:
            app1, client1, sender, settings = self._app_and_client(contact="ac5@example.com", document_typer=None)
            run_id = client1.post("/api/runs", headers=_CSRF).json()["run_id"]
            _finish_and_wait_completed(client1, run_id)

            conn = web_db.connect(settings.db_path)
            try:
                row = conn.execute("SELECT 1 FROM reports WHERE run_id = ?", (run_id,)).fetchone()
            finally:
                conn.close()
            self.assertIsNone(row)  # hook was a no-op while disabled

            conn = web_db.connect(settings.db_path)
            try:
                with web_db.transaction(conn):
                    moment = "2026-01-01T00:00:00Z"
                    conn.execute(
                        "INSERT INTO reports (run_id, status, attempts, created_at, updated_at) "
                        "VALUES (?, 'pending', 0, ?, ?)",
                        (run_id, moment, moment),
                    )
            finally:
                conn.close()
        finally:
            if saved is None:
                os.environ.pop("SOCIONICS_REPORT_ENABLED", None)
            else:
                os.environ["SOCIONICS_REPORT_ENABLED"] = saved

        # Second "process": same directories, enabled again, with the
        # deterministic typer -- its startup lifespan must resume the row.
        # A fresh HTTP login for the same contact would hit the "1 request
        # per 60s" per-contact rate limit (a DB row shared with the first
        # "process"), so this reuses the first client's already-verified
        # session cookie directly -- session validity is a plain DB lookup,
        # not tied to a particular FastAPI app instance.
        #
        # ``resume_pending()`` runs inside ``_lifespan``'s startup, which a
        # bare ``TestClient(app)`` (used everywhere else in this file, and
        # throughout the rest of the suite) never actually triggers --
        # Starlette only runs ASGI lifespan startup/shutdown when the client
        # is used as a context manager. This is the one test in the whole
        # report-generation suite that genuinely needs that, so it opts in
        # explicitly rather than changing the shared ``_app_and_client``
        # helper for everyone else.
        typer = DeterministicDocumentTyper(function=lambda request: _valid_response())
        app2 = create_app(settings, code_sender=LogCodeSender(), document_typer=typer)
        self._apps.append(app2)
        with TestClient(app2, raise_server_exceptions=True) as client2:
            client2.cookies.set(SESSION_COOKIE_NAME, client1.cookies.get(SESSION_COOKIE_NAME))
            self.assertTrue(
                _wait_until(lambda: client2.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=5.0)
            )


class DocumentPrivacyTests(_ReportsTestCase):
    """AC8: the rendered document excludes self-reports, masks type codes,
    and includes imported questionnaire content."""

    def test_document_excludes_planted_self_report_and_includes_questionnaire_answers(self):
        captured: list[dict] = []
        typer = DeterministicDocumentTyper(function=lambda request: (captured.append(request), _valid_response())[1])
        app, client, sender, settings = self._app_and_client(contact="ac8-self@example.com", document_typer=typer)

        response = client.post(
            "/api/runs",
            data={
                "import_text": questionnaire_text(),
                "self_report": json.dumps({"claimed_type": "LII", "source_kind": "self"}),
            },
            headers=_CSRF,
        )
        run_id = response.json()["run_id"]
        _finish_and_wait_completed(client, run_id)
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=5.0))

        self.assertTrue(captured)
        document_text = captured[0]["document_text"]
        self.assertNotIn("LII", document_text)
        self.assertIn(answer_for("q01"), document_text)

    def test_free_text_import_type_codes_are_masked(self):
        captured: list[dict] = []
        typer = DeterministicDocumentTyper(function=lambda request: (captured.append(request), _valid_response())[1])
        app, client, sender, settings = self._app_and_client(contact="ac8-mask@example.com", document_typer=typer)

        response = client.post(
            "/api/runs",
            data={"import_text": "我朋友说我很像 ILE 那种人，但我自己说不清楚，具体还要再想想。"},
            headers=_CSRF,
        )
        run_id = response.json()["run_id"]
        _finish_and_wait_completed(client, run_id)
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=5.0))

        document_text = captured[0]["document_text"]
        self.assertNotIn("ILE", document_text)
        self.assertIn("[类型代码]", document_text)


class TracePrivacyTests(_ReportsTestCase):
    """AC7: one ``report_sample`` trace record per sample; a text-free database."""

    def test_report_sample_trace_records_and_text_free_database(self):
        typer = DeterministicDocumentTyper(
            function=lambda request: _valid_response(claim_zh="非常独特的判断依据句子", quote="这是第1题的回答")
        )
        app, client, sender, settings = self._app_and_client(contact="ac7@example.com", document_typer=typer)

        response = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF)
        run_id = response.json()["run_id"]
        _finish_and_wait_completed(client, run_id)
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=5.0))

        records = _trace_records(run_id)
        sample_records = [record for record in records if record["stage"] == "report_sample"]
        self.assertEqual(len(sample_records), config.report_samples())
        self.assertTrue(all(record["turn_seq"] is None for record in sample_records))
        self.assertTrue(all(record["elapsed_ms"] >= 0 for record in sample_records))

        blob = _db_blob(settings)
        self.assertNotIn("非常独特的判断依据句子".encode("utf-8"), blob)
        self.assertNotIn("这是第1题的回答".encode("utf-8"), blob)


if __name__ == "__main__":
    unittest.main()
