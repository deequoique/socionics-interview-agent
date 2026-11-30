# Implementation plan: questionnaire import

Ordering: after `09-26-interview-runs-api`. Can run in parallel with `09-26-turn-trace` if the trace hook (`measured` stage name) is agreed: use `questionnaire_extraction`.

1. Move the parser core into `socionics_agent/questionnaire_parse.py`; script imports it; run `tests/test_normalization.py`.
2. Move extraction request/validation/extractors into `socionics_agent/calibration/questionnaire_observations.py`; script imports it; run `tests/test_extract_24q_observations.py`.
3. `ConversationContext.opening_notice` + renderer pass-through + test (opening label-free, notice reflected or fallback).
4. `InterviewCoordinator.merge_questionnaire_observations` + liveness rule + tests (profile, gate targets, shadow recompute, audit).
5. Migration `0004_imports.sql`; `web/imports.py` (parse, limits, store, schedule); extend `POST /runs`; tests AC2, AC3, AC4, AC6.
6. Spec update in `element-evidence-pipeline.md`.
7. Validation: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`.

Review gate: corpus tooling unchanged in behaviour (digests of normalized outputs unchanged in tests); no raw upload persisted; extraction failures never surface as user errors.

Rollback point: one commit.
