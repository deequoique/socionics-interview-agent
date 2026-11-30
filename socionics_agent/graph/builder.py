"""Assembly of the explicit A1 LangGraph topology."""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from .nodes import (
    GraphNodeDependencies,
    GraphRunner,
    await_answer,
    bootstrap_and_validate,
    call_model,
    completed,
    execute_transaction,
    failed,
    ingest_answer,
    prepare_action,
    persist_sanitized_state,
    provider_retry,
    replay_answer,
    repair_decision,
    validate_action,
)
from .routing import (
    route_after_bootstrap,
    route_after_await,
    route_after_ingest,
    route_after_persist,
    route_after_validation,
)
from .state import GraphState


def build_graph(runner: GraphRunner, *, checkpointer: Any = None):
    """Compile the A1 graph with named lifecycle boundaries.

    LangGraph owns the loop, routing, retries, interrupts, persistence, and
    terminal transitions.  The injected runner executes exactly one requested
    provider or domain action at a time; response preparation, validation,
    transaction execution, and persistence remain independently observable
    graph nodes.
    """

    dependencies = GraphNodeDependencies(runner=runner)
    graph = StateGraph(GraphState)

    graph.add_node("bootstrap_and_validate", bootstrap_and_validate)
    graph.add_node("await_answer", lambda state: await_answer(state, dependencies))
    graph.add_node("replay_answer", lambda state: replay_answer(state, dependencies))
    graph.add_node("ingest_answer", lambda state: ingest_answer(state, dependencies))
    # The live path uses a graph-owned answer hand-off between the interrupt,
    # provider, and transaction nodes.  Keep that hand-off available until a
    # committed/rejected transaction has crossed the visibility boundary;
    # direct unit callers retain the one-shot behaviour of ``call_model``.
    graph.add_node(
        "call_model",
        lambda state: call_model(state, dependencies, retain_answer=True),
    )
    graph.add_node(
        "prepare_action",
        lambda state: prepare_action(state, dependencies),
    )
    graph.add_node("validate_action", lambda state: validate_action(state, dependencies))
    graph.add_node(
        "execute_transaction",
        lambda state: execute_transaction(state, dependencies),
    )
    graph.add_node("provider_retry", provider_retry)
    graph.add_node("repair_decision", repair_decision)
    graph.add_node(
        "persist_sanitized_state",
        lambda state: persist_sanitized_state(state, dependencies),
    )
    graph.add_node("completed", lambda state: completed(state, dependencies))
    graph.add_node("failed", lambda state: failed(state, dependencies))

    graph.add_edge(START, "bootstrap_and_validate")
    graph.add_conditional_edges(
        "bootstrap_and_validate",
        route_after_bootstrap,
        {
            "call_model": "call_model",
            "ingest_answer": "ingest_answer",
            "replay_answer": "replay_answer",
            "await_answer": "await_answer",
            "completed": "completed",
            "failed": "failed",
        },
    )
    graph.add_conditional_edges(
        "replay_answer",
        lambda state: "ingest_answer" if state.get("status") != "failed" else "failed",
        {"ingest_answer": "ingest_answer", "failed": "failed"},
    )
    graph.add_conditional_edges(
        "await_answer",
        route_after_await,
        {
            "await_answer": "await_answer",
            "ingest_answer": "ingest_answer",
            "failed": "failed",
        },
    )
    graph.add_conditional_edges(
        "ingest_answer",
        route_after_ingest,
        {
            "await_answer": "await_answer",
            "call_model": "call_model",
            "failed": "failed",
        },
    )
    graph.add_conditional_edges(
        "call_model",
        lambda state: "prepare_action" if state.get("execution_result") else "failed",
        {"prepare_action": "prepare_action", "failed": "failed"},
    )
    graph.add_conditional_edges(
        "prepare_action",
        lambda state: "validate_action" if state.get("normalized_result") else "failed",
        {"validate_action": "validate_action", "failed": "failed"},
    )
    graph.add_conditional_edges(
        "validate_action",
        route_after_validation,
        {
            "execute_transaction": "execute_transaction",
            "persist_sanitized_state": "persist_sanitized_state",
            "failed": "failed",
        },
    )
    graph.add_edge("execute_transaction", "persist_sanitized_state")
    # Retry and repair are graph transitions.  Each edge returns to one model
    # call; the injected live runner performs exactly one provider attempt or
    # one ToolExecutor transaction for that node invocation.
    graph.add_edge("provider_retry", "call_model")
    graph.add_edge("repair_decision", "call_model")
    graph.add_conditional_edges(
        "persist_sanitized_state",
        route_after_persist,
        {
            "completed": "completed",
            "await_answer": "await_answer",
            "replay_answer": "replay_answer",
            "call_model": "call_model",
            "provider_retry": "provider_retry",
            "repair_decision": "repair_decision",
            "failed": "failed",
        },
    )
    graph.add_edge("completed", END)
    graph.add_edge("failed", END)
    return graph.compile(checkpointer=checkpointer, name="socionics_a1")


__all__ = ["GraphRunner", "build_graph"]
