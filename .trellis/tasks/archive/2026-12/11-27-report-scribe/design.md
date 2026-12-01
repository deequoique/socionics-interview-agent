# Design: report scribe agent (MCP tool calling + agentic RAG)

## Model choice (from the 2026-11-27 relay probes)

The scribe needs a multi-turn tool loop with `tool_choice: "auto"`.

| Vendor on aispot | Auto tool calls | Forced tool calls | Notes |
|---|---|---|---|
| Claude `claude-sonnet-5-5` | works | rejected by the relay | **primary** |
| GPT `gpt-6.1-sol` | untested | rejected by the relay | content filter is intermittent |
| Gemini `gemini-3.8-flash` | untested | works | |

- The scribe uses the **Claude panel slot** (`report/panel/slots.CLAUDE_SLOT`; key `SOCIONICS_PANEL_CLAUDE_API_KEY`) and builds its client the same way `PanelistClient` does.
- `SCRIBE_SLOT_PREFERENCE = ("claude", "gpt")` is a commented constant. The first available slot is used; the smoke test (below) decides whether GPT stays in the list.
- With no usable slot the scribe is skipped, and the card says so.

## Flow

```text
verdict (panel or single-model fallback)
  → build scribe input (verdict type + display, minority, key reasons with quotes, change log)
  → start MCP stdio server: python -m socionics_agent.knowledge.mcp_server   (mcp.Client + StdioServerParameters)
  → list_tools → convert to Chat Completions function tools + one local `submit_report_sections` tool
  → loop (tool_choice "auto"):
        model calls MCP tools → execute via MCP client → append tool results (passage ids + text)
        model calls submit_report_sections → validate → done
        model answers in plain text → one nudge ("请调用 submit_report_sections 提交")
     budget: MAX_TOOL_CALLS = 6 MCP calls; after the budget, only the submit tool is offered
  → validate citations ⊆ ids returned in THIS session
  → on failure: one repair turn with the error; still failing → sections omitted
```

- `mcp` is imported lazily inside `report/scribe.py`. If it is not installed, the scribe is skipped with `scribe_unavailable:mcp_missing`.
- The MCP client is async, so the scribe runs `asyncio.run(...)` inside the report worker thread. Each report run starts and stops its own server subprocess.

## Input (no raw document)

```json
{"verdict": {"kind": "judged", "type": "ILE", "name_zh": "构想推理型", "probability": 0.6, "agreement": "3-0"},
 "minority": null,
 "reasons": [{"claim_zh": "...", "quotes": ["..."]}],
 "changes": [{"label": "B", "from": "LII", "to": "ILE", "because": "A-r0-1"}],
 "panel_theory_claims": [{"ref": "A-r0-1", "claim_zh": "..."}]}
```

- Quotes are the already-verified ones from the verdict's reasons.
- On the fallback path, `changes` and `panel_theory_claims` are empty.

## Output schema (`submit_report_sections`)

```json
{"theory_basis": [{"claim_zh": "...", "passage_ids": ["type:ILE", "rules:model-a/position/leading"]}],   // 1..5 items, 1..3 ids each
 "discussion_summary_zh": "...",                                                                      // ≤ 300 chars; "" on fallback path
 "checked_claims": [{"ref": "A-r0-1", "status": "consistent|inconsistent|unclear", "passage_ids": [...], "note_zh": "..."}]}  // optional, ≤ 5
```

Validation:
- Every `passage_ids` entry must have been returned by a tool call in this session.
- `claim_zh` and `note_zh` must be non-empty, and IDs unique within an item.
- `checked_claims[].ref` must exist in the input.

## Persistence and display

- `scribe.json` (atomic, 0600, private run directory) records:
  - the slot vendor and model;
  - each tool call: name, arguments, returned IDs, elapsed time;
  - the total elapsed time, `status` (`ok` | `skipped` | `failed`) and its reason;
  - the validated output.
- The report card gains an optional `scribe` field:
  - `{status, reason, theory_basis: [{claim_zh, passages: [{id, title}]}], discussion_summary_zh, checked_claims}`;
  - the schema stays `report-card.v2` (additive; `from_dict` uses `.get`).
- `report.js` adds 「理论依据」 (each claim, then its passage titles in small text with the ID) and 「讨论纪要」, shown when `scribe.status == "ok"`. For any other status nothing is shown.
- Trace:
  - `measured("scribe")` for the whole loop;
  - `measured(f"scribe_tool_{name}")` for each MCP call;
  - `measured("scribe_model")` for each model turn.

## Runner integration

- `ReportRunner(..., scribe=None)` and `create_app(..., scribe=None)`. Precedence follows the panel rule:
  - an injected `scribe` is used;
  - otherwise, if `document_typer` is injected and no scribe, the scribe is disabled (protects existing tests from real keys);
  - otherwise the scribe is built from the env.
- The scribe runs after the verdict and before `builder.build`. **A scribe failure never fails the report**: its status and reason go on the card.
- Time budget: `SCRIBE_TIMEOUT_SECONDS = 120` (constant), enforced around the whole loop.

## Fake scribe

`report/scribe.py::FakeScribe` drives the **real MCP server** with a fixed script:
1. `get_type_profile(verdict)`;
2. `search_theory(<verdict type code> + first reason claim)`;
3. submit two claims citing the returned IDs.

It is used in tests (skipped when `mcp` is not installed) and in the notebook.

## Smoke

`scripts/scribe_smoke.py` makes one live scribe run on a synthetic verdict (`ILE`, two reasons). It prints the tool calls, whether validation passed, and the latency. It stores nothing. Owner approval is needed; it also tells us whether to keep GPT as the second choice.

## Testing

- Loop tests with a fake `chat.completions` that issues tool calls, run against the real MCP server:
  - happy path;
  - plain-text reply → nudge → submit;
  - budget exhausted → submit-only;
  - a fabricated passage ID → repair → success;
  - a repair that fails → sections omitted.
- Runner tests:
  - an injected FakeScribe puts the `scribe` section on the card;
  - a scribe exception leaves the report ready with `status: failed`;
  - an injected `document_typer` disables the scribe;
  - a missing `mcp` gives `skipped`.
- A `report.js` static-strings test.
