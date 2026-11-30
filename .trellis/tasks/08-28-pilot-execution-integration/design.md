# Formal frozen B0 versus A1 Pilot design

## Run order

1. Load and validate the frozen visible/labels/manifest/metadata cohort.
2. For each case, call B0 once with the complete 24Q visible case.
3. Run current A1 with a per-run checkpoint identity and the existing threshold/Quadra policy.
4. Score both arms privately using the evaluator label and shared pair ID.
5. Write private and safe projections atomically, then review identity, failure, and privacy invariants.

## Stop and recovery

A1 may stop before q24 only when the current runtime latches after score convergence and a consistent high-confidence Quadra assessment. Otherwise it continues; q24 unresolved runs finalize as `insufficient_information`. An interrupted A1 run may resume from its local checkpoint, but a changed model, policy, tool schema, question bank, or Quadra registry is a failure, not a migration.

## Review

The result is a measurement artifact, not a prompt or rule update. Go means the run is internally valid and safe to inspect. No-Go means execution integrity failed; it does not turn a model error into a code change automatically.
