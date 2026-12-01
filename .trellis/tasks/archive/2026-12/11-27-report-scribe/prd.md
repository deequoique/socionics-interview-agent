# Report scribe agent with MCP tool calling

Child of `11-27-ca6123-course-adaptation`.

## Goal

After the panel reaches its verdict, a scribe agent writes the report's 「理论依据」 (theory basis) and 「讨论纪要」 (discussion summary). It looks theory up through the MCP server, deciding itself what to query and how many times, and every theory claim must cite a passage it actually retrieved. This is the course's tool-calling and agentic-RAG demonstration.

## Ordering

Needs `11-27-theory-mcp-server`. Consumes `11-27-review-panel` output; it may be developed first against today's vote output and switched over when the panel lands.

## Requirements

- R1 Input: the verdict type, the minority opinion if any, key reasons per round and the position-change log. Raw document text is limited to the verified quotes already selected.
- R2 The scribe starts the MCP server over stdio, lists its tools, converts them to Chat Completions function tools and adds a local `submit_report_sections` tool. It runs a loop with `tool_choice: "auto"`: at most 6 MCP calls, then submit-only. It uses the Claude panel slot first, because the 2026-11-27 probes showed forced tool calls rejected for GPT and unsupported for Claude, while Claude's auto tool calls work. (Amended 2026-11-27 during design; this replaces the original Responses forced-tool wording. See `design.md`.)
- R3 Output schema:
  - `theory_basis`: a list of {claim, passage_ids}.
  - `discussion_summary`: short Chinese text.
  - Optionally `checked_claims`: panelist theory claims compared with retrieved passages.
- R4 Validation: every `passage_ids` entry must be among the IDs returned by tool calls in this session. A failure gets one retry. If it fails again, both sections are omitted, and the rest of the report is produced as normal and records why.
- R5 The trace records each tool call (tool name, arguments, returned passage IDs, latency) and the loop's total.
- R6 The report card (`report/builder.py`, `web/static/components/report.js`) shows the two sections, and each theory point lists its passage IDs.
- R7 A deterministic fake scribe for tests and the notebook. It drives the real MCP server with fixed calls.

## Acceptance criteria

- [ ] Offline: the fake scribe against the real MCP server produces both sections, with citations that pass validation.
- [ ] A fabricated passage ID is rejected; after the retry fails, the report still becomes ready without the sections.
- [ ] The trace shows the tool calls for a report run.
- [ ] The existing test suite stays green.

## Out of scope

The scribe changing the verdict; tool use by the panelists themselves.
