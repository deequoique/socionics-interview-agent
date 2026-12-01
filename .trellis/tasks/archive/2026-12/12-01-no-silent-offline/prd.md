# Refuse to start without a model key

Child of `11-27-ca6123-course-adaptation`. 2026-12-01: a third-party check ran the repo without API keys, got the canned offline replies (`build_interview_adapters` silently falls back to the fake adapters when no credential is set) and concluded the agent could not speak English. The owner: "不用离线版啊", and chose "启动时直接报错".

## Requirements

- R1 Without a usable model credential, `python -m socionics_agent serve` and the interview CLI commands stop at startup with a clear English message naming the variable(s) to set (one SiliconFlow key plus `OPENAI_BASE_URL=https://api.siliconflow.cn/v1` is enough; or `OPENAI_API_KEY`). No silent fallback to canned replies, no fallback notice.
- R2 The fake adapters stay for automated tests (injected by tests or via an explicit test-only setting); the explicit setting is documented in `.env.example` as test-only. Nothing a user can reach by default uses them.
- R3 Missing optional keys (extra panel seats) keep their current behaviour (that seat drops out); only the core model key is mandatory.

## Acceptance

- [ ] `serve` without a key exits non-zero with the message, before binding the port; with a key it starts as before.
- [ ] Tests cover: no key → error (message names the variable); key present → provider adapters; explicit test-only fake still works for tests.
- [ ] Full suite passes; existing tests that asserted the silent fallback are updated to the new behaviour.
