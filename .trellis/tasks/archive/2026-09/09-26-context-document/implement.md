# Implementation plan: context document

Ordering: independent of the web children; needs only the config conventions.

1. `document.py` model + serialization tests.
2. `build_questionnaire.py` (corpus record and import payload) + tests (AC1).
3. `build_interview.py` + tests (AC2), including the probe-answer matching.
4. `labels.py` + tests (AC4).
5. `render.py` (layout, budget trimming, digests) + pinned-digest test (AC3).
6. `config.py`/`.env.example`: `SOCIONICS_CONTEXT_BUDGET_CHARS`.
7. `scripts/build_context_docs.py` + real-corpus smoke test (AC5, skip if absent).
8. Validation: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`.

Review gate: no import of web or provider modules; no text in logs; digests stable.

Rollback point: one commit.
