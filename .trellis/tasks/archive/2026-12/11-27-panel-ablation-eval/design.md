# Design: panel ablation on the 24Q corpus

## Data and documents

- `data/normalized/agent-visible.core_24q.all.jsonl` holds 77 answer records (`respondent_id`, `answers`, `questionnaire_version`). `data/normalized/evaluator-labels.core_24q.all.jsonl` holds the reference `final_type` per `respondent_id`. The frozen subset is the 20 records whose partition is `frozen` in `freeze-manifest.core_24q.iee-smoke-excluded.json`.
- Document per respondent: `context/build_questionnaire.from_normalized_record(...)` → `render_panel(document, budget_chars=config.context_budget_chars())`. Question text is kept, element tags are removed, labels are masked. Every group uses this exact text.
- Labels are read only by the scorer, never by any request builder. A test asserts that no request contains a label.

## Groups and runs

| Group | How | Calls per document per run |
|---|---|---|
| G2 single-model vote | `ProviderDocumentTyper` (GPT, product config) × 5 → `report.sampling.decide` | 5 |
| G1 single sample | sample 0 of G2 | 0 extra |
| G3 panel, independent | round 0 of the G4 run, majority vote via `verdict.decide_panel` on round-0 outputs | 0 extra |
| G4 panel, discussion | `Moderator(...).run()` + `decide_panel` | 3–9 |
| Baseline | always the most frequent reference type in the evaluated set | 0 |

- `RUNS = 2` independent runs for G2 and G4. G1 and G3 come from those same runs.
- **Reuse of `data/calibration/24q_direct`: not reused.** That run used the direct-typer contract on a `render_full` document, so prompt and document both differ. The decision is recorded in the output.

## Metrics (stability first)

| Metric | Definition | Groups |
|---|---|---|
| **Verdict stability** | share of documents whose verdict type is equal in run A and run B (leaning counts with its type; undecided ≠ anything) | G1, G2, G3, G4 |
| Kind stability | the same for judged/leaning/undecided | G2, G4 |
| Discussion dynamics | rounds used; documents with any change; changes wrong→right / right→wrong / wrong→wrong (vs the reference); round-0 unanimity vs final unanimity | G4 |
| Abstention | abstention rate per vendor and round; fallback count | G3, G4 |
| Reference agreement | exact top-1 = reference; top-3 hit; plus the baseline | all |
| Cost | calls and mean latency per document | G2, G4 |

Results are reported **overall only**. No per-type tables, because several types have a single respondent.

## Code layout

```text
socionics_agent/calibration/panel_ablation.py   # pure: build docs, run groups via injected typer/panelists, score, aggregate
scripts/evaluate_panel_ablation.py              # CLI: --subset frozen|all (default frozen), --runs 2, --workers 2, --out, --fake
```

- **Cache and resume**: `<SOCIONICS_CALIBRATION_DIR>/panel-ablation/<run_id>/<group>/<respondent_id>.json`, written atomically following `calibration/signal_cache.py`. An existing file means the work is done and is never re-called.
  - A failed document goes to `failures.jsonl` and is retried on the next invocation.
  - This directory is git-ignored and holds raw outputs, including quotes.
- **Workers**: documents run in a small thread pool (`--workers`, default 2). Inside a document, the panel already parallelises round 0.
- **Outputs**: `docs/results/panel-ablation.v1.json` and `.md`. They contain aggregates only, plus the decision notes (no reuse of 24q_direct; the subset used; the models; the date). No respondent IDs and no text.

## Cost and time estimate (frozen 20, 2 runs)

- G2: 20 × 5 × 2 = 200 GPT calls.
- G4: 20 × (3 to 9) × 2 = 120–360 calls.
- At about 15 s per round with 2 workers, that is roughly 30–60 minutes.
- The full 77 is about 4× that.
- Start with the frozen 20; extending to all 77 is a separate owner decision.

## Testing

- With fake typer and fake panelists on 3 synthetic records (no real data in tests):
  - all groups and metrics are produced, including a scripted wrong→right change;
  - resume after an interruption makes no duplicate calls;
  - the privacy test on the committed aggregate files passes;
  - no request contains a label.
- `--fake` CLI run writes both output files to a temporary directory.
