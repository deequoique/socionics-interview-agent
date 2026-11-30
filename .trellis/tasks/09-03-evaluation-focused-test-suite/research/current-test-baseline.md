# Current test baseline

## Verified state

- `python3 -m unittest discover -s tests -v` passes all 247 tests in 30.772 seconds.
- `python3 -m py_compile` passes for the package and scripts.
- `python3 -m pip check` reports no broken requirements.
- The graph-native deterministic `single-turn-check` completes successfully.
- The local environment does not currently provide coverage, pytest, ruff,
  mypy, or hypothesis. This task does not treat adding those tools as the
  primary outcome because the requested goal is behavioral evaluation, not
  line coverage.

## Suite shape

The current suite contains 25 test modules and 247 test methods. The largest
test modules by method count are:

- `test_langgraph_runtime.py`: 27
- `test_tool_loop.py`: 24
- `test_scoring.py`: 23
- `test_langgraph_nodes.py`: 19
- `test_single_turn_loop.py`: 16
- `test_interactive_cli.py`: 12
- `test_langchain_adapter.py`: 12
- `test_langgraph_live_engine.py`: 12

Measured in isolated module runs, the expensive modules are:

- `test_langgraph_parity.py`: about 20.1 seconds
- `test_langgraph_runtime.py`: about 7.4 seconds
- `test_interactive_cli.py`: about 6.6 seconds
- `test_single_turn_trace_cli.py`: about 4.0 seconds

These timings include a fresh Python process per module and are useful only for
relative prioritization.

## Evaluation baseline

- The frozen visible and private-label projections contain 20 paired cases and
  cover all 16 Socionics types.
- The development partition contains 56 eligible core cases after the one
  permanent development smoke case and the 20 frozen cases are excluded.
- The current task log explicitly says no valid completed 20-case accuracy
  result exists.
- A partial run completed nine paired cases. It is not an accuracy result, but
  its safe operational projection shows all nine completed A1 runs consumed 24
  questions, stopped zero times before q24, and ended uncertain.
- The same partial artifact reports roughly 344,797 observed total tokens and
  653 seconds per observed A1 arm, versus roughly 5,031 tokens and 11.8 seconds
  per observed B0 arm. These figures are diagnostic only because the run was
  incomplete.

## Structural mismatch to resolve before a formal evaluation

`scripts/run_frozen_pilot.py` currently invokes the legacy `ToolLoop` directly,
while the supported CLI and Agent Server paths use the compiled LangGraph
facade. Its B0 and A1 retry loops are also unbounded. A whole-agent evaluation
must exercise the supported compiled graph and terminate every arm with a
bounded success or classified failure before it can be considered an
acceptance test of the deployed Agent.

## Working distinction

This task should separate two concerns:

1. A small contract safety suite protects privacy, data boundaries,
   checkpoint identity, idempotency, atomicity, and provider protocol shape.
2. A separate evaluation workflow measures whole-Agent outcome correctness,
   trajectory quality, consistency, stopping behavior, and cost on controlled
   datasets.

Tests that merely restate private implementation branches should not survive
when the same externally visible invariant is covered at the compiled-graph
boundary. Tests protecting a unique safety or data-integrity invariant must
not be deleted merely to reduce the count.
