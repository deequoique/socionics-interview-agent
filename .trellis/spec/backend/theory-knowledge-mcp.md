# Theory Knowledge Base and MCP Server

Package `socionics_agent/knowledge/` (task `11-27-theory-mcp-server`).

- **Corpus (`corpus.py`)**: built only from `ALLOWED_SOURCES`:
  - `docs/theory/*.md`;
  - the information-theory, Model A v0.2, quadra-language and type-display rule files;
  - probe-bank metadata: `item_id`, `element`, `role`, contrast keys and markers.

  Never index probe `prompt_zh` or `source.original_text_en`, anything under `data/question-banks/sources/`, or the provenance keys `source_document`, `source_class`, `type_membership_source` and `sources`. Tests enforce all of these. Passage IDs are stable (`doc:<file>/<nn>-<heading>`, `rules:<registry>/<kind>/<key>`, `type:<CODE>`, `probe:<item_id>`). `corpus_digest()` hashes `id + text`. Position passages and type profiles carry the Chinese position names from `docs/theory/quadra-language-reference.md` (主导 … 演示), so Chinese queries match.
- **Retrieval (`bm25.py`)**: pure-Python BM25 (k1 = 1.5, b = 0.75) over lowercase ASCII tokens plus CJK bigrams. It is deterministic, and ties break by passage ID.
- **Tools (`tools.py`, pure)**: `search_theory(query, k)` (k clamped to 1..10), `get_element`, `get_model_a_position`, `get_type_profile`. They return `{"passages": [...]}`, or `{"error": ...}` for invalid arguments.
- **Server (`mcp_server.py`)**: the only module that imports `mcp` (optional group `mcp = ["mcp>=2.3,<2.4"]`). It uses the 2.x API, not 1.x `FastMCP`: `mcp.server.mcpserver.MCPServer`, `@server.tool()` and `server.run("stdio")`. Errors raise `ToolError`, which reaches the client as `is_error`. The client used in tests is `mcp.Client(StdioServerParameters(...))`. Run it with `python3 -m socionics_agent.knowledge.mcp_server`. `socionics_agent.cli` must import without `mcp`.
- **`probe_intents(element=None, contrast=None, limit=5)`** (task `11-30-free-conversation-interview`): a fifth, read-only tool for the interview analyst. It lists probe-bank items' `item_id`, `element`, contrast key and expected-observation markers ("what it wants to learn"). It never returns `prompt_zh` or source wording, skips `prompt_style == "task"` items, validates `element`/`contrast` and clamps `limit` to 1..10. It is analyst-only: `report/scribe/loop.py` filters `ANALYST_ONLY_TOOLS` out of the scribe's tool list.
