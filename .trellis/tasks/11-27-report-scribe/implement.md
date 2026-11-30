# Implement: report scribe agent

Read `prd.md`, then `design.md`. It builds on `knowledge/` (the MCP server) and `report/panel/` (slots and client). No env variables, no live calls, no commits. The live smoke is run only by the main session, with the owner's approval.

## Checklist
1. [ ] `report/scribe.py`:
   - input builder;
   - MCP session helper (lazy `mcp` import, stdio client, `list_tools`, `call_tool`);
   - tool conversion;
   - the auto-tool loop with budget, nudge and repair;
   - citation validation;
   - `ScribeResult`, `FakeScribe`.
2. [ ] `scribe.json` store, plus the `ReportCard.scribe` field and its `to_dict` / `from_dict`.
3. [ ] Runner and `create_app` seam (`scribe=`), the precedence rule, and the non-fatal integration.
4. [ ] `report.js` 「理论依据」 and 「讨论纪要」 sections, plus `strings.js` labels.
5. [ ] `scripts/scribe_smoke.py` with a `--fake` mode.
6. [ ] Tests listed in the design.

## Validation

```bash
python3 -m unittest tests.test_report_scribe -v
python3 -m unittest discover -s tests
```

## Review gate

Report back:
- the converted tool list as the model sees it;
- one full fake-loop transcript (tool calls and returned IDs);
- the card's `scribe` JSON from the runner test;
- the full-suite result.

## Rollback

The scribe is optional on the card. Leaving no scribe slot available, or injecting `scribe=False`, removes it.
