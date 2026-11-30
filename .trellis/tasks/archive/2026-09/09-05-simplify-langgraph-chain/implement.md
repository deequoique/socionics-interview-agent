# Implementation plan

## Phase 1 — Baseline and contract inventory

- [x] Record current graph topology and focused test baseline.
- [x] Read the backend assessment-policy runtime contract and identify tests
      covering pause/resume, privacy, retry, repair, transaction, and terminal
      behavior.
- [x] Confirm the implementation scope does not overlap unrelated dirty files.

## Phase 2 — Compact the graph

- [x] Refactor `build_graph` to remove marker-only registrations and edges.
- [x] Fold initial routing and answer-interrupt preparation into surviving
      boundaries while preserving live/replay selection.
- [x] Fold select/analysis/finalization request markers into the model boundary.
- [x] Combine provider-response capture and normalization into one named
      preparation node with equivalent safe failure behavior.
- [x] Keep validation, transaction, persistence, retry, repair, and terminal
      boundaries distinct.
- [x] Preserve compatibility imports or aliases only where required; do not
      register aliases as extra graph nodes.

## Phase 3 — Update and run verification

- [x] Update directly affected graph tests to assert compact topology and
      external behavior rather than removed marker-node internals.
- [x] Run focused graph-native tests covering builder topology, nodes, runtime,
      live engine, server contract, parity smoke, and persistence failure.
- [x] Run Python compilation and `git diff --check`.
- [x] Review the diff for accidental edits to unrelated working-tree changes.

## Validation commands

```bash
python3 -m unittest \
  tests.test_langgraph_nodes \
  tests.test_langgraph_runtime \
  tests.test_langgraph_live_engine \
  tests.test_langgraph_server_contract \
  tests.test_langgraph_parity -v
python3 -m py_compile socionics_agent/graph/*.py tests/test_langgraph_*.py
git diff --check
```

## Rollback points

- Revert only the graph topology consolidation if pause/resume or privacy
  contracts regress.
- Restore separate response-preparation boundaries if normalization failures or
  compatibility tests expose a behavior difference.
- Do not revert or rewrite unrelated pre-existing working-tree changes.
