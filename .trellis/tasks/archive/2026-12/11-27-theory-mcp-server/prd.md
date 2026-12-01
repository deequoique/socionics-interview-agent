# Theory knowledge MCP server

Child of `11-27-ca6123-course-adaptation`. Owner decision D6 applies.

## Goal

The project's own Socionics theory material becomes a retrievable knowledge base, exposed through an MCP server, so that an agent can look theory up by tool call. This covers the course's Action stage and the agentic-RAG and MCP bonus items.

## Requirements

- R1 Corpus: only project-authored material.
  - `docs/theory/*.md`.
  - `data/rules/` information-theory rules, Model A structure v0.2 (function stacks), quadra rules and type display.
  - Probe bank metadata (element and expected markers), but not prompt text adapted from external sources.
  - Nothing from `data/question-banks/sources/` and no participant data.
- R2 Chunk the corpus into passages with stable IDs (source path plus section key). Retrieval is BM25 over Chinese character bigrams (plus ASCII tokens), pure Python, deterministic, with a stable tie-break. No embedding service.
- R3 The tools, each returning passage IDs with text:
  - `search_theory(query, k)`
  - `get_element(element)`: one of Ti/Te/Fi/Fe/Ni/Ne/Si/Se.
  - `get_model_a_position(position)`
  - `get_type_profile(type)`: display name, description, and the function stack from `model_a.stack`.
- R4 An MCP stdio server built with the official `mcp` Python SDK, with the version pinned in a new optional dependency group. The same functions are importable in-process for offline tests.
- R5 Invalid arguments (unknown element, type or position) return a clear tool error, not an exception trace.

## Acceptance criteria

- [ ] A test starts the stdio server, lists the four tools through an MCP client and calls each successfully.
- [ ] Retrieval is deterministic: the same query returns the same IDs in the same order across processes.
- [ ] A test asserts that no corpus passage comes from excluded paths.
- [ ] Manual check with MCP Inspector (recorded for the video).

## Out of scope

Embeddings; remote (HTTP) MCP transport; write tools.
