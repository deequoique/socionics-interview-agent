# Multi-model review panel (GPT, Claude, Gemini)

Child of `11-27-ca6123-course-adaptation`. Owner decisions D1, D3, D4, D5 and D7 there apply.

## Goal

Replace the report stage's "one model, five independent samples, vote" with a panel of three vendors' models. The panelists type the respondent independently, discuss anonymously for at most two rounds and then vote. The panel is the project's multi-agent centrepiece for the course video, and it should reduce single-model systematic bias in the final verdict.

## Ordering

Starts after `11-26-structured-output-tool-mode` lands, because GPT goes through the relay that needs forced-tool structured output. The scribe (`11-27-report-scribe`) and the ablation (`11-27-panel-ablation-eval`) consume this task's output.

## Requirements

### Panel document (D5)

- R1 Add a panel render of the existing `SubjectDocument` in `socionics_agent/context/render.py`. The existing `render_full` output must stay byte-identical.
  - Every interview user turn is preceded by the assistant turn that prompted it, labelled 「提问（不是证据）」. The interview builder must therefore carry that question text; today it keeps user turns only.
  - Probe tags (「回应探针: …」) are removed from user-turn headers.
  - Questionnaire answer headers lose 元素 / 题面要求 / 可自然观察 but keep the question text.
  - Type codes stay masked (`context/labels.py`), and accepted facts stay in.
  - Budget trimming drops a question together with its answer, never one without the other.

### Relay probe (2026-11-27, aispot, 9 calls, owner-approved)

| Vendor / model | Responses + `text.format` | Chat + `response_format` json_schema | Chat + forced tool |
|---|---|---|---|
| GPT `gpt-6.1-sol` | 400 「请求被拒绝」 | **valid** (2.5 s) | 400 「请求被拒绝」 |
| Gemini `gemini-3.8-flash` | empty output | empty output | **valid** (4.9 s) |
| Claude `claude-sonnet-5-5` | 500 not implemented | ignored: JSON in a code fence, enum casing wrong | 400 forced `tool_choice` unsupported ("use auto or none") |

Follow-up probe (same day, 3 calls, owner-approved):

| Call | Result |
|---|---|
| GPT Responses, plain text | valid (3.2 s) |
| GPT Responses + forced strict tool (the product's current `tool` mode) | 400 「请求被拒绝」 |
| Claude Chat + one strict tool, `tool_choice: "auto"` | **valid** (4.0 s) |

Consequences:
- Every panelist goes through Chat Completions. Each vendor's structured mode is a code constant:
  - GPT: `response_format` json_schema;
  - Gemini: a forced tool;
  - Claude: a single tool with `tool_choice: "auto"` and an instruction to call it.
- The Claude mode does not guarantee a tool call, so code-side validation plus one repair attempt (R3) is mandatory.
- On aispot, GPT's Responses API answers plain requests but rejects any structured mechanism, both `text.format` and tools. The product runtime, which sends Responses requests in `json_schema` or `tool` mode, therefore cannot run on aispot as is. See the parent task for the decision this needs.

### Panelists

- R2 Three panelist slots, defined as code constants in `socionics_agent/report/panel/`:
  - GPT: through the existing shared client factory, so `OPENAI_*` and the structured-output mode apply.
  - Gemini: `SOCIONICS_PANEL_GEMINI_API_KEY`. The owner's Gemini access is a separate key on the same OpenAI-compatible relay as GPT (aispot, 2026-11-27), so the base URL defaults to `OPENAI_BASE_URL`. An optional `SOCIONICS_PANEL_GEMINI_BASE_URL` overrides it if Gemini ever moves to another relay.
  - Claude: `SOCIONICS_PANEL_CLAUDE_API_KEY`, also on aispot, with the same rule (optional `SOCIONICS_PANEL_CLAUDE_BASE_URL`, otherwise `OPENAI_BASE_URL`). Model choice is still open; Gemini only offers `gemini-3.8-flash`, so pick tiers of comparable strength.

  Model names and the API style (Responses or Chat Completions, decided by the smoke test) are commented constants. A slot whose key is not set is simply absent; there is no panel on/off switch.
- R3 All panelist output is validated in code against the round's JSON schema, whatever the provider supports natively. An invalid output gets one repair attempt that is told the validation error. If it is still invalid, the panelist abstains for that round.

### Protocol

- R4 Round 0 is independent: each panelist sees only the panel document. It outputs its top-3 types with probabilities (summing to ≤ 1) and reasons, and each reason quotes the document verbatim.
- R5 Rounds 1–2 are the discussion. Panelists are labelled A/B/C in an order fixed per run, and vendor names are never shown to them. Each panelist sees the others' latest top-3 and reasons and answers keep or change. A change must cite the persuading quote or the other panelist's reason ID. A panelist may also dispute another's quote.
- R6 The moderator is deterministic code, not an LLM. It stops when every valid panelist's top-1 agrees or after round 2.
- R7 Verdict:
  - 3-0 → judged.
  - 2-1 → judged, with the minority opinion and its reasons recorded.
  - All different → "leaning", with the disagreement listed.
  - With two valid panelists: 2-0 → judged, 1-1 → leaning.
  - Probability is the mean of the final-round probabilities for the verdict type, reported together with the agreement level.
- R8 Reasons are verbatim-verified against the rendered panel document, reusing the logic in `report/reasons.py`. A reason whose quote is not found is dropped.
- R9 Fallback: with fewer than two valid panelists, the runner takes today's single-model five-sample path on the same panel document. The report records which path produced it.

### Persistence and display

- R10 The full discussion (every round, every panelist's raw validated output, change events) is stored in the run's private directory, never in the SQLite database. The report card gains a panel summary: positions per round, position changes with their cited reason, the minority opinion and the path used.
- R11 Per-panelist vendor, model, latency and token usage per round are stored in `panel.json`. Each panelist call is timed as a trace stage (`panel_r{round}_{label}`). The report page shows the rounds. (Amended 2026-11-27 during design: the thinking panel is not changed, because trace records have a fixed content-free key set and report-stage records carry no turn.)
- R12 Consent wording (`web/static/strings.js` and the agreement text) states that answers are sent to several model providers, and the default consent version is bumped so that existing users re-consent.

### Offline and live checks

- R13 Fake panelists driven by a script (including at least one position change) are used in tests and in the demo notebook.
- R14 A smoke-test script makes one round-0 call per configured panelist and reports whether the output validated. It is run only with the owner's approval.

## Acceptance criteria

- [ ] `render_full` output is unchanged for existing fixtures. The panel render passes tests for question pairing, tag removal and pair-wise budget trimming.
- [ ] Offline, with fake panelists, a finished run produces a report whose panel summary shows a 2-1 case with a recorded change and a minority opinion. A 3-0 case and an all-different case are covered by unit tests.
- [ ] Validation and repair: malformed output, unverifiable quotes and the abstain path are each covered by a test. Fewer than two valid panelists triggers the fallback, and the report says so.
- [ ] `.env.example` gains only `SOCIONICS_PANEL_GEMINI_API_KEY`, `SOCIONICS_PANEL_CLAUDE_API_KEY` and the two optional base-URL overrides, each with a Chinese comment.
- [ ] The existing test suite stays green.
- [ ] Smoke test, after owner approval: every slot with a key returns a validated round-0 output.

## Out of scope

The per-turn judge; question planning; A2A; showing vendor names to panelists.

## Live smoke results (2026-11-27, owner-approved)

- First run: GPT and Gemini abstained with `provider_error` in 0 ms, and Claude returned 404. The 404 was caused by the host's exported `ANTHROPIC_BASE_URL=https://api.anthropic.com` colliding with the panel's variable name. The same collision could have sent an exported official `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` to the third-party relay. Fix: the panel reads only `SOCIONICS_PANEL_{GEMINI,CLAUDE}_{API_KEY,BASE_URL}`, and a test asserts that the official SDK variables are never read.
- A manual GPT round-0 call with the panel prompt was rejected once by aispot's content filter (400 「请求被拒绝」).
- Rerun after the fix: `scripts/panel_smoke.py` gave 3/3 valid with no repairs (GPT 14.3 s, Claude 15.1 s, Gemini 13.1 s).
- Takeaway: the aispot filter is not deterministic, so an occasional GPT abstention should be expected. The panel tolerates one abstention (2 valid → still the panel path).

## SiliconFlow probe (2026-11-28, owner-approved)

The aispot Claude channel returned 503 "no available channel" and Gemini returned 502 "Upstream access forbidden", so the owner moved the non-GPT seats to SiliconFlow (OpenAI-compatible, base URL `https://api.siliconflow.cn/v1`, key `SOCIONICS_SILICONFLOW_API_KEY`).

| Model | Mode | Result |
|---|---|---|
| `deepseek-ai/DeepSeek-V4.1-Flash` | forced tool + `extra_body {"enable_thinking": false}` | valid, 9.7 s, clean (real 24Q document, round 0) |
| same, thinking on | forced tool | tool arguments end in junk starting with "<" (invalid JSON); with `response_format` and thinking on: 8k tokens, truncated |
| `Qwen/Qwen3.6-35B-A3B` | `response_format` json_schema + thinking off | valid, 13 s |
| `Qwen/Qwen3.5-9B` | `response_format` + thinking off | crisis-message classification correct in 1.4 s, no refusal |
| `deepseek-ai/DeepSeek-V4-Pro` | | rejected: timeout at 150 s |
| `Qwen/Qwen3.8-27B` | | rejected: slow, runaway output |
| GLM-5.3 | | rejected: 134 s / timeout |

Decisions: panel = first three keyed slots of GPT, DeepSeek, Qwen, Claude, Gemini; scribe prefers DeepSeek, Qwen, Claude, GPT; guardrail judge = Qwen3.5-9B, else Gemini. Every SiliconFlow slot sends `enable_thinking: false`. Consent is `v3`.
