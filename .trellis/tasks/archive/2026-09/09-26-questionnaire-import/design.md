# Design: questionnaire import

## 1. Modules

```text
socionics_agent/questionnaire_parse.py                    # parsing core moved from the normalizer script
socionics_agent/calibration/questionnaire_observations.py # extraction request, chunking, verbatim validation, extractors (moved from the script)
socionics_agent/web/imports.py                            # form parsing, size limits, storage, background extraction job
socionics_agent/interview/orchestrator.py                 # merge_questionnaire_observations(...)
socionics_agent/web/migrations/0004_imports.sql
```

## 2. Flow at run creation

1. `runs.py` parses the multipart form; when import fields are present it calls `imports.parse_upload(...)` → `ParsedQuestionnaire` or `unrecognized` free text.
2. The run is created and `start()` runs with `ConversationContext(style=..., opening_notice=<fixed text>)` when an import exists (extend `ConversationContext` with an optional `opening_notice`; the renderer passes it as the opening intent's `notice`).
3. `imports.store(run_dir, parsed)` writes `import.json`; the `imports` row is inserted.
4. `imports.schedule_extraction(handle, parsed)` submits a job to the registry's worker pool with `thread_role="observation"`: build chunked requests with the question metadata sidecar (`theory_metadata.load_theory_metadata()`), call the extractor built from `config.interview_adapter()` (`ProviderCorpusObservationExtractor` or the deterministic one), validate spans against the imported answers with `locate_verbatim_span`, then under the run lock call `coordinator.merge_questionnaire_observations(rows)`.

## 3. Coordinator method

`merge_questionnaire_observations(observations)`: appends rows whose `observation_id` is new to `state.element_observations`, audits `questionnaire_observations_recorded` with counts, recomputes the shadow posterior, commits through `_commit`. It does not trigger a judge submission by itself (the next turn's drain/gate does), keeping the "judge only on profile change after a turn" rule intact. Liveness: `_live_observations` already keeps every non-`event_fact` row until a live event-fact observation covers the same element; `questionnaire` rows get exactly that treatment with no code change. Document this in the spec.

## 4. Free-text fallback

`unrecognized` imports skip extraction. The report's document builder (`09-26-context-document`) renders `free_text` as one segment with `role="import_free_text"`.

## 5. Tradeoffs

- Feeding the ledger makes the interview adapt to the questionnaire without any new planner logic; the earlier calibration showed these observations carry little typing signal on their own, which is fine here because they steer coverage and the report reads the raw text anyway.
- Import only at creation avoids re-planning mid-interview and keeps `resume` trivial.

## 6. Rollback

Additive endpoints and one coordinator method; the parser and extractor moves are pure refactors verified by the existing normalization and extraction tests.
