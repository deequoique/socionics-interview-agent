# Design: report generation

## 1. Pipeline

```text
RunCompletedHook(run_id)
  → reports.status = pending
  → ReportRunner worker:
      load InterviewState from the private store (resume-safe load, read only)
      load import.json (if any)
      document = merge(from_import(...), from_interview_state(...))
      context  = render_full(document, label_policy="mask", budget_chars=config.context_budget_chars())
      samples  = [typer.infer(request) for _ in range(N)]     # each under measured("report_sample")
      verdict, candidates = sampling.decide(samples, min_share)
      reasons  = reasons.select(samples, verdict, document, context.manifest)
      report   = builder.build(...)  → report.json (atomic write, 0600)
      reports.status = ready
```

The runner is a single-worker `ThreadPoolExecutor` mirroring `JudgeRunner`; a `RunCompletedHook` only enqueues. Retries use attempts stored in the table, so a crash mid-generation is resumed at startup by re-enqueueing `pending`/`running` rows.

## 2. Typer

`ProviderDocumentTyper.from_env()` follows `ProviderJudge`/`ProviderDirectTyper` (OpenAI client, `responses.create` with `json_schema` strict format, `store=False`). The system instruction asks for a Socionics type ranking with reasons quoted verbatim from the document; it is a constant with a `contract` version string that lands in provenance. `DeterministicDocumentTyper(function=...)` for tests.

## 3. Sampling and reasons

Pure functions with explicit inputs/outputs so they are trivially testable:
- `decide(samples, min_share) -> (Verdict, [Candidate])`.
- `select(samples, verdict, document, manifest) -> [Reason]`: verbatim check via `locate_verbatim_span(context_text, quote)`; segment reference by mapping the located offset back to the manifest's segment spans; frequency = number of samples containing an overlapping quote.

## 4. Wording

`texts_zh.py`: verdict labels (`判定为` / `倾向于` / `未能判定，候选为`), the sample-count sentence, and two caveats (self-report basis; stability improves with a retest). No dynamic composition by a model.

## 5. Tradeoffs

- Vote share as probability is honest and directly measures judge stability; a calibrated probability would need labelled runs the product does not have yet.
- Reading raw text rather than the observation profile follows the calibration findings (direct reading outperformed the observation judge); the runtime's own verdict stays available for comparison in the thinking panel.

## 6. Rollback

Additive package, router, migration and hook; disabling `SOCIONICS_REPORT_ENABLED` turns generation off without code changes.
