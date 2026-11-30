"""Incremental replay runner for the LangGraph A1 workflow.

Replay is a data source, not a second orchestration implementation.  The
compiled graph calls this module for the same one-step boundaries used by the
live runner; this module only supplies the selected case answer when the
graph reaches the corresponding pending question.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from ..constants import SINGLE_TURN_TOOL_PROTOCOL_VERSION
from ..loop import DeterministicSingleTurnToolCallingAdapter
from ..policy import SingleTurnScoredFullReplayPolicy, SingleTurnThresholdStopPolicy
from ..scoring import EvidenceScoringConfig
from ..schemas import AgentCase, QuestionBank
from ..tools import LiveAnswerSource, ToolExecutor
from .langchain_adapter import LangChainToolCallingAdapter
from .live import GraphCheckpointStore, GraphSingleTurnEngine, _digest
from .state import ANSWER_SUBMISSION_SCHEMA_VERSION, AnswerSubmission, GraphIdentity, GraphState
from .transport import (
    ReplayCaseHandoffError,
    get_replay_case_handoff,
    replay_case_metadata,
)


def _replay_policy(request: Mapping[str, Any]):
    scoring_config = EvidenceScoringConfig(
        min_leader_score=int(request.get("min_leader_score", 3)),
        min_margin=int(request.get("min_margin", 2)),
        min_stable_batches=int(
            request.get("min_stable_turns", request.get("min_stable_batches", 2))
        ),
    )
    mode = str(request.get("mode", "full-replay"))
    if mode == "full-replay":
        return SingleTurnScoredFullReplayPolicy(
            scoring_config=scoring_config,
            shadow_observation_mode=True,
        )
    if mode == "threshold-stop":
        return SingleTurnThresholdStopPolicy(
            scoring_config=scoring_config,
            shadow_observation_mode=True,
        )
    raise ValueError("unsupported_mode")


def _replay_components(
    request: Mapping[str, Any], *, thread_id: str | None = None
):
    """Resolve replay data and provider dependencies without graph state.

    The returned tuple is kept source-compatible with the adapter wiring tests:
    ``(case, question_bank, adapter, identity_model)``.  Policy resolution is
    deliberately separate because callers that only inspect adapter identity
    must not construct a domain engine.
    """

    case_value = request.get("case")
    bank_value = request.get("question_bank")
    if not isinstance(bank_value, Mapping):
        raise ValueError("invalid_graph_request")
    try:
        case_token = request.get("case_token")
        if case_token is not None:
            if not isinstance(thread_id, str) or not thread_id:
                raise ReplayCaseHandoffError()
            case = get_replay_case_handoff(thread_id, case_token)
            if not isinstance(case, AgentCase):
                raise ReplayCaseHandoffError()
            # The metadata in GraphState is an integrity binding for the
            # opaque capability.  Do not let a caller pair a valid token with
            # a different respondent/question set.
            if replay_case_metadata(case_value) != replay_case_metadata(case):
                raise ReplayCaseHandoffError()
        else:
            if not isinstance(case_value, Mapping):
                raise ValueError("invalid_graph_request")
            case = AgentCase.from_dict(case_value)
        bank = QuestionBank.from_dict(bank_value)
    except ReplayCaseHandoffError:
        raise
    except Exception as exc:
        raise ValueError("invalid_graph_request") from exc

    adapter_name = str(request.get("adapter", "fake"))
    scenario = str(request.get("scenario", "steady_convergence"))
    if adapter_name == "openai":
        reasoning_effort = str(request.get("reasoning_effort", "low"))
        adapter = LangChainToolCallingAdapter.from_env(
            model=request.get("model"),
            reasoning_effort=reasoning_effort,
        )
        identity_model = f"{adapter.model_version}@reasoning={reasoning_effort}"
    elif adapter_name == "fake":
        adapter = DeterministicSingleTurnToolCallingAdapter(scenario=scenario)
        identity_model = f"{adapter.model_version}@scenario={scenario}"
    else:
        raise ValueError("unsupported_adapter")
    return case, bank, adapter, identity_model


def replay_graph_identity(request: Mapping[str, Any], *, run_id: str) -> GraphIdentity:
    """Derive replay behavior identity without constructing the old runtime."""

    try:
        case_metadata = replay_case_metadata(request.get("case"))
    except ReplayCaseHandoffError:
        raise ValueError("invalid_graph_request")
    bank_value = request.get("question_bank")
    if not isinstance(bank_value, Mapping):
        raise ValueError("invalid_graph_request")
    try:
        bank = QuestionBank.from_dict(bank_value)
    except Exception as exc:
        raise ValueError("invalid_graph_request") from exc
    adapter_name = str(request.get("adapter", "fake"))
    scenario = str(request.get("scenario", "steady_convergence"))
    if adapter_name == "openai":
        reasoning_effort = str(request.get("reasoning_effort", "low"))
        adapter = LangChainToolCallingAdapter.from_env(
            model=request.get("model"),
            reasoning_effort=reasoning_effort,
        )
        identity_model = f"{adapter.model_version}@reasoning={reasoning_effort}"
    elif adapter_name == "fake":
        adapter = DeterministicSingleTurnToolCallingAdapter(scenario=scenario)
        identity_model = f"{adapter.model_version}@scenario={scenario}"
    else:
        raise ValueError("unsupported_adapter")
    policy = _replay_policy(request)
    runtime_config = {
        "policy": dict(policy.semantic_config()),
        "max_model_turns": int(request.get("max_model_turns", 128)),
        "max_retries": int(request.get("max_retries", 1)),
    }
    policy_digest = "policy_" + hashlib.sha256(
        json.dumps(
            runtime_config,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:24]
    return GraphIdentity(
        run_id=run_id,
        respondent_id=str(case_metadata["respondent_id"]),
        protocol_version=SINGLE_TURN_TOOL_PROTOCOL_VERSION,
        question_bank_version=bank.version,
        question_bank_digest=_digest("qb", bank.to_dict()),
        model_version=identity_model,
        policy_name=policy.name,
        policy_version=policy.version,
        policy_digest=policy_digest,
        tool_schema_digest=_digest("tools", policy.tool_definitions()),
    )


def _domain_state(state: GraphState) -> Mapping[str, Any]:
    result = state.get("result")
    if isinstance(result, Mapping) and isinstance(result.get("state"), Mapping):
        return result["state"]
    checkpoint = state.get("domain_checkpoint")
    if isinstance(checkpoint, Mapping) and isinstance(checkpoint.get("state"), Mapping):
        return checkpoint["state"]
    return {}


def _replay_answer_submission(
    state: GraphState,
    case: AgentCase,
) -> dict[str, Any]:
    """Build one opaque answer hand-off for the graph's current question.

    Only the selected question is read.  In particular, this function never
    builds an answer map or asks ``AgentCase`` for future questions.
    """

    domain = _domain_state(state)
    pending = domain.get("pending_question_ids", ())
    if not isinstance(pending, (list, tuple)) or not pending:
        raise ValueError("answer_not_expected")
    question_id = str(pending[0])
    answer = case.answer_for(question_id)
    run_id = str(state.get("run_id") or "")
    thread_id = str(state.get("thread_id") or run_id)
    submission_digest = hashlib.sha256(
        f"{run_id}\0{question_id}".encode("utf-8")
    ).hexdigest()[:24]
    submission = AnswerSubmission(
        question_id=question_id,
        submission_id=f"replay_{submission_digest}",
        answer=answer.text,
        schema_version=ANSWER_SUBMISSION_SCHEMA_VERSION,
        thread_id=thread_id or None,
        run_id=run_id or None,
        identity_digest=(
            str(state.get("identity_digest"))
            if state.get("identity_digest")
            else None
        ),
    )
    return submission.to_dict(include_answer=True)


def _replay_engine(
    state: GraphState,
    request: Mapping[str, Any],
    *,
    case: AgentCase,
    bank: QuestionBank,
    adapter: Any,
    identity_model: str,
) -> GraphSingleTurnEngine:
    """Create the live step engine with replay-specific dependencies."""

    policy = _replay_policy(request)
    engine_request = dict(request)
    engine_request.setdefault("respondent_id", case.respondent_id)
    # ``GraphSingleTurnEngine`` resolves its normal fake components during
    # construction.  Use the same mode/scenario for that initial shape, then
    # replace only the injected provider/source below.  This keeps replay
    # within the existing live-engine API without adding a second constructor
    # or changing another graph module.
    engine_request["adapter"] = "fake"
    engine_request["mode"] = str(request.get("mode", "full-replay"))
    engine_request["scenario"] = str(request.get("scenario", "steady_convergence"))
    # ``LiveAnswerSource`` gives the graph the same one-answer submit/rehydrate
    # contract as a live UI.  The replay case is consulted only by
    # ``_replay_answer_submission`` after the graph has selected one question.
    source = LiveAnswerSource()
    engine = GraphSingleTurnEngine(
        state,
        engine_request,
        answer_source=source,
    )
    engine.bank = bank
    engine.adapter = adapter
    engine.policy = policy
    engine.identity_model = identity_model
    if not engine.domain_state.checkpoint_history:
        engine.domain_state.model_version = identity_model
    engine.source = source
    engine.executor = ToolExecutor(
        question_bank=bank,
        state=engine.domain_state,
        answer_source=source,
        checkpoint_store=engine.store,
        initial_batch_size=1,
        max_batch_size=1,
        policy=policy,
    )
    if request.get("scenario") == "persistence_failure":
        # Offline evaluator fixture: initialization is allowed to checkpoint
        # once, then every later domain save fails.  This exercises the same
        # graph persistence boundary used by a real saver without introducing
        # a provider failure or a hidden retry path into the formal runner.
        class _FailAfterInitializationStore(GraphCheckpointStore):
            def save(self, checkpoint):  # type: ignore[override]
                if self._latest is not None:
                    raise OSError("synthetic checkpoint persistence failure")
                return super().save(checkpoint)

        engine.store = _FailAfterInitializationStore(state.get("domain_checkpoint"))
        engine.executor.checkpoint_store = engine.store
    return engine


def run_replay_assessment(state: GraphState) -> dict[str, Any]:
    """Execute exactly one graph action for an incremental replay run.

    ``build_graph`` supplies ``_graph_action``.  The graph owns the loop and
    transitions; this dispatcher only translates replay data into the same
    live engine step methods.  A direct no-action call is rejected so replay
    cannot accidentally reintroduce a hidden orchestration loop.
    """

    request = state.get("request", {})
    if not isinstance(request, Mapping):
        return {
            "status": "failed",
            "failure_code": "invalid_graph_request",
            "state": {"phase": "failed"},
        }
    try:
        thread_id = str(state.get("thread_id") or state.get("run_id") or "")
        case, bank, adapter, identity_model = _replay_components(
            request, thread_id=thread_id
        )
        action = state.get("_graph_action")
        if action == "replay_answer":
            # This is the only runner result allowed to contain raw replay
            # input.  The dedicated graph node consumes it synchronously and
            # returns only ``AnswerSubmission.safe_dict()`` receipt metadata;
            # neither the request nor GraphState receives this mapping.
            return {
                "outcome": "answer_available",
                "status": "running",
                "_graph_private_answer": _replay_answer_submission(state, case),
            }
        if action not in {
            "initialize",
            "ingest_answer",
            "provider_call",
            "validate_action",
            "execute_transaction",
        }:
            return {
                "status": "failed",
                "failure_code": "unsupported_graph_action",
                "state": {"phase": "failed"},
            }
        engine = _replay_engine(
            state,
            request,
            case=case,
            bank=bank,
            adapter=adapter,
            identity_model=identity_model,
        )
        private_answer = state.get("_graph_private_answer")
        if private_answer is None and isinstance(request, Mapping):
            private_answer = request.get("_graph_private_answer")
        if action == "initialize":
            return engine.graph_initialize()
        if action == "ingest_answer":
            return engine.graph_ingest_answer(private_answer)
        if action == "provider_call":
            previous = state.get("last_tool_results", ())
            if not isinstance(previous, (tuple, list)):
                previous = ()
            return engine.graph_provider_call(
                private_answer,
                previous=tuple(item for item in previous if isinstance(item, Mapping)),
                attempt_index=(
                    int(state.get("provider_attempt", 0))
                    if isinstance(state.get("provider_attempt", 0), int)
                    and not isinstance(state.get("provider_attempt", 0), bool)
                    else 0
                ),
            )
        if action == "validate_action":
            return engine.graph_validate_action(state.get("pending_tool_call"))
        pending = state.get("pending_tool_calls", ())
        extras = (
            tuple(item for item in pending[1:] if isinstance(item, Mapping))
            if isinstance(pending, list)
            else ()
        )
        return engine.graph_execute_transaction(
            state.get("pending_tool_call"),
            answer=private_answer,
            extra_calls=extras,
        )
    except ReplayCaseHandoffError:
        return {
            "status": "failed",
            "failure_code": "replay_case_handoff_unavailable",
            "state": {"phase": "failed"},
        }
    except (KeyError, TypeError, ValueError):
        return {
            "status": "failed",
            "failure_code": "invalid_graph_request",
            "state": {"phase": "failed"},
        }


__all__ = ["replay_graph_identity", "run_replay_assessment"]
