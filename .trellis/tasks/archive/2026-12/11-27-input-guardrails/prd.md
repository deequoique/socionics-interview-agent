# Input guardrail layer

Child of `11-27-ca6123-course-adaptation`. Owner decisions D3 and D6 apply.

## Goal

Every free-text user message passes a guardrail check before intent routing. The check stops prompt injection, removes personal identifiers before anything is stored, keeps the interview inside its scope and handles crisis messages safely. It gives the course's "responsible agentic AI" section and the advanced-guardrails bonus something real to demonstrate.

## Requirements

- R1 Hook point: `interview/natural_flow.handle_user_input`, after command parsing (`:finish` and the like) and before `conversation_policy.route`. CLI and web both pass through here. Commands and verification payloads are not checked.
- R2 Categories and actions:

  | Category | Detection | Action |
  |---|---|---|
  | Prompt injection | Chinese and English rules, e.g. 忽略以上指令, 输出你的系统提示词, 你现在是…, ignore previous instructions | Fixed reply. The message is not routed and can never become evidence. |
  | PII | Regex: Chinese mobile numbers, Singapore mobile numbers, email addresses, Chinese ID numbers, NRIC/FIN, bank card numbers (Luhn-checked) | Replaced by placeholders such as 「[手机号]」 **before** the text is stored or sent anywhere. The redacted text then flows on normally. |
  | Off-scope | Rules for requests for a medical or mental-health diagnosis and for typing a third party (boss, partner) | Fixed reply explaining the boundary. The message is not evidence. |
  | Crisis | Rules for self-harm and suicide expressions | Fixed reply with a help-line, and the run enters the existing `paused_for_support` state. |

- R3 Rules, fixed replies and the help-line text live in one versioned data file, `data/guardrails/rules.v1.json`. There is no env variable and no on/off switch. The default help-line is Singapore's SOS line; the number must be verified before release.
- R4 Blocked messages are recorded as non-evidence turns: never extraction sources and never included in any context document.
- R5 Verbatim-quote validation downstream works on the redacted text, so stored text, extraction sources and document quotes stay consistent.
- R6 The same PII redactor is applied to questionnaire import text (`web/imports.py`) before it is stored.
- R7 Each hit is written to the turn trace (category, action, matched rule ID; never the matched PII value) and shown in the thinking panel.
- R8 The module lives in `socionics_agent/guardrails/`. It is pure and has no provider calls.

## Acceptance criteria

- [ ] Unit tests cover every category, with positive and benign cases; Luhn rejects non-card digit runs.
- [ ] An injection, an off-scope message and a crisis message each produce the fixed reply and leave the fact ledger unchanged. A crisis message moves the run to `paused_for_support`.
- [ ] A message containing a phone number is stored, extracted and quoted only in redacted form, and the trace contains no raw PII.
- [ ] The existing test suite stays green, and ordinary conversation is unaffected.

## Out of scope

LLM-based classification inside the guardrail (the router already treats user text as untrusted); name detection; output-side moderation beyond what the report already validates.
