# Design: interview runs API

## 1. Modules

```text
socionics_agent/web/
├── runs.py              # router: /runs, /runs/active, /runs/{id}, /transcript, /turns, /finish, /abandon
├── run_registry.py      # RunRegistry, RunHandle, sweeper thread, completion hooks
├── transcript.py        # project(state) -> list[TranscriptTurn]; status mapping
├── run_ids.py           # new_run_id(); validation shared with the private store
└── migrations/0003_runs.sql
```

## 2. Registry

```python
class RunHandle:
    run_id: str
    coordinator: InterviewCoordinator
    lock: threading.Lock
    busy: bool
    last_used: float
    condition: threading.Condition   # notified after every committed turn, wakes long-pollers
```

`RunRegistry.acquire(run_id, *, user_id)` checks ownership in `test_runs`, then returns the cached handle or builds one: `InterviewCoordinator(**adapters, checkpoint_dir=config.checkpoint_dir(), run_id=run_id, context=ConversationContext(style=...), resume=store_exists)`. `start()` is called once at creation (the opening turn is persisted by the coordinator). Turn submission: insert `run_turns` row (`received_at`), set `busy`, submit to a `ThreadPoolExecutor(max_workers=SOCIONICS_WEB_TURN_WORKERS, default 4)`; the worker takes the run lock, calls `handle_user_input(text)`, updates `run_turns` and `test_runs.last_seq/status`, runs completion hooks when applicable, clears `busy`, notifies the condition. Errors set `error_code` and clear `busy`; the coordinator's own error path already appends a safe reply.

Sweeper: daemon thread every 60 s; a handle idle beyond the threshold and not busy is closed (`coordinator.close()`) and dropped. `acquire` after eviction rebuilds with `resume=True`.

## 3. Long-poll

`GET /transcript` computes the projection; if `last_seq <= after` and `wait > 0`, waits on the handle's condition up to the bound (checking `status` and `busy` each wake), then re-projects. Sync endpoint; FastAPI runs it on its threadpool, so `SOCIONICS_WEB_POLL_WAIT_SECONDS` stays small (≤ 25) to keep threads available.

## 4. Projection

`transcript.project(state)` iterates `state.turns` in `sequence` order and applies R5. `status_for(run_row, state)` implements R6. Both are pure and unit-tested on synthetic `InterviewState` values.

## 5. Ownership and errors

A dependency `owned_run(run_id, user)` loads the `test_runs` row and raises `WebError("run_not_found", 404)` when absent or foreign. `POST /turns` validates `text` (non-empty after strip, ≤ 4000 chars) and `client_turn_id` (≤ 64 chars, id-safe characters).

## 6. Tradeoffs

- In-memory registry keeps the coordinator's background runners (judge, observation extraction) alive between requests; the price is single-process deployment, documented in README.
- Long-polling over SSE: reconnect-safe by construction and simpler on mobile networks; latency is bounded by the wait window.
- Turns are queued rather than processed inline so an HTTP timeout on a slow provider call never loses the reply: it lands in the store and the next poll shows it.

## 7. Rollback

Additive router, registry and one migration; the CLI path is untouched.
