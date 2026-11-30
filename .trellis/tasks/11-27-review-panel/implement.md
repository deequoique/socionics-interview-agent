# Implement: multi-model review panel

Read `prd.md`, then `design.md`. The prerequisite is the `chat` / `tool` structured-output modes (`11-26-structured-output-tool-mode`), uncommitted in the working tree. Do not modify them.

No live provider calls, no commits, and never read real keys in tests.

The work is dispatched in chunks. Each chunk ends green, and the main session reviews between chunks.

## Chunk 1: panel document
- [ ] `question_text` meta in `context/build_interview.py`.
- [ ] `render_panel` in `context/render.py`.
- [ ] `report/panel/evidence.py`.
- [ ] Tests: a byte-identity regression for `render_full`, plus the `render_panel` and evidence tests.

## Chunk 2: slots and clients
- [ ] `config` accessors (`SOCIONICS_PANEL_GEMINI_API_KEY`, `SOCIONICS_PANEL_GEMINI_BASE_URL`, `SOCIONICS_PANEL_CLAUDE_API_KEY`, `SOCIONICS_PANEL_CLAUDE_BASE_URL`), `_VARIABLE_DEFAULTS` and `.env.example` comments.
- [ ] `report/panel/slots.py` and `client.py`, plus tests with a fake `chat.completions`.

## Chunk 3: protocol and verdict
- [ ] `schemas.py`, `protocol.py`, `verdict.py`, `store.py` and `fake.py`, plus the protocol tests listed in the design.

## Chunk 4: runner and builder integration
- [ ] The `panelists=` seam on `ReportRunner` and `create_app`, the injection precedence rule, the panel path, the fallback and the `path` field.
- [ ] `ReportCard.panel`, the v2 schema with v1 read support, and `panel.json`.
- [ ] Web report tests with fake panelists. The existing report tests must stay unchanged and green.

## Chunk 5: display and consent
- [ ] The panel block in `report.js` and its labels in `strings.js`.
- [ ] Consent sentence and v2 bump (`config`, `strings.js`, `.env.example`, tests).
- [ ] A manual check in the built-in browser against fake panelists at 375 px and 1280 px.

## Chunk 6: smoke script
- [ ] `scripts/panel_smoke.py`. The main session runs it only after owner approval.

## Validation (every chunk)

```bash
python3 -m unittest discover -s tests
```

## Review gate

At the end of each chunk, report the files changed, the new tests and the full-suite count.

## Rollback

The panel is reachable only through the runner seam. Disabling it means making `available_slots()` return fewer than 2 slots, for example by removing the Gemini and Anthropic keys from `.env`. That falls back to today's vote path, now on the panel render.
