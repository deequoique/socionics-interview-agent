"""Interview runs API: create/list/read/turn/finish/abandon, resumption,
idempotency, long-polling, ownership, privacy, and the completion hook.

See ``.trellis/tasks/09-26-interview-runs-api/prd.md`` AC1-AC8. Every test
here points ``SOCIONICS_CHECKPOINT_DIR`` at a per-test temporary directory
and forces ``SOCIONICS_INTERVIEW_ADAPTER=fake`` (``_WebRunsTestCase.setUp``)
so nothing is ever written under the repo's real ``data/`` directories.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import threading
import time
import unittest

import httpx
import uvicorn
from fastapi.testclient import TestClient

from socionics_agent.interview.extractor import DeterministicFactExtractor
from socionics_agent.interview.factory import InterviewAdapters
from socionics_agent.interview.interviewer import DeterministicInterviewer
from socionics_agent.interview.judge import DeterministicJudge
from socionics_agent.interview.models import ConversationTurn, InterviewState
from socionics_agent.interview.observation_extractor import DeterministicObservationExtractor
from socionics_agent.interview.theory import DeterministicTheoryAdapter
from socionics_agent.web import db as web_db
from socionics_agent.web import transcript as transcript_module
from socionics_agent.web.app import create_app
from socionics_agent.web.run_ids import is_valid_run_id, new_run_id
from socionics_agent.web.senders import LogCodeSender
from socionics_agent.web.settings import WebSettings

from tests.test_fact_interview import NARRATIVE

_CSRF = {"X-Requested-With": "soc-web"}
_CONSENT_VERSION = "v4"


def _wait_until(predicate, *, timeout: float = 2.0, delay: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(delay)
    return predicate()


def _settings(root: Path) -> WebSettings:
    web_dir = root / "web"
    return WebSettings(host="127.0.0.1", port=8000, web_dir=web_dir, db_path=web_dir / "app.sqlite3")


def _consented_client(app, sender: LogCodeSender, contact: str) -> TestClient:
    """Log ``contact`` in and record consent for the configured version."""

    client = TestClient(app, raise_server_exceptions=True)
    client.post("/api/auth/code", json={"contact": contact}, headers=_CSRF)
    sent_contact, code = sender.sent[-1]
    client.post(
        "/api/auth/verify",
        json={"contact": sent_contact, "code": code, "consent_version": _CONSENT_VERSION},
        headers=_CSRF,
    )
    return client


def _seed_user_and_run(settings: WebSettings, *, run_id: str) -> int:
    """Insert a minimal ``users``+``test_runs`` row pair directly, bypassing
    the HTTP auth/create flow -- used by low-level ``RunRegistry`` tests
    that do not need a real session."""

    conn = web_db.connect(settings.db_path)
    try:
        with web_db.transaction(conn):
            moment = "2026-01-01T00:00:00Z"
            cursor = conn.execute(
                "INSERT INTO users (created_at, last_seen_at) VALUES (?, ?)", (moment, moment)
            )
            user_id = cursor.lastrowid
            conn.execute(
                """
                INSERT INTO test_runs
                    (run_id, user_id, kind, status, created_at, updated_at, started_at, last_seq)
                VALUES (?, ?, 'interview', 'active', ?, ?, ?, 0)
                """,
                (run_id, user_id, moment, moment, moment),
            )
        return user_id
    finally:
        conn.close()


def _counting_adapters_factory(counter: list[int]):
    """Every call builds real (fake) adapters, but also increments
    ``counter[0]`` -- lets a test assert a coordinator was, or was not,
    rebuilt (item 3)."""

    def factory() -> InterviewAdapters:
        counter[0] += 1
        return InterviewAdapters(
            extractor=DeterministicFactExtractor(),
            theory_adapter=DeterministicTheoryAdapter(),
            judge=DeterministicJudge(),
            observation_extractor=DeterministicObservationExtractor(),
            label="counting-test-fixture",
        )

    return factory


def _once_blocking_adapters_factory(release: threading.Event, entered: threading.Event):
    """The *first* call signals ``entered`` and then blocks on ``release``;
    every later call returns immediately. Lets a test force exactly one
    run's ``_build_handle`` to be slow while proving a *different* run's
    ``acquire`` never waits on it (item 2)."""

    calls = {"count": 0}

    def factory() -> InterviewAdapters:
        calls["count"] += 1
        if calls["count"] == 1:
            entered.set()
            release.wait(timeout=5.0)
        return InterviewAdapters(
            extractor=DeterministicFactExtractor(),
            theory_adapter=DeterministicTheoryAdapter(),
            judge=DeterministicJudge(),
            observation_extractor=DeterministicObservationExtractor(),
            label="once-blocking-test-fixture",
        )

    return factory


def _db_blob(settings: WebSettings) -> bytes:
    blob = b""
    for suffix in ("", "-wal", "-shm"):
        companion = settings.db_path.with_name(settings.db_path.name + suffix)
        if companion.exists():
            blob += companion.read_bytes()
    return blob


class _BlockingInterviewer:
    """Wraps the offline interviewer; every non-opening reply blocks on an event
    the test controls, forcing a deterministic busy window for a real turn."""

    model_version = "blocking-fixture.v1"

    def __init__(self, release: threading.Event, *, entered: threading.Event) -> None:
        self._inner = DeterministicInterviewer()
        self._release = release
        self._entered = entered

    def reply(self, request, retry_note=None):
        if not request["context"]["is_opening"]:
            self._entered.set()
            self._release.wait(timeout=5.0)
        return self._inner.reply(request, retry_note)


def _blocking_adapters_factory(release: threading.Event, entered: threading.Event):
    def factory() -> InterviewAdapters:
        return InterviewAdapters(
            extractor=DeterministicFactExtractor(),
            theory_adapter=DeterministicTheoryAdapter(),
            judge=DeterministicJudge(),
            observation_extractor=DeterministicObservationExtractor(),
            label="blocking-test-fixture",
            interviewer=_BlockingInterviewer(release, entered=entered),
        )

    return factory


class _WebRunsTestCase(unittest.TestCase):
    """Per-test temp checkpoint dir + fake adapter; tracked apps auto-closed."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._env_saved = {
            name: os.environ.get(name)
            for name in ("SOCIONICS_INTERVIEW_ADAPTER", "SOCIONICS_CHECKPOINT_DIR", "SOCIONICS_REPORT_ENABLED")
        }
        os.environ["SOCIONICS_INTERVIEW_ADAPTER"] = "fake"
        os.environ["SOCIONICS_CHECKPOINT_DIR"] = str(self.root / "checkpoints")
        # ``09-26-report-generation``: every app now also builds a
        # ReportRunner, and (unlike the interview side) there is no "fake"
        # adapter mode for its document typer -- the default is always a
        # real ``ProviderDocumentTyper.from_env()`` on first use. Disabled
        # here so completing a run in this shared harness (used by several
        # test files that know nothing about reports) can never trigger a
        # real provider call in the background; ``tests.test_web_reports``
        # re-enables it explicitly and always passes ``document_typer=``.
        os.environ["SOCIONICS_REPORT_ENABLED"] = "0"
        self._apps: list = []

    def tearDown(self) -> None:
        for app in self._apps:
            try:
                app.state.run_registry.close_all()
            except Exception:
                pass
            try:
                app.state.report_runner.close()
            except Exception:
                pass
        for name, value in self._env_saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def _app_and_client(self, *, contact: str = "user@example.com", **create_app_kwargs):
        settings = _settings(self.root)
        sender = LogCodeSender()
        app = create_app(settings, code_sender=sender, **create_app_kwargs)
        self._apps.append(app)
        client = _consented_client(app, sender, contact)
        return app, client, sender, settings


class TranscriptProjectionTests(unittest.TestCase):
    """Pure projection: R5 filters, synthetic ``InterviewState`` values."""

    @staticmethod
    def _state(turns) -> InterviewState:
        state = InterviewState(run_id="run_1", conversation_id="conversation_run_1")
        for turn in turns:
            state = state.with_turn(turn)
        return state

    def test_keeps_user_and_assistant_narrative_and_response_turns(self):
        turns = (
            ConversationTurn("t1", "assistant", "你好", 1, "conversation_run_1", turn_kind="assistant_response"),
            ConversationTurn("t2", "user", "我买了手机", 2, "conversation_run_1", turn_kind="narrative"),
            ConversationTurn("t3", "assistant", "然后呢", 3, "conversation_run_1", turn_kind="assistant_response"),
            ConversationTurn("t4", "user", "先聊别的", 4, "conversation_run_1", turn_kind="conversation_control"),
        )
        projected = transcript_module.project(self._state(turns))
        self.assertEqual([item.seq for item in projected], [1, 2, 3, 4])
        self.assertEqual([item.speaker for item in projected], ["assistant", "user", "assistant", "user"])

    def test_drops_verification_and_system_turn_kinds_and_fact_verification_text(self):
        turns = (
            ConversationTurn("t1", "user", "我买了手机", 1, "conversation_run_1", turn_kind="narrative"),
            ConversationTurn(
                "t2", "system", "[fact_verification] accepted_by_default cand_1", 2, "conversation_run_1",
                turn_kind="verification",
            ),
            ConversationTurn("t3", "user", "确认一下", 3, "conversation_run_1", turn_kind="verification"),
            ConversationTurn("t4", "assistant", "记下了", 4, "conversation_run_1", turn_kind="assistant_response"),
        )
        projected = transcript_module.project(self._state(turns))
        self.assertEqual([item.seq for item in projected], [1, 4])

    def test_drops_explicit_command_turns_such_as_finish(self):
        turns = (
            ConversationTurn("t1", "user", "我昨天自己修好了水管", 1, "conversation_run_1", turn_kind="narrative"),
            ConversationTurn("t2", "user", ":finish", 2, "conversation_run_1", turn_kind="conversation_control"),
            ConversationTurn(
                "t3", "assistant", "这几件事里有哪件记得不对吗？", 3, "conversation_run_1",
                turn_kind="assistant_response",
            ),
        )
        projected = transcript_module.project(self._state(turns))
        self.assertEqual([item.text for item in projected], ["我昨天自己修好了水管", "这几件事里有哪件记得不对吗？"])

    def test_output_dict_never_carries_a_source_span_key(self):
        turn = ConversationTurn("t1", "user", "我买了手机", 1, "conversation_run_1", turn_kind="narrative")
        [projected] = transcript_module.project(self._state((turn,)))
        self.assertEqual(set(projected.to_dict()), {"seq", "speaker", "text", "created_at"})


class StatusMappingTests(unittest.TestCase):
    """Pure R6 status mapping."""

    def test_abandoned_wins_over_a_completed_runtime_status(self):
        self.assertEqual(transcript_module.status_for(abandoned=True, runtime_status="completed"), "abandoned")

    def test_completed_runtime_status_maps_to_completed(self):
        self.assertEqual(transcript_module.status_for(abandoned=False, runtime_status="completed"), "completed")

    def test_every_other_runtime_status_is_active(self):
        for runtime_status in ("awaiting_narrative", "awaiting_final_review", "paused_for_support"):
            self.assertEqual(
                transcript_module.status_for(abandoned=False, runtime_status=runtime_status), "active"
            )


class RunIdsTests(unittest.TestCase):
    def test_new_run_id_matches_the_documented_shape_and_validates(self):
        run_id = new_run_id()
        self.assertRegex(run_id, r"^run_[0-9]{8}_[0-9a-f]{12}$")
        self.assertTrue(is_valid_run_id(run_id))

    def test_new_run_id_is_accepted_by_the_private_store(self):
        from socionics_agent.interview.store import PrivateInterviewStore

        with TemporaryDirectory() as root:
            store = PrivateInterviewStore(root, new_run_id())  # must not raise
            self.assertFalse(store.exists)

    def test_is_valid_run_id_rejects_malformed_values(self):
        for bad in ("", "not-a-run-id", "run_2026927_abc", "run_20260927_" + "a" * 11, "../etc/passwd"):
            self.assertFalse(is_valid_run_id(bad))


class CreateStartTurnFinishHistoryTests(_WebRunsTestCase):
    """AC1."""

    def test_full_offline_flow(self):
        app, client, sender, settings = self._app_and_client(contact="ac1@example.com")

        created = client.post("/api/runs", headers=_CSRF)
        self.assertEqual(created.status_code, 201)
        run_id = created.json()["run_id"]
        self.assertEqual(created.json()["status"], "active")

        opening = client.get(f"/api/runs/{run_id}/transcript").json()
        self.assertEqual(len(opening["turns"]), 1)
        self.assertEqual(opening["turns"][0]["speaker"], "assistant")

        for index, text in enumerate(("你好，第一句", "你好，第二句", "你好，第三句")):
            resp = client.post(
                f"/api/runs/{run_id}/turns",
                json={"text": text, "client_turn_id": f"turn-{index}"},
                headers=_CSRF,
            )
            self.assertEqual(resp.status_code, 202, resp.text)

        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) == 7)
        )
        speakers = [item["speaker"] for item in client.get(f"/api/runs/{run_id}/transcript").json()["turns"]]
        self.assertEqual(
            speakers, ["assistant", "user", "assistant", "user", "assistant", "user", "assistant"]
        )

        finished = client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        self.assertEqual(finished.status_code, 202)
        self.assertTrue(
            _wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["runtime_status"] == "awaiting_final_review")
        )
        self.assertTrue(_wait_until(lambda: not client.get(f"/api/runs/{run_id}").json()["busy"]))
        confirmed = client.post(
            f"/api/runs/{run_id}/turns", json={"text": ":review_confirm", "client_turn_id": "confirm"}, headers=_CSRF,
        )
        self.assertEqual(confirmed.status_code, 202)
        self.assertTrue(
            _wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["status"] == "completed")
        )

        history = client.get("/api/runs").json()["runs"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["run_id"], run_id)
        self.assertEqual(history[0]["status"], "completed")
        self.assertEqual(history[0]["turn_count"], 5)  # 3 turns + finish + review confirm
        self.assertIsNone(history[0]["report"])


class ResumeAfterEvictionTests(_WebRunsTestCase):
    """AC2."""

    def test_transcript_resumes_after_the_sweeper_evicts_the_coordinator(self):
        app, client, sender, settings = self._app_and_client(contact="ac2@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(
            f"/api/runs/{run_id}/turns",
            json={"text": "你好，这是第一条", "client_turn_id": "t1"},
            headers=_CSRF,
        )
        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) == 3)
        )
        before = client.get(f"/api/runs/{run_id}/transcript").json()

        registry = app.state.run_registry
        self.assertIsNotNone(registry.peek(run_id))
        self.assertEqual(registry.sweep(idle_seconds=0), 1)
        self.assertIsNone(registry.peek(run_id))

        after = client.get(f"/api/runs/{run_id}/transcript").json()
        self.assertEqual(after["turns"], before["turns"])

        resp = client.post(
            f"/api/runs/{run_id}/turns",
            json={"text": "你好，这是恢复后的一条", "client_turn_id": "t2"},
            headers=_CSRF,
        )
        self.assertEqual(resp.status_code, 202)
        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) == 5)
        )


class IdempotentTurnsAndBusyTests(_WebRunsTestCase):
    """AC3."""

    def test_duplicate_client_turn_id_is_idempotent(self):
        app, client, sender, settings = self._app_and_client(contact="ac3a@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        first = client.post(
            f"/api/runs/{run_id}/turns", json={"text": "你好第一次", "client_turn_id": "dup-1"}, headers=_CSRF
        )
        self.assertEqual(first.status_code, 202)
        seq = first.json()["seq"]
        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) == 3)
        )

        second = client.post(
            f"/api/runs/{run_id}/turns", json={"text": "你好第一次", "client_turn_id": "dup-1"}, headers=_CSRF
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["seq"], seq)
        self.assertEqual(len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]), 3)

    def test_posting_while_busy_returns_409(self):
        release = threading.Event()
        entered = threading.Event()
        app, client, sender, settings = self._app_and_client(
            contact="ac3b@example.com",
            run_adapters_factory=_blocking_adapters_factory(release, entered),
        )
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        try:
            first = client.post(f"/api/runs/{run_id}/turns", json={"text": "我买了一台新电脑"}, headers=_CSRF)
            self.assertEqual(first.status_code, 202)
            self.assertTrue(entered.wait(timeout=2.0))

            busy = client.post(f"/api/runs/{run_id}/turns", json={"text": "还有一件事"}, headers=_CSRF)
            self.assertEqual(busy.status_code, 409)
            self.assertEqual(busy.json()["error_code"], "turn_in_progress")
        finally:
            release.set()
        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) >= 3)
        )


class LongPollTests(_WebRunsTestCase):
    """AC4."""

    def test_empty_long_poll_returns_within_the_requested_wait(self):
        app, client, sender, settings = self._app_and_client(contact="ac4a@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        last_seq = client.get(f"/api/runs/{run_id}/transcript").json()["last_seq"]

        started = time.monotonic()
        resp = client.get(f"/api/runs/{run_id}/transcript?after={last_seq}&wait=0.3")
        elapsed = time.monotonic() - started

        self.assertEqual(resp.json()["turns"], [])
        self.assertLess(elapsed, 1.5)
        self.assertGreaterEqual(elapsed, 0.2)

    def test_long_poll_returns_as_soon_as_a_turn_lands(self):
        release = threading.Event()
        entered = threading.Event()
        app, client, sender, settings = self._app_and_client(
            contact="ac4b@example.com",
            run_adapters_factory=_blocking_adapters_factory(release, entered),
        )
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        last_seq = client.get(f"/api/runs/{run_id}/transcript").json()["last_seq"]
        client.post(f"/api/runs/{run_id}/turns", json={"text": "我买了一台新电脑"}, headers=_CSRF)
        self.assertTrue(entered.wait(timeout=2.0))

        def _release_soon() -> None:
            time.sleep(0.3)
            release.set()

        threading.Thread(target=_release_soon, daemon=True).start()
        started = time.monotonic()
        resp = client.get(f"/api/runs/{run_id}/transcript?after={last_seq}&wait=5")
        elapsed = time.monotonic() - started

        self.assertGreater(len(resp.json()["turns"]), 0)
        self.assertLess(elapsed, 2.0)


class OwnershipAndConsentTests(_WebRunsTestCase):
    """AC5."""

    def test_non_owner_gets_404_on_every_run_endpoint(self):
        app, owner_client, sender, settings = self._app_and_client(contact="owner@example.com")
        run_id = owner_client.post("/api/runs", headers=_CSRF).json()["run_id"]

        other_client = _consented_client(app, sender, "other@example.com")
        cases = (
            ("get", f"/api/runs/{run_id}", {}),
            ("get", f"/api/runs/{run_id}/transcript", {}),
            ("post", f"/api/runs/{run_id}/turns", {"json": {"text": "hi"}, "headers": _CSRF}),
            ("post", f"/api/runs/{run_id}/finish", {"headers": _CSRF}),
            ("post", f"/api/runs/{run_id}/abandon", {"headers": _CSRF}),
        )
        for method, path, kwargs in cases:
            resp = getattr(other_client, method)(path, **kwargs)
            self.assertEqual(resp.status_code, 404, f"{method} {path}: {resp.text}")
            self.assertEqual(resp.json()["error_code"], "run_not_found")

    def test_unconsented_create_returns_403(self):
        settings = _settings(self.root)
        sender = LogCodeSender()
        app = create_app(settings, code_sender=sender)
        self._apps.append(app)
        client = TestClient(app, raise_server_exceptions=True)
        client.post("/api/auth/code", json={"contact": "noconsent@example.com"}, headers=_CSRF)
        contact, code = sender.sent[-1]
        client.post("/api/auth/verify", json={"contact": contact, "code": code}, headers=_CSRF)

        resp = client.post("/api/runs", headers=_CSRF)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["error_code"], "consent_required")

    def test_second_create_while_one_is_unfinished_returns_the_same_run(self):
        app, client, sender, settings = self._app_and_client(contact="dup@example.com")
        first = client.post("/api/runs", headers=_CSRF)
        second = client.post("/api/runs", headers=_CSRF)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["run_id"], second.json()["run_id"])

        active = client.get("/api/runs/active")
        self.assertEqual(active.status_code, 200)
        self.assertEqual(active.json()["run_id"], first.json()["run_id"])

    def test_no_active_run_returns_204(self):
        app, client, sender, settings = self._app_and_client(contact="none@example.com")
        resp = client.get("/api/runs/active")
        self.assertEqual(resp.status_code, 204)


class PrivacyTests(_WebRunsTestCase):
    """AC6."""

    def test_transcript_and_detail_never_leak_private_fields(self):
        app, client, sender, settings = self._app_and_client(contact="ac6a@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/turns", json={"text": NARRATIVE}, headers=_CSRF)
        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) >= 3)
        )

        transcript_resp = client.get(f"/api/runs/{run_id}/transcript").json()
        transcript_text = json.dumps(transcript_resp, ensure_ascii=False)
        self.assertNotIn("fact_verification", transcript_text)
        self.assertNotIn("source_span", transcript_text)
        self.assertEqual({item["speaker"] for item in transcript_resp["turns"]}, {"user", "assistant"})

        detail_text = json.dumps(client.get(f"/api/runs/{run_id}").json(), ensure_ascii=False)
        self.assertNotIn("evidence_span", detail_text)
        self.assertNotIn("candidate_id", detail_text)

    def test_database_never_contains_transcript_text_or_turn_commands(self):
        app, client, sender, settings = self._app_and_client(contact="ac6b@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/turns", json={"text": NARRATIVE}, headers=_CSRF)
        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) >= 3)
        )
        # ``:finish`` with an active fact enters the final review rather than
        # closing outright (existing runtime semantics, untouched by this
        # child); a plain assent turn closes it, exactly like a real user
        # confirming the recap.
        client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        # ``status`` stays the coarse "active" for both the pre- and
        # post-``:finish`` runtime states, so wait on the precise
        # ``runtime_status`` instead of racing the assent turn below against
        # the still-processing ``:finish`` one.
        self.assertTrue(
            _wait_until(
                lambda: client.get(f"/api/runs/{run_id}").json()["runtime_status"] == "awaiting_final_review"
            )
        )
        client.post(f"/api/runs/{run_id}/turns", json={"text": "对"}, headers=_CSRF)
        self.assertTrue(
            _wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["status"] == "completed")
        )

        blob = _db_blob(settings)
        self.assertNotIn("项目截止日期提前".encode("utf-8"), blob)
        self.assertNotIn(b":finish", blob)


class CompletionHookTests(_WebRunsTestCase):
    """AC7."""

    def test_hook_runs_exactly_once_after_final_report_is_stored_and_survives_a_raising_hook(self):
        app, client, sender, settings = self._app_and_client(contact="ac7@example.com")
        calls: list[str] = []

        def raising_hook(run_id: str) -> None:
            raise RuntimeError("boom")

        def recording_hook(run_id: str) -> None:
            calls.append(run_id)

        app.state.run_registry.register_completion_hook(raising_hook)
        app.state.run_registry.register_completion_hook(recording_hook)

        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        self.assertTrue(_wait_until(lambda: len(calls) == 1))
        self.assertEqual(calls, [run_id])

        conn = web_db.connect(settings.db_path)
        try:
            row = conn.execute(
                "SELECT final_report_json FROM test_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row["final_report_json"])

        # Already completed: a further finish is refused and the hook is not re-fired.
        resp = client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        self.assertEqual(resp.status_code, 409)
        time.sleep(0.1)
        self.assertEqual(len(calls), 1)


class FinishDeduplicationTests(_WebRunsTestCase):
    """A finish that is still queued or running absorbs further clicks."""

    def _finish_rows(self, settings, run_id):
        conn = web_db.connect(settings.db_path)
        try:
            return conn.execute(
                "SELECT seq, finished_at FROM run_turns WHERE run_id = ? AND client_turn_id LIKE 'finish:%' "
                "ORDER BY seq",
                (run_id,),
            ).fetchall()
        finally:
            conn.close()

    def test_second_finish_while_one_is_unfinished_returns_the_same_seq_without_a_new_turn(self):
        app, client, sender, settings = self._app_and_client(contact="finish-dup@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        # Simulate a finish turn that is queued/running: row exists, not finished.
        conn = web_db.connect(settings.db_path)
        try:
            with web_db.transaction(conn):
                conn.execute(
                    "INSERT INTO run_turns (run_id, seq, client_turn_id, received_at) VALUES (?, ?, ?, ?)",
                    (run_id, 99, "finish:pending", "2026-01-01 00:00:00"),
                )
        finally:
            conn.close()
        resp = client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"seq": 99})
        self.assertEqual(len(self._finish_rows(settings, run_id)), 1)

    def test_a_finish_after_the_previous_one_finished_is_a_new_turn(self):
        # ``:finish`` enters the final review and leaves the run active; the
        # second finish that closes the review must not be swallowed.
        app, client, sender, settings = self._app_and_client(contact="finish-again@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/turns", json={"text": NARRATIVE}, headers=_CSRF)
        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) >= 3)
        )
        first = client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        self.assertEqual(first.status_code, 202)
        self.assertTrue(
            _wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["runtime_status"] == "awaiting_final_review")
        )
        self.assertTrue(_wait_until(lambda: not client.get(f"/api/runs/{run_id}").json()["busy"]))
        second = client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        self.assertEqual(second.status_code, 202)
        self.assertNotEqual(second.json()["seq"], first.json()["seq"])
        self.assertEqual(len(self._finish_rows(settings, run_id)), 2)

    def test_transcript_carries_review_items_only_during_the_review(self):
        app, client, sender, settings = self._app_and_client(contact="review-field@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        self.assertIsNone(client.get(f"/api/runs/{run_id}/transcript").json()["review"])
        client.post(f"/api/runs/{run_id}/turns", json={"text": NARRATIVE, "client_turn_id": "n1"}, headers=_CSRF)
        self.assertTrue(
            _wait_until(lambda: len(client.get(f"/api/runs/{run_id}/transcript").json()["turns"]) >= 3)
        )
        client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        self.assertTrue(
            _wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["runtime_status"] == "awaiting_final_review")
        )
        self.assertTrue(_wait_until(lambda: not client.get(f"/api/runs/{run_id}").json()["busy"]))
        review = client.get(f"/api/runs/{run_id}/transcript").json()["review"]
        self.assertTrue(review["items"])
        first = review["items"][0]
        self.assertEqual(set(first), {"item_id", "text", "removed"})
        self.assertFalse(first["removed"])

        client.post(
            f"/api/runs/{run_id}/turns",
            json={"text": f":review_remove {first['item_id']}", "client_turn_id": "rm1"},
            headers=_CSRF,
        )
        self.assertTrue(
            _wait_until(
                lambda: any(
                    item["removed"] for item in (client.get(f"/api/runs/{run_id}/transcript").json()["review"] or {"items": []})["items"]
                )
            )
        )

    def test_non_owner_cannot_read_review(self):
        app, client, sender, settings = self._app_and_client(contact="review-owner@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        other = _consented_client(app, sender, "review-other@example.com")
        self.assertEqual(other.get(f"/api/runs/{run_id}/transcript").status_code, 404)

    def test_transcript_exposes_runtime_status(self):
        app, client, sender, settings = self._app_and_client(contact="rt-status@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        body = client.get(f"/api/runs/{run_id}/transcript").json()
        self.assertEqual(body["status"], "active")
        self.assertIn("runtime_status", body)


class AbandonTests(_WebRunsTestCase):
    def test_abandon_marks_the_run_inactive_but_keeps_the_transcript_readable(self):
        app, client, sender, settings = self._app_and_client(contact="abandon1@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]

        self.assertEqual(client.post(f"/api/runs/{run_id}/abandon", headers=_CSRF).status_code, 204)

        turn_resp = client.post(f"/api/runs/{run_id}/turns", json={"text": "hi"}, headers=_CSRF)
        self.assertEqual(turn_resp.status_code, 409)
        self.assertEqual(turn_resp.json()["error_code"], "run_not_active")

        transcript_resp = client.get(f"/api/runs/{run_id}/transcript")
        self.assertEqual(transcript_resp.status_code, 200)
        self.assertEqual(transcript_resp.json()["status"], "abandoned")

        # Idempotent repeat.
        self.assertEqual(client.post(f"/api/runs/{run_id}/abandon", headers=_CSRF).status_code, 204)

    def test_abandoning_a_completed_run_is_refused(self):
        app, client, sender, settings = self._app_and_client(contact="abandon2@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        self.assertTrue(
            _wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["status"] == "completed")
        )
        resp = client.post(f"/api/runs/{run_id}/abandon", headers=_CSRF)
        self.assertEqual(resp.status_code, 409)


class TurnValidationTests(_WebRunsTestCase):
    def test_blank_text_is_rejected(self):
        app, client, sender, settings = self._app_and_client(contact="validate1@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        resp = client.post(f"/api/runs/{run_id}/turns", json={"text": "   "}, headers=_CSRF)
        self.assertEqual(resp.status_code, 422)

    def test_text_over_the_length_limit_is_rejected(self):
        app, client, sender, settings = self._app_and_client(contact="validate2@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        resp = client.post(f"/api/runs/{run_id}/turns", json={"text": "x" * 4001}, headers=_CSRF)
        self.assertEqual(resp.status_code, 422)

    def test_client_turn_id_must_be_id_safe(self):
        app, client, sender, settings = self._app_and_client(contact="validate3@example.com")
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        resp = client.post(
            f"/api/runs/{run_id}/turns",
            json={"text": "hi", "client_turn_id": "not a valid id!"},
            headers=_CSRF,
        )
        self.assertEqual(resp.status_code, 422)


class FinishedRunsSkipCoordinatorTests(_WebRunsTestCase):
    """Item 3 fix: a completed/abandoned run's detail and transcript read
    the private store directly and never rebuild a coordinator."""

    def test_completed_run_reads_do_not_rebuild_the_coordinator(self):
        build_count = [0]
        app, client, sender, settings = self._app_and_client(
            contact="finished1@example.com",
            run_adapters_factory=_counting_adapters_factory(build_count),
        )
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        client.post(f"/api/runs/{run_id}/finish", headers=_CSRF)
        self.assertTrue(
            _wait_until(lambda: client.get(f"/api/runs/{run_id}").json()["status"] == "completed")
        )
        full_transcript = client.get(f"/api/runs/{run_id}/transcript").json()["turns"]

        registry = app.state.run_registry
        self.assertTrue(_wait_until(lambda: registry.evict(run_id)))
        self.assertIsNone(registry.peek(run_id))
        builds_before = build_count[0]

        detail = client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(detail["status"], "completed")
        self.assertFalse(detail["busy"])
        transcript_resp = client.get(f"/api/runs/{run_id}/transcript").json()
        self.assertEqual(transcript_resp["turns"], full_transcript)
        self.assertEqual(transcript_resp["status"], "completed")

        self.assertEqual(build_count[0], builds_before)
        self.assertIsNone(registry.peek(run_id))

    def test_abandoned_run_reads_do_not_build_a_coordinator(self):
        build_count = [0]
        app, client, sender, settings = self._app_and_client(
            contact="finished2@example.com",
            run_adapters_factory=_counting_adapters_factory(build_count),
        )
        run_id = client.post("/api/runs", headers=_CSRF).json()["run_id"]
        self.assertEqual(client.post(f"/api/runs/{run_id}/abandon", headers=_CSRF).status_code, 204)
        # abandon() already evicts the (create-time-built) handle.
        registry = app.state.run_registry
        self.assertIsNone(registry.peek(run_id))
        builds_before = build_count[0]

        detail = client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(detail["status"], "abandoned")
        self.assertFalse(detail["busy"])
        transcript_resp = client.get(f"/api/runs/{run_id}/transcript").json()
        self.assertEqual(transcript_resp["status"], "abandoned")

        self.assertEqual(build_count[0], builds_before)
        self.assertIsNone(registry.peek(run_id))


class PerRunBuildLockTests(unittest.TestCase):
    """Item 2 fix: ``acquire`` must not hold the registry lock for the
    whole (possibly slow) coordinator build -- only for O(dict) bookkeeping.
    Exercises ``RunRegistry`` directly rather than through HTTP (its own
    docstring: safe to call on its own, e.g. directly from tests)."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._env_saved = {
            name: os.environ.get(name)
            for name in ("SOCIONICS_INTERVIEW_ADAPTER", "SOCIONICS_CHECKPOINT_DIR")
        }
        os.environ["SOCIONICS_INTERVIEW_ADAPTER"] = "fake"
        os.environ["SOCIONICS_CHECKPOINT_DIR"] = str(self.root / "checkpoints")

    def tearDown(self) -> None:
        for name, value in self._env_saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def test_a_slow_first_build_for_one_run_does_not_block_a_different_run(self):
        release = threading.Event()
        entered = threading.Event()
        settings = _settings(self.root)
        app = create_app(
            settings,
            code_sender=LogCodeSender(),
            run_adapters_factory=_once_blocking_adapters_factory(release, entered),
        )
        try:
            run_a, run_b = new_run_id(), new_run_id()
            user_a = _seed_user_and_run(settings, run_id=run_a)
            user_b = _seed_user_and_run(settings, run_id=run_b)
            registry = app.state.run_registry

            results: dict[str, float] = {}

            def _acquire_a() -> None:
                started = time.monotonic()
                registry.acquire(run_a, user_id=user_a)
                results["a_elapsed"] = time.monotonic() - started

            thread_a = threading.Thread(target=_acquire_a)
            thread_a.start()
            try:
                self.assertTrue(entered.wait(timeout=2.0))  # run A's build is now blocked

                started_b = time.monotonic()
                registry.acquire(run_b, user_id=user_b)
                b_elapsed = time.monotonic() - started_b
                # Run B was acquired while run A's build is still blocked:
                # the proof that A's build never held the registry lock.
                self.assertTrue(thread_a.is_alive())
                self.assertIsNotNone(registry.peek(run_b))
                self.assertIsNone(registry.peek(run_a))
            finally:
                release.set()
            thread_a.join(timeout=5.0)
            self.assertFalse(thread_a.is_alive())

            self.assertLess(b_elapsed, 1.0)
            self.assertIn("a_elapsed", results)
            self.assertIsNotNone(registry.peek(run_a))
        finally:
            release.set()
            app.state.run_registry.close_all()


class ShutdownDrainsRunningTurnsAndCancelsQueuedOnesTests(_WebRunsTestCase):
    """Item 4 fix: ``close_all`` must let an already-running turn finish and
    cancel a merely-queued one, closing coordinators only after the
    executor has actually drained."""

    def test_close_all_waits_for_the_running_turn_and_cancels_the_queued_one(self):
        release = threading.Event()
        entered = threading.Event()
        prior_workers = os.environ.get("SOCIONICS_WEB_TURN_WORKERS")
        # Exactly one worker: run B's turn below is then merely *queued*
        # behind run A's, never started, while run A blocks.
        os.environ["SOCIONICS_WEB_TURN_WORKERS"] = "1"
        try:
            app, client_a, sender, settings = self._app_and_client(
                contact="shutdown-a@example.com",
                run_adapters_factory=_blocking_adapters_factory(release, entered),
            )
            client_b = _consented_client(app, sender, "shutdown-b@example.com")

            run_a = client_a.post("/api/runs", headers=_CSRF).json()["run_id"]
            run_b = client_b.post("/api/runs", headers=_CSRF).json()["run_id"]

            first = client_a.post(
                f"/api/runs/{run_a}/turns", json={"text": "我买了一台新电脑"}, headers=_CSRF
            )
            self.assertEqual(first.status_code, 202)
            self.assertTrue(entered.wait(timeout=2.0))

            queued = client_b.post(
                f"/api/runs/{run_b}/turns", json={"text": "还有一件事"}, headers=_CSRF
            )
            self.assertEqual(queued.status_code, 202)
            queued_seq = queued.json()["seq"]

            registry = app.state.run_registry
            shutdown_state: dict[str, float] = {}

            def _shutdown() -> None:
                started = time.monotonic()
                registry.close_all()
                shutdown_state["elapsed"] = time.monotonic() - started

            shutdown_thread = threading.Thread(target=_shutdown)
            shutdown_thread.start()
            time.sleep(0.2)  # close_all is now blocked draining run A's turn
            self.assertTrue(shutdown_thread.is_alive())
            release.set()
            shutdown_thread.join(timeout=5.0)
            self.assertFalse(shutdown_thread.is_alive())

            conn = web_db.connect(settings.db_path)
            try:
                run_a_row = conn.execute(
                    "SELECT finished_at FROM run_turns WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
                    (run_a,),
                ).fetchone()
                run_b_row = conn.execute(
                    "SELECT started_at, finished_at FROM run_turns WHERE run_id = ? AND seq = ?",
                    (run_b, queued_seq),
                ).fetchone()
            finally:
                conn.close()
            self.assertIsNotNone(run_a_row["finished_at"])  # ran to completion
            self.assertIsNone(run_b_row["started_at"])  # cancelled before it ever started
            self.assertIsNone(run_b_row["finished_at"])
        finally:
            release.set()
            if prior_workers is None:
                os.environ.pop("SOCIONICS_WEB_TURN_WORKERS", None)
            else:
                os.environ["SOCIONICS_WEB_TURN_WORKERS"] = prior_workers


class EventLoopIsNotBlockedByLongPollTests(_WebRunsTestCase):
    """Item 1 fix: every route handler and dependency runs on Starlette's
    worker threadpool, never the event loop. Verified against a real
    uvicorn server -- a TestClient's own single-event-loop portal is not a
    faithful enough reproduction of production concurrency for this."""

    def test_health_check_is_not_delayed_by_a_concurrent_long_poll(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", 0))
        except OSError:
            probe.close()
            self.skipTest("cannot bind a local port in this environment")
        port = probe.getsockname()[1]
        probe.close()

        settings = _settings(self.root)
        sender = LogCodeSender()
        app = create_app(settings, code_sender=sender)
        self._apps.append(app)

        server_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        server = uvicorn.Server(server_config)
        server_thread = threading.Thread(target=server.run, daemon=True)
        server_thread.start()
        try:
            if not _wait_until(lambda: server.started, timeout=5.0):
                self.skipTest("uvicorn server did not start in this environment")

            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10.0) as http_client:
                http_client.post(
                    "/api/auth/code", json={"contact": "loop@example.com"}, headers=_CSRF
                )
                contact, code = sender.sent[-1]
                http_client.post(
                    "/api/auth/verify",
                    json={"contact": contact, "code": code, "consent_version": _CONSENT_VERSION},
                    headers=_CSRF,
                )
                run_id = http_client.post("/api/runs", headers=_CSRF).json()["run_id"]
                last_seq = http_client.get(f"/api/runs/{run_id}/transcript").json()["last_seq"]

                poll_result: dict[str, object] = {}

                def _long_poll() -> None:
                    started = time.monotonic()
                    resp = http_client.get(
                        f"/api/runs/{run_id}/transcript",
                        params={"after": last_seq + 1000, "wait": 4},
                    )
                    poll_result["elapsed"] = time.monotonic() - started
                    poll_result["status_code"] = resp.status_code

                poll_thread = threading.Thread(target=_long_poll)
                poll_thread.start()
                time.sleep(0.5)  # let the poll actually start waiting

                started = time.monotonic()
                health = http_client.get("/api/health")
                health_elapsed = time.monotonic() - started

                poll_thread.join(timeout=8.0)
                self.assertFalse(poll_thread.is_alive())

            self.assertEqual(health.status_code, 200)
            self.assertLess(health_elapsed, 1.0)
            self.assertEqual(poll_result.get("status_code"), 200)
            self.assertGreaterEqual(poll_result.get("elapsed", 0.0), 3.5)
        finally:
            server.should_exit = True
            server_thread.join(timeout=5.0)


if __name__ == "__main__":
    unittest.main()
