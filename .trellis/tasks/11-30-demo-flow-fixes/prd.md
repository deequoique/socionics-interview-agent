# Demo flow fixes before recording

Child of `11-27-ca6123-course-adaptation`. On 2026-11-30 the owner said 「先修这几个吧」 about these demo issues and the unverified help-line.

## Requirements

- R1 **"结束访谈" triggers once.**
  - Today each click of the web finish button posts `/api/runs/{id}/finish`.
  - `web/runs.finish_run` then starts a new `:finish` turn with `client_turn_id=None`, so there is no de-duplication.
  - The front end (`web/static/pages/interview.js` ~line 614) re-enables the button in `finally`, even after success.
  - Clicking twice therefore queues two final reviews.

  Fix both sides:
  - **Backend.** A second finish while one is queued or running returns the existing turn's `seq` (200) and does not create a new turn. Prefer reusing the `begin_turn` de-duplication with a stable per-run finish id, if its semantics allow that; check them.
  - **Front end.** After a successful post, the button stays disabled until the run status or turn state says otherwise. It is re-enabled only on error.
- R2 **The closing expression on DeepSeek.** On SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash`, the closing expression failed on `/quit` (2026-11-30 CLI smoke, `expression failed` → `fallback:closing`).
  1. Reproduce the failure with at most 10 live calls.
  2. Find which validation in `interview/conversation_provider.py` (~lines 130–160, 400–415) it fails. The suspect is `expression must not end with a question`.
  3. Fix the cause with the smallest change that keeps every validation rule. For example:
     - one repair attempt that tells the model the violated rule, the same way the panel client repairs;
     - or a clearer instruction.

  Do not loosen or remove a validation. Record the observed error and the fix.
- R3 **A continue button during a crisis pause.**
  - The coordinator already supports `/continue` → `resume_support()` (`interview/natural_flow.py` ~line 62).
  - While a run is `paused_for_support`, any normal message gets `support_pause_active`, and the web UI offers no way out.

  When the run is paused for support, show a clearly labelled button, 「我现在好些了，继续访谈」. It sends `/continue` through the normal turn path. It is hidden otherwise. All strings live in `strings.js`. Add a Chinese error text for `support_pause_active` if one is missing. It should say the conversation is paused and point to the button.
- R4 **A verified help-line.** Replace the `helpline` text in `data/guardrails/rules.v2.json` and set `"verified": true`. Use exactly:

  「如果你在新加坡，可以拨打 Samaritans of Singapore（SOS）24 小时热线 1767，或通过 WhatsApp 联系 9151 1767；如果你在中国大陆，可以拨打全国心理援助热线 12356。如有即时危险，请拨打 995（新加坡）或 120（中国大陆）。」

  Sources, verified 2026-11-30:
  - sos.org.sg and the MOH Singapore crisis resources list SOS 1767 (24 h) and CareText on WhatsApp 9151 1767. SOS points to 995 for immediate danger.
  - China's National Health Commission set 12356 as the national psychological-assistance hotline, live in all 31 provinces by 2025-05-01 (news.cn, gmw.cn).

  `rules.v1.json` is the frozen legacy copy for the evaluation's `rules_v1` arm, so leave it unchanged.

## Acceptance criteria

- [ ] Tests:
  - two finish posts produce one `:finish` turn, and the second returns the same `seq`;
  - the front-end finish button stays disabled after success, using the existing frontend test pattern (`tests/test_web_frontend.py`);
  - the continue button is shown only while paused and sends `/continue`;
  - the help-line text and `verified: true` are pinned;
  - the R2 fix has a unit test with a fake client reproducing the observed failure shape.
- [ ] The full suite is green.
- [ ] R2 records the live repro: the number of calls, the error seen, and the result after the fix.

## Outcome (2026-11-30)

- R1: unfinished-finish de-duplication (`finish:<uuid>` ids) plus the front-end disable-until-idle. In the browser, a double-click sent exactly one POST `/finish`.
- R2: not reproduced live (8/8 closing calls passed). The fix is a single repair call on a validation failure, covered by unit tests.
  - Browser observation: a closing line claimed the user had shared something they had not ("你愿意把刚才那段缓过来的过程说出来，我记下了"). It is noted and not fixed here.
- R3: `runtime_status` was added to the transcript, and the button is shown only while paused.
  - The browser check found the bar visible while `hidden`, because `.support-resume { display: flex }` overrode it. Fixed with a `[hidden]` override and a source-pin test.
  - The crisis reply now points to the button instead of `:continue`. In the browser, pause → button → resume to `awaiting_narrative` works.
- R4: the help-line text was replaced and `verified: true` set. It is visible in the browser.
- Tests: the related files pass (132). The full suite was 1632 green before the last data-only edit. Its only later failure was the known-flaky `test_turn_trace`, which passes alone.
