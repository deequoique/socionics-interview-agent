# Evidence Scoring and Convergence — Implementation Plan

> Planning artifact only. Do not start implementation until the user reviews and explicitly approves this plan.

## 1. Freeze baseline and scoring contracts

- [ ] Record current 63-test, compileall and BaseFullReplay 24Q smoke baseline.
- [ ] Inventory every existing experimental scoring field and branch in constants, schemas, tools, protocol, loop, CLI and tests.
- [ ] Freeze names/versions for `ScoredFullReplayPolicy`, `ThresholdStopPolicy` and the scoring tool protocol.
- [ ] Add focused contract tests proving BaseFullReplay remains non-scoring and checkpoint-compatible.

Validation:

```bash
python3 -m unittest tests.test_policy tests.test_tool_loop
python3 -m socionics_agent tool-check
```

Rollback point: no runtime behavior change; only tests/contracts.

## 2. Add durable score and convergence schemas

- [ ] Add validated score-application and convergence-snapshot schema types.
- [ ] Add append-only histories plus optional first-convergence record to `RunState`.
- [ ] Preserve round-trip, safe-output and reasoning-output separation.
- [ ] Add checkpoint compatibility tests for missing/new fields and policy identity mismatch.

Focused validation: schema construction, serialization, invalid delta/config, no answer text leakage.

Rollback point: new fields remain unused by BaseFullReplay.

## 3. Implement shared evidence-scoring rules

- [ ] Centralize sign/effect/scope/reason validation outside concrete stop policies.
- [ ] Resolve every cited evidence item to source answer IDs.
- [ ] Enforce atomic `candidate × answer` dedup across same evidence, regenerated evidence, mixed old/new evidence and repeated calls.
- [ ] Append deterministic score applications and update candidate totals only after full validation.
- [ ] Derive leader, runner-up, ties, margin, stability, alignment blockers and threshold state after analyzed batches.

Focused validation: positive/negative direction matrix, ambiguous evidence, multi-evidence atomicity, transaction rollback, idempotency.

Rollback point: shared rules are not selected by BaseFullReplay.

## 4. Add ScoredFullReplayPolicy

- [ ] Provide scoring tool definitions and policy state summary.
- [ ] Reuse durable batch-analysis gates; allow zero-score ambiguous batches through explicit open discrimination.
- [ ] Record convergence after each analyzed batch and first counterfactual convergence.
- [ ] Continue accepting follow-up questions after convergence until all 24Q are completed.
- [ ] Require final complete ranking but do not force ranking order mechanically from scores.

Focused validation: steady convergence, no convergence, ranking conflict, post-convergence reversal, 24Q completion.

Rollback point: callers can continue selecting BaseFullReplay.

## 5. Add ThresholdStopPolicy

- [ ] Reuse the exact scoring rules and convergence snapshot contract.
- [ ] On convergence, transition to finalizing and reject further `ask_questions`.
- [ ] Accept `score_threshold_reached` only when current convergence remains valid.
- [ ] Require complete 16-type ranking whose Top-1 matches the unique active score leader.
- [ ] Fall back to normal 24Q completion when threshold is never reached.

Focused validation: threshold boundary, stable-batch boundary, tie/excluded leader/ranking mismatch, q24 fallback.

Rollback point: disable Threshold policy selection without altering score ledgers or FullReplay.

## 6. Wire protocol, loop, CLI and synthetic fixtures

- [ ] Freeze a new scoring protocol version and text.
- [ ] Make ToolLoop construction validate policy/protocol compatibility explicitly.
- [ ] Add a CLI/smoke entry that selects policy without changing the existing `tool-check` default.
- [ ] Add deterministic `steady_convergence`, `reversal_after_convergence` and `ambiguous_no_convergence` adapters/fixtures.
- [ ] Save complete JSON output with score/convergence histories as the audit source of truth.
- [ ] Add a deterministic Markdown trace renderer driven by the persisted structured state, not a second mutable log model.
- [ ] Render one readable section per batch with observations, score before/after, leaders, convergence blockers and next action, retaining stable IDs for JSON lookup.
- [ ] Keep the default Markdown safe: no answer text or hidden label; support an explicitly authorized local-detail projection through references rather than duplicated state.
- [ ] Print a concise CLI completion summary with Top-4, first convergence, reversal count, stop reason, JSON path and Markdown path.

Validation examples (exact CLI names finalized during implementation):

```bash
python3 -m socionics_agent scoring-check --mode full-replay --scenario steady --output data/runs/scoring-steady.json
python3 -m socionics_agent scoring-check --mode threshold-stop --scenario steady --output data/runs/scoring-threshold.json
python3 -m socionics_agent scoring-check --mode full-replay --scenario reversal --output data/runs/scoring-reversal.json
```

No network and no real questionnaire data.

## 7. Quality gate and review

- [ ] Run focused policy/tool/schema/loop tests.
- [ ] Run the full unit suite and compileall.
- [ ] Re-run unchanged BaseFullReplay smoke and compare its safe summary.
- [ ] Run all scoring synthetic scenarios and inspect persisted histories.
- [ ] Verify JSON and Markdown describe the same batch order, score deltas, first convergence, reversals and final result.
- [ ] Verify every Markdown score/convergence row links back to stable IDs and that safe summaries contain no answer text or reference label.
- [ ] Snapshot-test stable Markdown ordering so logs remain meaningfully diffable.
- [ ] Independently review evidence dedup, transaction rollback, policy leakage, checkpoint resume and ranking/score disagreement.
- [ ] Update the Assessment Policy Runtime spec with the implemented scoring contract.
- [ ] Commit only after review passes; do not run a real OpenAI/IEE smoke in this task.

Final validation:

```bash
python3 -m unittest discover -s tests
python3 -m compileall socionics_agent tests
python3 -m socionics_agent tool-check
```

## Risky files / review focus

- `socionics_agent/policy.py`: policy ownership and stop transitions.
- `socionics_agent/tools.py`: transaction boundary and duplicate scoring.
- `socionics_agent/schemas.py`: checkpoint round-trip and safe serialization.
- `socionics_agent/loop.py`: policy/protocol binding and resume behavior.
- `socionics_agent/protocol.py`, `constants.py`: version isolation.
- `socionics_agent/cli.py`: preserving existing smoke defaults.
- trace renderer/output module: remaining a pure projection of validated run state and preserving privacy boundaries.

## Before task activation

- [ ] User reviews and explicitly approves the latest PRD/design/implementation summary.
- [ ] Exact scoring policy/protocol names are frozen.
- [ ] Initial synthetic config values are recorded as experimental, not calibrated.
- [ ] `implement.jsonl` and `check.jsonl` validate with real spec/research entries.

## Review remediation gate

> Added after the first independent review. These items block commit and task completion.

### A. Stop-state correctness

- [ ] Add a failing regression proving ThresholdStop cannot be unlocked by a later ranking mismatch or phase mutation.
- [ ] Persist a durable threshold-stop latch once convergence is accepted; reject all later `ask_questions` while preserving finalization recovery.
- [ ] Add mismatch, soft-excluded, reintroduced and tie stability tests.
- [ ] Reset stable leader batches whenever the current leader is not uniquely valid, active and ranking-aligned.

### B. Checkpoint integrity

- [ ] Route score applications and convergence snapshots through their validated schema types in `RunState.from_dict` and serialization.
- [ ] Validate `first_convergence` membership and candidate score/scored-answer/history consistency.
- [ ] Reject malformed candidate, delta, score arithmetic, ID references and contradictory ledger checkpoints.
- [ ] Verify normal resume does not repeat a score application.

### C. Trace correctness

- [ ] Add fault-injection coverage for failure during the second artifact replacement.
- [ ] Roll back or restore the first target so JSON and Markdown cannot finish as a mismatched pair.
- [ ] Include the score reason in Markdown.
- [ ] Render tied leaders explicitly with equal runner-up score and zero margin.
- [ ] Compare JSON and Markdown score/convergence facts in tests.

### D. Final gate

- [ ] Run focused scoring tests, full tests and compileall.
- [ ] Run BaseFullReplay, steady FullReplay, steady ThresholdStop, reversal and ambiguous smokes.
- [ ] Send the six original findings to an independent reviewer for CLOSED/OPEN verification.
- [ ] Do not commit or archive until all six findings are CLOSED.

## Completion evidence

- Independent review: all six findings CLOSED.
- Focused scoring tests: 19/19 passed.
- Full test suite: 82/82 passed.
- Scoring + runtime focused review suite: 43/43 passed.
- `compileall`: passed.
- BaseFullReplay smoke: 24/24 completed with no scoring regression.
- Scored FullReplay steady: 24/24; first convergence at q6; replay continued.
- ThresholdStop steady: stopped at 6/24 with durable question latch.
- Reversal scenario: completed 24/24 and recorded one leader reversal.
- Ambiguous scenario: completed 24/24 with zero score applications and `insufficient_information`.
- No real provider or real questionnaire data was used.
