# Web frontend: login, interview with import and thinking panel, history with report

Child of `09-26-product-v0-1` (read its `prd.md` first; requirements S3, S5, S6, S7, S8). Depends on `09-26-interview-runs-api` and `09-26-turn-trace`; final integration after `09-26-report-generation`.

## Goal

Ship the user-facing web pages as static files served by the service: a minimal login, the interview page with an import panel, a chat view and a collapsible thinking panel, and the history page with report cards. Works on phones and desktops; a user who leaves can return and continue from the server-side state.

## Requirements

- R1 No build toolchain: plain HTML, CSS and ES modules under `socionics_agent/web/static/`; no external CDN or fonts; Chinese UI strings in one `strings.js`. Three entry routes served by the app: `/` (login or redirect), `/interview`, `/history`; client-side navigation between the two pages; deep links work on reload.
- R2 Login: contact input → request code → code input → verify; first-time users must tick the consent checkbox (text and version from `GET /me` or a constant matching `SOCIONICS_CONSENT_VERSION`); errors map `error_code` to fixed Chinese messages; rate-limit responses show the wait.
- R3 Interview page: on load call `GET /runs/active`; if a run exists, open it; otherwise show the pre-start panel: optional import (paste textarea or file picker for `.docx`/`.txt`), optional "之前的判型结果" (type code select + source kind), optional demographics (collapsed by default), then "开始访谈". Starting calls `POST /runs` with the multipart fields. The panel is hidden once a run exists.
- R4 Chat: messages from `GET /runs/{id}/transcript` with cursor `after`, long-poll loop with exponential backoff on errors and a visible "正在回复" state from `busy`; sending posts `POST /runs/{id}/turns` with a generated `client_turn_id`, renders the message optimistically, keeps the unsent text in `localStorage` keyed by run id until the server transcript echoes it, then clears it; "结束访谈" calls `/finish`; input bar stays visible above the on-screen keyboard on iOS and Android (use `visualViewport`); Enter sends on desktop, a button sends on touch.
- R5 Thinking panel: collapsed by default under each assistant message (or a single side drawer on desktop), fed by `GET /runs/{id}/trace?after_seq`; per turn shows the summary line (total ms, provider calls, slowest stage), a timings table, and the internals blocks (accepted events, observations with spans, gate, planner, judgements, shadow posterior, runtime status) when visibility is `full`; hides gracefully for `timings`/`off`.
- R6 History page: `GET /runs` list newest first: date, status, turn count, report status; unfinished runs show "继续"; completed runs expand the report card from `GET /runs/{id}/report` (verdict wording, display name, share sentence, candidates, reasons with quotes, caveats); `pending` shows a spinner and re-polls; `failed` shows a fixed message.
- R7 Responsive: mobile-first single column with 16 px gutters, no horizontal scroll at 375 px; desktop ≥ 1024 px: centered column (max 760 px) with the thinking drawer to the right; touch targets ≥ 44 px; respects `prefers-color-scheme`.
- R8 Resilience: 401 anywhere → back to login preserving the intended route; 409 `turn_in_progress` → keep the draft and retry after the next poll; network loss → banner and automatic resume of polling.
- R9 Accessibility basics: semantic landmarks, labelled inputs, focus management after sending, `aria-live` for new messages.
- R10 No analytics, no third-party scripts, no transcript in `localStorage` (only the unsent draft and UI preferences such as the panel state).

## Constraints

- All state of record comes from the server; the browser holds conveniences only.
- Keep the API surface as defined by the other children; if a gap is found, extend the relevant child rather than adding endpoints here.
- Chinese only in 0.1.

## Acceptance Criteria

- [ ] AC1 Static routes serve the pages; a Python test loads each HTML and checks it references only local assets.
- [ ] AC2 Manual review in the built-in browser with `SOCIONICS_INTERVIEW_ADAPTER=fake` and the log sender: login with the code printed to stderr → import a pasted questionnaire → chat several turns → open the thinking panel and see timings → finish → history shows the run → report card renders (deterministic typer). Recorded at 375 px and 1280 px with screenshots attached to the task directory.
- [ ] AC3 Resume: close the tab mid-interview, reopen `/interview` → the transcript is restored from the server and a new turn works; a turn sent right before closing appears after reopening.
- [ ] AC4 No horizontal overflow at 375 px; input bar visible with the keyboard open on a mobile viewport emulation.
- [ ] AC5 Thinking panel respects `timings` and `off` visibility.
- [ ] AC6 Full suite green; no console errors during the manual walkthrough.
