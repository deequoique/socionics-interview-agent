# Formal frozen B0 versus A1 execution plan

## Preflight

- [ ] Validate the frozen 20-case cohort and metadata identity;
- [ ] Confirm `.env` provides model credentials without printing secrets;
- [ ] Create gitignored run/checkpoint directories and record model/policy identity.

## Execution

- [ ] Run B0 and current A1 for every frozen case with stable pair IDs;
- [ ] Continue after classified provider/runtime failure while preserving the pair;
- [ ] Write evaluator-private and safe reports atomically.

## Review

- [ ] Verify case counts, labels, manifest digest, model versions and A1 runtime identity;
- [ ] Verify no label/answer/source leakage in requests and safe artifacts;
- [ ] Review A1 early stops, Quadra conflicts, q24 uncertainty and failure categories;
- [ ] Produce Go/No-Go report without changing runtime or dataset.

## Validation

- [ ] Run no-network unit/synthetic checks after execution;
- [ ] Preserve all raw local checkpoints under gitignored paths;
- [ ] Archive this task only after the report and review are complete.

## Runtime stabilization update (2026-08-30)

- Quadra model input now uses registered `observable_features`; axis IDs and
  polarities are runtime-derived and absent from the v5 provider schema.
- Quadra assessment exposes `gate_eligible`; mixed/opposed signals lower
  confidence and remain in diagnostics without automatically blocking a gate.
- The Quadra registry is now version `0.2.0`, so existing checkpoints must not
  be resumed across this identity change.
- Information-element theory is isolated in `information-theory-rules.v0.1.json`,
  `information_theory.py`, and its reference document. The model reports only
  observable information features; runtime derives elements and dimensional
  evidence separately from Quadra.

## Execution log (2026-08-30)

- The first formal attempt was invalid before scoring: the provider rejected
  the B0 schema's unsupported `uniqueItems` keyword and the A1 tool schema's
  incomplete `required` list. Both compatibility issues were fixed and the
  adapter/unit suite passed (`35` tests); a synthetic smoke confirmed B0 and
  two A1 provider turns returned successfully.
- A new formal attempt was authorized but could not start because the local
  proxy returned `503 auth_unavailable` (all three configured accounts were
  unavailable). No valid accuracy result exists; the task remains No-Go until
  the provider account pool recovers and a fresh run completes.
- The throttled low-reasoning attempt was stopped at the user's request after
  9 paired cases completed and case 10 A1 was mid-run. A partial audit was
  generated at `data/runs/pilot-b0-a1-20260830-rerun07-partial.*`; it is not a
  20-case result and must not be used as a release decision.
