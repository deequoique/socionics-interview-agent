# Move the main model and the panel's third seat to SiliconFlow

Child of `11-27-ca6123-course-adaptation`. Owner decision 2026-11-30: 「先换成硅基流动吧」, then 「测完直接换」.

## Problem

The aispot GPT quota ran out on 2026-11-28 (403 `insufficient_user_quota`). As a result, the interview main model (route, extraction, expression, judge, theory, document typer) and the panel's GPT seat stopped working, and the few-shot and panel-ablation (T7) evaluations could not run. The panel's DeepSeek and Qwen seats, the scribe and the guardrail judge already run on SiliconFlow (commit 5868e10).

## Model choice (live probes, 2026-11-30)

**Main model.** Zero-shot routing on the 110-example few-shot bank (`data/fewshot/route_examples.v1.jsonl`), not the held-out eval set, with thinking off:

| Model | Kind accuracy | Invalid outputs | p50 / p95 latency |
|---|---|---|---|
| deepseek-ai/DeepSeek-V4.1-Flash | 0.664 | 6 | 1.3 s / 2.3 s |
| Pro/moonshotai/Kimi-K2.6 | 0.609 | 13 | 3.1 s / 5.6 s |
| Qwen/Qwen3.6-35B-A3B | 0.545 | 19 | 1.8 s / 2.8 s |
| zai-org/GLM-5.3-Flash | timed out (stopped) | | |

DeepSeek-V4.1-Flash is the main model. Thinking must be off on SiliconFlow:
- with thinking on, Qwen took 19–29 s per route call;
- DeepSeek returned unparseable JSON;
- `reasoning_effort` does not turn thinking off.

The GPT path's per-stage reasoning efforts therefore have no effect on SiliconFlow. That is an accepted tradeoff.

**Third panel seat.** Panel round 0 was run on 3 real frozen documents for each candidate in two modes, forced tool and `response_format` json_schema, with thinking off. Each cell gives valid first tries out of 3 and the time per call.

| Model | Forced tool | json_schema |
|---|---|---|
| zai-org/GLM-4.5-Air | **3/3**, 16–32 s | 400 "Json mode is not supported" |
| zai-org/GLM-5.2 | 1/3, 10–26 s | 2/3, 12–17 s |
| tencent/Hy4-preview | 2/3, 11–14 s | 2/3, 10–13 s |
| Pro/moonshotai/Kimi-K2.6 | 1/3, 25–43 s | 0/3, 41–79 s |
| zai-org/GLM-5.3-Flash | timeouts (150 s) | timeouts |
| inclusionAI/Ling-flash-2.0 | timeouts | 0/3 |
| ByteDance-Seed/Seed-OSS-36B-Instruct | 400, forced `tool_choice` unsupported | 0/3, not JSON |
| MiniMaxAI/MiniMax-H3 | 400 "Model does not exist" (listed but unavailable) | same |

The first-try failures were semantic: too many quotes or reasons, or duplicate types. The panel client's one repair would usually fix those. The choice is GLM-4.5-Air with a forced tool, vendor key `glm`, display name 「智谱 GLM」, because it was stable on every try and is not a preview model. That follows the stability-first goal.

## Requirements

- R1 **Main provider on SiliconFlow is pure configuration.**
  - The owner sets `OPENAI_BASE_URL=https://api.siliconflow.cn/v1` and `SOCIONICS_OPENAI_MODEL=deepseek-ai/DeepSeek-V4.1-Flash`.
  - No new env variable.
  - When `config.base_url()` is the SiliconFlow root, `config.api_key()` returns `SOCIONICS_SILICONFLOW_API_KEY`. The SiliconFlow key then lives in one variable, and `OPENAI_API_KEY` (the aispot key) is ignored and never sent to SiliconFlow.
  - Otherwise `api_key()` behaves exactly as today.
- R2 **Client.** `build_openai_client(**kwargs)` sees whether `kwargs["base_url"]` is the SiliconFlow root. If it is, the client always runs the chat translation, whatever `SOCIONICS_OPENAI_STRUCTURED_OUTPUT` says, because SiliconFlow has no Responses API. Every translated request:
  - drops `reasoning_effort`;
  - sends `extra_body={"enable_thinking": False}`;
  - uses `max_tokens` instead of `max_completion_tokens`.

  Other base URLs behave exactly as today. `SILICONFLOW_BASE_URL` and `NO_THINKING` move to `config.py`, next to `siliconflow_api_key()`. `report/panel/slots.py` imports them from there, so there is one constant and no import from `report` into the client layer.
- R3 **Panel seats.**
  - Add the third SiliconFlow slot, `GLM_SLOT` (`zai-org/GLM-4.5-Air`, `MODE_FORCED_TOOL`), with thinking off.
  - `PANEL_PREFERENCE` becomes `("deepseek", "qwen", "glm", "gpt", "claude", "gemini")`.
  - `GPT_SLOT` is unavailable (key resolver returns `None`) while the main base URL is SiliconFlow, because its model does not exist there.
  - The scribe preference and the guardrail judge are unchanged.
- R4 **Consent v4.** The provider sentence names the vendors actually used: 「你的回答会发送给多家模型服务商（如 DeepSeek、阿里通义千问、智谱 GLM，经硅基流动平台中转）进行分析。」
  - Bump the version to `v4` in `config.DEFAULT_CONSENT_VERSION`, `strings.js` `CONSENT_VERSION` and the `.env.example` default.
  - Update the tests that assert `v3`.
  - `panelVendorNames` gains the third vendor.
- R5 **Wording.** Docstrings and docs that say the single-model ablation arms (G1/G2) are "GPT" say "the main model" instead: `calibration/panel_ablation.py`, `scripts/evaluate_panel_ablation.py`. The vendor lists in `docs/course-plan.zh.md` and in the specs `review-panel.md` and `web-service.md` (client factory) are updated.

  In `.env.example`, in Chinese:
  - `OPENAI_BASE_URL` may be the SiliconFlow root, in which case `SOCIONICS_SILICONFLOW_API_KEY` is used and chat mode and thinking-off are automatic;
  - the main-model example names DeepSeek-V4.1-Flash.
- R6 Out of scope:
  - calibration and research scripts, such as the element-signal probe and `SOCIONICS_SIGNAL_MODEL`;
  - the legacy `openai_adapter` / `openai_tools_adapter` / LangGraph paths, beyond what R1 changes for free;
  - prompts, schemas and routing logic.

## Acceptance criteria

- [ ] Unit tests with fake clients cover:
  - SiliconFlow base URL → chat translation with `enable_thinking: False`, no `reasoning_effort`, and `max_tokens`, even when the mode env says `json_schema`;
  - other base URLs → byte-identical requests to today;
  - `api_key()` rule in both directions;
  - `GPT_SLOT` unavailable on SiliconFlow;
  - `panel_slots()` order with the SiliconFlow key set;
  - consent v4 and the vendor name.
- [ ] The full suite is green, apart from the known flaky `test_turn_trace` under load, which is re-run alone.
- [ ] Live checks, run by the main session:
  - `scripts/panel_smoke.py`: 3/3 valid on the SiliconFlow seats;
  - one short CLI or web interview turn routes, extracts and replies on DeepSeek;
  - one document-typer call validates.

## Outcome (2026-11-30)

- Suite: `python3 -m pytest -q -p no:cacheprovider`, 1621 passed and 1 skipped.
- Live panel smoke: 3/3 valid.

  | Seat | Time | Repair |
  |---|---|---|
  | DeepSeek | 5.4 s | none |
  | Qwen | 13.7 s | none |
  | GLM | 47.7 s | one |

- Live document typer: 2/2 valid, 8–9 s.
- Live CLI interview, two turns plus `/quit`, on DeepSeek:
  - routing took 1.0–1.7 s with 6 few-shot examples;
  - extraction took 12.3 s, with one schema retry;
  - expression and response were fine.

  The closing expression on `/quit` failed and fell back to the fixed closing line. This is noted and not fixed here.
- **Bug found by the live check, fixed in this task.** `ProviderFactExtractor.from_env` read `OPENAI_API_KEY` with `os.getenv` instead of `config.api_key()`. Two research scripts did the same.
  - With the SiliconFlow base URL, the relay key went to SiliconFlow and was rejected with 401 on about 4 requests.
  - Every interview turn fell back to "technical failure".
  - All three now read through `config.api_key()`, and a regression test fails on any direct read.
  - The Gemini/Claude base URLs also no longer fall back to the SiliconFlow root.
