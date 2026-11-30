# Review Panel (report stage)

Package `socionics_agent/report/panel/` (task `11-27-review-panel`). It replaces the single-model five-sample vote when at least two panelists are available.

- **Slots (`slots.py`)**: GPT `gpt-6.1-sol` (`chat_json_schema`, `OPENAI_*`), Claude `claude-sonnet-4-6` (5.x Claude models force extended thinking on the relay and truncate; changed 2026-11-27) (`chat_auto_tool`, `SOCIONICS_PANEL_CLAUDE_API_KEY` / optional `SOCIONICS_PANEL_CLAUDE_BASE_URL`), Gemini `gemini-3.8-flash` (`chat_forced_tool`, `SOCIONICS_PANEL_GEMINI_API_KEY` / optional `SOCIONICS_PANEL_GEMINI_BASE_URL`). Each base URL falls back to `OPENAI_BASE_URL` unless that is the SiliconFlow root (then `None`, so a relay key never reaches SiliconFlow; 2026-11-30), and the modes come from the 2026-11-27 relay probe. `available_slots()` returns the slots whose key is set; there is no on/off switch.
  - **SiliconFlow slots (2026-11-28)**: the aispot Claude (503) and Gemini (502) channels are unreliable, so `DEEPSEEK_SLOT` (`deepseek-ai/DeepSeek-V4.1-Flash`, `chat_forced_tool`), `QWEN_SLOT` (`Qwen/Qwen3.6-35B-A3B`, `chat_json_schema`) and `JUDGE_SLOT` (`Qwen/Qwen3.5-9B`, json_schema) use `SOCIONICS_SILICONFLOW_API_KEY` and the code constant `SILICONFLOW_BASE_URL`. Each carries `extra_body={"enable_thinking": False}`, which `PanelistClient.build_request` (repair calls included) and the scribe send on every request. They take `max_tokens`; only GPT uses `max_completion_tokens`.
  - **Composition**: `panel_slots()` (used by the runner, ablation and smoke) returns the first 3 keyed slots in `PANEL_PREFERENCE = ("deepseek", "qwen", "glm", "gpt", "claude", "gemini")`. `GLM_SLOT` (`zai-org/GLM-4.5-Air`, `chat_forced_tool`, thinking off; 3/3 valid first tries in the 2026-11-30 probe) is the third SiliconFlow seat; `GPT_SLOT` has no key while `OPENAI_BASE_URL` is the SiliconFlow root. The constants `SILICONFLOW_BASE_URL`/`NO_THINKING` live in `config`. The scribe prefers `("deepseek", "qwen", "claude", "gpt")`. `judge_slot()` returns `JUDGE_SLOT`, else the Gemini slot, else none. The card's vendor names are DeepSeek / 通义千问 / 智谱 GLM / GPT / Claude / Gemini.
- **Client (`client.py`)**: `PanelistClient` calls `chat.completions` directly. It validates output with `jsonschema` plus a semantic validator, makes exactly one repair call, and otherwise raises `PanelistAbstained(code)`. Transient provider errors (429, 5xx, timeout, connection) are retried up to twice (`TRANSIENT_RETRY_BACKOFF = (2, 6)` s, `Retry-After` honoured, capped at 30 s) before abstaining; other 4xx, including 451, abstain at once with no repair. JSON parsing accepts a code fence or trailing text after the first object (`raw_decode`, tag `json_trailing_text`), and the result is still fully validated. Before the semantic validator, `normalize.normalize_output` fixes only auxiliary fields: reasons ≤ 6, quotes ≤ 3, over-long quotes dropped (never cut), reason refs canonicalised against the ids shown, unknown rebuttal refs dropped, rebuttals ≤ 3, unknown `changed_because.reason_ref` nulled. `top3`, `decision` and "a change needs a valid ref or evidence-checked quote" stay strict. Tags and `retries` are recorded on each `PanelTurn` and in `panel.json`. Discussion prompts show the panelist's own reasons without ids and list the citable ids explicitly (2026-11-30: most unknown refs cited the panelist's own ids).
- **Protocol (`protocol.py`)**: a deterministic `Moderator`.
  - Labels A/B/C come from a `sha256(run_id)`-seeded shuffle of the panelists sorted by vendor and model.
  - Round 0 is independent and runs in parallel. Rounds 1–2 are the discussion: each panelist sees its own previous output and the others' latest positions and reason IDs (`{label}-r{k}-{i}`), never vendor names.
  - A `change` must cite another panelist's reason ID or an evidence quote.
  - The moderator stops on top-1 agreement or after `MAX_ROUNDS = 2`. Each call is timed as `panel_r{round}_{label}`.
- **Verdict (`verdict.py`)**:
  - A strict majority → judged; a non-unanimous judged verdict records the minority.
  - Otherwise → leaning, on the voted top-1 type with the highest mean probability.
  - The probability is the mean over all valid panelists with absent = 0, so `Verdict.share` equals the top candidate's share.
  - Reasons pass `evidence.filter_evidence_quotes` (question lines are never evidence) and then `report.reasons.select`.
- **Runner**:
  - Injected `panelists` → panel. Injected `document_typer` only → panel disabled (today's path; protects tests from real keys). Otherwise `available_slots()`.
  - Fewer than 2 panelists configured, or fewer than 2 valid after round 0, falls back to the N-sample vote on the panel text.
  - On the panel path, `samples_valid` / `samples_total` mean valid round-0 panelists / panelists seated.
- **Storage**:
  - `panel.json` (`report-panel.v1`, 0600, private run dir) holds every round, change and per-panelist latency and usage.
  - The report card (`report-card.v2`; `from_dict` still reads v1) carries a `panel` summary with vendor names, which the owner chose to show users.
  - The DB stores no panel text.
- **Display and consent (chunk 5)**:
  - `web/static/components/report.js` renders the panel block only for `panel.path == "panel"`. It shows 「三位/两位评审 x-y 意见」, per-round positions with vendor names, changes with their cited reason ID or quote, and the minority. A `single_model_vote` card with a `fallback_reason` keeps the old rendering plus a short "panel unavailable" note. All strings are `STRINGS.report.panel*`.
  - The consent checkbox text names the providers actually used (DeepSeek, 阿里通义千问, 智谱 GLM via 硅基流动), and the consent version is `v4` in `config.DEFAULT_CONSENT_VERSION` and `strings.js` `CONSENT_VERSION`, so earlier consenters must re-consent.
- **Smoke (chunk 6)**: `scripts/panel_smoke.py` makes one real round-0 call per available slot on a synthetic panel document. It stores nothing and exits 1 if fewer than 2 slots validate. Run it only with the owner's approval; `--fake` exists for tests.


## Report scribe (`report/scribe/`, task `11-27-report-scribe`)

- **Role**: after the verdict, a scribe writes the card's 「理论依据」 and 「讨论纪要」 through MCP tool calls; it never changes the verdict. Input (`input.build_scribe_input`) is the verdict, minority, verified reasons and quotes, the change log and panelist reason claims by label; no raw document and no vendor names.
- **Loop (`loop.py`)**: `ScribeLoop` starts the stdio MCP server (`mcp` imported lazily; missing → `skipped: scribe_unavailable:mcp_missing`), converts its tools to Chat Completions function tools plus the local `submit_report_sections`, and runs `tool_choice: "auto"` with `MAX_TOOL_CALLS = 6` (then submit-only), one nudge for a plain-text reply, one repair for a failed validation, and a 120 s whole-loop timeout. Slot: first available of `SCRIBE_SLOT_PREFERENCE = ("claude", "gpt")`; the client comes from `panel.client.slot_completions`.
- **Citations (`schema.py`)**: every `passage_ids` entry must have been returned by a tool call in this session; `checked_claims[].ref` must be a panelist reason ID from the input. A second failure omits both sections and the report still becomes ready.
- **Runner**: `ReportRunner(scribe=...)` / `create_app(scribe=...)`. An injected scribe is used (`False` disables); an injected `document_typer` or `panelists` without a scribe disables it; otherwise `LiveScribe` from the env. A scribe failure never fails the report. Trace stages: `scribe`, `scribe_model`, `scribe_tool_<name>`.
- **Storage and display**: `scribe.json` (`report-scribe.v1`, 0600) holds the tool calls, timings, status and output. The card (still `report-card.v2`, additive) carries `scribe: {status, reason, theory_basis[{claim_zh, passages[{id,title}]}], discussion_summary_zh, checked_claims}`; `report.js` shows it only for `status == "ok"`.
- **Test doubles and smoke**: `FakeScribe` runs the real loop and real MCP server with a scripted model. `scripts/scribe_smoke.py` makes one live run on a synthetic verdict (owner approval needed; `--fake` for tests).
- **Scribe robustness (2026-11-27 live smoke)**:
  - The submit schema is built per run. `checked_claims[].ref` is an `enum` of the input's refs, and the property is omitted when there are none. An unusable `checked_claims` entry is dropped and recorded in `scribe.json` as `dropped_checked_claims`; it is never fatal. `theory_basis` citations stay strict (one repair, then fail).
  - **Hard deadline**: the whole scribe, including its `asyncio.run`, runs in a daemon thread joined with `SCRIBE_TIMEOUT_SECONDS`. On timeout it returns `failed: timeout` and the report continues. Only the returned result is written, so an abandoned thread can never write anything.
  - Model calls pass `timeout=min(remaining, config.timeout_seconds())`, and MCP calls are bounded with `asyncio.wait_for`.
  - Do not use `asyncio.to_thread` for blocking provider calls inside the scribe: `asyncio.run` teardown joins the default executor, and a stuck call then hangs forever. That was the cause of a hang over an hour long in the first live smoke.

