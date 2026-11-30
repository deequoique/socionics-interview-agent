# Web foundation: app factory, SQLite migrations, serve command

Child of `09-26-product-v0-1` (read its `prd.md` first). First deliverable of version 0.1; every other web child builds on it.

## Goal

Stand up the Python web service skeleton in this repository: an application factory, an SQLite store with versioned migrations, a `serve` CLI subcommand driven by environment variables, a static mount for the frontend, a content-free error contract, and a shared interview-adapter factory so the CLI and the web service construct the runtime identically.

## Requirements

- R1 Add an optional dependency group `web` in `pyproject.toml`: `fastapi`, `uvicorn[standard]`, `httpx` (test client), `python-multipart` (uploads). Pin compatible ranges like the existing groups. The base package must still import without these installed; only `socionics_agent.web` and the `serve` command require them, and importing them without the extra must raise a clear `AdapterError`-style message naming `pip install -e '.[web]'`.
- R2 New package `socionics_agent/web/` with `app.py` (`create_app(settings=None) -> FastAPI`), `settings.py` (a frozen `WebSettings` built from `socionics_agent.config` accessors), `db.py` (connection + migrations), `errors.py` (JSON error contract), `migrations/0001_base.sql` (creates `schema_migrations` only), and `static/` with a placeholder `index.html`.
- R3 Environment variables, documented in `.env.example` under a new section `===== Web 服务 =====` and registered in `config.py` (`_VARIABLE_DEFAULTS`, accessor functions, `describe()`): `SOCIONICS_WEB_HOST` (default `127.0.0.1`), `SOCIONICS_WEB_PORT` (default `8000`, validated 1-65535), `SOCIONICS_WEB_DIR` (default `data/web`; holds `app.sqlite3`). No CLI flags for these.
- R4 CLI subcommand `serve` in `socionics_agent/cli.py`: loads the local `.env`, prints deprecated-variable notices like `interview`, creates the app and runs uvicorn with one worker. It takes no options.
- R5 Shared adapter factory: move `cli._build_interview_adapters` to `socionics_agent/interview/factory.py` as `build_interview_adapters(adapter: str) -> InterviewAdapters` (frozen dataclass: `extractor`, `theory_adapter`, `judge`, `observation_extractor`, `label`, `fallback_notice: str | None`). The CLI prints `fallback_notice` itself; the factory never prints. Behaviour and the existing fallback message text stay identical.
- R6 Static mount: `GET /` and `GET /static/...` serve files from `socionics_agent/web/static/`; `GET /api/health` returns `{"status": "ok", "schema_version": <migration version>}`.
- R7 Error contract: every handled error returns JSON `{"error_code": "<snake_case>", "message_zh": "<fixed short text>"}` with an appropriate status; unhandled exceptions return 500 with `error_code="internal_error"` and never a traceback, provider text or user text. Request logging is content-free (method, path, status, elapsed ms) through the existing diagnostics logger style.
- R8 Storage hygiene: `SOCIONICS_WEB_DIR` is created with mode `0700`, the SQLite file with `0600`; `data/web/` is added to `.gitignore`. Connections use WAL journal mode and `foreign_keys=ON`; one connection per request; migrations run at app start and are idempotent.
- R9 Single process: `serve` always runs one worker; the README documents that the in-memory run registry (later child) requires this.

## Constraints

- Follow `config-lives-in-env-not-cli-flags`: no new CLI flags.
- Keep the `interview` CLI path byte-for-byte compatible in behaviour and messages; `tests/test_interview_cli_config.py` must stay green.
- No frontend work beyond the placeholder page; no auth, runs or users tables here.

## Acceptance Criteria

- [ ] AC1 `create_app()` with a temporary `SOCIONICS_WEB_DIR` serves `/api/health` 200 and `/` 200 (placeholder) under the FastAPI test client.
- [ ] AC2 Running migrations twice on the same file applies each migration once; `schema_migrations` lists `0001_base`.
- [ ] AC3 Directory and database file permissions are `0700`/`0600` after first start (POSIX check in the test).
- [ ] AC4 An unhandled exception in a test-only route yields 500 with `error_code="internal_error"` and no traceback text in the body.
- [ ] AC5 `build_interview_adapters("fake")` returns deterministic adapters; `build_interview_adapters("openai")` without credentials returns the fake set plus the existing fallback notice; the CLI prints the same notice as before.
- [ ] AC6 `python3 -m socionics_agent config` lists the three new variables with defaults and sources; invalid `SOCIONICS_WEB_PORT` raises `ConfigurationError`.
- [ ] AC7 `serve` is registered in the argument parser and refuses extra options; a unit test covers the parser without binding a port.
- [ ] AC8 Full suite green: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`.
