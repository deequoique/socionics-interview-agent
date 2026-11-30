# Implementation plan: web frontend

Ordering: after `09-26-interview-runs-api` and `09-26-turn-trace`; the history/report parts after `09-26-report-generation`. The login and interview pages can be built against the runs API before the report exists.

1. `styles.css` tokens, layout, dark mode; `index.html` shell; app routes served by FastAPI (extend `app.py` for the three HTML routes).
2. `api.js` + `strings.js`; login page; manual check against the log sender.
3. Interview page: pre-start panel with import fields, chat, composer, send path, resume flow.
4. Thinking panel component fed by the trace endpoint; visibility modes.
5. History page and report card component.
6. Python tests for static routes and local-asset references (AC1); manual walkthrough with screenshots at 375 px and 1280 px saved under this task directory (AC2-AC5).
7. Validation: `python3 -m pytest tests -q`; walkthrough notes recorded in this file.

Review gate: no external asset, no transcript in browser storage, no console errors, no horizontal overflow at 375 px.

Rollback point: one commit.

## Manual walkthrough (main session, real browser; AC2-AC6)

Implemented and unit-checked (routes, asset references, error-code/CSRF
coverage in `tests/test_web_frontend.py`); the following needs a real
browser and is not covered by the automated suite. Start the server with:

```bash
SOCIONICS_INTERVIEW_ADAPTER=fake SOCIONICS_CODE_SENDER=log python3 -m socionics_agent serve
```

Record screenshots at 375 px and 1280 px under this task directory.

- [ ] Login: request a code, read it from the server's stderr, verify with
  the consent checkbox ticked; confirm a wrong code shows the fixed
  message and a second code request inside 60 s shows the rate-limit
  message.
- [ ] Interview pre-start panel: paste questionnaire text (mutually
  exclusive with the file picker), set a prior-result type/source, expand
  the collapsed demographics group, start the interview; confirm the
  import summary line above the chat matches the outcome (full/partial/
  unrecognized).
- [ ] Chat: send several turns; confirm the optimistic bubble, the "正在回复…"
  busy state, and that Enter sends on desktop while a visible button is
  required on a touch/mobile emulation. Reload mid-interview (AC3): the
  transcript restores from the server and a new turn still works. Send a
  turn, close the tab immediately, reopen `/interview`: the turn is not
  lost (drafts live in `localStorage`, keyed by run id, until the
  transcript echoes the same `seq` -- check Application > Local Storage
  that only a draft entry and thinking-panel open/closed flags exist,
  never transcript text, R10).
- [ ] Thinking panel: expand a message's disclosure and confirm it shows the
  *same* turn's internals as the one it sits under, not an adjacent turn's
  (this is the `sequence_before < seq <= sequence_after` match in
  `components/thinking.js`, fed by the new `sequence_before`/
  `sequence_after` fields this task added to `GET .../trace`'s turn
  entries) -- with the fake adapter, a turn where a fact gets accepted is
  the easiest to eyeball against the accepted-facts block. At >=1024 px,
  confirm the right-hand drawer mirrors the latest turn without needing to
  expand anything. Set `SOCIONICS_WEB_THINKING_PANEL=timings` and reload:
  the timings table stays, internals disappear. Set it to `off`: the panel
  (both the per-message disclosure and the drawer) disappears entirely.
- [ ] Finish the interview ("结束访谈"); confirm the composer hides and a
  link to history appears.
- [ ] History: the finished run shows up first with the right turn count
  and an import badge; expand its report toggle -- watch it go from the
  pending spinner (re-polling every 3 s) to the rendered card (verdict
  sentence, share sentence, candidates, reasons with quoted spans and
  segment refs, caveats). An still-`active` run shows "继续" and reopens
  the same interview.
- [ ] Resize the browser across the 768 px/1024 px breakpoints and confirm
  no horizontal scrollbar appears anywhere down to 375 px, that every
  tappable control still looks >=44 px on the mobile emulation, and that
  the composer stays above the on-screen keyboard when the mobile
  emulator's virtual keyboard opens (`visualViewport` offset).
- [ ] Toggle OS dark mode and confirm both `prefers-color-scheme` branches
  are legible (contrast, no invisible text).
- [ ] Open the browser console throughout and confirm it stays free of
  errors/warnings.

## Walkthrough record (main session, 2026-09-28, built-in browser)

Server: a scratch script wrapping `create_app(document_typer=DeterministicDocumentTyper(...))` with the fake
interview adapter, the log code sender, temporary data directories and `OPENAI_API_KEY` blank, so no provider
call could happen. Viewports: 375×812 (mobile preset) and 1280×900.

Verified: login (code read from stderr, consent checkbox), pre-start panel with a pasted 3-question import and
a self-report, opening line carrying the import notice, three narrative turns with replies, thinking panel per
message (summary line, timings incl. a background `observation_infer` row, accepted fact, gate, planner
decision, runtime status), `结束访谈` → recap → assent `对` → completion banner and disabled composer, history
row with report summary, report card (verdict, display name, share sentence, candidates, reasons with quotes,
caveats), leave-and-return through a fresh tab (re-login, transcript restored from the server), desktop
two-column layout (716 px chat column, 320 px thinking drawer mirroring the latest turn), no horizontal
overflow at either width.

Defects found and fixed during the walkthrough:
- Draft echo detection compared the server's per-request `seq` with transcript sequence numbers (different
  counters), so a sent turn was re-posted on every poll and left a duplicate pending bubble; now a draft is
  echoed when a user turn with identical text appears after the send, and a draft that already has a server
  seq is never posted again (`pages/interview.js`).
- The thinking timings table overflowed the phone viewport; it now scrolls inside its card (`styles.css`).
- Static assets had no `Cache-Control`, so a deploy would leave browsers on stale modules; the shell and
  `/static/*` now send `no-cache` (revalidate via ETag) with a test (`app.py`, `tests/test_web_frontend.py`).
- The raw `:finish` command showed as a user bubble; explicit command turns are dropped from the transcript
  projection with a test (`web/transcript.py`, `tests/test_web_runs.py`).
- Report card showed document-internal segment ids after each quote; hidden in the UI (`components/report.js`).
- Two reasons with an identical claim appeared twice; identical claims are merged into one reason with up to
  three quotes (`report/reasons.py`, unit test).

Not covered by this walkthrough: real touch keyboard behaviour (the built-in browser emulates a mobile
viewport, not an on-screen keyboard); a real provider run.

