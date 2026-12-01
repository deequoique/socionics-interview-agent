# Implement: dynamic few-shot for intent routing

Read `prd.md`, then `design.md`. No env variables, no live provider calls, no commits.

## Checklist

1. [ ] Draft `data/fewshot/route_examples.v1.jsonl` (11 kinds × 10) and `route_eval.v1.jsonl` (11 × 8), synthetic Chinese with a few English lines, covering the boundaries listed in the design. **The owner reviews them before the live evaluation.**
2. [ ] `interview/route_examples.py` (loader, validation, selection) plus `tests/test_route_examples.py`.
3. [ ] Router changes in `conversation_provider.py` plus the extended provider tests.
4. [ ] Trace: the callback, `record_route_examples`, the snapshot key, the run_registry wiring, the thinking-panel block. If T2 has landed, reuse its callback style.
5. [ ] `scripts/evaluate_route_fewshot.py` with `--fake`, plus its test.

## Validation

```bash
python3 -m unittest tests.test_route_examples tests.test_conversation_provider -v
python3 scripts/evaluate_route_fewshot.py --fake --out /tmp/route-fewshot-check
python3 -m unittest discover -s tests
```

## Review gate

Report back:
- the per-kind counts in both files;
- five sample example lines;
- one full few-shot request JSON, with the user text replaced by "...";
- the full-suite result.

## Rollback

Construct the policy with `examples=None` at the single construction site, which restores today's behaviour exactly.
