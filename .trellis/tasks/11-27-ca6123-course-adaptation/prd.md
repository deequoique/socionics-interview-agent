# CA6123 course adaptation

Parent task. It owns the source requirements, the child-task map, the cross-child acceptance criteria and the final integration review. It has no direct implementation work; start the child that owns the next deliverable, never this task.

Human-readable plan (Chinese, with flowcharts and schedule): `docs/course-plan.zh.md`. Gap analysis: `docs/project-overview.zh.md`.

## Source requirements (course brief, pasted by the owner 2026-11-25)

- S1 CA6123 "Agentic AI and its applications" group project. Deliverables: one continuous video of at most 12 minutes, plus all source code as .ipynb or a .zip whose file name carries the group number. Due 2026-12-04 12:00 (SGT). The code must be readable, commented and reproducible.
- S2 The workflow must include planning, a multi-agent workflow, multi-step reasoning, tool use, learning and responsible human oversight.
- S3 The video covers eight parts: overview; Perceive (prompt and context engineering against hallucination); Reason (intent classification and routing, task decomposition); Action (tool calling); Learn (in-context learning such as few-shot); human interaction; responsible agentic AI (guardrails plus a test procedure that evaluates them); summary.
- S4 Bonus items, weighted 15%, need credible evidence in the video that they really run: agentic RAG, observability, agent evaluation, MCP, A2A, advanced guardrails (prompt-injection filtering, PII redaction), RL, others.

## Owner decisions (2026-11-27)

- D1 Multi-agent centrepiece: a review panel of three vendors' models (GPT, DeepSeek, Qwen; Claude and Gemini remain fallback slots, see the 2026-11-28 amendment in D8). They type the respondent independently, discuss anonymously and then vote. The owner proposed it: "用多agent去做小组讨论，用多种api在一起讨论这个人的类型".
- D2 Socionics only, no MBTI: "不用MBTI，还是用soc吧，不然体系不一样".
- D3 Keep `.env` minimal and add no feature toggles: "为什么新功能都要能开关 env尽量少吧". New features are on by default and failures degrade automatically in code. Model names, round limits and k values are commented code constants. The only new env variables are `SOCIONICS_PANEL_GEMINI_API_KEY` and `SOCIONICS_PANEL_CLAUDE_API_KEY`, plus optional `SOCIONICS_PANEL_GEMINI_BASE_URL` / `SOCIONICS_PANEL_CLAUDE_BASE_URL` that default to `OPENAI_BASE_URL`.
- D4 The panel runs once, in the report stage after the interview ends. The per-turn judge stays as is, because it serves question planning and has a latency budget.
- D5 The panel reads a panel-specific render of the context document. Each answer carries the assistant question that prompted it, labelled as not evidence. Element and probe tags are removed so that the interviewer's hypotheses do not anchor the panel.
- D6 Real participant data (`data/normalized`, `data/calibration`, checkpoints) stays local. It never enters the submission zip, few-shot examples or the knowledge base; only aggregate numbers are published. Demo material is synthetic.
- D7 Implementation goes to Sonnet subagents. The main session designs, sequences and reviews. Live provider runs (smoke tests and evaluations) need the owner's explicit go-ahead each time.
- D8 Model access (2026-11-27): all three vendors go through the aispot relay, each with its own key: `OPENAI_API_KEY`, `SOCIONICS_PANEL_GEMINI_API_KEY` and `SOCIONICS_PANEL_CLAUDE_API_KEY`. hzapi is kept commented out in `.env`. Model lists per key: GPT has 8 models (`gpt-5.6-sol` … `gpt-6.2-sol`; the product uses `gpt-6.1-sol`); Gemini has only `gemini-3.8-flash`; Claude has 14 models (Haiku, Sonnet, Opus and Fable families). Structured-output support per vendor is still untested. The owner enters keys into `.env` personally.
- D8 amendment (2026-11-28): the aispot Claude (503 "no available channel") and Gemini (502) channels proved unreliable. The owner chose SiliconFlow (OpenAI-compatible, `SOCIONICS_SILICONFLOW_API_KEY`) for DeepSeek-V4.1-Flash and Qwen3.6-35B-A3B; the panel is GPT + DeepSeek + Qwen, the scribe prefers DeepSeek, the guardrail judge is Qwen3.5-9B. See the review-panel PRD "SiliconFlow probe".

## Open decision: product GPT on aispot (2026-11-27)

The probe recorded in `11-27-review-panel/prd.md` shows the following. On aispot, GPT's Responses API rejects every structured mechanism, both `text.format` and forced tools, while Chat Completions with `response_format` works. The product runtime sends structured Responses requests, so with `.env` pointing at aispot the interview cannot run. The options are:
- point the product's GPT back to hzapi, where forced-tool Responses calls worked on 2026-11-26;
- add a Chat Completions mode to the shared client factory that translates the product's Responses json_schema calls.

Update (same day): the owner chose the `chat` mode. It is implemented in `11-26-structured-output-tool-mode`, with all offline tests green (1383). The live smoke on aispot then found a second blocker:
- The expression call and a minimal route call succeed in `chat` mode.
- The product's real route request is rejected with 400 「请求被拒绝」.
- Bisecting shows the cause is content, not length: neutral filler of the same length passes, while a 5-sentence window of the route instruction (the assent/correction/denial rules) is rejected, and neither of its halves is rejected on its own.

This looks like a classifier-style content filter on the relay. It may reject other product prompts unpredictably, so the relay choice is open again.

## Prerequisite outside this tree

`11-26-structured-output-tool-mode` (in progress, uncommitted changes in the working tree). The relay drops Responses `text.format`, so every GPT call in this tree relies on its forced-tool mode. Land it before starting `review-panel` or `report-scribe`.

## Child-task map and ordering

| Child | Deliverable | Depends on |
|---|---|---|
| 11-27-review-panel | panel render of the document, three panelists, moderator, discussion rounds, verdict, fallback, persistence, report/trace display | structured-output-tool-mode |
| 11-27-input-guardrails | guardrail layer before routing: injection, PII redaction, off-scope, crisis | – |
| 11-27-guardrail-redteam-eval | synthetic red-team set and evaluation script with block / false-positive tables | input-guardrails (the set can be drafted in parallel) |
| 11-27-theory-mcp-server | theory corpus, BM25 retrieval, MCP stdio server with four tools | – |
| 11-27-report-scribe | scribe agent: MCP client, tool loop, cited theory basis and discussion summary in the report | theory-mcp-server, review-panel (can start against the current vote output) |
| 11-27-route-fewshot | synthetic example bank and eval set, dynamic few-shot selection in routing, comparison script | – |
| 11-27-panel-ablation-eval | 4-group comparison on the local 24Q corpus, stability-first metrics, aggregate-only outputs | review-panel |
| 11-27-submission-package | lock file, synthetic demo personas, demo notebook, zip builder, SUBMISSION.md, fresh-environment check | all others |

Parent/child links are not a dependency system; each child's `prd.md` restates its own ordering.

## Schedule

| Date | Work |
|---|---|
| 11-27 Fri | PRDs; owner applies for keys; draft the red-team set, few-shot examples and eval sets |
| 11-28 Sat | smoke test (approval); review-panel, input-guardrails, theory-mcp-server, route-fewshot in parallel |
| 11-29 Sun | review-panel wrap-up; guardrail-redteam-eval, report-scribe, panel-ablation-eval |
| 11-30 Mon | live evaluations (approval); fixes |
| 12-01 Tue | full test run; code freeze in the evening; notebook |
| 12-02 Wed | submission-package; fresh-environment check |
| 12-03 Thu | fatal fixes only (video work runs in parallel) |

Cut order if behind: red-team group B; a single discussion round; ablation on the 20-respondent frozen subset; a scribe tool loop capped at 3 calls with two tools; a notebook that is offline only.

## Cross-child acceptance criteria

- [ ] A1 Offline end-to-end with fake adapters, fake panelists and a fake scribe against the real MCP server. A web run sees a guardrail hit in its trace, finishes, and gets a report card that shows the panel's verdict, per-round positions, any minority opinion and a theory basis citing retrieved passage IDs.
- [ ] A2 The existing suites stay green (`python3 -m unittest discover -s tests`), and the CLI `interview` command behaves as before apart from the guardrail replies.
- [ ] A3 `.env.example` gains only `SOCIONICS_PANEL_GEMINI_API_KEY`, `SOCIONICS_PANEL_CLAUDE_API_KEY` and their optional base-URL overrides, each with a Chinese comment, and no feature toggle is added anywhere.
- [ ] A4 No real participant text appears in any committed file or in the submission zip. The zip builder checks this and refuses to build otherwise.
- [ ] A5 The video evidence exists as committed aggregate files: the red-team table, the few-shot comparison table and the panel ablation table.
- [ ] A6 The submission zip, unpacked into a fresh virtual environment, installs from the lock file, and the demo notebook runs offline from top to bottom.

## Out of scope

MBTI; A2A; reinforcement learning; changing the per-turn judge or the interview's question planning; moving the legacy 24Q / LangGraph paths; video production (tracked in `docs/course-plan.zh.md`, not here).
