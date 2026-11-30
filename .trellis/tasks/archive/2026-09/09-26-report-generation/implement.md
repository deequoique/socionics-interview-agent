# Implementation plan: report generation

Ordering: after `09-26-questionnaire-import`, `09-26-context-document` and `09-26-turn-trace`.

1. `data/rules/type-display.v0.1.json` + loader + `docs/theory/type-display-reference.md`; loader tests (AC6). Mark for owner review in the task notes.
2. `report/document_typer.py`: contract, schema, validation, provider and deterministic typers; tests mirroring `test_provider_judge`.
3. `report/sampling.py` + `report/reasons.py` pure functions; tests AC1, AC2.
4. `report/builder.py` model, storage, `texts_zh.py`; serialization tests.
5. Migration `0005_reports.sql`; `report/runner.py` with hook, retries, startup resume; tests AC3, AC5, AC7.
6. `web/reports.py` router; history row extension in `runs.py`; tests AC4, AC8.
7. `config.py`/`.env.example`: `SOCIONICS_REPORT_SAMPLES`, `SOCIONICS_REPORT_MIN_SHARE`, `SOCIONICS_REPORT_REASONING_EFFORT`, `SOCIONICS_REPORT_ENABLED`.
8. Validation: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`.

Review gate: no self-report or reference label reachable from report code (grep for `self_reports`, `reference_type`, `reference_label` under `socionics_agent/report/`); quotes verbatim-verified; database text-free.

Rollback point: one commit; generation can be disabled by env.
