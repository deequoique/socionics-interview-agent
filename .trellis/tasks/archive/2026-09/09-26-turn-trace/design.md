# Design: turn trace

## 1. Runtime side (`socionics_agent/interview/trace.py`)

```python
_active_trace: ContextVar["TurnTrace | None"]

@dataclass
class TraceRecord: stage, reason, attempts, elapsed_ms, at, background, thread_role, turn_seq

class TurnTrace:            # one per run, lives on the RunHandle
    run_id: str
    records: list[TraceRecord]     # in-memory tail; flushed to trace.jsonl after each turn
    def activate(turn_seq, thread_role="turn") -> context manager  # sets the ContextVar
    def snapshot(before: InterviewState, after: InterviewState, result: InterviewResult) -> dict
```

A `TraceHandler(logging.Handler)` is attached once to the diagnostics logger; `emit` reads `record.stage/reason/attempts/elapsed_ms` (already attached as `extra`) and appends to `_active_trace.get()` when set, else does nothing. The CLI's stderr handler stays attached alongside.

Background propagation: `JudgeRunner.submit` and `ObservationRunner.submit` wrap the callable as `contextvars.copy_context().run(fn, ...)`; `thread_role` is set by the runner (`judge` / `observation`) through a tiny helper in `trace.py` so the runners do not import web code.

Snapshot diffing uses `to_safe_dict()` for counts and ids plus direct reads of `element_observations` (spans), `confirmed_facts.active_facts()`, `judgements`, `shadow_posterior`, `substitution_hints`, `progress.outstanding_probe`; gate and planner decisions are captured from `_plan_and_render` through a small optional `on_plan(gate_result, probe)` callback with a no-op default (the only runtime hook this child adds).

## 2. Web side

`run_registry.py` creates a `TurnTrace` per handle, activates it around `start()`, `handle_user_input()` and the finish command, and after the commit writes `trace.jsonl` (append) and `thinking/<seq>.json`. `trace.py` (web) adds the router and the summary computation; `SOCIONICS_WEB_THINKING_PANEL` in `config.py`.

Files live under `PrivateInterviewStore(...).directory`; written with the store's atomic write helper and `0600`.

## 3. Stage audit method

`grep -n "observe(\|measured(" socionics_agent/interview/*.py` → table in this task's `implement.md` with stage name, file, whether it carries `elapsed_ms`. Gaps are closed with `measured(...)` blocks; names follow the existing `snake_case` stage vocabulary.

## 4. Tradeoffs

- Logging-handler capture reuses the existing instrumentation instead of threading a trace object through every function; the ContextVar makes attribution exact without changing signatures.
- Per-turn JSON files over one big file: cheap random access for `after_seq` and no rewrite of growing files.

## 5. Rollback

Additive module, one optional callback, context propagation in two runners. Reverting restores the previous behaviour; no data migration.
