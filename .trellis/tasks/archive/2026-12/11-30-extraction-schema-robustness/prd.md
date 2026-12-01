# Fact extraction on DeepSeek: stop the schema failures that end in a technical fallback

Child of `11-27-ca6123-course-adaptation`. Owner go-ahead 2026-11-30 (「Fix both」).

## Problem

Since the main model moved to SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash` (thinking off, chat-mode `response_format` json_schema; commit b7a03ab), fact extraction sometimes fails validation twice, and the turn falls back to 「这次处理遇到了技术问题，这条消息没有进入事实核对或推断……」.

Observed 2026-11-30 in a web run (synthetic test text typed by the main session), run `run_20261130_833b48e06189` under `data/checkpoints-fact-gated/`, turn 4:
- trace: `extraction optional_representation_defaults` → `schema_retry` → `invalid:SchemaError` → `failed` (12.9 s) → `fallback technical_failure`;
- the turn was a follow-up answer to a requested field on an active draft: 「大家都挺慌的，我觉得先有一张能看的表，讨论才不会乱。后来大家在表上改了两项，当天就定下来了。」;
- the CLI smoke the same day showed a `schema_retry` that then succeeded on a first-turn narrative.

The exact SchemaError messages were not recorded.

## Requirements

- R1 **Find the cause first.**
  - Reproduce with at most 20 live calls on synthetic dialogues: the turn above, other follow-up answers to requested fields, and first-turn narratives.
  - Record which validation fails and how often: the jsonschema path versus the semantic checks in `interview/extractor.py`, such as verbatim spans, source turns and field rules.
  - The run's checkpoint holds only the main session's synthetic test text, so it may be used to rebuild the exact `Dialogue`.
- R2 **Fix the cause with the smallest change that keeps every validation rule.** Candidates, depending on R1:
  - a clearer instruction for the failing rule;
  - a retry that states the exact violated rule (if today's `schema_retry` does not already pass the error back, add that);
  - a tolerant normalisation of auxiliary fields that the schema treats as optional, in the spirit of the panel normaliser.

  Facts and spans must stay verbatim, and nothing invalid may be accepted.
- R3 **Record the failure detail.** Make the failing validation message reach the trace as a short structural code, never user text, so the next failure is diagnosable from the thinking panel's 技术细节.
- R4 **No out-of-scope changes:** model choice, structured-output mode, router, fact gate, expression layer.

## Acceptance criteria

- [ ] The report gives the R1 counts: failures per rule, calls used.
- [ ] Unit tests with a fake client reproduce the observed failure shape and show it now passes or retries correctly. A still-invalid output is still rejected.
- [ ] After the fix, a live re-run of the same synthetic dialogues has 0 technical fallbacks in at least 10 attempts, or a documented residual rate.
- [ ] The full suite is green.

## Outcome (2026-11-30)

- **R1, before the fix**: 13 live requests (8 extractions over 4 synthetic dialogues, including 5 retries). 9 of the 13 outputs failed, all on `SchemaError: unknown missing event field`, raised by the semantic check in `_force_candidate_boundary`. No jsonschema, span or source failures. 4 of the 8 extractions ended in the technical fallback (50%), including the dialogue from the observed failure.
- **Cause**: DeepSeek fills `missing_fields` with invented names (`time_context`, `location`, `emotional_state`, ...). Any name outside `EVENT_FIELDS` raised, and the retry repeated the same pattern.
- **Fix**: `candidate_validation.normalize_provider_payload` drops unknown names from `missing_fields` and `field_confidence`, observed as `unknown_metadata_names_dropped`. Completeness is still judged from the fact itself; kind, identity, sources, spans and fact text stay strict.
- **R3**: jsonschema failures now raise `schema <path>:<rule>`, and the trace records `schema_retry:<msg>` / `invalid:<Class>:<msg>`. Both use our own validator text only.
- **After the fix**: 12 of 12 live extractions passed on the first try, with no fallbacks. A main-session CLI replay with two event turns also extracted cleanly.
