# Design: multi-model review panel

## Owner decisions (confirmed 2026-11-27: "按建议来")

1. Panel models: GPT `gpt-6.1-sol`, Claude `claude-sonnet-5-5` (changed to `claude-sonnet-4-6` on 2026-11-27: the 5.x models force extended thinking on the relay and were truncated on real documents), Gemini `gemini-3.8-flash`, as commented constants in `slots.py`.
2. The user-facing report card shows vendor names ("GPT 认为…"). The panelists themselves never see vendor names.

## Module layout

```text
socionics_agent/context/build_interview.py   + question_text meta on user_turn segments
socionics_agent/context/render.py            + render_panel(); render_full untouched
socionics_agent/report/panel/
  __init__.py
  slots.py        # PanelSlot constants, env-key resolution, available_slots()
  client.py       # PanelistClient over Chat Completions, 3 structured modes, validation + one repair
  schemas.py      # round-0 and discussion JSON schemas + semantic validators
  protocol.py     # Moderator: labels, rounds, stop rule, parallel calls
  verdict.py      # final votes -> sampling.Verdict / Candidates / minority / agreement
  evidence.py     # evidence-only quote check (question text never counts)
  store.py        # panel.json write/read (private run dir)
  fake.py         # scripted FakePanelist for tests and notebook
socionics_agent/report/runner.py             panel path + fallback
socionics_agent/report/builder.py            ReportCard.panel (schema v2, still reads v1)
socionics_agent/web/static/components/report.js + strings.js   panel summary block; consent text
socionics_agent/config.py + .env.example     GEMINI_/ANTHROPIC_ key + optional base URL accessors; consent v2
scripts/panel_smoke.py                       one round-0 call per available slot (owner-approved)
```

## 1. Panel document

**Question text.** In `from_interview_state`, each user-turn segment gains `meta["question_text"]`. Its value is the text of the last assistant turn (speaker `assistant`) whose `sequence` lies between the previous user turn and this one. If there is none, the key is omitted.

`render_full` does not read this key, so its output stays byte-identical. Only `document_digest` changes.

**`render_panel(document, *, budget_chars)`.** It reuses the block, mask, manifest and budget machinery with a different header and body. Labels are always masked.

| Role | Header | Body |
|---|---|---|
| user_turn | `[第n轮 \| 用户发言]` (no 回应探针) | `提问（不是证据）: {question_text}\n回答: {text}` if the question exists, else `{text}` |
| answer | `[{question_id}]` (no 元素/题面要求/可自然观察) | `问: {question_text}\n答: {answer}` (as today) |
| accepted_fact / import_free_text | as in `render_full` | as in `render_full` |

- The question sits inside its answer's block, so the existing per-segment trimming drops the pair together.
- The manifest shape is unchanged, so `reasons._segment_spans` still works.

**Evidence-only quotes (`evidence.py`).** A quote counts only if it is found verbatim inside an evidence body: user-turn text, questionnaire answer text, accepted-fact text or import free text. Quotes that appear only inside a question line are dropped. This check runs before `reasons.select`.

## 2. Slots and clients

**`PanelSlot(vendor, model, key_env, base_url_env, mode, reasoning_effort)`**, as commented constants:

| Vendor | Key | Base URL | Mode (from the 2026-11-27 probe) | Reasoning effort |
|---|---|---|---|---|
| gpt | `config.api_key()` | `config.base_url()` | `chat_json_schema` (`response_format`) | `config.reasoning_effort("report")` |
| gemini | `SOCIONICS_PANEL_GEMINI_API_KEY` | `SOCIONICS_PANEL_GEMINI_BASE_URL` or `config.base_url()` | `chat_forced_tool` | none |
| claude | `SOCIONICS_PANEL_CLAUDE_API_KEY` | `SOCIONICS_PANEL_CLAUDE_BASE_URL` or `config.base_url()` | `chat_auto_tool` (`tool_choice: "auto"` plus an instruction to call it) | none |

- `available_slots()` returns the slots whose key is set. Add new `config` accessors following the `_raw`/`_blank_to_none` pattern. Register the variables in `_VARIABLE_DEFAULTS` and document them in `.env.example` in Chinese.
- **`PanelistClient.call(system, user, schema, name) -> dict`**:
  - It uses `openai.OpenAI(api_key, base_url, timeout, max_retries)` and `chat.completions.create` directly, not `build_openai_client`; the panel owns its transport.
  - It parses `tool_calls[0].function.arguments` in the tool modes and `message.content` otherwise. Content is tolerated if fenced in triple backticks, as a fallback.
  - The result is validated with `jsonschema` plus the semantic validators.
  - On failure, it makes **one repair call**: the same messages, plus the assistant's raw output and a user message stating the validation error. If that also fails, it raises `PanelistAbstained(error_code)`.
  - It records `elapsed_ms`, `usage` (prompt and completion tokens, if present) and `repaired`.

## 3. Protocol

**Schemas (`schemas.py`)**

- **Round 0**: `{top3: [{type, probability}] × 3 distinct, reasons: [{type, claim_zh, quotes: [≤3]}] ≤ 6, notes_zh}`.
  - Probabilities lie in [0, 1], are non-increasing and sum to at most 1.0 (tolerance 0.01).
  - Quotes are at most 200 characters.
- **Discussion round**: `{decision: "keep"|"change", top3, changed_because: {reason_ref|null, quote|null}, rebuttals: [{reason_ref, comment_zh}] ≤ 3, reasons: [...] ≤ 6}`.
  - When the top-1 differs from the panelist's previous top-1, `decision` must be `change`.
  - A `change` requires `reason_ref` (an existing reason ID of another panelist) or a `quote` that passes the evidence check.

**Moderator (`protocol.py`, deterministic)**

1. **Labels.** Slots are shuffled with `random.Random(sha256(run_id))` and assigned A/B/C. A panelist learns only its own label.
2. **Round 0.** Every available panelist is called in parallel (thread pool, one per slot) with the panel document. Valid outputs get reason IDs `"{label}-r0-{i}"`, assigned by the moderator, not the model.
3. **Stop check.** If every valid panelist has the same top-1, or round 2 is done, stop.
4. **Rounds 1–2.**
   - Each valid panelist sees its own previous output and the others' latest top-3 and reasons, labelled A/B/C with reason IDs. The document is included again.
   - Abstained panelists stay out.
   - Reason IDs from round k are `"{label}-r{k}-{i}"`.
5. **Change log.** A change record is `{round, label, from, to, because: reason_ref|quote}`. The changed and unchanged cases are recorded from the model output and checked against the previous top-1.

`MAX_ROUNDS = 2` is a constant. Each call goes through `measured(f"panel_r{round}_{label}")`, so the trace shows the timings with no schema change.

## 4. Verdict (`verdict.py`)

The final positions are the latest valid top-3 of each panelist.

| Valid panelists / top-1 votes | Verdict |
|---|---|
| 3 voting 3-0, or 2 voting 2-0 | `judged` |
| 3 voting 2-1 | `judged` on the majority; minority = the dissenter's top-1 and its reasons |
| 3 voting 1-1-1, or 2 voting 1-1 | `leaning` on the type with the highest mean probability (tie → type code); the disagreement lists each label's top-1 |

- `Verdict.share` holds the mean final probability for the verdict type, which is the "probability" on the card.
- Candidates are the mean probability per type over all final top-3s, top 3, mapped to `sampling.Candidate(type_code, share=mean_prob, mean_score=mean_prob)`.
- The agreement string is, for example, `"3-0"`, `"2-1"` or `"1-1-1"`.
- Reasons: each panelist's final output is wrapped as a sample-like object (`index`, `valid`, `top3`, `reasons`). After the evidence filter, `reasons.select` runs on these wrapped outputs; its pool and frequency logic still applies, with frequency measured in panelists.

## 5. Runner integration and fallback

- `ReportRunner(..., document_typer=None, panelists=None)` and `create_app(..., panelists=None)`:
  - If `panelists` is injected, use it (tests and notebook).
  - Else, if `document_typer` is injected, **disable the panel** and keep today's path. Existing tests inject only `document_typer`, so they keep passing and can never reach real keys.
  - Else, build the panelists from `available_slots()`.
- `_build_document` renders both texts: the panel text with `render_panel`, and `render_full` only where an existing path still needs it.
- **Panel path.** With at least 2 panelists available, run the moderator. If fewer than 2 are valid after round 0, take the fallback.
- **Fallback.** Today's N-sample single-model vote, fed the `render_panel` text, so comparisons stay fair (D5).
- The report records `path: "panel" | "single_model_vote"` and, for a fallback, a reason code.
- The existing 3-attempt retry wraps the whole attempt, as today.

## 6. Persistence and display

- `panel.json` (`report/panel/store.py`) is written with the existing atomic 0600 helper into the run's private directory. Its schema is `report-panel.v1`:
  - the label → vendor/model map;
  - every round with each panelist's status, validated output, `error_code`, `repaired`, `elapsed_ms` and usage;
  - the change log, verdict, agreement and path.
- `ReportCard` gains an optional `panel` summary:
  - `{path, agreement, labels: {A: {vendor, model}}, rounds: [{round, positions: {A: {top1, probability}}}], changes, minority, fallback_reason}`.
  - `REPORT_SCHEMA_VERSION` becomes `report-card.v2`. `from_dict` accepts v1 (with `panel` set to None) and v2.
- `report.js`:
  - On the panel path, the vote sentence becomes 「三位评审 x-y 意见」. A new block shows per-round positions, the changes with their stated reasons, and the minority opinion. Vendor names are shown if decision 2 is accepted.
  - The single-model path renders as today.
- The thinking panel is unchanged: the report-stage timings already reach `GET /trace`, and the round details live on the report card. This narrows PRD R11; the PRD is amended accordingly.

## 7. Consent

There is no agreement document in the repository; the consent wording is the checkbox text in `strings.js`.

- Add one sentence to it: 「你的回答会发送给多家模型服务商（OpenAI、Anthropic、Google，经第三方中转）进行分析。」
- Bump the version to `v2` in `config.DEFAULT_CONSENT_VERSION`, `strings.js` `CONSENT_VERSION` and the `.env.example` default, and update the tests that assert `v1`.

## 8. Smoke script

`scripts/panel_smoke.py` makes one round-0 call per available slot on a tiny synthetic document. It prints vendor, model, valid or abstained, whether a repair was needed, and the latency. It needs the owner's approval to run, and nothing is stored.

## Testing

- **Context**: `render_full` is byte-identical on the existing fixtures; `render_panel` covers question pairing (including no question and two assistant turns in a row), tag removal and pair trimming. Evidence: a quote taken from a question line is dropped.
- **Client**: a fake `chat.completions` covers each mode's parsing (`tool_calls` and content, fenced content), the repair path and abstention.
- **Protocol** (fake panelists):
  - a 3-0 case stops after round 0;
  - a 2-1 case reaches round 1, where one panelist changes with a `reason_ref`, ends 3-0 and records the change;
  - a persistent 2-1 case records a minority;
  - a 1-1-1 case ends as leaning;
  - a panelist that abstains in round 0 is handled, and fewer than 2 valid panelists trigger the fallback;
  - labels are deterministic per `run_id`.
- **Runner/web** (the `test_web_reports` pattern with injected fake panelists):
  - the card includes `panel`, `panel.json` exists, the database holds no panel text, and v1 report files still load;
  - the existing report tests pass unchanged, with the panel disabled by injecting `document_typer`.
- **Consent**: a v1 consent requires re-consent.
