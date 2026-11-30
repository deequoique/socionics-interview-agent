# Implementation plan: web foundation

Ordering: this child starts first. Nothing depends on other 09-26 children.

1. `pyproject.toml`: add the `web` extra. Install locally with `python3 -m pip install -e '.[web]'` (the implementer may run this; it is not a live provider call).
2. `socionics_agent/interview/factory.py`: move `_build_interview_adapters` from `cli.py`, return `InterviewAdapters`, keep the fallback branch; update `cli._interview` to use it and print the notice. Run `tests/test_interview_cli_config.py`.
3. `socionics_agent/config.py` + `.env.example`: `web_host()`, `web_port()`, `web_dir()` accessors with validation, `_VARIABLE_DEFAULTS` entries, and the new `.env.example` section with comments in the existing style. Extend `tests/test_config.py`.
4. `socionics_agent/web/{__init__,settings,errors,db}.py`, `migrations/0001_base.sql`; tests for migrate idempotence and permissions.
5. `socionics_agent/web/app.py`: factory, health route, static mount, error handlers, request-log middleware; placeholder `static/index.html`.
6. `cli.py`: `serve` subcommand; parser test.
7. `.gitignore`: `data/web/`. README: a short "Web service" subsection (how to start, single worker note).
8. Validation: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`.

Review gate before finishing: confirm no CLI flag was added, no behaviour change in `interview`, and that `socionics_agent` imports cleanly without the `web` extra installed (test by simulating `ImportError` for `fastapi`).

Rollback point: single commit; revert restores the previous state.
