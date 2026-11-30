# Integration plan (parent)

The parent has no code of its own. Use it to sequence children and to run the final integration review.

1. Start children in this order: web-foundation → auth-and-users → interview-runs-api → turn-trace → questionnaire-import → context-document (may run in parallel with turn-trace/questionnaire-import) → report-generation → web-frontend.
2. After each child finishes, re-run `python3 -m pytest tests -q` and `python3 -m compileall -q socionics_agent scripts` before starting the next.
3. Final integration review, after web-frontend:
   - Run the cross-child acceptance test A1 and the resume test A2 from `prd.md`.
   - Grep the SQLite file and the `data/web` directory for a known fake transcript sentence and a known code: zero hits (A3).
   - Compare CLI stderr diagnostics with the trace for one fake turn (A4).
   - Manual review in the built-in browser at 375 px and 1280 px (A6); record findings in this file.
4. Update `.trellis/spec/backend/index.md` with a new "Web service" guideline and update `element-evidence-pipeline.md` (questionnaire rows in a live ledger) and `conversation-first-interview.md` (trace capture) as the children specify.
5. Archive children, then this parent.
