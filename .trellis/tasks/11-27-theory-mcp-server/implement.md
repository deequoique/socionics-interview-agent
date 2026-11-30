# Implement: theory knowledge MCP server

Read `prd.md`, then `design.md`. No env variables, no network, no commits.

## Checklist

1. [ ] `python3 -m pip install 'mcp>=2.3,<2.4'`. Read the installed SDK's server API (tool registration, stdio run) and client API (stdio client and session: list_tools, call_tool), and write down the exact names used in a short comment at the top of `mcp_server.py`.
2. [ ] Add the `mcp` group to `pyproject.toml` `[project.optional-dependencies]`.
3. [ ] `knowledge/corpus.py` plus `tests/test_knowledge_corpus.py`.
4. [ ] `knowledge/bm25.py` plus `tests/test_knowledge_bm25.py`.
5. [ ] `knowledge/tools.py` plus `tests/test_knowledge_tools.py`.
6. [ ] `knowledge/mcp_server.py` plus `tests/test_knowledge_mcp_server.py` (`skipUnless` `mcp` importable).
7. [ ] Add a short README section: how to run the server and how to inspect it with MCP Inspector.

## Validation

```bash
python3 -m unittest tests.test_knowledge_corpus tests.test_knowledge_bm25 tests.test_knowledge_tools tests.test_knowledge_mcp_server -v
python3 -m unittest discover -s tests
python3 -c "import socionics_agent.cli"   # must work without importing mcp
```

## Review gate

Report back:
- the passage count per source;
- three example passage IDs per source;
- the `search_theory("Ni 在创造位")` top-5 IDs;
- the full-suite result.

## Rollback

All changes are new files plus one `pyproject.toml` group, so delete `socionics_agent/knowledge/`, the four test files and the group.
