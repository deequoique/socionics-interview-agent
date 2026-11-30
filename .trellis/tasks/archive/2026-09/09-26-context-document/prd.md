# Context document: per-run document view with metadata and full render

Child of `09-26-product-v0-1` (read its `prd.md` first; requirement S4, S7). Pure library; depends on `09-26-web-foundation` only for configuration conventions. Read `.trellis/tasks/09-20-bayes-24q-calibration/research/handoff-context-assembly.md` for the origin of this design.

## Goal

Assemble one document per test run from that run's own sources: the imported questionnaire answers with per-question metadata, the interview's user turns with the probe metadata they answered, and the accepted events. Render it deterministically as model context with a fixed layout, label masking and a character budget. This is the foundation the report reads; the same builder also works on the 98-record calibration corpus so evaluation and product share one view.

## Requirements

- R1 Package `socionics_agent/context/` with `document.py` (model), `build_questionnaire.py`, `build_interview.py`, `render.py`, `labels.py`, and a CLI `scripts/build_context_docs.py` for the corpus.
- R2 Document model: `SubjectDocument(schema_version="context-document.v1", subject_key, source_kind ∈ questionnaire|interview|mixed, provenance, segments, labels)`; `Segment(segment_id, order, role ∈ answer|import_free_text|user_turn|accepted_fact, text, anchors, meta, paragraphs)`; `anchors` carries `question_id` or `turn_id`/`asked_turn_id`/`probe_item_id` or `confirmation_id`; `meta` carries `elements`, `explicit_demands`, `natural_observation_opportunities`, `element_content`, `life_domain`, `turn_kind`; `paragraphs` are `(start, end)` offsets split on blank lines. `labels` holds `reference_label` for corpus records and is never rendered. `provenance` records question-bank version, theory-metadata digest, probe-bank digest, and `render_version`.
- R3 Builders: `from_normalized_record(record, *, metadata, bank)` (corpus) and `from_import(import_payload, *, metadata, bank)` (product) produce answer segments in question order with the question text available for rendering; `from_interview_state(state, *, probe_bank)` produces user-turn segments (all `speaker == "user"` turns except verification/system, tagged with the probe's element and demands when the turn answered an outstanding probe) and accepted-fact segments (active facts only, fields joined as labelled lines); `merge(documents)` orders questionnaire segments first, then interview segments by sequence.
- R4 Render: `render_full(document, *, label_policy="mask", budget_chars, include_question_text=True) -> RenderedContext(text, manifest, context_digest)`. Fixed layout: a header line (source kind, segment counts, no dates, no ids), then each segment preceded by one metadata line, e.g. `[q07 | 元素: Fe | 题面要求: 无 | 可自然观察: EX, ST]` or `[第12轮 | 用户发言 | 回应探针: Ti (NR)]` or `[事件 3 | 领域: work]`. Budget trimming drops whole segments from the end of the interview part first, then the longest questionnaire answers, and lists dropped segment ids in the manifest. Key order and separators are fixed for prefix caching.
- R5 Label masking: `labels.mask(text)` replaces the 16 Socionics codes (reuse `label_safety.contains_type_label`'s token rule) and 4-letter MBTI codes with `[类型代码]`; `label_policy="keep"` disables it. Reference labels are never part of `text` regardless of policy.
- R6 Digests: `document_digest` and `context_digest` are sha256 over canonical JSON excluding timestamps; same inputs → same digests (test).
- R7 Config: `SOCIONICS_CONTEXT_BUDGET_CHARS` (default 12000) in `config.py` and `.env.example`. The corpus CLI writes documents under `SOCIONICS_CALIBRATION_DIR/context/<respondent_id>.json` (git-ignored) and prints counts only; `--inspect <respondent_id>` prints one rendered document to stdout for local review.
- R8 Privacy: no document text in logs; the CLI never prints text without `--inspect`; rendered text goes only to the report typer (later child).

## Constraints

- No LLM calls, no theory inference, no ledger writes; pure functions over state and records.
- Surface statistics and topic retrieval are 0.2; leave room (segment `meta`/`paragraphs`) but do not implement them.
- Do not import `socionics_agent.web` from this package.

## Acceptance Criteria

- [ ] AC1 Synthetic 24-answer record → 24 answer segments in order with the right metadata from the sidecar; a sparse record keeps only present questions and lists missing ids in provenance.
- [ ] AC2 Synthetic `InterviewState` with narrative turns, one probe-answer turn, one verification turn, one active and one withdrawn fact → user-turn segments exclude the verification turn, the probe answer carries the probe element, only the active fact appears.
- [ ] AC3 `render_full` output is byte-identical across two calls and across process restarts (digest pinned in the test for a fixed fixture); trimming under a small budget drops interview segments first and records them in the manifest.
- [ ] AC4 Masking replaces `ILE` and `INTJ` tokens but leaves `file` untouched; `keep` policy leaves them; the rendered text never contains the fixture's `reference_label`.
- [ ] AC5 Real-corpus smoke: all 98 records build and render without error (skipped when the private file is absent).
- [ ] AC6 Full suite green.
