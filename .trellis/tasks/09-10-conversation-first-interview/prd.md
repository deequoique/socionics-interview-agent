# Conversation-first interview with optional fact extraction

## Goal

Keep evidence strict while allowing natural conversation independent of fact
extraction, event completeness, or pending confirmation.

## Requirements

- Open with one concrete everyday question, with no assumption that the user
  has a matching experience. Allow changing topic without penalty.
- Handle requests for ideas, explanations, uncertainty, refusal, and ordinary
  conversation before deciding whether extraction is appropriate.
- Accept fragments and ask one grounded follow-up at a time. Never invent
  missing context, motives, or outcomes to complete an event.
- Use contextual curiosity and flexible expression, not merely more templates,
  games, or personality suggestions.
- Confirm naturally without IDs or JSON; bind assent to one presented version.
- Preserve confirmed-facts-only inference, provenance, privacy, persistence,
  and explicit verification APIs. Leave legacy 24Q paths unchanged.

## Acceptance Criteria

- [ ] Opening asks one concrete question, not a multi-field checklist.
- [ ] Pure conversation, including paraphrased idea/explanation/topic requests,
  receives relevant replies without calling extraction or theory.
- [ ] Conversation works while candidates are pending without implicit ledger edits.
- [ ] A short purchase fragment continues with one relevant question, not an
  incomplete-candidate confirmation dead end.
- [ ] Multiple turns build one event without merging unrelated events.
- [ ] Natural assent confirms only one current displayed version; stale or
  ambiguous assent and candidate queues cannot cause batch confirmation.
- [ ] Natural correction creates a revised version for renewed confirmation.
- [ ] Resume preserves topic, drafts, and confirmation scope; assistant and
  conversation-control text cannot become independent evidence.
- [ ] CLI delegates to coordinator routing without an ID/JSON gate.
- [ ] Tests cover multi-turn behavior, privacy, failures, interruption, and correction.

## Notes

- The task is in progress. The user approved the 2026-09-18 resilience revision
  and authorized implementation without another planning gate.
- Conversation fails open with honest technical fallback; evidence fails closed.
  Preserve failed input privately, never silently reuse it as evidence, and avoid
  repeated clarification traps or unbounded provider chains.
- Track not-asked, unknown, declined and not-applicable fields independently of
  substantive completeness. Ask at most once per field/scope unless reopened.
  Unknown motives may remain an empty list, never evidence of absent motives or
  personality. Unresolved required fields may remain deferred indefinitely.
  Record an unavailable status only for an explicit answer to that field;
  emotional support or a pause request must preserve the draft without inventing
  an unknown value.
- Preserve multiple event scopes, current-draft corrections, explanatory
  continuity and suspend/resume state. Assent binds the displayed target, not
  hidden queue size. Ordinary English is not a management command.
- Record privacy-safe stage failures, normalization, bypasses, latency and calls.
  Broad paid evaluation is excluded until the main coordinator authorizes it;
  a bounded synthetic live contract smoke does not establish semantic quality.
