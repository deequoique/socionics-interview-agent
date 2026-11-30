# Context Document

Contracts for the per-run document view (`socionics_agent/context/`): one document per subject assembled from that subject's own sources and rendered deterministically as model context. Source: `.trellis/tasks/09-26-context-document/{prd,design}.md` and the handoff note `.trellis/tasks/09-20-bayes-24q-calibration/research/handoff-context-assembly.md`. Consumers: the report generator (`09-26-report-generation`) and, for evaluation, the corpus script.

## Boundaries

- Pure library: no provider calls, no theory inference, no ledger writes, no file or network access in the builders, and no import of `socionics_agent.web`, adapters or `openai` (`tests.test_context_document.ImportGraphTests`). Only `build_questionnaire.load_question_bank` reads a file, explicitly.
- Nothing in the package prints or logs; the corpus script prints counts only unless `--inspect <respondent_id>` is given, and writes only under `config.calibration_dir()/context/` (git-ignored).
- Configuration: `SOCIONICS_CONTEXT_BUDGET_CHARS` (`config.context_budget_chars()`, default `DEFAULT_CONTEXT_BUDGET_CHARS = 12000`, positive integer). `render_full` takes the budget as an explicit argument; it never reads the environment itself.

## Model (`context/document.py`)

- `SubjectDocument(schema_version="context-document.v1", subject_key, source_kind ∈ questionnaire|interview|mixed, provenance, segments, labels)`. `subject_key` is the respondent id for corpus records and the **run id** for product runs; `merge` refuses documents whose keys differ, so every builder for one run must use the run id (`from_interview_state` reads `state.run_id`, falling back to `conversation_id` only for duck-typed doubles).
- `Segment(segment_id, order, role ∈ answer|import_free_text|user_turn|accepted_fact, text, anchors, meta, paragraphs)`; `segment_id = seg_<sha256(subject_key, role, anchors)[:24]>` so rebuilding the same source yields the same id; `paragraphs` are `(start, end)` offsets split on blank lines. `order` must be a contiguous 0-based sequence and ids unique.
- `Provenance(question_bank_version, theory_metadata_digest, probe_bank_digest, render_version, missing_question_ids)`; `RENDER_VERSION` is bumped whenever the layout changes in a way that alters `context_digest` for unchanged content.
- `labels` (currently `reference_label` for corpus records) is never rendered under any policy; keeping it on the document makes "never rendered" structural.
- `document_digest()` = sha256 of canonical JSON; the model has no timestamps.

## Builders

- `build_questionnaire.from_normalized_record(record, *, metadata, bank=None)` and `from_import(payload, *, metadata, bank=None)` produce `answer` segments in `QUESTION_IDS` order with `meta` from the theory-metadata sidecar (`elements`, `explicit_demands`, `natural_observation_opportunities`, `element_content`) plus `question_text` when a bank is given; absent questions go to `provenance.missing_question_ids`. `from_import` reads only `subject_key`, `answers: [{question_id, text}]` and `free_text` (one `import_free_text` segment); any other payload key (self-report, demographics, contact) is ignored by construction so it can never become model context. `09-26-questionnaire-import` stores its `import.json` in exactly this shape.
- `build_interview.from_interview_state(state, *, probe_bank)` keeps user turns except `turn_kind ∈ {verification, system}` and any text starting with `[fact_verification]`, ordered by `sequence`, then active facts as `accepted_fact` segments (`情境/行动/决定因素/结果` lines, `life_domain` from `event_life_domains`). A user turn is tagged as a probe answer (`meta.elements`, `meta.explicit_demands`, `anchors.probe_item_id`) exactly when a live `reflective_probe` observation is anchored to it; `progress.outstanding_probe` carries no history, and a probe answered by an event narrative currently has no durable per-turn link (known gap; the turn-trace child may record the planner's probe→turn link).
- `merge(documents)`: questionnaire segments first, then interview, orders recomputed; single input keeps its own `source_kind`.

## Render (`context/render.py`, `context/labels.py`)

- `render_full(document, *, label_policy="mask"|"keep", budget_chars, include_question_text=True) -> RenderedContext(text, manifest, context_digest)`. Layout is fixed: a header line (`来源 | 总片段数 | 问答 | 导入文本 | 用户发言 | 事件`, no dates or ids), then blocks separated by a blank line, each block one metadata line plus the body, e.g. `[q07 | 元素: Fe | 题面要求: 无 | 可自然观察: EX, ST]` then `问: …` / `答: …`; `[第12轮 | 用户发言 | 回应探针: Ti (NR)]`; `[事件 3 | 领域: work]`; `[导入文本 1]`.
- Budget trimming (`select_dropped_segments`, pure): drop whole interview segments from the end first, then the longest questionnaire segments; never reorder; the manifest lists every segment with `chars` and `included`. `context_digest` = sha256 over text + manifest. Two renders of the same document are byte-identical (pinned-digest test).
- Masking replaces the 16 Socionics codes **case-sensitively** (uppercase only, letter-boundary rule shared with `label_safety.contains_type_label`, so `file`/`self` and the English words `see`/`lie` are untouched) and the 16 MBTI codes case-insensitively with `[类型代码]`. `keep` disables masking; reference labels are never part of the text regardless.

## Regression suites

`tests.test_context_document` (model round-trips and validation, paragraph splitting, merge ordering and key mismatch, corpus and import builders incl. sparse records, interview builder incl. verification exclusion and probe tagging, masking rules, render layout, pinned digest, byte-identical renders, trimming order, reference-label absence, config accessor, import graph, the corpus script's env-driven output directory and counts-only stdout, and a real-corpus smoke over all 98 records that skips when the private file is absent).

## Panel render (task `11-27-review-panel`)

- `from_interview_state` adds `meta["question_text"]` to each user_turn segment. Its value is the last non-empty assistant turn strictly between the previous document user turn and this one, and the key is omitted when there is none. `render_full` never reads this key, so its output stays byte-identical.
- `render_panel(document, *, budget_chars)` shares `_assemble` (header line, trimming, manifest, digest) with `render_full`:
  - labels are always masked;
  - user turns render as `[第n轮 | 用户发言]` with the body `提问（不是证据）: …\n回答: …`;
  - questionnaire answers show `[{question_id}]` plus question and answer, and no element, demand or observation tags.

  The question lives in its answer's block, so trimming drops the pair together. The report path (`report/runner._build_document`) uses `render_panel` for both the panel and the single-model fallback.

