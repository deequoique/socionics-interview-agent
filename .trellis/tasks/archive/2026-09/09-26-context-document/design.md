# Design: context document

## 1. Model

Frozen dataclasses with `to_dict`/`from_dict`, validated in `__post_init__` like the interview models. `segment_id = sha256(subject_key, role, anchor)` prefix `seg_`. `paragraphs` computed at build time from the text.

## 2. Builders

- Questionnaire: iterate `QUESTION_IDS`; for each present answer, `meta` from `theory_metadata.load_theory_metadata().question(qid)`; question text from `data.load_question_bank()` (or the existing bank loader) for rendering only.
- Interview: iterate `state.turns`; a user turn whose `turn_id` equals an `OutstandingProbe.asked_turn_id`'s following user turn is matched by walking the assistant probe turn → next user turn; probe metadata from `ProbeBank.get(item_id)` (`element`, `demands`, `prompt_style`). Facts from `state.confirmed_facts.active_facts()` with `event_life_domains` lookup.
- Mixed: `merge` concatenates and recomputes orders; `subject_key` must match.

## 3. Render

Deterministic string assembly; no f-string dictionaries with unordered keys. The manifest lists `(segment_id, role, chars, included)`. Trimming algorithm is a pure function tested separately.

## 4. Where it plugs in

- `09-26-report-generation` builds `from_import` + `from_interview_state`, merges, renders with `mask`, and feeds the typer.
- `scripts/bayes_calibrate.py --direct` may later switch to this render (not in scope now).

## 5. Rollback

Pure additive library and one script.
