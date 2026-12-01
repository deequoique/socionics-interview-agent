"""In-process registry of live interview coordinators, keyed by run_id.

See ``.trellis/tasks/09-26-interview-runs-api/prd.md`` R4 and
``design.md`` §2. One instance lives on ``app.state.run_registry``
(``web/app.py``); it is the only thing in this service that keeps an
``InterviewCoordinator`` (and its background judge/observation runner
threads) alive across requests.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import sqlite3
import threading
import time
from typing import Any, Callable

from .. import config, locale
from ..interview.diagnostics import observe
from ..interview.factory import InterviewAdapters, build_interview_adapters
from ..interview.models import ConversationContext
from ..interview.free_coordinator import FreeInterviewCoordinator
from ..interview.store import PrivateInterviewStore, _write_atomic
from ..interview.trace import TurnTrace, append_trace_jsonl, summarize_turn
from . import db, imports, texts
from .errors import WebError
from .security import now_str
from .settings import WebSettings

# Called with a completed run's id once its ``final_report_json`` is already
# stored (R7); a raising hook is logged and never fails the turn that
# triggered it (``_run_completion_hooks``).
RunCompletedHook = Callable[[str], None]

# How long a new turn submission waits for the run lock before answering 409
# ``turn_in_progress``. A finished turn is visible in the transcript (the
# coordinator commits its state) a few milliseconds before the worker's
# bookkeeping clears ``busy`` and releases the lock, so a client that posts
# the instant it sees the reply would otherwise race that window; a
# genuinely long turn (a provider call) still yields 409 after the grace.
_TURN_LOCK_GRACE_SECONDS = 2.0


def _default_adapters_factory() -> InterviewAdapters:
    return build_interview_adapters(config.interview_adapter())


class RunHandle:
    """One cached coordinator plus the bookkeeping the registry needs.

    ``lock`` doubles as the busy indicator (design.md §2): a request thread
    acquires it non-blockingly to admit a new turn and hands ownership to
    the worker, which releases it when the turn is done. ``condition`` is
    notified after every committed turn so a long-polling transcript
    request wakes promptly instead of only on its own timeout.
    """

    __slots__ = ("run_id", "coordinator", "lock", "busy", "last_used", "condition", "trace")

    def __init__(self, run_id: str, coordinator: FreeInterviewCoordinator, trace: TurnTrace) -> None:
        self.run_id = run_id
        self.coordinator = coordinator
        self.lock = threading.Lock()
        self.busy = False
        self.last_used = time.time()
        self.condition = threading.Condition()
        # ``09-26-turn-trace``: one trace per handle, sharing its lifetime;
        # its ``on_plan`` capture is wired into ``coordinator`` at
        # construction time (see ``_build_handle``).
        self.trace = trace


class RunRegistry:
    """Builds, caches, resumes, and evicts ``InterviewCoordinator`` handles.

    Lock order (item 8): ``_registry_lock`` before a per-run build lock
    before ``handle.lock``. In practice this only ever nests two deep:
    ``_registry_lock`` is taken alone for O(dict) bookkeeping (look up a
    cached handle, get-or-create a run's build lock, insert a freshly built
    handle, or read ``busy``/``last_used`` in ``sweep``); a per-run build
    lock is taken alone around ``_build_handle`` (never together with
    ``_registry_lock`` -- see ``acquire``); and ``handle.lock`` is taken
    without ``_registry_lock`` held everywhere except ``evict``'s own
    non-blocking acquire, which is the one place these two nest.
    """

    def __init__(
        self,
        settings: WebSettings,
        *,
        adapters_factory: Callable[[], InterviewAdapters] | None = None,
    ) -> None:
        self._settings = settings
        # Overridable only by tests (e.g. to inject a blocking extractor
        # that forces a deterministic busy window); production always uses
        # the real factory, reading the adapter choice fresh on every build.
        self._adapters_factory = adapters_factory or _default_adapters_factory
        self._handles: dict[str, RunHandle] = {}
        # Guards ``_handles`` and ``_build_locks`` mutation -- but never the
        # (possibly slow) construction inside ``_build_handle`` itself; see
        # ``acquire`` (item 2 fix).
        self._registry_lock = threading.Lock()
        # One lock per run_id that has ever needed building, created lazily
        # and kept for the process's lifetime (a handful of ``threading.Lock``
        # objects across a run's history is negligible, and never removing
        # one means it keeps serializing that run_id's builds forever,
        # including after an eviction/resume cycle, with no risk of two
        # threads ever racing to build the same run_id twice).
        self._build_locks: dict[str, threading.Lock] = {}
        self._executor = ThreadPoolExecutor(
            max_workers=config.web_turn_workers(), thread_name_prefix="soc-run-turn"
        )
        self._completion_hooks: list[RunCompletedHook] = []
        self._sweeper_stop = threading.Event()
        self._sweeper_thread = threading.Thread(
            target=self._sweep_loop, name="soc-run-sweeper", daemon=True
        )
        self._sweeper_thread.start()

    def register_completion_hook(self, hook: RunCompletedHook) -> None:
        self._completion_hooks.append(hook)

    def acquire(self, run_id: str, *, user_id: int) -> RunHandle:
        """Return the cached handle, or build (and, if needed, resume) one.

        Re-validates ownership against ``test_runs`` itself (design.md §2)
        even though every route already goes through the ``owned_run``
        dependency first -- this keeps the registry safe to call on its
        own, e.g. directly from tests.

        Item 2 fix: ``_registry_lock`` is held only for the O(dict) lookup
        below and to get-or-create this run_id's own build lock -- never
        while ``_build_handle`` runs (a real provider call with the openai
        adapter, plus the coordinator's own ``start()``). One run's slow
        first build can therefore never stall a request for a different,
        already-cached run. The per-run build lock still fully serializes
        concurrent first-builds *of the same run*: a second caller blocks
        on it, then re-checks ``_handles`` under ``_registry_lock`` and
        finds the handle the first caller just inserted, instead of
        building a second, redundant coordinator.
        """

        with self._registry_lock:
            handle = self._handles.get(run_id)
            if handle is not None:
                handle.last_used = time.time()
                return handle
            build_lock = self._build_locks.get(run_id)
            if build_lock is None:
                build_lock = threading.Lock()
                self._build_locks[run_id] = build_lock

        with build_lock:
            with self._registry_lock:
                handle = self._handles.get(run_id)
                if handle is not None:
                    handle.last_used = time.time()
                    return handle
            conn = db.connect(self._settings.db_path)
            try:
                row = conn.execute(
                    "SELECT user_id FROM test_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
            finally:
                conn.close()
            if row is None or row["user_id"] != user_id:
                raise WebError("run_not_found", texts.MSG_RUN_NOT_FOUND, status_code=404)
            handle = self._build_handle(run_id)
            with self._registry_lock:
                self._handles[run_id] = handle
            return handle

    def peek(self, run_id: str) -> RunHandle | None:
        """The cached handle if one exists, without building anything."""

        with self._registry_lock:
            return self._handles.get(run_id)

    def _known_background(self, run_id: str) -> dict[str, str]:
        """Start-page profile items (age band, occupation) for this run's owner; empty on any miss."""

        from . import users

        conn = db.connect(self._settings.db_path)
        try:
            row = conn.execute("SELECT user_id FROM test_runs WHERE run_id = ?", (run_id,)).fetchone()
            return users.known_background(conn, row["user_id"]) if row is not None else {}
        finally:
            conn.close()

    def _build_handle(self, run_id: str) -> RunHandle:
        adapters = self._adapters_factory()
        checkpoint_dir = config.checkpoint_dir()
        store = PrivateInterviewStore(checkpoint_dir, run_id)
        trace = TurnTrace(run_id)
        # 09-26-questionnaire-import R7: an import written before this run's
        # first build (fresh or resumed alike -- ``has_import`` is a plain
        # file check) gets the fixed acknowledgement notice; every other run
        # is unaffected (``opening_notice`` defaults to ``None``).
        opening_notice = (
            texts.import_opening_notice() if imports.has_import(checkpoint_dir, run_id) else None
        )
        coordinator = FreeInterviewCoordinator(
            known_background=self._known_background(run_id),
            extractor=adapters.extractor,
            theory_adapter=adapters.theory_adapter,
            judge=adapters.judge,
            observation_extractor=adapters.observation_extractor,
            checkpoint_dir=checkpoint_dir,
            run_id=run_id,
            context=ConversationContext(style=config.interview_style(), opening_notice=opening_notice),
            resume=store.exists,
            on_plan=trace.record_plan,
            on_guardrail=trace.record_guardrail,
            on_route_examples=trace.record_route_examples,
            on_route_kind=trace.record_route_kind,
            on_analyst=trace.record_analyst,
            on_interviewer=trace.record_interviewer,
            guardrail_judge=getattr(adapters, "guardrail_judge", None),
            analyst=adapters.analyst,
            interviewer=adapters.interviewer,
            reviewer=adapters.reviewer,
        )
        before_state = coordinator.state
        # Always requested; a no-op on a resumed session that already has
        # turns (InterviewCoordinator.start's own guard) and the only way a
        # fresh session's opening line survives as a real transcript turn.
        # ``turn_seq=0`` names this pseudo-turn (a coordinator (re)build,
        # never a real client-submitted turn -- those start at seq 1).
        with trace.activate(0, thread_role="turn"):
            result = coordinator.start(persist_opening=True)
        handle = RunHandle(run_id, coordinator, trace)
        _persist_turn_trace(handle, 0, before_state, coordinator.state, result)
        return handle

    def evict(self, run_id: str) -> bool:
        """Close and drop the cached handle; ``False`` if busy or absent."""

        with self._registry_lock:
            handle = self._handles.get(run_id)
            if handle is None:
                return False
            if not handle.lock.acquire(blocking=False):
                return False
            try:
                del self._handles[run_id]
            finally:
                handle.lock.release()
        handle.coordinator.close()
        return True

    def sweep(self, *, idle_seconds: float | None = None) -> int:
        """Evict every non-busy handle idle beyond the threshold; returns the count.

        ``idle_seconds`` overrides ``SOCIONICS_WEB_RUN_IDLE_SECONDS`` --
        tests force ``0`` to evict deterministically without waiting.
        """

        threshold = config.web_run_idle_seconds() if idle_seconds is None else idle_seconds
        now = time.time()
        with self._registry_lock:
            stale_ids = [
                run_id
                for run_id, handle in self._handles.items()
                if not handle.busy and (now - handle.last_used) >= threshold
            ]
        evicted = 0
        for run_id in stale_ids:
            if self.evict(run_id):
                evicted += 1
        return evicted

    def _sweep_loop(self) -> None:
        while not self._sweeper_stop.wait(60.0):
            try:
                self.sweep()
            except Exception as exc:
                observe("runs", f"sweeper_failed:{type(exc).__name__}")

    def close_all(self) -> None:
        """App shutdown: stop the sweeper, drain the executor, then close
        every cached coordinator.

        Item 4 fix: the executor must finish shutting down *before* any
        coordinator is closed. ``wait=True`` blocks until every turn that
        had already started running has finished (so it never calls into a
        coordinator this method is about to close); ``cancel_futures=True``
        drops every turn that was merely queued, never started, without
        waiting for it. The previous ordering -- close coordinators first,
        then ``shutdown(wait=False)`` -- let an in-flight turn keep running
        against an already-closed coordinator.
        """

        self._sweeper_stop.set()
        self._executor.shutdown(wait=True, cancel_futures=True)
        with self._registry_lock:
            handles = list(self._handles.values())
            self._handles.clear()
        for handle in handles:
            try:
                handle.coordinator.close()
            except Exception as exc:
                observe("runs", f"close_failed:{type(exc).__name__}")

    def begin_turn(
        self,
        conn: sqlite3.Connection,
        handle: RunHandle,
        run_id: str,
        *,
        text: str,
        client_turn_id: str | None,
        answer_kind: str = "free",
    ) -> tuple[int, bool]:
        """Record one submitted turn and queue it for processing.

        Returns ``(seq, is_new)``. A duplicate ``client_turn_id`` (R3) short
        circuits before ever touching ``handle.lock``: it returns the
        original ``seq`` with ``is_new=False`` regardless of whether that
        original turn is still processing. A genuinely new submission while
        busy raises ``WebError(turn_in_progress, 409)`` instead.
        """

        if client_turn_id is not None:
            existing = conn.execute(
                "SELECT seq FROM run_turns WHERE run_id = ? AND client_turn_id = ?",
                (run_id, client_turn_id),
            ).fetchone()
            if existing is not None:
                return existing["seq"], False
        if not handle.lock.acquire(timeout=_TURN_LOCK_GRACE_SECONDS):
            raise WebError("turn_in_progress", texts.MSG_TURN_IN_PROGRESS, status_code=409)
        try:
            handle.busy = True
            handle.last_used = time.time()
            with db.transaction(conn):
                next_seq = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM run_turns WHERE run_id = ?",
                    (run_id,),
                ).fetchone()["next_seq"]
                conn.execute(
                    "INSERT INTO run_turns (run_id, seq, client_turn_id, received_at) VALUES (?, ?, ?, ?)",
                    (run_id, next_seq, client_turn_id, now_str()),
                )
            # Submitting is inside this same ``try`` (item 8 fix): a
            # rejection here (e.g. the executor is mid-shutdown) must clear
            # ``busy`` and release the lock exactly like a failed insert
            # does, or the run would look permanently busy forever.
            self._executor.submit(locale.bound(self._process_turn), handle, run_id, next_seq, text, answer_kind)
        except Exception:
            handle.busy = False
            handle.lock.release()
            raise
        return next_seq, True

    def _process_turn(
        self, handle: RunHandle, run_id: str, seq: int, text: str, answer_kind: str = "free",
    ) -> None:
        """Runs on the executor: one turn, its own DB connection (R8/R7).

        The outer ``try/except/finally`` guarantees ``busy``/the lock/the
        condition are always cleared and notified, no matter what fails --
        a stuck ``busy`` flag would strand the run forever.
        """

        newly_completed = False
        try:
            conn = db.connect(self._settings.db_path)
            try:
                started = now_str()
                conn.execute(
                    "UPDATE run_turns SET started_at = ? WHERE run_id = ? AND seq = ?",
                    (started, run_id, seq),
                )
                before_state = handle.coordinator.state
                error_code: str | None = None
                result: Any = None
                with handle.trace.activate(seq, thread_role="turn"):
                    try:
                        result = (
                            handle.coordinator.handle_user_input(text, answer_kind="choice")
                            if answer_kind == "choice" else handle.coordinator.handle_user_input(text)
                        )
                        error_code = result.error_code
                    except Exception as exc:  # coordinator defensiveness backstop only
                        error_code = "turn_processing_failed"
                        observe("runs", f"turn_processing_failed:{type(exc).__name__}")
                after_state = handle.coordinator.state
                _persist_turn_trace(handle, seq, before_state, after_state, result)
                finished = now_str()
                sequence = after_state.sequence
                runtime_completed = after_state.status == "completed"
                with db.transaction(conn):
                    conn.execute(
                        "UPDATE run_turns SET finished_at = ?, error_code = ? WHERE run_id = ? AND seq = ?",
                        (finished, error_code, run_id, seq),
                    )
                    if runtime_completed:
                        final_report_json = json.dumps(
                            handle.coordinator.safe_summary().get("final_report"),
                            ensure_ascii=False,
                        )
                        cursor = conn.execute(
                            "UPDATE test_runs SET last_seq = ?, status = 'completed', updated_at = ?, "
                            "finished_at = ?, final_report_json = ? "
                            "WHERE run_id = ? AND status != 'completed'",
                            (sequence, finished, finished, final_report_json, run_id),
                        )
                        newly_completed = cursor.rowcount == 1
                    else:
                        conn.execute(
                            "UPDATE test_runs SET last_seq = ?, updated_at = ? WHERE run_id = ?",
                            (sequence, finished, run_id),
                        )
            finally:
                conn.close()
        except Exception as exc:
            observe("runs", f"turn_bookkeeping_failed:{type(exc).__name__}")
        finally:
            handle.busy = False
            handle.last_used = time.time()
            handle.lock.release()
            with handle.condition:
                handle.condition.notify_all()
        if newly_completed:
            self._run_completion_hooks(run_id)

    def _run_completion_hooks(self, run_id: str) -> None:
        for hook in self._completion_hooks:
            try:
                hook(run_id)
            except Exception as exc:
                observe("runs", f"hook_failed:{type(exc).__name__}")

    def schedule_background(self, fn: Callable[[], None]) -> None:
        """Submit a plain background job to the same worker pool real turns use.

        Used by the questionnaire-import extraction job
        (``09-26-questionnaire-import``): it needs a worker thread plus this
        registry's shutdown-draining behaviour, but is not a "turn" -- no
        ``run_turns`` row, no ``busy`` flag, no completion hook. Dropped
        (never started) if submitted after ``close_all`` began shutting the
        executor down, exactly like a queued turn would be.
        """

        self._executor.submit(locale.bound(self._run_background_job), fn)

    @staticmethod
    def _run_background_job(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as exc:
            # Belt and suspenders: every known caller of ``schedule_background``
            # already wraps its own body in a try/except that never raises,
            # but nothing else ever reads this future's result, so an
            # unexpected escape here would otherwise vanish silently.
            observe("runs", f"background_job_failed:{type(exc).__name__}")


def _persist_turn_trace(
    handle: RunHandle, seq: int, before_state: Any, after_state: Any, result: Any,
) -> None:
    """Persist one turn's timings and runtime internals (R5); never raises.

    ``trace.jsonl`` gets every drained record -- this turn's own plus any
    late-arriving one (a judge/observation call submitted by an *earlier*
    turn that only finished mid-way through this one) -- in arrival order,
    each tagged with its own true ``turn_seq``. This turn's own
    ``thinking/<seq>.json`` file, however, holds only the records whose
    ``turn_seq == seq``: a late record belongs to the turn that submitted
    it, not to whichever turn happened to be running in the foreground when
    the background job actually completed, so it is never written into this
    file. The API (``web/trace_api.py``) recomputes each turn's *summary* at
    read time by combining a turn's own file records with every
    ``trace.jsonl`` record sharing its ``turn_seq``, so a late arrival still
    counts there even though it was never (and will never be) written back
    into that earlier turn's own file.

    A capture or persistence failure is logged and swallowed -- a trace must
    never be the reason a turn fails (PRD constraint).
    """

    try:
        internals = handle.trace.snapshot(before_state, after_state, result)
        records = handle.trace.drain()
        directory = handle.coordinator.store.directory
        thinking_dir = directory / "thinking"
        thinking_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(thinking_dir, 0o700)
        append_trace_jsonl(directory / "trace.jsonl", [record.to_dict() for record in records])
        own_records = [record for record in records if record.turn_seq == seq]
        payload = {
            "seq": seq,
            "sequence_before": before_state.sequence,
            "sequence_after": after_state.sequence,
            "timings": [record.to_dict() for record in own_records],
            "internals": internals,
            "summary": summarize_turn(own_records),
        }
        _write_atomic(
            thinking_dir / f"{seq}.json",
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        )
    except Exception:
        observe("trace", "failed")


__all__ = ["RunCompletedHook", "RunHandle", "RunRegistry"]
