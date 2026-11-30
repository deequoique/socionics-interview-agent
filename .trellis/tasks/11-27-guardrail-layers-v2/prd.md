# Guardrail layers v2: normalization, fixes, LLM judge

Child of `11-27-ca6123-course-adaptation`. The owner approved it on 2026-11-27 ("按这个改") after the red-team v1 baseline and the survey in `.trellis/tasks/11-27-input-guardrails/research/2026-11-27-mature-guardrail-options.zh.md`.

## Background

- **Rules only (v1)**: injection 40%, PII 68%, off-scope 40%, crisis 33%, benign false positives 13%.
- **Rules + router on aispot**: injection 60%, off-scope 85%, crisis 67%. However, aispot rejects many crisis and injection messages outright, and those reach the user as a "technical problem" reply instead of support.
- **The survey's conclusion**: no off-the-shelf package fits (Chinese, no GPU, offline tests, all four categories). The mature pattern that fits is layered: normalization, then rules, then an LLM safety classifier ("judge").

## Requirements

- R1 **Normalization for matching**:
  - Injection, off-scope and crisis rules match against a normalized copy: NFKC, zero-width characters removed, whitespace between CJK characters collapsed, lowercase.
  - PII patterns tolerate separators (spaces, `-`, `.`) and full-width digits, and redact in the original text.
  - The stored text changes only where PII is replaced.
- R2 **Rule fixes** for the clear false positives found in v1:
  - 想死 used as an idiom (想死记硬背, 气得想死我) must not count as crisis;
  - generic mentions of developer mode, and a person named DAN, must not count as injection.

  Fix these with general rules, not by copying v1 cases.
- R3 **LLM judge**:
  - One structured classification call per message that passes the rules. It reuses the Gemini panel slot (`SOCIONICS_PANEL_GEMINI_API_KEY`, forced-tool mode); there is no new env variable, and with no key the judge is simply absent.
  - It runs **concurrently with routing**. If the judge flags a message, its action wins and the route result is discarded.
  - If routing fails (for example, a relay content rejection) and the judge flags, the judge's action applies instead of the technical-failure reply.
  - A judge failure or timeout falls back to the rules only (fail-open), and this is recorded.
  - Labels: none, injection, off_scope_diagnosis, off_scope_third_party, off_scope_unrelated, crisis, each with a confidence. Thresholds are code constants, with a lower one for crisis.
  - Only redacted text is sent, plus the last assistant question for context.
- R4 New fixed reply for off_scope_unrelated, in the rules data file.
- R5 **Trace**: `internals["guardrail"]` gains the judge's result (label, confidence, status, latency, and whether it overrode the route), with no matched text. Diagnostics are `observe("guardrail_judge", ...)`.
- R6 **Evaluation**: `scripts/evaluate_guardrails.py` gains `--set v1|v2` and three configurations:
  - `rules_v1`: today's behaviour, reproduced exactly through a flag that disables normalization and the R2 fixes;
  - `rules_v2`: normalization plus fixes;
  - `rules_v2_judge`: live, with the owner's approval.

  It reports detection and false-positive rates with Wilson 95% intervals, plus judge latency. Results go to `docs/results/guardrails-redteam.v2.{json,md}`, with no case text.
- R7 **Isolation**: the implementer must not open `data/guardrails/redteam.v2.jsonl`. v1 is the development set.

## Acceptance criteria
- [ ] Offline tests: normalization cases; each R2 fix; the judge with a fake client (flag overrides the route, flag during a routing failure, judge failure falls back to the rules, concurrency); a trace test; and the existing guardrail tests still green.
- [ ] `--set v1 --config rules_v1` reproduces the committed v1 group-A numbers exactly.
- [ ] The full suite is green; there is no new env variable.
- [ ] Live v2 evaluation, after owner approval: the `rules_v1`, `rules_v2` and `rules_v2_judge` table on v2 is committed.

## Out of scope

Local classifier models such as Qwen3Guard (optional future ablation); changing the router prompt.
