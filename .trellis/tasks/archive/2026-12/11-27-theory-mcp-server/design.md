# Design: theory knowledge MCP server

## Module layout

```text
socionics_agent/knowledge/
  __init__.py
  corpus.py      # build passages from the allowlisted sources (pure, deterministic)
  bm25.py        # tokenizer + BM25 index (pure Python)
  tools.py       # the four tool functions over corpus + index (pure, importable offline)
  mcp_server.py  # official `mcp` SDK stdio server wrapping tools.py; main()
```

Entry point: `python3 -m socionics_agent.knowledge.mcp_server` (stdio). `mcp` is imported only inside `mcp_server.py`, so the package and the CLI import cleanly without it. New optional dependency group in `pyproject.toml`: `mcp = ["mcp>=2.3,<2.4"]`. Confirm the 2.x API (server class, tool registration, stdio runner, client session) against the installed SDK before writing code; do not assume the 1.x `FastMCP` API.

## Corpus (allowlist only)

| Source | Passages | Passage ID |
|---|---|---|
| `docs/theory/information-theory-reference.md` | one per `##` section | `doc:information-theory/<n>-<heading>` |
| `docs/theory/quadra-language-reference.md` | one per deepest heading (`##`/`###`/`####`) | `doc:quadra-language/<n>-<heading>` |
| `docs/theory/type-display-reference.md` | one per `##` section | `doc:type-display/<n>-<heading>` |
| `data/rules/information-theory-rules.v0.1.json` | one per element (`elements.<Ti..Se>`), one per dimension, one per question route, one for constraints | `rules:information-theory/element/<Ti>` etc. |
| `data/rules/model-a-structure.v0.2.json` | one per position (`position_dimensions.1..8` joined with `theory_vocab.POSITIONS` names), one for interpretation rules | `rules:model-a/position/<leading>` |
| `data/rules/quadra-language-rules.v0.1.json` | one per quadra, one per axis, one for signal semantics | `rules:quadra/<quadra>/<Alpha>` |
| derived type profiles | one per type: `type-display` name and one-liner + `model_a.stack` rendered as "position: element" + quadra membership | `type:<EIE>` |
| `data/question-banks/probes.v0.1.json` | one per item: `item_id`, `element`, `role`, contrast keys, `expected_observations.markers` only | `probe:<item_id>` |

Rules:
- `<n>` is the section's ordinal in the file (two digits) and `<heading>` is the heading text with whitespace collapsed to `-`. IDs change only when the source text changes.
- Never index `prompt_zh` or `source.original_text_en` of any probe item. Never index anything under `data/question-banks/sources/`.
- Drop provenance fields (`source_document`, `source_class`, `type_membership_source`, `sources`) from rule passages. They name a private reference document.
- Each passage is `{id, source, title, text}`. JSON entries are rendered as readable `key: value` lines; order follows the file.
- Corpus order is fixed by the allowlist order above, then the file order. `corpus_digest()` returns a sha256 over `id + text` of all passages, for traces.
- The corpus is built once per process and cached.
- Reuse the existing loaders: `model_a.load_registry` / `stack`, `report.type_display.load_type_display`, `probe_bank.load_probe_bank` (default digest pin), `theory_vocab.POSITIONS`, `information_theory.ELEMENTS`.

## Retrieval

- Tokens: lowercase ASCII word tokens (`[a-z0-9]+`, so `ti`, `ne` and `leading` are tokens) plus overlapping CJK character bigrams. A single CJK character between non-CJK characters becomes a unigram.
- BM25 with k1 = 1.5 and b = 0.75 (module constants). The score is computed over `title + text`.
- Ties are broken by passage ID ascending. A query with no tokens returns an empty list.

## Tools (`tools.py`, pure)

| Tool | Arguments | Returns |
|---|---|---|
| `search_theory` | `query: str`, `k: int = 5` (clamped to 1..10) | `{"passages": [{id, title, text, score}]}` |
| `get_element` | `element` ∈ `ELEMENTS` | the element's rules passage plus its doc table row passage |
| `get_model_a_position` | `position` ∈ `POSITIONS` | the position passage |
| `get_type_profile` | `type` ∈ `SOCIONICS_TYPES` | the `type:<code>` passage |

- Invalid arguments return `{"error": "<short message listing the valid values>"}`; the server surfaces this as a tool error, not a crash.
- Every returned passage carries its ID. The scribe validates citations against these IDs.

## MCP server

- Register the four tools with typed parameters and docstrings, which become the tool descriptions the model sees.
- The server is stdio only, has no write tools and performs no network I/O.
- `main()` builds the corpus eagerly at start-up, so that errors surface before the first call.

## Testing

- `tests/test_knowledge_corpus.py`:
  - every passage comes from an allowlisted path;
  - there is no `prompt_zh` or `original_text_en` text: every augusta item's `original_text_en` and `prompt_zh` must be absent from all passage texts;
  - there are no provenance fields;
  - IDs are unique;
  - the digest is stable across two builds;
  - there are 16 type profiles whose stacks match `model_a.stack`.
- `tests/test_knowledge_bm25.py`: the tokenizer cases (mixed Chinese and codes); deterministic ranking and tie-break; an empty query.
- `tests/test_knowledge_tools.py`: each tool's happy path and the invalid-argument error.
- `tests/test_knowledge_mcp_server.py` (skipped when `mcp` is not importable): start the stdio server as a subprocess through the SDK client, list the tools (all four, with parameter schemas) and call each one.
