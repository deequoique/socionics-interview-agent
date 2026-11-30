# Questionnaire import: parse a completed 24Q, store it, feed the ledger

Child of `09-26-product-v0-1` (read its `prd.md` first, requirement S5). Depends on `09-26-interview-runs-api`.

## Goal

Let a user who already completed the 24-question questionnaire paste or upload it when starting an interview. The answers are parsed with the same logic that normalized the 98-record corpus, stored privately with the run, turned into questionnaire-source element observations in the run's ledger so the interview concentrates on what the questionnaire did not cover, and made available to the report's document view.

## Requirements

- R1 Parser extraction: move the parsing core of `scripts/normalize_questionnaires.py` (`Paragraph`, `QuestionHit`, `read_docx_paragraphs`, `read_txt_paragraphs`, `_question_variants`, `_find_hits`, `_near_start`, `_cut_after_normalized`, `_select_hits`, `_extract_answers`) into `socionics_agent/questionnaire_parse.py` with a public `parse_questionnaire(paragraphs, bank) -> ParsedQuestionnaire(answers, hits, flags, issue_codes, question_count)` plus byte/text readers. The script imports these; `tests/test_normalization.py` and the corpus digests stay identical.
- R2 Import input at run creation: `POST /api/runs` (from `09-26-interview-runs-api`) gains optional multipart fields `import_file` (`.docx` or `.txt`, ≤ 2 MB) and `import_text` (≤ 60,000 characters). At most one of the two. Also accepted: `self_report` and `profile` JSON fields, forwarded to the existing user endpoints' validators so the import panel can send everything in one request.
- R3 Outcome classes: `full` (24 answers), `partial` (1-23 answers), `unrecognized` (no question markers: the whole text becomes one free-text block). All three create the run; the class, `question_count` and flags are stored in `imports(run_id PK, format, outcome, question_count, flags_json, created_at)` and returned in the run detail.
- R4 Private storage: `<run dir>/import.json` `{schema_version, subject_key: <run_id>, format, outcome, answers: [{question_id, text}], free_text, flags, created_at}` with the store's permissions. `subject_key`, `answers` and `free_text` are exactly the keys `socionics_agent.context.build_questionnaire.from_import` reads (implemented in `09-26-context-document`), so the stored file can be passed to it unchanged. The database never holds the text.
- R5 Ledger feed: after the run is created, a background job extracts questionnaire observations from the imported answers using the same request/validation logic as `scripts/extract_24q_observations.py` (move `build_extraction_request`, chunking, verbatim-span validation and the provider/deterministic extractors into `socionics_agent/calibration/questionnaire_observations.py`; the script imports from there). Results become `ElementObservation.from_raw_questionnaire(...)` rows (respondent id = run id) merged into the run through a new coordinator method `merge_questionnaire_observations(observations)` that commits through the normal store transaction and recomputes the shadow posterior. `unrecognized` imports are not extracted.
- R6 Runtime semantics: questionnaire observations follow the existing `reflective_probe` liveness rule in `observations._live_observations` unchanged: never withdrawn by fact denial, live for `build_profile`, the sufficiency gate's `elements_covered` and the judge request, and dropped for an element once a live `event_fact` observation covers that element (no double counting in the shadow posterior). The gate's `min_events`/`min_domains` still count events only, so the interview still elicits at least 5 events. Update `.trellis/spec/backend/element-evidence-pipeline.md` (the sentence "corpus rows never enter an interview state" becomes "corpus rows never enter an interview state; an owner-imported questionnaire's rows do, via `merge_questionnaire_observations`").
- R7 Opening: when an import exists, the opening intent carries the fixed application-owned notice `已收到你之前填写的问卷，接下来我们聊几件具体发生过的事` so the composed opening acknowledges it without characterizing the person; label safety is enforced by the existing expression validator.
- R8 Extraction failure never blocks the interview: a failed or timed-out extraction is audited (`questionnaire_observations_failed`, safe code), the run continues, and the import still feeds the report.
- R9 Timing: the extraction runs under `measured("questionnaire_extraction")` with `thread_role="observation"` so it appears in the trace.

## Constraints

- No new provider prompt vocabulary; reuse the corpus extractor's request shape and attitude/dimension catalogue.
- Import is allowed only at creation; a run cannot import later (keeps the ledger story simple).
- Uploaded files are parsed in memory and never written to disk in raw form.

## Acceptance Criteria

- [ ] AC1 Parser extraction is behaviour-preserving: `tests/test_normalization.py` green and a new test parses a synthetic 24-answer text and a docx built in-test with `zipfile` into the same answers the script would produce.
- [ ] AC2 Creating a run with `import_text` of 24 answers → `imports.outcome=full`; with 10 answers → `partial`; with prose without markers → `unrecognized` and `free_text` set; oversize inputs → 413.
- [ ] AC3 With a deterministic questionnaire extractor, the run's ledger gains questionnaire observations whose spans are verbatim; a non-verbatim span is dropped and counted; `safe_summary()["element_profile"]` reflects them; the gate's `next_probe_targets` excludes elements covered by them.
- [ ] AC4 A raising extractor leaves the run usable and records the failure audit; the thinking trace shows the extraction stage.
- [ ] AC5 The opening transcript turn is present and label-free when an import exists.
- [ ] AC6 `import.json` exists with `0600`; the database contains none of the imported text.
- [ ] AC7 Spec updated; full suite green.
