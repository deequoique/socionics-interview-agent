"""Web layer of the turn trace: persistence, API visibility, ownership, AC1-AC7.

Runtime-side capture/diffing (R1-R4, AC2) lives in ``tests/test_turn_trace.py``.
Every test here points ``SOCIONICS_CHECKPOINT_DIR``/``SOCIONICS_WEB_DIR`` at a
per-test temporary directory and uses the fake adapter (``_WebRunsTestCase``),
mirroring ``tests/test_web_runs.py``'s conventions.
"""

from __future__ import annotations

import json
import logging
import re
import stat
from tempfile import TemporaryDirectory
import threading
import unittest

from socionics_agent.interview.judge import DeterministicJudge, JudgeRunner
from socionics_agent.interview.free_coordinator import FreeInterviewCoordinator
from socionics_agent.interview.trace import PROVIDER_CALL_STAGES, TRACE_RECORD_KEYS
from socionics_agent.web import db as web_db

from tests.test_config import _env
from tests.test_web_runs import _CSRF, _WebRunsTestCase, _consented_client, _wait_until

_DIAGNOSTICS_LOGGER = "socionics_agent.interview.diagnostics"


def _user_id_for_run(settings, run_id: str) -> int:
    conn = web_db.connect(settings.db_path)
    try:
        row = conn.execute("SELECT user_id FROM test_runs WHERE run_id = ?", (run_id,)).fetchone()
    finally:
        conn.close()
    return row["user_id"]


def _wait_for_trace_turns(client, run_id: str, *, at_least: int) -> bool:
    """Wait on the trace endpoint itself, never ``/transcript``.

    ``/transcript`` reflects ``handle.coordinator.state`` the instant
    ``handle_user_input`` returns, which is *before* ``_process_turn``
    persists this turn's ``thinking/<seq>.json`` a few lines later -- a
    ``/transcript``-based wait can therefore race the write this file's own
    assertions depend on.
    """

    return _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/trace").json()["turns"]) >= at_least)


class ThinkingPanelPersistenceTests(_WebRunsTestCase):
    """AC3: thinking/<seq>.json content; AC4: trace.jsonl is content-free."""

    def test_analyst_and_interviewer_internals_are_persisted(self):
        app, client, sender, settings = self._app_and_client(contact="ac3@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        user_id = _user_id_for_run(settings, run_id)
        handle = app.state.run_registry.acquire(run_id, user_id=user_id)

        for index, text in enumerate(("我上周临时改了行程。", "订了第二天的票。"), start=1):
            resp = client.post(f"/api/runs/{run_id}/turns", json={"text": text}, headers=_CSRF)
            self.assertEqual(resp.status_code, 202, resp.text)
            self.assertTrue(_wait_until(lambda: not handle.busy))
            runner = handle.coordinator._analyst_runner
            self.assertTrue(_wait_until(lambda: runner._future is None or runner._future.done()))

        trace_resp = client.get(f"/api/runs/{run_id}/trace").json()
        self.assertEqual(trace_resp["visibility"], "full")
        by_seq = {t["seq"]: t["internals"] for t in trace_resp["turns"] if t["seq"] > 0}
        first, second = by_seq[min(by_seq)], by_seq[max(by_seq)]
        self.assertEqual(first["analyst"]["status"], "absent")
        self.assertEqual(second["analyst"]["status"], "ok")
        self.assertTrue(second["analyst"]["learn"])
        self.assertIn("leaning", second["analyst"])
        self.assertEqual(second["interviewer"]["reply_kind"], "follow_up")
        self.assertTrue(second["interviewer"]["used_intent"])

    def test_trace_jsonl_contains_only_the_allowed_content_free_keys(self):
        app, client, sender, settings = self._app_and_client(contact="ac4@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/turns", json={"text": "你好，随便聊聊"}, headers=_CSRF)
        self.assertTrue(_wait_for_trace_turns(client, run_id, at_least=1))
        trace_path = self.root / "checkpoints" / run_id / "trace.jsonl"
        self.assertTrue(trace_path.exists())
        lines = [line for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertTrue(lines)
        for line in lines:
            record = json.loads(line)
            self.assertEqual(set(record), TRACE_RECORD_KEYS)
            self.assertNotIn("evidence_span", json.dumps(record, ensure_ascii=False))


class VisibilityAndOwnershipTests(_WebRunsTestCase):
    """AC5: visibility modes behave as specified; non-owner 404."""

    def _run_with_one_turn(self, *, contact: str):
        app, client, sender, settings = self._app_and_client(contact=contact)
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/turns", json={"text": "你好"}, headers=_CSRF)
        self.assertTrue(_wait_for_trace_turns(client, run_id, at_least=1))
        return app, client, sender, run_id

    def test_full_mode_includes_internals(self):
        _app, client, _sender, run_id = self._run_with_one_turn(contact="full@example.com")
        with _env(SOCIONICS_WEB_THINKING_PANEL=None):
            resp = client.get(f"/api/runs/{run_id}/trace")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["visibility"], "full")
        self.assertTrue(body["turns"])
        self.assertIn("internals", body["turns"][0])

    def test_timings_mode_strips_internals_but_keeps_timings_and_summary(self):
        _app, client, _sender, run_id = self._run_with_one_turn(contact="timings@example.com")
        with _env(SOCIONICS_WEB_THINKING_PANEL="timings"):
            resp = client.get(f"/api/runs/{run_id}/trace")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["visibility"], "timings")
        self.assertTrue(body["turns"])
        for turn in body["turns"]:
            self.assertNotIn("internals", turn)
            self.assertIn("timings", turn)
            self.assertIn("summary", turn)

    def test_off_mode_refuses_with_403(self):
        _app, client, _sender, run_id = self._run_with_one_turn(contact="off@example.com")
        with _env(SOCIONICS_WEB_THINKING_PANEL="off"):
            resp = client.get(f"/api/runs/{run_id}/trace")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["error_code"], "thinking_panel_disabled")

    def test_non_owner_gets_404(self):
        app, _client, sender, run_id = self._run_with_one_turn(contact="owner-trace@example.com")
        other_client = _consented_client(app, sender, "other-trace@example.com")
        resp = other_client.get(f"/api/runs/{run_id}/trace")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.json()["error_code"], "run_not_found")

    def test_after_seq_filters_out_already_seen_turns(self):
        _app, client, _sender, run_id = self._run_with_one_turn(contact="afterseq@example.com")
        full = client.get(f"/api/runs/{run_id}/trace").json()["turns"]
        # seq 0 (the opening/build pseudo-turn) is never included at the
        # default after_seq=0 (0 <= 0): only real, client-submitted turns are.
        self.assertGreaterEqual(len(full), 1)
        max_seq = max(turn["seq"] for turn in full)
        filtered = client.get(
            f"/api/runs/{run_id}/trace", params={"after_seq": max_seq}
        ).json()["turns"]
        self.assertEqual(filtered, [])


class LateBackgroundRecordAndPaginationTests(_WebRunsTestCase):
    """Item 2 fix: a background record that lands after its submitting turn
    is excluded from that turn's own persisted file but still counted in its
    recomputed ``summary`` and delivered through the flat, paginated
    ``records`` ledger."""

    def test_late_judge_record_is_excluded_from_its_own_file_but_counted_in_summary_and_records(self):
        app, client, sender, settings = self._app_and_client(contact="late-judge@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        user_id = _user_id_for_run(settings, run_id)
        handle = app.state.run_registry.acquire(run_id, user_id=user_id)

        resp = client.post(f"/api/runs/{run_id}/turns", json={"text": "你好，随便聊聊"}, headers=_CSRF)
        self.assertEqual(resp.status_code, 202, resp.text)
        self.assertTrue(_wait_until(lambda: not handle.busy))
        submitting_seq = 1

        release = threading.Event()

        def _blocked_response(request):
            release.wait(timeout=5.0)
            return {"ok": True}

        # A standalone runner (never wired into the coordinator): submitting
        # it while ``handle.trace`` is activated for turn 1 reproduces
        # exactly the attribution a real ``JudgeRunner.submit`` call inside
        # that turn's own processing would have produced, without needing a
        # full gate-opening event plan just to trigger one for real.
        runner = JudgeRunner(DeterministicJudge(function=_blocked_response))
        self.addCleanup(runner.close)
        with handle.trace.activate(submitting_seq, thread_role="turn"):
            runner.submit("late-trigger", {}, ())

        # Turn 2 processes and persists while the judge is still blocked:
        # its own file cannot possibly contain the not-yet-finished call.
        resp = client.post(f"/api/runs/{run_id}/turns", json={"text": "还没释放，先继续聊"}, headers=_CSRF)
        self.assertEqual(resp.status_code, 202, resp.text)
        self.assertTrue(_wait_until(lambda: not handle.busy))

        release.set()
        self.assertTrue(_wait_until(lambda: runner._future is not None and runner._future.done()))

        # Turn 3 is the one whose own drain actually picks up the now
        # finished (but foreign, turn_seq=1) record from the shared buffer.
        resp = client.post(f"/api/runs/{run_id}/turns", json={"text": "再聊一句"}, headers=_CSRF)
        self.assertEqual(resp.status_code, 202, resp.text)
        self.assertTrue(_wait_until(lambda: not handle.busy))

        trace_resp = client.get(f"/api/runs/{run_id}/trace").json()
        turn1 = next(t for t in trace_resp["turns"] if t["seq"] == submitting_seq)
        own_stages = [timing["stage"] for timing in turn1["timings"]]
        self.assertNotIn("judge_infer", own_stages, "late record leaked into its own turn's file")
        own_provider_calls = sum(1 for stage in own_stages if stage in PROVIDER_CALL_STAGES)
        self.assertEqual(turn1["summary"]["provider_calls"], own_provider_calls + 1)

        late_records = [
            r for r in trace_resp["records"]
            if r["stage"] == "judge_infer" and r["turn_seq"] == submitting_seq
        ]
        self.assertEqual(len(late_records), 1)
        self.assertTrue(late_records[0]["background"])
        self.assertEqual(late_records[0]["thread_role"], "judge")

        turn3 = next(t for t in trace_resp["turns"] if t["seq"] == 3)
        self.assertNotIn("judge_infer", [timing["stage"] for timing in turn3["timings"]])

    def test_after_record_pagination_returns_only_new_lines(self):
        _app, client, _sender, run_id = self._run_with_one_turn(contact="pagination@example.com")
        first = client.get(f"/api/runs/{run_id}/trace").json()
        total = first["records_total"]
        self.assertGreater(total, 0)
        self.assertEqual(len(first["records"]), total)

        unchanged = client.get(
            f"/api/runs/{run_id}/trace", params={"after_record": total}
        ).json()
        self.assertEqual(unchanged["records"], [])
        self.assertEqual(unchanged["records_total"], total)

        resp = client.post(f"/api/runs/{run_id}/turns", json={"text": "再来一句"}, headers=_CSRF)
        self.assertEqual(resp.status_code, 202, resp.text)
        self.assertTrue(_wait_for_trace_turns(client, run_id, at_least=2))

        grown = client.get(f"/api/runs/{run_id}/trace", params={"after_record": total}).json()
        self.assertTrue(grown["records"])
        self.assertEqual(grown["records_total"], total + len(grown["records"]))
        seen_before = {tuple(sorted(r.items())) for r in first["records"]}
        for record in grown["records"]:
            self.assertNotIn(tuple(sorted(record.items())), seen_before)

    def _run_with_one_turn(self, *, contact: str):
        _app, client, sender, settings = self._app_and_client(contact=contact)
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/turns", json={"text": "你好"}, headers=_CSRF)
        self.assertTrue(_wait_for_trace_turns(client, run_id, at_least=1))
        return _app, client, sender, run_id


class TraceJsonlAppendAndPermissionsTests(_WebRunsTestCase):
    """Item 3 fix: ``trace.jsonl`` grows by true append, never a rewrite.
    Item 6: ``thinking/`` is 0700 and every file inside plus ``trace.jsonl``
    is 0600."""

    def test_trace_jsonl_grows_by_append_and_earlier_lines_never_change(self):
        app, client, sender, settings = self._app_and_client(contact="append@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/turns", json={"text": "第一句"}, headers=_CSRF)
        self.assertTrue(_wait_for_trace_turns(client, run_id, at_least=1))

        trace_path = self.root / "checkpoints" / run_id / "trace.jsonl"
        first_lines = trace_path.read_text(encoding="utf-8").splitlines()
        self.assertTrue(first_lines)

        client.post(f"/api/runs/{run_id}/turns", json={"text": "第二句"}, headers=_CSRF)
        self.assertTrue(_wait_for_trace_turns(client, run_id, at_least=2))

        second_lines = trace_path.read_text(encoding="utf-8").splitlines()
        self.assertGreater(len(second_lines), len(first_lines))
        self.assertEqual(second_lines[: len(first_lines)], first_lines)

    def test_thinking_directory_and_its_files_and_trace_jsonl_are_owner_only(self):
        app, client, sender, settings = self._app_and_client(contact="perms@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/turns", json={"text": "你好"}, headers=_CSRF)
        self.assertTrue(_wait_for_trace_turns(client, run_id, at_least=1))

        run_dir = self.root / "checkpoints" / run_id
        trace_path = run_dir / "trace.jsonl"
        thinking_dir = run_dir / "thinking"
        self.assertTrue(trace_path.exists())
        self.assertTrue(thinking_dir.is_dir())

        self.assertEqual(stat.S_IMODE(thinking_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(trace_path.stat().st_mode), 0o600)
        thinking_files = list(thinking_dir.glob("*.json"))
        self.assertTrue(thinking_files)
        for path in thinking_files:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


class StageSetParityWithCliFormatterTests(_WebRunsTestCase):
    """AC1: the stage set captured through the registry for one fake turn
    equals the stage set the CLI's stderr diagnostics formatter would print
    for the identical turn driven directly on a bare coordinator."""

    _TEXT = "今天天气不错"

    def _cli_formatter_stage_set(self) -> set[str]:
        from socionics_agent.cli import _DiagnosticsFormatter

        class _Collect(logging.Handler):
            def __init__(self) -> None:
                super().__init__()
                self.lines: list[str] = []

            def emit(self, record: logging.LogRecord) -> None:
                self.lines.append(self.format(record))

        with TemporaryDirectory() as root:
            coordinator = FreeInterviewCoordinator(checkpoint_dir=root, run_id="cli-parity")
            logger = logging.getLogger(_DIAGNOSTICS_LOGGER)
            handler = _Collect()
            handler.setFormatter(_DiagnosticsFormatter())
            logger.addHandler(handler)
            previous_level = logger.level
            logger.setLevel(logging.INFO)
            try:
                coordinator.handle_user_input(self._TEXT)
            finally:
                logger.removeHandler(handler)
                logger.setLevel(previous_level)
        stages = set()
        for line in handler.lines:
            match = re.match(r"\[(?:耗时|诊断)\] (\S+) ", line)
            if match:
                stages.add(match.group(1))
        return stages

    def test_stage_set_matches_between_registry_and_cli_formatter(self):
        cli_stages = self._cli_formatter_stage_set()
        self.assertTrue(cli_stages, "CLI formatter observed no stages at all")

        app, client, sender, settings = self._app_and_client(contact="ac1@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        resp = client.post(f"/api/runs/{run_id}/turns", json={"text": self._TEXT}, headers=_CSRF)
        self.assertEqual(resp.status_code, 202, resp.text)
        self.assertTrue(_wait_for_trace_turns(client, run_id, at_least=1))

        trace_resp = client.get(f"/api/runs/{run_id}/trace").json()
        registry_stages: set[str] = set()
        for turn in trace_resp["turns"]:
            for timing in turn["timings"]:
                registry_stages.add(timing["stage"])

        # The analyst runs in the background; whether its record lands before the
        # turn is persisted is a race, so it is excluded from the comparison.
        background = {"analyst_infer", "analyst_model"}
        self.assertEqual(registry_stages - background, cli_stages - background)


if __name__ == "__main__":
    unittest.main()
