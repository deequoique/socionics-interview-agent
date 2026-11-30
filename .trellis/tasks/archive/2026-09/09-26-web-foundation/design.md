# Design: web foundation

## 1. Module layout

```text
socionics_agent/web/
├── __init__.py          # lazy import guard: raises a clear error if fastapi is missing
├── app.py               # create_app(settings) -> FastAPI; registers routers, static mount, error handlers, startup/shutdown
├── settings.py          # WebSettings(host, port, web_dir, db_path) from config accessors
├── db.py                # connect(db_path) -> sqlite3.Connection; migrate(conn, migrations_dir); get_db() request dependency
├── errors.py            # WebError(code, status, message_zh); handlers producing the JSON contract
├── migrations/0001_base.sql
└── static/index.html    # placeholder, replaced by 09-26-web-frontend
socionics_agent/interview/factory.py   # build_interview_adapters (moved from cli.py)
```

Later children add routers under `socionics_agent/web/` (`auth.py`, `runs.py`, ...) and register them in `create_app` through a small `ROUTERS` list so this file stays short.

## 2. Contracts

- `WebSettings` is frozen and built once per `create_app` call from `config.web_host()`, `config.web_port()`, `config.web_dir()`; tests pass an explicit instance pointing at a temporary directory.
- `db.connect` sets `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, `row_factory=sqlite3.Row`, `check_same_thread=False` (each request opens and closes its own connection inside a dependency, so no cross-thread sharing happens in practice).
- `db.migrate` reads `NNNN_name.sql` files sorted by name, applies those absent from `schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT)`, each inside one transaction. A failing migration rolls back and raises; the app refuses to start.
- Error handling: `WebError` → its status and JSON; `RequestValidationError` → 422 `invalid_request`; any other `Exception` → 500 `internal_error`, logged as `observe("web", "internal_error")` with the exception class only.
- Request log: a middleware calls `observe("web_request", f"{method} {route_template} {status}", elapsed_ms=...)`; path parameters are never logged (route template, not the raw path).

## 3. Adapter factory

`build_interview_adapters(adapter)` keeps the exact branching of the current `_build_interview_adapters`, returning `InterviewAdapters`. The CLI wrapper becomes three lines: call the factory, print `fallback_notice` to stderr when present, unpack. `tests/test_interview_cli_config.py` assertions on the printed notice stay valid.

## 4. Serve command

`serve` → `config.load_local_env()` → deprecated notices → `uvicorn.run(create_app(), host=..., port=..., workers=1, log_level="warning")`. Uvicorn's access log is disabled; our middleware logs instead.

## 5. Tradeoffs

- FastAPI over stdlib: typed request models, dependency injection for `current_user` later, and a test client; the cost is one optional dependency group.
- One connection per request over a pooled connection: SQLite in WAL mode handles this fine at pilot scale and avoids cross-thread sharing rules.
- Migrations as plain SQL files over an ORM: fewer moving parts, reviewable diffs.

## 6. Rollback

Everything is additive: a new package, a new extra, a new subcommand, one moved function. Reverting the commit restores the previous CLI exactly.
