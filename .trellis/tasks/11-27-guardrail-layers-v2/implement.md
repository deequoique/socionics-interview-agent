# Implement: guardrail layers v2

Read `prd.md`, then `design.md`.

**Do not open `data/guardrails/redteam.v2.jsonl`.** v1 is the development set. No env variables, no live calls, no commits.

## Checklist
1. [ ] `guardrails/normalize.py` plus tests.
2. [ ] `pii.py` separator and full-width support plus tests.
3. [ ] `rules.v2` data (keep the v1 file for legacy), the R2 fixes, `check(..., legacy=)`, plus a legacy reproduction test against the committed v1 numbers.
4. [ ] `guardrails/judge.py`, the factory wiring, the coordinator `guardrail_judge` parameter, the concurrent flow in `natural_flow.py`, and the new off_scope_unrelated reply.
5. [ ] Trace and thinking panel judge line.
6. [ ] `evaluate_guardrails.py` with `--set` and `--config`, Wilson intervals and judge latency. `rules_v2_judge` requires `--live`.
7. [ ] Run offline: `--set v1 --config all` without `--live` (rules_v1 and rules_v2 only), and report the v1 dev-set improvement. Do NOT run on v2.

## Validation

```bash
python3 -m unittest tests.test_guardrails_pii tests.test_guardrails_rules tests.test_guardrail_flow tests.test_guardrail_redteam -v
python3 -m unittest discover -s tests
```
