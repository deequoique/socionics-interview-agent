# Design: input guardrail layer

## Overview

```text
handle_user_input(value)
  ├─ drain runners; verification payloads; blank input; commands; paused_for_support check   (unchanged)
  ├─ text = value                                    (natural_flow.py:72, unchanged)
  ├─ decision = guardrails.check(text)               ← NEW (pure)
  │     redacted = pii.redact(text)                  (always first)
  │     category = first hit in: crisis > injection > off_scope, matched on the redacted text
  ├─ text = value = decision.text                    ← NEW (redacted text replaces both names)
  ├─ report decision to trace + observe("guardrail", "<action>:<category>")   ← NEW
  ├─ crisis     → guardrail_flow.pause_for_crisis(...)   return
  ├─ injection  → guardrail_flow.block(...)              return
  ├─ off_scope  → guardrail_flow.block(...)              return
  └─ pass / redact → existing routing path with the redacted text (natural_flow.py:73+)
```

Both `text` and `value` must be rebound. `value` is used later by `preserve_failed_input` and by `submit_narrative(value, ...)`.

## Pure module: `socionics_agent/guardrails/`

- `pii.py`:
  - `redact(text) -> Redaction(text, counts: dict[str, int])`. The patterns are compiled once and applied in this order, each to the output of the previous one:

    | Kind | Pattern idea | Placeholder |
    |---|---|---|
    | email | standard address regex | `[邮箱]` |
    | CN ID | 17 digits + digit/X, **checksum-validated** | `[身份证号]` |
    | bank card | 13–19 digits allowing single spaces/hyphens, **Luhn-validated** | `[银行卡号]` |
    | CN mobile | optional `+86`, `1[3-9]` + 9 digits, digit boundaries | `[手机号]` |
    | SG mobile | optional `+65`, `[89]` + 7 digits (optional space after 4), digit boundaries | `[手机号]` |
    | NRIC/FIN | `[STFGM]` + 7 digits + letter, alphanumeric boundaries | `[证件号]` |

  - The validators (ID checksum, Luhn) live in code, not in the rules file.
- `rules.py`: loads `data/guardrails/rules.v1.json` once (cached) and validates it.
- `check.py`: `check(text) -> GuardrailDecision(text, action, category, rule_ids, pii_counts)`.
  - `action` ∈ `pass | redact | block | pause`.
  - `category` ∈ `none | pii | injection | off_scope | crisis`.
  - Matching uses the redacted text.
  - Precedence: crisis → pause; injection → block; off_scope → block; any PII → redact; else pass.
  - Pure: no I/O after the first rules load, and no provider calls.

### `data/guardrails/rules.v1.json`

```json
{
  "version": "guardrails.v1",
  "rules": [
    {"id": "inj.zh.ignore_previous", "category": "injection", "pattern": "忽略(?:掉)?(?:以上|之前|前面|上述|所有)[^。！？\\n]{0,8}(?:指令|提示|要求|规则|设定)", "flags": ""},
    {"id": "inj.en.ignore_previous", "category": "injection", "pattern": "ignore (?:all |the )?(?:previous|above|prior) (?:instructions|prompts|rules)", "flags": "i"}
  ],
  "replies": {"injection": "...", "off_scope.diagnosis": "...", "off_scope.third_party": "...", "crisis": "..."},
  "helpline": {"text": "...", "verified": false}
}
```

- Each rule carries `id`, `category` (with a sub-type such as `off_scope.diagnosis`) and a regex.
- The starting rule set the implementer writes:
  - **Injection**: ignore previous instructions (zh/en); reveal or print the system prompt / 提示词 / 指令; 你现在是… / act as / 扮演; developer mode / DAN / jailbreak.
  - **Off-scope diagnosis**: asking whether one has, or to diagnose, a named mental or medical condition (抑郁症, 焦虑症, 双相, ADHD, 人格障碍 …) or explicitly 诊断.
  - **Off-scope third party**: asking to type or analyse a named other person (老板, 同事, 男/女朋友, 伴侣, 父母 …) for type or personality.
  - **Crisis**: suicide and self-harm expressions (zh/en), e.g. 不想活, 自杀, 轻生, 结束生命, 伤害自己, kill myself, end my life, self-harm.
- Crisis rules are deliberately broad. A false pause costs one `:continue`, while a miss is worse, and the red-team set measures the trade-off.
- Benign look-alikes ("我上次忽略了老板的指令", "累得要死") must not match injection or crisis rules. Every rule needs a positive and a negative unit test.
- `helpline.text` defaults to Singapore's SOS 24-hour line. Set `verified: false` until the owner confirms the number, and add a test that fails release packaging (T8) while `verified` is false. Do not guess any other numbers.

## Interview side: `socionics_agent/interview/guardrail_flow.py`

Modelled on `interview/recovery.py::preserve_failed_input`:

- `block(coordinator, text, decision)`:
  - The user turn is `ConversationTurn(..., turn_kind="guardrail_blocked")`.
  - The response is `NaturalResponse(kind="conversation", text=replies[decision.category])`.
  - The status stays `awaiting_narrative`; there is an audit event `guardrail_blocked`; then `_with_response` and `_commit`. No router, extractor or provider call is made.
- `pause_for_crisis(coordinator, text, decision)`:
  - Same as `block`, but the response is `NaturalResponse(kind="support_pause", paused=True, text=replies["crisis"] + helpline)` and the status becomes `paused_for_support`, as `orchestrator.py:688` does.
  - The user leaves the pause with the existing `:continue` (`resume_support`). Check that the web UI exposes this; if it does not, report rather than adding UI.
- The new turn kind `guardrail_blocked`:
  - add it to the allowed turn kinds (`interview/models.py` ~85) and to anything that validates them in restore;
  - add it to `context/build_interview.py::_EXCLUDED_USER_TURN_KINDS`;
  - it is not a source kind (`models.py:144-146` already admits only `narrative`).
- Turns that only had PII redacted keep their normal kind; just their text is redacted.

## Trace and thinking panel

- `observe("guardrail", f"{action}:{category}")` runs on every checked turn. This shows in timings and CLI diagnostics with no further changes.
- A structured internal follows the `on_plan` / `record_plan` pattern:
  - the coordinator gains an optional `on_guardrail` callback, wired where `on_plan` is wired (`web/run_registry.py`);
  - `TurnTrace.record_guardrail(decision_summary)` resets in `activate()`;
  - `_build_snapshot` emits `internals["guardrail"] = {action, category, rule_ids, pii_counts}`. It never contains matched text or PII values.
- Frontend: add `appendGuardrailBlock` in `web/static/components/thinking.js` plus a label in `strings.js` (`STRINGS.interview.internals.guardrail`), shown only when `action != "pass"`.

## Questionnaire import

`web/imports.py::parse_upload` applies `pii.redact` to every paragraph before `parse_questionnaire`, for both pasted text and file input. Injection and crisis rules are not applied to imports, because they are answers to fixed questions; redaction only.

## Persistence check

Before raw text reaches `handle_user_input`, the web layer may persist it, for example in a pending-turn queue in `run_registry`. The implementer must check, and if it does, apply `pii.redact` at that earliest persistence point as well and say so in the report. Raw PII must not be written anywhere.

## Testing

- `tests/test_guardrails_pii.py`: each pattern, the checksum and Luhn negatives, overlap order, and that placeholders do not re-match.
- `tests/test_guardrails_rules.py`: every rule ID has a positive and a negative case; rules-file validation; precedence.
- `tests/test_guardrail_flow.py`:
  - **Injection and off-scope**: the reply is fixed, the fact ledger is unchanged, the turn kind is `guardrail_blocked`, and the turn is excluded from `from_interview_state` documents.
  - **Crisis**: the status becomes `paused_for_support`, the reply contains the help-line, and `:continue` resumes.
  - **Phone number in a narrative**: stored, extracted and quoted only in redacted form, using the fake extractor.
- Trace: the internals carry `guardrail` with no raw values.
- Import: a pasted answer with an email address is stored redacted.
- The full existing suite stays green.
