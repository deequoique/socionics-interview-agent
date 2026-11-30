# Product v0.1: accounts, web interview, questionnaire import, report

Parent task. It owns the source requirement set, the child-task map, the cross-child acceptance criteria and the final integration review. It has no direct implementation work; start the child that owns the next deliverable, never this task.

## Source requirements (owner, 2026-09-26)

- S1 The product needs real user accounts so that information can be collected per person for operations. The user system is built first.
- S2 Login is by verification code, no passwords. Channel unspecified; email first, SMS later behind the same sender adapter.
- S3 The web frontend ships with the backend, works on phones and desktops, and a user who leaves the page can come back and continue an unfinished test. Resumption is from server-side state, never from anything held only in the browser.
- S4 Every test run is a cold start: a user's earlier runs never enter the model's context. History serves operations and stability statistics only.
- S5 The 24Q questionnaire is not a form in the product. It is a small import step: a user who already completed a questionnaire pastes or uploads it, and the interview then builds on that content ("基于问卷内容再去做问答").
- S6 The product has exactly two pages, the interview and the history list, plus what login requires.
- S7 When an interview ends the user receives a report card with the judged type, the reasons and a probability.
- S8 The runtime's own internals (element observations, gate state, judgements, probe choices) are shown in a collapsible "thinking" panel on the interview page, and the elapsed time of every pipeline step is preserved and visible per turn, because the owner optimises the pipeline from those numbers. Existing timing instrumentation must never be dropped when the runtime moves behind the web layer.
- S9 Information collected beyond the test: self-reported type or other people's typing verdicts (reference labels for evaluation only, never model context), basic demographics, contact for retest invitations, informed consent with data-use authorization.

## Decisions and defaults (owner confirmed or accepted by silence)

- D1 Backend: FastAPI + uvicorn as a new optional dependency group `web`; SQLite via stdlib `sqlite3`; single process.
- D2 Verification codes over email (stdlib SMTP) with a log sender for development; SMS is a later adapter.
- D3 Frontend: static HTML/CSS/JS served by the same service, no Node toolchain, mobile-first.
- D4 Consent is a required checkbox at first login. Self-report and demographics are optional fields inside the import step. Contact is the login email.
- D5 Report: N independent document-judge samples, default 5, fixed reasoning effort; probability = vote share; "judged" wording only when the top share ≥ 0.6, else "leaning"; ties are "undecided between".
- D6 Thinking panel visibility is an environment variable (`full` | `timings` | `off`), default `full`. Note the priming risk: `full` shows judge top-3 type codes mid-interview.
- D7 The runtime's observation-based final report is stored with the report for research and surfaced in the thinking panel; the report card itself shows the document-judge verdict only.
- D8 Type display names (16 Chinese names + one-line descriptions) are drafted by the implementer and reviewed by the owner before release.

## Child-task map and ordering

| Child | Deliverable | Depends on |
|---|---|---|
| 09-26-web-foundation | app factory, SQLite migrations, `serve` command, shared adapter factory, static mount, env vars | – |
| 09-26-auth-and-users | verification-code login, sessions, consent, profile, self-report | web-foundation |
| 09-26-interview-runs-api | run registry, turns, transcript, resume, history, completion hook | auth-and-users |
| 09-26-turn-trace | per-step timings and runtime internals captured per turn, trace API | interview-runs-api |
| 09-26-questionnaire-import | parser extracted to the package, import at run creation, ledger feed | interview-runs-api |
| 09-26-context-document | per-run document view (import + interview), full render, label masking | web-foundation (pure library; only shares config conventions) |
| 09-26-report-generation | sampled document judge, verbatim reasons, probability, storage, API | questionnaire-import, context-document, turn-trace |
| 09-26-web-frontend | login, interview page with import panel and thinking panel, history with report | interview-runs-api, turn-trace; final integration after report-generation |

Parent/child links are not a dependency system; each child's `prd.md`/`implement.md` restates its own ordering.

## Cross-child acceptance criteria

- [ ] A1 Offline end-to-end (fake adapters, log code sender, deterministic document typer): request code → verify with consent → create run with an imported questionnaire → several turns → finish → run `completed` → report `ready` → history lists the run with its type → trace endpoint returns per-turn timings and internals. One test drives this whole path through the HTTP test client.
- [ ] A2 Resume: after the run registry evicts the coordinator, the next transcript request rebuilds it from the private store and returns the complete transcript; a duplicate `client_turn_id` is accepted once.
- [ ] A3 Privacy: the SQLite database contains no transcript text, no questionnaire text, no report text and no verification codes in clear; every run, trace, import and report endpoint returns 404 for a non-owner; no API response used by the model contains a reference label.
- [ ] A4 Timing preservation: for a turn processed through the web layer, the trace contains at least the same set of `observe` stages that the CLI's stderr diagnostics print for the same fake-adapter turn.
- [ ] A5 Existing suites stay green (`python3 -m pytest tests -q`) and the CLI `interview` command behaves as before.
- [ ] A6 Manual review in the built-in browser at 375 px and 1280 px widths against the fake adapter: login, import panel, chat, thinking panel, history, report card.

## Deferred to 0.2

Full 24Q online form; surface-statistics header; topic retrieval and the automatic context assembler purposes beyond `full`; research export and retest-invitation commands; SMS sender; multi-process deployment; result explanation beyond the report card.
