"""Background report generation: sampling, retries, DB status (``09-26-
report-generation`` PRD R8).

Pipeline (design.md SS1)::

    RunCompletedHook(run_id)
      -> reports.status = pending
      -> ReportRunner worker:
          load InterviewState from the private store (read only)
          load import.json (if any)
          document = merge(from_import(...), from_interview_state(...))
          context  = render_panel(document, label_policy="mask", ...)
          samples  = [typer.infer(request) for _ in range(N)]   # measured("report_sample")
          verdict, candidates = sampling.decide(samples, min_share)
          reasons  = reasons.select(samples, verdict, context.text, context.manifest)
          report   = builder.build(...) -> report.json (atomic, 0600)
          reports.status = ready

A single-worker ``ThreadPoolExecutor`` mirrors ``interview.judge.
JudgeRunner``'s shape; ``on_run_completed`` (the ``RunCompletedHook`` target
registered on the run registry) only ever inserts a ``pending`` row and
enqueues -- it never itself calls the typer, so it can never block the
turn-processing thread that fires it.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING, Any

from .. import config, locale
from ..context.build_interview import from_interview_state
from ..context.build_questionnaire import from_import, load_question_bank
from ..context.document import SubjectDocument, merge
from ..context.render import RenderedContext, render_panel
from ..interview.diagnostics import measured, observe
from ..interview.store import PrivateInterviewStore
from ..interview.trace import TurnTrace, append_trace_jsonl
from ..probe_bank import load_probe_bank
from ..theory_metadata import load_theory_metadata
from . import builder, document_typer, reasons, sampling
from .panel import store as panel_store
from .panel.client import PanelistClient
from .panel.protocol import Moderator
from .panel.slots import panel_slots
from .panel.verdict import decide_panel
from .scribe import LiveScribe, build_scribe_input
from .scribe import result as scribe_result

if TYPE_CHECKING:
    from ..web.settings import WebSettings


def _web_db():
    """``socionics_agent.web.db``, imported lazily.

    ``web/app.py`` imports this module to wire the runner, so a module-level
    ``from ..web import db`` here would make ``import socionics_agent.report.
    runner`` fail with a circular import whenever the report package happens
    to be imported before ``socionics_agent.web`` (live finding during the
    check pass). Importing inside the function breaks the cycle without
    changing behaviour.
    """

    from ..web import db as web_db

    return web_db


def _now_str() -> str:
    from ..web.security import now_str

    return now_str()

__all__ = ["ReportRunner"]

# PRD design.md: "at most 3 attempts with backoff"; ``_BACKOFF_SECONDS[i]``
# is the pause after attempt ``i + 1`` fails (so 2 pauses across 3 attempts).
# Module-level (rather than a ``create_app`` keyword) so a test can shrink it
# with a plain attribute assignment (``runner._BACKOFF_SECONDS = (0.0, 0.0)``)
# before building the app, without widening the public seam surface of
# ``create_app`` beyond the ``document_typer`` seam the task actually calls
# for.
_MAX_ATTEMPTS = 3
_BACKOFF_SECONDS: tuple[float, float] = (1.0, 3.0)


@dataclass(frozen=True)
class _PanelSample:
    """Sample-like provenance entry for a round-0 panelist."""

    index: int
    top3: tuple[tuple[str, float], ...]
    elapsed_ms: float
    valid: bool = True


class _InsufficientValidSamplesError(Exception):
    """Raised internally when too few samples validated (PRD R3).

    Never escapes :class:`ReportRunner`: caught by the same attempt loop
    that catches every other per-attempt failure, and only changes what
    ``error_code`` lands in the ``reports`` row.
    """

    error_code = "insufficient_valid_samples"

    def __init__(self, valid_count: int, total: int) -> None:
        super().__init__(f"only {valid_count}/{total} document-typer samples were valid")
        self.valid_count = valid_count
        self.total = total


def _required_valid_samples(samples_total: int) -> int:
    """Minimum valid sample count for a report to generate at all (PRD R3).

    "the run fails only when fewer than ``ceil(N/2)`` samples are valid" --
    so a report attempt succeeds only when at least that many samples
    validated. ``(samples_total + 1) // 2`` is ``ceil(N/2)`` without
    floating-point rounding (N=5 -> 3, N=2 -> 1, N=1 -> 1); ``samples_total``
    is always >= 1 (``config.report_samples()`` validates 1-15), so this is
    never zero.
    """

    return (samples_total + 1) // 2


class ReportRunner:
    """Owns the single background worker that turns a completed run into a
    report card, and the ``reports`` table's status bookkeeping."""

    def __init__(
        self,
        settings: WebSettings,
        *,
        document_typer: Any | None = None,
        panelists: list[Any] | None = None,
        scribe: Any | None = None,
        backoff_seconds: tuple[float, float] | None = None,
    ) -> None:
        self._settings = settings
        # Overridable only by tests (mirrors ``code_sender``/``run_adapters_
        # factory`` on ``create_app``); production always leaves this unset
        # so a real ``ProviderDocumentTyper`` is built fresh on first use.
        self._document_typer = document_typer
        # Panel precedence: injected panelists -> used; else an injected
        # document_typer disables the panel (existing tests, never real keys);
        # else panelists come from the configured slots at attempt time.
        self._panelists = panelists
        self._panel_enabled = panelists is not None or document_typer is None
        # Scribe precedence: injected scribe -> used (``False`` disables);
        # otherwise an injected document_typer or panelists disable it (tests
        # never reach real keys); else a LiveScribe built from the env.
        if scribe is None and (document_typer is not None or panelists is not None):
            scribe = False
        self._scribe = LiveScribe() if scribe is None else scribe
        self._backoff = backoff_seconds if backoff_seconds is not None else _BACKOFF_SECONDS
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="soc-report")
        # Coarse progress for the loading page (``document`` -> ``panel`` ->
        # ``scribe`` -> ``done``). In memory only: a restart simply reports
        # no stage until the resumed generation sets one again.
        self._stages: dict[str, str] = {}
        self._stage_lock = threading.Lock()

    def current_stage(self, run_id: str) -> str | None:
        """The coarse stage (document, panel, scribe, done) a run is in, or ``None`` if unknown; in-memory only, used by the loading page."""
        with self._stage_lock:
            return self._stages.get(run_id)

    def _set_stage(self, run_id: str, stage: str) -> None:
        with self._stage_lock:
            self._stages[run_id] = stage

    # -- wiring ---------------------------------------------------------

    def on_run_completed(self, run_id: str) -> None:
        """``RunCompletedHook`` target (``run_registry.RunCompletedHook``).

        A no-op when ``SOCIONICS_REPORT_ENABLED=0`` (R8). ``ON CONFLICT ...
        DO NOTHING`` guards a run_id that somehow already has a row (a run
        only ever completes once, so this is belt and suspenders, not a
        path exercised in practice).
        """

        if not config.report_enabled():
            return
        conn = _web_db().connect(self._settings.db_path)
        try:
            with _web_db().transaction(conn):
                moment = _now_str()
                conn.execute(
                    "INSERT INTO reports (run_id, status, attempts, created_at, updated_at, language) "
                    "VALUES (?, 'pending', 0, ?, ?, ?) ON CONFLICT(run_id) DO NOTHING",
                    (run_id, moment, moment, locale.language()),
                )
        finally:
            conn.close()
        self._executor.submit(self._generate, run_id)

    def resume_pending(self) -> None:
        """App startup (AC5): re-enqueue every row a previous process left
        ``pending``/``running`` so a crash (or a plain restart) mid-generation
        never strands a report."""

        if not config.report_enabled():
            return
        conn = _web_db().connect(self._settings.db_path)
        try:
            rows = conn.execute(
                "SELECT run_id FROM reports WHERE status IN ('pending', 'running')"
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            self._executor.submit(self._generate, row["run_id"])

    def close(self) -> None:
        """Wait for the running generation to finish, drop queued ones and stop the worker."""
        self._executor.shutdown(wait=True, cancel_futures=True)

    # -- generation -------------------------------------------------------

    def _stored_language(self, run_id: str) -> str:
        """Language recorded when the report was enqueued; NULL (a row from
        before the column existed) means Chinese. Retries and restart resumes
        reuse it, so a later request's language never overwrites it."""

        conn = _web_db().connect(self._settings.db_path)
        try:
            row = conn.execute("SELECT language FROM reports WHERE run_id = ?", (run_id,)).fetchone()
        finally:
            conn.close()
        stored = row["language"] if row is not None else None
        return stored if stored in locale.LANGUAGES else "zh"

    def _generate(self, run_id: str) -> None:
        try:
            with locale.use(self._stored_language(run_id)):
                self._generate_unsafe(run_id)
        except Exception as exc:
            # Belt and suspenders: every step below already turns its own
            # failure into a ``reports`` status update; this only guards
            # against something outside that (e.g. the database itself
            # briefly unreachable) escaping this background thread silently.
            observe("report", f"generate_crashed:{type(exc).__name__}")

    def _generate_unsafe(self, run_id: str) -> None:
        attempts = self._current_attempts(run_id)
        self._set_status(run_id, status="running", attempts=attempts)

        samples_total = config.report_samples()
        min_share = config.report_min_share()
        required_valid = _required_valid_samples(samples_total)

        last_error_code = "report_generation_failed"
        while attempts < _MAX_ATTEMPTS:
            attempts += 1
            try:
                report, valid_count, total = self._attempt(run_id, samples_total, required_valid, min_share)
            except Exception as exc:
                last_error_code = getattr(exc, "error_code", None) or type(exc).__name__
                observe("report", f"attempt_failed:{last_error_code}")
                self._set_status(run_id, status="running", attempts=attempts, error_code=last_error_code)
                if attempts < _MAX_ATTEMPTS:
                    time.sleep(self._backoff[attempts - 1])
                continue
            self._store_ready(
                run_id, report, attempts=attempts, samples_valid=valid_count, samples_total=total,
            )
            self._set_stage(run_id, "done")
            return
        self._store_failed(run_id, attempts=attempts, error_code=last_error_code)

    def _attempt(
        self, run_id: str, samples_total: int, required_valid: int, min_share: float,
    ) -> tuple[builder.ReportCard, int, int]:
        """One generation attempt; returns ``(card, samples_valid, samples_total)``.

        On the panel path ``samples_*`` count the round-0 panelists (valid /
        seated), not typer samples; the DB columns are reused as-is.
        """

        self._set_stage(run_id, "document")
        document, rendered, runtime_final_report = self._build_document(run_id)
        self._set_stage(run_id, "panel")
        panel_block = None
        if self._panel_enabled:
            panelists = self._resolve_panelists()
            fallback_reason = "fewer_than_two_panelists_configured"
            outcome = None
            if len(panelists) >= 2:
                outcome = self._run_panel(run_id, panelists, document, rendered.text)
                fallback_reason = outcome.fallback_reason
            if fallback_reason is None:
                return self._finish_panel(run_id, outcome, document, rendered, runtime_final_report)
            panel_block = panel_store.card_summary(outcome, None, fallback_reason=fallback_reason)
            if outcome is not None:
                panel_store.store(self._run_directory(run_id), panel_store.payload(outcome, None))
        typer = self._resolve_typer()
        request = document_typer.build_request(rendered.text)

        samples: list[document_typer.Sample] = []
        trace = TurnTrace(run_id)
        with trace.activate(None, thread_role="report"):
            for index in range(samples_total):
                samples.append(self._run_one_sample(typer, request, index))
        self._persist_trace(run_id, trace)

        valid_count = sum(1 for sample in samples if sample.valid)
        if valid_count < required_valid:
            raise _InsufficientValidSamplesError(valid_count, samples_total)

        verdict, candidates = sampling.decide(samples, min_share)
        selected_reasons = reasons.select(samples, verdict, rendered.text, rendered.manifest)
        report = builder.build(
            run_id=run_id,
            verdict=verdict,
            candidates=candidates,
            reasons=selected_reasons,
            samples=samples,
            document_digest=document.document_digest(),
            context_digest=rendered.context_digest,
            model=getattr(typer, "model_version", getattr(typer, "model", "unknown")),
            contract=document_typer.DOCUMENT_TYPER_CONTRACT_VERSION,
            runtime_final_report=runtime_final_report,
            panel=panel_block,
            scribe=self._run_scribe(run_id, build_scribe_input(verdict, selected_reasons)),
        )
        builder.store(self._run_directory(run_id), report)
        return report, valid_count, samples_total

    def _run_panel(self, run_id: str, panelists: list[Any], document: SubjectDocument, text: str):
        trace = TurnTrace(run_id)
        with trace.activate(None, thread_role="report"):
            outcome = Moderator(run_id, panelists, document=document, document_text=text).run()
        self._persist_trace(run_id, trace)
        return outcome

    def _finish_panel(self, run_id, outcome, document, rendered, runtime_final_report):
        panel_verdict = decide_panel(outcome.final, document, rendered.text, rendered.manifest)
        scribe_input = build_scribe_input(
            panel_verdict.verdict, panel_verdict.reasons, agreement=panel_verdict.agreement,
            minority=panel_verdict.minority, changes=outcome.changes, final=outcome.final,
        )
        samples = [
            _PanelSample(index=index, top3=tuple((i["type"], i["probability"]) for i in turn.output["top3"]),
                         elapsed_ms=turn.elapsed_ms)
            for index, turn in enumerate(t for t in outcome.rounds[0] if t.status == "valid")
        ]
        models = ",".join(f"{label}={info['vendor']}:{info['model']}" for label, info in sorted(outcome.labels.items()))
        report = builder.build(
            run_id=run_id,
            verdict=panel_verdict.verdict,
            candidates=panel_verdict.candidates,
            reasons=panel_verdict.reasons,
            samples=samples,
            document_digest=document.document_digest(),
            context_digest=rendered.context_digest,
            model=f"panel[{models}]",
            contract="panel.v1",
            runtime_final_report=runtime_final_report,
            panel=panel_store.card_summary(outcome, panel_verdict),
            scribe=self._run_scribe(run_id, scribe_input),
        )
        directory = self._run_directory(run_id)
        panel_store.store(directory, panel_store.payload(outcome, panel_verdict))
        builder.store(directory, report)
        return report, len(samples), len(outcome.rounds[0])

    def _run_scribe(self, run_id: str, scribe_input: dict[str, Any]) -> dict[str, Any] | None:
        """Theory basis and discussion summary; never fails the report.

        Returns the card's ``scribe`` block (``None`` when the scribe is
        disabled) and writes ``scribe.json`` for every attempted run.
        """

        if self._scribe is False:
            return None
        self._set_stage(run_id, "scribe")
        if scribe_input["verdict"]["type"] is None or not scribe_input["reasons"]:
            result = scribe_result.ScribeResult(status=scribe_result.STATUS_SKIPPED, reason="no_grounded_verdict")
        else:
            trace = TurnTrace(run_id)
            try:
                with trace.activate(None, thread_role="report"):
                    with measured("scribe"):
                        result = self._scribe.run(scribe_input)
            except Exception as exc:
                result = scribe_result.ScribeResult(
                    status=scribe_result.STATUS_FAILED, reason=f"scribe_error:{type(exc).__name__}"
                )
            self._persist_trace(run_id, trace)
        observe("report", f"scribe:{result.status}")
        try:
            scribe_result.store(self._run_directory(run_id), result)
        except Exception:
            observe("report", "scribe_persist_failed")
        return result.card_block()

    @staticmethod
    def _run_one_sample(typer: Any, request: dict[str, Any], index: int) -> document_typer.Sample:
        started = time.perf_counter()
        result = None
        error_code: str | None = None
        try:
            with measured("report_sample"):
                raw = typer.infer(request)
                result = document_typer.parse_document_typing(raw)
        except Exception as exc:
            error_code = type(exc).__name__
        elapsed_ms = (time.perf_counter() - started) * 1000
        if result is None:
            return document_typer.Sample(index=index, valid=False, error_code=error_code, elapsed_ms=elapsed_ms)
        return document_typer.Sample(
            index=index,
            valid=True,
            top3=result.top3,
            reasons=result.reasons,
            notes_zh=result.notes_zh,
            elapsed_ms=elapsed_ms,
        )

    def _persist_trace(self, run_id: str, trace: TurnTrace) -> None:
        try:
            records = trace.drain()
            append_trace_jsonl(
                self._run_directory(run_id) / "trace.jsonl", [record.to_dict() for record in records],
            )
        except Exception:
            observe("report", "trace_persist_failed")

    def _resolve_panelists(self) -> list[Any]:
        if self._panelists is not None:
            return list(self._panelists)
        return [PanelistClient(slot) for slot in panel_slots()]

    def _resolve_typer(self) -> Any:
        if self._document_typer is not None:
            return self._document_typer
        return document_typer.ProviderDocumentTyper.from_env()

    def _run_directory(self, run_id: str) -> Path:
        return PrivateInterviewStore(config.checkpoint_dir(), run_id).directory

    def _build_document(self, run_id: str) -> tuple[SubjectDocument, RenderedContext, Any]:
        """Read-only assembly of this run's document view (design.md SS1).

        Loads the interview state straight from the private store (like
        ``web/runs.py``'s ``_load_finished_state``) -- never through the run
        registry, so generating a report never builds a live coordinator
        (and never needs one: the run is already ``completed``).
        """

        metadata = load_theory_metadata()
        bank = load_question_bank()
        probe_bank = load_probe_bank()

        store = PrivateInterviewStore(config.checkpoint_dir(), run_id)
        state = store.load()

        documents = []
        import_path = store.directory / "import.json"
        if import_path.exists():
            payload = json.loads(import_path.read_text(encoding="utf-8"))
            documents.append(from_import(payload, metadata=metadata, bank=bank))
        documents.append(from_interview_state(state, probe_bank=probe_bank))

        document = merge(documents)
        rendered = render_panel(document, budget_chars=config.context_budget_chars())
        runtime_final_report = state.to_safe_dict().get("final_report")
        return document, rendered, runtime_final_report

    # -- reports table ----------------------------------------------------

    def _current_attempts(self, run_id: str) -> int:
        conn = _web_db().connect(self._settings.db_path)
        try:
            row = conn.execute("SELECT attempts FROM reports WHERE run_id = ?", (run_id,)).fetchone()
        finally:
            conn.close()
        return row["attempts"] if row is not None else 0

    def _set_status(
        self, run_id: str, *, status: str, attempts: int, error_code: str | None = None,
    ) -> None:
        conn = _web_db().connect(self._settings.db_path)
        try:
            with _web_db().transaction(conn):
                conn.execute(
                    "UPDATE reports SET status = ?, attempts = ?, error_code = ?, updated_at = ? WHERE run_id = ?",
                    (status, attempts, error_code, _now_str(), run_id),
                )
        finally:
            conn.close()

    def _store_ready(
        self,
        run_id: str,
        report: builder.ReportCard,
        *,
        attempts: int,
        samples_valid: int,
        samples_total: int,
    ) -> None:
        conn = _web_db().connect(self._settings.db_path)
        try:
            with _web_db().transaction(conn):
                conn.execute(
                    """
                    UPDATE reports
                    SET status = 'ready', attempts = ?, type_code = ?, verdict_kind = ?, share = ?,
                        samples_valid = ?, samples_total = ?, document_digest = ?, model = ?,
                        error_code = NULL, updated_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        attempts,
                        report.verdict.type_code,
                        report.verdict.kind,
                        report.verdict.share,
                        samples_valid,
                        samples_total,
                        report.document_digest,
                        report.model,
                        _now_str(),
                        run_id,
                    ),
                )
        finally:
            conn.close()

    def _store_failed(self, run_id: str, *, attempts: int, error_code: str) -> None:
        conn = _web_db().connect(self._settings.db_path)
        try:
            with _web_db().transaction(conn):
                conn.execute(
                    "UPDATE reports SET status = 'failed', attempts = ?, error_code = ?, updated_at = ? "
                    "WHERE run_id = ?",
                    (attempts, error_code, _now_str(), run_id),
                )
        finally:
            conn.close()
