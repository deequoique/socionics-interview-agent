# Implement: input guardrail layer

Read `prd.md`, then `design.md`. No env variables, no provider calls, no commits.

## Checklist

1. [ ] `guardrails/pii.py` plus `tests/test_guardrails_pii.py`.
2. [ ] `data/guardrails/rules.v1.json` (with `helpline.verified: false`), `guardrails/rules.py`, `guardrails/check.py`, plus `tests/test_guardrails_rules.py`.
3. [ ] Turn kind `guardrail_blocked`: `interview/models.py` validation and restore; `context/build_interview.py` exclusion.
4. [ ] `interview/guardrail_flow.py` (`block`, `pause_for_crisis`) and the hook in `interview/natural_flow.py`, rebinding both `text` and `value`.
5. [ ] Trace: the `observe` call, the `on_guardrail` callback, `TurnTrace.record_guardrail`, the `_build_snapshot` key, and the `run_registry` wiring.
6. [ ] Thinking panel: `appendGuardrailBlock` and the strings label.
7. [ ] Import redaction in `web/imports.py`, plus the persistence check from design §"Persistence check".
8. [ ] `tests/test_guardrail_flow.py` plus trace and import tests.

## Validation

```bash
python3 -m unittest tests.test_guardrails_pii tests.test_guardrails_rules tests.test_guardrail_flow -v
python3 -m unittest discover -s tests
```

## Review gate

Report back:
- the rule list (ID and one example match each);
- the earliest point where raw user text is persisted, and what you did about it;
- whether the web UI lets a user leave `paused_for_support`;
- the full-suite result.

## Rollback

The hook is one block in `natural_flow.py` plus a new turn kind. To roll back, remove the hook and keep the turn kind, so that checkpoints written meanwhile still restore.
