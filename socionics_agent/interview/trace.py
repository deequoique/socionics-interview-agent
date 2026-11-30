"""Per-turn timing and runtime-internals capture for the interview thinking panel.

Passive, additive instrumentation (PRD ``09-26-turn-trace``): this module
never changes interview behaviour. ``diagnostics.observe``/``measured``
already emit every per-stage timing the pipeline produces; this module adds
a :class:`logging.Handler` that, while a :class:`TurnTrace` is active for
the current logical "turn" (tracked through a ``contextvars.ContextVar`` so
attribution survives a hop onto a background thread), appends a
content-free :class:`TraceRecord` for every measurement. The CLI's own
stderr handler (``cli._enable_diagnostics_logging``) is untouched: multiple
handlers on the same logger simply both see the same records independently.

Deliberately free of any runtime import of ``.models``/``.judge``/
``.observation_extractor``/``.orchestrator`` (only ``TYPE_CHECKING`` hints):
those modules import *this* one (see ``background_context``), so importing
any of them back here would be circular. Every value this module reads off
an ``InterviewState``/``InterviewResult``/``GateResult``/``ProbeItem`` is
accessed by plain attribute (duck typing), never by ``isinstance``.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import contextmanager
import contextvars
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .models import InterviewResult, InterviewState

DIAGNOSTICS_LOGGER_NAME = "socionics_agent.interview.diagnostics"

# Stages that wrap an actual provider/network call (PRD R7's "provider_calls"
# count). Everything else in the pipeline's stage vocabulary is local,
# deterministic bookkeeping (gate evaluation, probe selection, store commit,
# shadow-posterior recompute, submit/poll scheduling, turn_total, ...).
PROVIDER_CALL_STAGES = frozenset({
    "routing",
    "response",
    "expression",
    "extraction",
    "reflection_extraction",
    "inference",
    "judge_infer",
    "observation_infer",
    "analyst_infer",
    "review_generation",
})

# The exact, content-free key set every persisted trace record carries (PRD
# AC4/R5): stage/reason codes and numbers only, never turn or evidence text.
TRACE_RECORD_KEYS = frozenset({
    "stage", "reason", "attempts", "elapsed_ms", "at", "background", "thread_role", "turn_seq",
})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True, slots=True)
class TraceRecord:
    """One content-free ``diagnostics.observe`` measurement, attributed to a turn.

    A plain ``observe(...)`` call (no surrounding ``measured(...)``) carries
    no real duration; it is still kept, with ``elapsed_ms=0`` (R1).
    """

    stage: str
    reason: str
    attempts: int
    elapsed_ms: float
    at: str
    background: bool
    thread_role: str
    turn_seq: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "reason": self.reason,
            "attempts": self.attempts,
            "elapsed_ms": self.elapsed_ms,
            "at": self.at,
            "background": self.background,
            "thread_role": self.thread_role,
            "turn_seq": self.turn_seq,
        }


@dataclass(frozen=True, slots=True)
class _ActiveContext:
    trace: "TurnTrace"
    turn_seq: int | None
    thread_role: str
    background: bool


_active: contextvars.ContextVar[_ActiveContext | None] = contextvars.ContextVar(
    "socionics_turn_trace_active", default=None
)


class TurnTrace:
    """One instance per interview run; accumulates records until drained.

    ``activate`` is entered on the foreground "turn" thread for the
    duration of one ``start``/``handle_user_input``/``submit_narrative``
    call. ``record_plan`` (the ``on_plan`` callback target) and every
    ``TraceHandler.emit`` append are guarded by the same lock, since a
    background judge/observation worker can append concurrently with the
    next turn's own foreground work.
    """

    def __init__(self, run_id: str) -> None:
        ensure_trace_handler_installed()
        self.run_id = run_id
        self.records: list[TraceRecord] = []
        self._lock = threading.Lock()
        self._last_gate_result: Any | None = None
        self._last_probe: Any | None = None
        self._plan_recorded = False
        self._last_guardrail: dict[str, Any] | None = None
        self._last_route_examples: list[str] | None = None
        self._last_route_kind: str | None = None
        self._last_analyst: dict[str, Any] | None = None
        self._last_interviewer: dict[str, Any] | None = None

    def _append(self, record: TraceRecord) -> None:
        with self._lock:
            self.records.append(record)

    @contextmanager
    def activate(self, turn_seq: int | None, *, thread_role: str = "turn"):
        """Mark this trace active for the current context (a turn, or a resubmitted job).

        Resets the planner-decision capture only for a foreground ``"turn"``
        activation, so ``record_plan`` reflects only *this* turn's own
        ``_plan_and_render`` call (or stays absent when that turn never
        planned at all, e.g. a pure conversational reply).
        """

        if thread_role == "turn":
            with self._lock:
                self._last_gate_result = None
                self._last_probe = None
                self._plan_recorded = False
                self._last_guardrail = None
                self._last_route_examples = None
                self._last_route_kind = None
                self._last_analyst = None
                self._last_interviewer = None
        token = _active.set(_ActiveContext(self, turn_seq, thread_role, thread_role != "turn"))
        try:
            yield
        finally:
            _active.reset(token)

    def record_plan(self, gate_result: Any, probe: Any | None) -> None:
        """``on_plan`` target (``InterviewCoordinator``): capture the latest planner decision."""

        with self._lock:
            self._last_gate_result = gate_result
            self._last_probe = probe
            self._plan_recorded = True

    def record_guardrail(self, summary: dict[str, Any]) -> None:
        """``on_guardrail`` target: the turn's content-free guardrail decision."""

        with self._lock:
            self._last_guardrail = dict(summary)

    def record_route_examples(self, example_ids: Any) -> None:
        """``on_route_examples`` target: ids (never text) of the router's few-shot examples."""

        with self._lock:
            self._last_route_examples = list(example_ids)

    def record_route_kind(self, kind: Any) -> None:
        """``on_route_kind`` target: the routed intent kind, a fixed enum string."""

        with self._lock:
            self._last_route_kind = str(kind)

    def record_analyst(self, summary: dict[str, Any]) -> None:
        """``on_analyst`` target: the analyst version the interviewer used this turn."""

        with self._lock:
            self._last_analyst = dict(summary)

    def record_interviewer(self, summary: dict[str, Any]) -> None:
        """``on_interviewer`` target: reply kind / intent use / repair flag (never text)."""

        with self._lock:
            self._last_interviewer = dict(summary)

    def drain(self) -> list["TraceRecord"]:
        """Pop and return every record buffered so far (persisted by the caller)."""

        with self._lock:
            records, self.records = self.records, []
        return records

    def snapshot(
        self, before: "InterviewState", after: "InterviewState", result: "InterviewResult | None"
    ) -> dict[str, Any]:
        """Diff ``before``/``after`` into the R4 internals dict.

        Reads ``self.records`` (not yet drained) only to detect an
        expression fallback this turn; callers must call this before
        :meth:`drain`. Never raises: a computation failure yields an empty
        dict rather than failing the turn (the persistence layer already
        wraps this in its own try/except too, belt and suspenders).
        """

        try:
            return _build_snapshot(self, before, after, result)
        except Exception:
            return {}


def background_context(role: str) -> contextvars.Context:
    """Capture a context snapshot for a background submit call.

    Used by ``JudgeRunner.submit``/``ObservationRunner.submit`` (design R2):
    whatever ``TurnTrace``/``turn_seq`` is active on the *submitting* thread
    right now travels with the background call, with ``thread_role``
    overridden to ``role`` and ``background`` forced ``True`` -- so a
    measurement taken inside the worker thread is attributed to the
    submitting turn, never whatever turn happens to be running in the
    foreground when the background call actually completes. When nothing is
    active (e.g. a resubmission during coordinator construction, before any
    web registry activation, or a bare CLI run), this is a plain, unmodified
    context snapshot: the worker then emits no trace records at all, exactly
    like today.
    """

    current = _active.get()
    if current is None or current.thread_role == role:
        return contextvars.copy_context()
    token = _active.set(replace(current, thread_role=role, background=True))
    try:
        return contextvars.copy_context()
    finally:
        _active.reset(token)


class TraceHandler(logging.Handler):
    """Appends a :class:`TraceRecord` for every diagnostics record while a trace is active.

    Attached once, alongside (never instead of) the CLI's own stderr handler
    (``cli._enable_diagnostics_logging``): both simply receive the same log
    records independently, so CLI stderr diagnostics are byte-identical
    whether or not any ``TurnTrace`` exists in the process (PRD R8).
    """

    def emit(self, record: logging.LogRecord) -> None:
        active = _active.get()
        if active is None:
            return
        try:
            trace_record = TraceRecord(
                stage=str(record.stage),
                reason=str(record.reason),
                attempts=int(record.attempts),
                elapsed_ms=float(record.elapsed_ms),
                at=_now(),
                background=active.background,
                thread_role=active.thread_role,
                turn_seq=active.turn_seq,
            )
        except Exception:
            # Missing the named ``extra`` attributes ``observe`` always sets
            # (a future non-``observe`` log call on this logger), or any
            # other formatting surprise: never let capture raise.
            return
        active.trace._append(trace_record)


_handler_lock = threading.Lock()
_handler_installed = False


def ensure_trace_handler_installed() -> None:
    """Attach :class:`TraceHandler` to the diagnostics logger exactly once per process.

    Mirrors ``cli._enable_diagnostics_logging``'s idempotence guard, and
    also raises the logger's level to ``INFO`` if nothing has already done
    so: without that, ``diagnostics.observe``'s ``logger.info(...)`` calls
    are suppressed before any handler ever sees them (the CLI's own setup
    does the same thing for the same reason). It also disables
    ``propagate`` -- again mirroring the CLI -- since raising the level is
    what makes this *process* (not just this handler) start building
    ``LogRecord``s for every ``observe``/``measured`` call; under the web
    server, which never otherwise touches this logger, leaving propagation
    on would let every one of those records newly bubble up to the root
    logger and print through whatever handler the host process has there
    (new noise this task must not introduce -- R8). ``unittest.assertLogs``
    already forces ``propagate=False`` on its target logger for the
    duration of its own capture and restores the previous value afterwards,
    so this has no effect on the many tests that assert against this same
    logger directly. Safe to call repeatedly.
    """

    global _handler_installed
    if _handler_installed:
        return
    with _handler_lock:
        if _handler_installed:
            return
        logger = logging.getLogger(DIAGNOSTICS_LOGGER_NAME)
        logger.addHandler(TraceHandler())
        if logger.level == logging.NOTSET or logger.level > logging.INFO:
            logger.setLevel(logging.INFO)
        logger.propagate = False
        _handler_installed = True


def append_trace_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    """Append content-free timing records to a run's ``trace.jsonl`` (PRD R5).

    Shared by ``web/run_registry.py`` (per-turn records) and
    ``report/runner.py`` (``report_sample`` records, ``09-26-report-
    generation``): moved here rather than kept private to the registry so
    the report runner does not need to import ``web.run_registry`` just for
    this one file-append helper. A true append (``O_APPEND``), never a
    read-modify-rewrite: this file grows by one line per timed stage for the
    run's whole lifetime, so re-reading and rewriting the whole file on
    every call would be O(n^2) over a long run. ``fchmod`` is applied on
    every call (not just relied on via the ``O_CREAT`` mode bits, which a
    hostile ``umask`` could weaken) so the file is always ``0600`` regardless
    of whether this call created it or merely reopened an existing one.
    """

    if not records:
        return
    new_lines = "".join(
        json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for record in records
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, new_lines.encode("utf-8"))
    finally:
        os.close(fd)


def summarize_turn(records: Sequence[TraceRecord]) -> dict[str, Any]:
    """Server-side per-turn summary for the thinking-panel header (PRD R7).

    ``total_ms`` is the ``turn_total`` record's own elapsed time (0 when
    absent, e.g. a resumed no-op ``start()``); ``slowest_stage`` excludes
    ``turn_total`` itself, since it always nests every other stage and would
    otherwise trivially "win".
    """

    total_ms = 0.0
    provider_calls = 0
    slowest: TraceRecord | None = None
    for record in records:
        if record.stage == "turn_total":
            total_ms = record.elapsed_ms
            continue
        if record.stage in PROVIDER_CALL_STAGES:
            provider_calls += 1
        if slowest is None or record.elapsed_ms > slowest.elapsed_ms:
            slowest = record
    return {
        "total_ms": total_ms,
        "provider_calls": provider_calls,
        "slowest_stage": (
            None if slowest is None else {"stage": slowest.stage, "elapsed_ms": slowest.elapsed_ms}
        ),
    }


def _fact_summary(item: Any) -> dict[str, Any]:
    return {
        "confirmation_id": item.confirmation_id,
        "event_id": item.fact.event_id,
        "situation": item.fact.situation,
        "actual_action": item.fact.actual_action,
        "outcome": item.fact.outcome,
    }


def _observation_summary(item: Any) -> dict[str, Any]:
    return {
        "observation_id": item.observation_id,
        "element": item.element,
        "attitude": item.attitude,
        "dimension_marker": item.dimension_marker,
        "confidence": item.confidence,
        "source_kind": item.source_kind,
        "evidence_span": item.evidence_span,
    }


def _judgement_summary(item: Any) -> dict[str, Any]:
    return {
        "judgement_id": item.judgement_id,
        "top3": [[type_code, score] for type_code, score in item.top3],
        "pairwise": [note.to_dict() for note in item.pairwise],
        "confidence": item.confidence,
        "undecided_between": list(item.undecided_between) if item.undecided_between else None,
        "cited_count": len(item.cited_observation_ids),
    }


def _hint_summary(item: Any) -> dict[str, Any]:
    return {
        "hint_id": item.hint_id,
        "probe_item_id": item.probe_item_id,
        "element": item.element,
        "observed_elements": list(item.observed_elements),
    }


def _withdrawn_facts(before: Any, after: Any, removed_ids: set[str], before_facts: dict[str, Any]) -> list[dict[str, Any]]:
    newly_denied = set(after.confirmed_facts.denied_candidate_ids) - set(before.confirmed_facts.denied_candidate_ids)
    newly_superseded = (
        set(after.confirmed_facts.superseded_confirmation_ids)
        - set(before.confirmed_facts.superseded_confirmation_ids)
    )
    withdrawn = []
    for confirmation_id in removed_ids:
        item = before_facts[confirmation_id]
        if confirmation_id in newly_superseded:
            reason = "revised"
        elif item.candidate_id in newly_denied:
            reason = "denied"
        else:
            reason = "removed"
        withdrawn.append({"confirmation_id": confirmation_id, "event_id": item.fact.event_id, "reason": reason})
    return withdrawn


def _planner_snapshot(trace: TurnTrace) -> tuple[dict[str, Any] | None, Any]:
    if not trace._plan_recorded:
        return None, None
    gate_result = trace._last_gate_result
    gate = (
        None
        if gate_result is None
        else {
            "open": gate_result.open,
            "missing": list(gate_result.missing),
            "next_probe_targets": list(gate_result.next_probe_targets),
        }
    )
    probe = trace._last_probe
    if probe is None:
        planner_decision: Any = "generic"
    else:
        planner_decision = {
            "probe_item_id": probe.item_id,
            "element": probe.element,
            "prompt_style": probe.prompt_style,
            "contrast_key": probe.contrast_key,
        }
    return gate, planner_decision


def _build_snapshot(
    trace: TurnTrace, before: "InterviewState", after: "InterviewState", result: "InterviewResult | None"
) -> dict[str, Any]:
    before_facts = {item.confirmation_id: item for item in before.confirmed_facts.active_facts()}
    after_facts = {item.confirmation_id: item for item in after.confirmed_facts.active_facts()}
    accepted = [
        {**_fact_summary(item), "life_domain": after.event_life_domains.get(confirmation_id)}
        for confirmation_id, item in after_facts.items()
        if confirmation_id not in before_facts
    ]
    removed_ids = set(before_facts) - set(after_facts)
    withdrawn = _withdrawn_facts(before, after, removed_ids, before_facts)

    before_observation_ids = {item.observation_id for item in before.element_observations}
    new_observations = [
        _observation_summary(item)
        for item in after.element_observations
        if item.observation_id not in before_observation_ids
    ]

    before_judgement_ids = {item.judgement_id for item in before.judgements}
    new_judgements = [
        _judgement_summary(item) for item in after.judgements if item.judgement_id not in before_judgement_ids
    ]

    before_hint_ids = {item.hint_id for item in before.substitution_hints}
    new_hints = [
        _hint_summary(item) for item in after.substitution_hints if item.hint_id not in before_hint_ids
    ]

    shadow_posterior = None
    if after.shadow_posterior is not None and after.shadow_posterior != before.shadow_posterior:
        shadow_posterior = {
            "top3": after.shadow_posterior.get("top3"),
            "entropy": after.shadow_posterior.get("entropy"),
            "margin": after.shadow_posterior.get("margin"),
        }

    gate, planner_decision = _planner_snapshot(trace)

    expression_fallback = any(
        record.stage == "expression" and record.reason.startswith("fallback:") for record in trace.records
    )
    response = None if result is None else result.response
    return {
        "accepted_facts": accepted,
        "withdrawn_facts": withdrawn,
        "new_observations": new_observations,
        "gate": gate,
        "planner_decision": planner_decision,
        "guardrail": trace._last_guardrail,
        "route_examples": trace._last_route_examples,
        "route_kind": trace._last_route_kind,
        "analyst": trace._last_analyst,
        "interviewer": trace._last_interviewer,
        "judgements": new_judgements,
        "shadow_posterior": shadow_posterior,
        "substitution_hints": new_hints,
        "response_kind": None if response is None else response.kind,
        "expression_fallback": expression_fallback,
        "runtime_status": after.status,
        "error_code": None if result is None else result.error_code,
    }


__all__ = [
    "DIAGNOSTICS_LOGGER_NAME",
    "PROVIDER_CALL_STAGES",
    "TRACE_RECORD_KEYS",
    "TraceHandler",
    "TraceRecord",
    "TurnTrace",
    "append_trace_jsonl",
    "background_context",
    "ensure_trace_handler_installed",
    "summarize_turn",
]
