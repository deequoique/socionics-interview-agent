"""Provider-neutral model/tool loop for the A1-skeleton runtime."""

from __future__ import annotations

from dataclasses import dataclass, field
from copy import deepcopy
import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Protocol, Sequence

from .adapters import AdapterError
from .constants import (
    FULL_REPLAY_TOOL_PROTOCOL_VERSION,
    QUESTION_IDS,
    SCORING_TOOL_PROTOCOL_VERSION,
    SINGLE_TURN_TOOL_PROTOCOL_VERSION,
    SOCIONICS_TYPES,
)
from .errors import SchemaError, ValidationError
from .policy import AssessmentPolicy, BaseFullReplayPolicy
from .protocol import frozen_tool_protocol
from .schemas import AgentCase, Answer, FinalReport, QuestionBank, RunState, derive_run_id
from .state_store import CheckpointStore
from .tools import (
    AnswerSource,
    LiveAnswerSource,
    ReplayAnswerSource,
    ToolCall,
    ToolExecutor,
    ToolExecutionError,
    ToolResult,
)


class ToolCallingAdapter(Protocol):
    """SDK-independent seam for one model turn.

    An OpenAI Responses tools adapter can implement ``respond`` by translating
    its provider events into :class:`ToolAgentResponse`; no provider details
    enter the workflow or ToolExecutor.
    """

    model_version: str

    def respond(self, request: "ToolLoopRequest") -> "ToolAgentResponse | Mapping[str, Any]":
        """Return one or more tool calls for the current loop state."""


@dataclass(frozen=True, slots=True)
class ToolLoopRequest:
    """The small context given to an Agent for one model turn."""

    run_id: str
    respondent_id: str
    protocol_version: str
    protocol_text: str
    state_summary: Mapping[str, Any]
    tools: tuple[Mapping[str, Any], ...]
    tool_results: tuple[Mapping[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "respondent_id": self.respondent_id,
            "protocol_version": self.protocol_version,
            "protocol_text": self.protocol_text,
            "state_summary": dict(self.state_summary),
            "tools": [dict(tool) for tool in self.tools],
            "tool_results": [dict(result) for result in self.tool_results],
        }


@dataclass(frozen=True, slots=True)
class ToolAgentResponse:
    """Normalized provider-neutral model output."""

    tool_calls: tuple[ToolCall, ...] = ()
    message: str | None = None

    @classmethod
    def from_value(cls, value: Any) -> "ToolAgentResponse":
        if isinstance(value, cls):
            return value
        if isinstance(value, ToolCall):
            return cls(tool_calls=(value,))
        if isinstance(value, Mapping):
            if "tool_calls" in value:
                raw_calls = value.get("tool_calls")
                if raw_calls is None or isinstance(raw_calls, (str, bytes)) or not isinstance(raw_calls, Sequence):
                    raise SchemaError("tool_calls must be a list")
                return cls(
                    tool_calls=tuple(ToolCall.from_dict(item) for item in raw_calls),
                    message=value.get("message"),
                )
            if "name" in value or "tool_name" in value:
                return cls(tool_calls=(ToolCall.from_dict(value),))
            return cls(tool_calls=(), message=value.get("message"))
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            return cls(tool_calls=tuple(ToolCall.from_dict(item) for item in value))
        raise SchemaError("adapter response must contain tool calls")


@dataclass
class ToolLoopResult:
    run_id: str
    status: str
    state: RunState
    report: FinalReport | None = None
    tool_results: list[ToolResult] = field(default_factory=list)
    failure_code: str | None = None
    failure_message: str | None = None

    def to_dict(
        self,
        *,
        include_reasoning: bool = False,
        include_answer_text: bool = False,
    ) -> dict[str, Any]:
        def safe_result(tool_result: ToolResult) -> dict[str, Any]:
            value = tool_result.to_dict()
            if not include_answer_text and isinstance(value.get("result"), Mapping):
                value["result"] = _strip_answer_text(value["result"])
            if not include_reasoning and isinstance(value.get("result"), Mapping):
                value["result"] = _strip_reasoning_fields(value["result"])
            return value

        result: dict[str, Any] = {
            "run_id": self.run_id,
            "status": self.status,
            "state": self.state.to_dict(include_reasoning=include_reasoning),
            "report": None if self.report is None else self.report.to_dict(include_reasoning=include_reasoning),
            "tool_results": [safe_result(tool_result) for tool_result in self.tool_results],
        }
        if self.failure_code is not None:
            result["failure_code"] = self.failure_code
        if include_reasoning and self.failure_message is not None:
            result["failure_message"] = self.failure_message
        return result


def _strip_answer_text(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _strip_answer_text(child)
            for key, child in value.items()
            if str(key) not in {"text", "answer_text"}
        }
    if isinstance(value, list):
        return [_strip_answer_text(child) for child in value]
    if isinstance(value, tuple):
        return [_strip_answer_text(child) for child in value]
    return value


_REASONING_RESULT_KEYS = frozenset(
    {
        "agent_stop_rationale",
        "alternative_explanations",
        "discrimination_intent",
        "exclusion_reason",
        "key_uncertainties",
        "observation",
        "observation_target",
        "open_discriminations",
        "ranking_rationale",
        "reason",
        "recommended_followups",
        "report",
        "revisions",
        "uncertainty",
    }
)


def _strip_reasoning_fields(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _strip_reasoning_fields(child)
            for key, child in value.items()
            if str(key) not in _REASONING_RESULT_KEYS
        }
    if isinstance(value, list):
        return [_strip_reasoning_fields(child) for child in value]
    if isinstance(value, tuple):
        return [_strip_reasoning_fields(child) for child in value]
    return value


class ToolLoop:
    """Run a tool-calling Agent against replay or live answers."""

    def __init__(
        self,
        question_bank: QuestionBank,
        adapter: ToolCallingAdapter | Any,
        answer_source: AnswerSource | None = None,
        *,
        checkpoint_store: CheckpointStore | None = None,
        protocol_version: str | None = None,
        initial_batch_size: int = 3,
        max_batch_size: int = 3,
        policy: AssessmentPolicy | None = None,
        max_model_turns: int = 128,
        max_retries: int = 1,
        progress_callback: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        # Single-turn policies have a fixed one-question boundary.  Keep the
        # legacy constructor defaults for existing batch callers, but
        # normalize those defaults when the new policy is selected.
        if getattr(policy, "single_turn", False):
            initial_batch_size = 1
            max_batch_size = 1
        if max_model_turns < 1:
            raise ValueError("max_model_turns must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if initial_batch_size < 1 or max_batch_size < initial_batch_size:
            raise ValueError("question batch sizes are invalid")
        if max_batch_size > len(question_bank.questions):
            raise ValueError("max_batch_size exceeds the frozen question bank")
        resolved_policy = policy or BaseFullReplayPolicy(
            initial_batch_size=initial_batch_size,
            max_batch_size=max_batch_size,
            question_budget=len(question_bank.questions),
        )
        # Select a protocol only when the caller leaves it unspecified. An
        # explicit version is never rewritten: a scoring policy paired with
        # the old v0.3/full-replay identity must fail at construction or
        # resume rather than silently changing checkpoint semantics.
        if protocol_version is None:
            protocol_version = (
                SINGLE_TURN_TOOL_PROTOCOL_VERSION
                if getattr(resolved_policy, "single_turn", False)
                else SCORING_TOOL_PROTOCOL_VERSION
                if getattr(resolved_policy, "scoring_enabled", False)
                else FULL_REPLAY_TOOL_PROTOCOL_VERSION
            )
        semantic_config = dict(resolved_policy.semantic_config())
        policy_initial_batch_size = semantic_config.get("initial_batch_size")
        policy_max_batch_size = semantic_config.get("max_batch_size")
        if policy_initial_batch_size != initial_batch_size or policy_max_batch_size != max_batch_size:
            raise ValueError("policy batch configuration does not match ToolLoop")
        self.question_bank = question_bank
        self.adapter = adapter
        self.answer_source = answer_source
        self.checkpoint_store = checkpoint_store
        self.protocol_version = protocol_version
        self.policy = resolved_policy
        self.initial_batch_size = initial_batch_size
        self.max_batch_size = max_batch_size
        self.max_model_turns = max_model_turns
        self.max_retries = max_retries
        self.progress_callback = progress_callback

    def run(
        self,
        case: AgentCase | None = None,
        *,
        run_id: str | None = None,
        respondent_id: str | None = None,
        nonce: str = "",
        resume: bool = False,
        allow_repair_reset: bool = False,
    ) -> ToolLoopResult:
        resolved_respondent = respondent_id or self._respondent_id(case)
        resolved_run_id = run_id or derive_run_id(resolved_respondent, nonce=f"tools:{nonce}")
        replay_case = case
        if replay_case is None and isinstance(self.answer_source, ReplayAnswerSource):
            replay_case = self.answer_source.case
        if replay_case is not None:
            self._validate_replay_case(replay_case, resolved_respondent)
        state = self._load_or_initialize(
            resolved_run_id,
            resolved_respondent,
            resume=resume,
        )
        source = self.answer_source
        if source is None:
            if case is None:
                raise ValueError("case or answer_source is required")
            source = ReplayAnswerSource(case)
        if case is not None and isinstance(source, ReplayAnswerSource) and source.case.respondent_id != case.respondent_id:
            raise ValueError("answer source respondent does not match case")

        executor = ToolExecutor(
            question_bank=self.question_bank,
            state=state,
            answer_source=source,
            checkpoint_store=self.checkpoint_store,
            initial_batch_size=self.initial_batch_size,
            max_batch_size=self.max_batch_size,
            policy=self.policy,
        )
        if not state.checkpoint_history:
            try:
                executor.persist_checkpoint(reason="initialized")
            except Exception:
                # A run without its initial checkpoint cannot safely enter
                # the model loop.  Return a recoverable persistence failure
                # instead of making the caller handle a raw store exception.
                state.phase = "failed"
                state.stop_reason = "data_error"
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="failed",
                    state=state,
                    failure_code="checkpoint_error",
                    failure_message="run initialization could not be checkpointed",
                )
        if getattr(self.policy, "single_turn", False):
            return self._run_single_turn(
                state,
                executor,
                source,
                resolved_respondent,
                results=[] ,
                resume=resume,
                allow_repair_reset=allow_repair_reset,
            )
        if state.phase == "completed":
            return ToolLoopResult(
                run_id=state.run_id,
                status="completed",
                state=state,
                report=self._report_from_state(state),
            )
        if state.phase == "awaiting_answers":
            return ToolLoopResult(
                run_id=state.run_id,
                status="paused",
                state=state,
            )
        if state.phase == "failed" and resume:
            current_batch = state.current_batch
            if current_batch is None:
                state.phase = "selecting_seed"
            elif current_batch.status == "pending_answers":
                state.phase = "awaiting_answers"
            elif current_batch.status == "pending_analysis":
                state.phase = "analyzing"
            else:
                state.phase = "selecting_followup" if executor._remaining_ids() else "finalizing"
            state.stop_reason = None
            executor.persist_checkpoint(reason="resumed_after_failure")

        results: list[ToolResult] = []
        previous_results: tuple[Mapping[str, Any], ...] = ()
        for _turn in range(self.max_model_turns):
            request = ToolLoopRequest(
                run_id=state.run_id,
                respondent_id=resolved_respondent,
                protocol_version=self.protocol_version,
                protocol_text=frozen_tool_protocol(version=self.protocol_version),
                # A provider-neutral adapter may not retain a conversation
                # across calls or process restarts.  The semantic ledger makes
                # a durable checkpoint sufficient to continue reasoning while
                # raw answer text remains behind the answer tools.
                state_summary=executor._tool_inspect_state(
                    {"view": "detail"}, call_id="loop-inspect"
                ),
                tools=tuple(self.policy.tool_definitions()),
                tool_results=previous_results,
            )
            raw_response: Any = None
            last_error: Exception | None = None
            for _attempt in range(self.max_retries + 1):
                try:
                    method = getattr(self.adapter, "respond", None) or getattr(self.adapter, "step")
                    raw_response = method(request)
                    last_error = None
                    break
                except Exception as exc:  # provider error boundary; details stay private
                    last_error = exc
            if last_error is not None:
                state.phase = "failed"
                state.stop_reason = "data_error"
                executor.persist_checkpoint(reason="provider_error")
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="failed",
                    state=state,
                    tool_results=results,
                    failure_code=self._provider_error_code(last_error),
                    failure_message=type(last_error).__name__,
                )
            try:
                response = ToolAgentResponse.from_value(raw_response)
            except (SchemaError, TypeError, ValueError) as exc:
                state.phase = "failed"
                state.stop_reason = "data_error"
                executor.persist_checkpoint(reason="invalid_agent_response")
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="failed",
                    state=state,
                    tool_results=results,
                    failure_code="invalid_agent_response",
                    failure_message=type(exc).__name__,
                )
            if not response.tool_calls:
                if state.phase == "awaiting_answers":
                    return ToolLoopResult(
                        run_id=state.run_id,
                        status="paused",
                        state=state,
                        tool_results=results,
                    )
                state.phase = "failed"
                state.stop_reason = "data_error"
                executor.persist_checkpoint(reason="agent_no_tool_call")
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="failed",
                    state=state,
                    tool_results=results,
                    failure_code="agent_no_tool_call",
                    failure_message="adapter returned no tool call",
                )

            turn_results: list[Mapping[str, Any]] = []
            question_batch_seen = False
            for call in response.tool_calls:
                # ``parallel_tool_calls=False`` is a provider preference, not
                # a correctness boundary.  If a gateway still emits several
                # calls, keep their order and execute every call before the
                # first question batch independently.  Once an ask appears,
                # all later calls are policy-rejected and returned as safe
                # tool results; none can observe or request a second batch.
                if question_batch_seen:
                    tool_result = executor.reject(
                        call,
                        error_code="question_batch_boundary",
                        error_message="tool call was rejected after the first question batch",
                    )
                else:
                    tool_result = executor.execute(call)
                    if call.name == "ask_questions":
                        # Mark the boundary even when the first ask is
                        # rejected.  A malformed batch must be corrected on a
                        # subsequent model turn, not bypassed by a second ask
                        # emitted in the same provider response.
                        question_batch_seen = True
                results.append(tool_result)
                # Stateless Responses requests must replay the original
                # function_call item alongside function_call_output.
                turn_result = tool_result.to_dict()
                turn_result["_function_call"] = call.to_dict()
                turn_results.append(turn_result)
                if state.phase == "completed":
                    break
            previous_results = tuple(turn_results)
            if state.phase == "completed":
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="completed",
                    state=state,
                    report=self._report_from_state(state),
                    tool_results=results,
                )
            if state.phase == "awaiting_answers":
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="paused",
                    state=state,
                    tool_results=results,
                )
            if isinstance(source, LiveAnswerSource) and any(
                result.error_code == "answers_pending"
                for result in results[-len(turn_results):]
            ):
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="paused",
                    state=state,
                    tool_results=results,
                    failure_code="live_answer_rehydration_required",
                )
            # A failed tool call is returned to the Agent on the next turn so
            # it can correct arguments; no successful transaction is replayed.

        state.phase = "failed"
        state.stop_reason = "data_error"
        executor.persist_checkpoint(reason="model_turn_budget_exhausted")
        return ToolLoopResult(
            run_id=state.run_id,
            status="failed",
            state=state,
            tool_results=results,
            failure_code="model_turn_budget_exhausted",
                failure_message="model turn budget exhausted",
        )

    def _single_turn_tools(self, state: RunState) -> tuple[Mapping[str, Any], ...]:
        resolver = getattr(self.policy, "tool_definitions_for_state", None)
        if callable(resolver):
            definitions = resolver(state)
        else:
            definitions = self.policy.tool_definitions()
        return tuple(dict(definition) for definition in definitions)

    def _single_turn_summary(self, executor: ToolExecutor, state: RunState) -> dict[str, Any]:
        """Build a bounded, answer-visible projection for one model request."""

        policy_summary = self.policy.state_summary(state)
        judgment_history = list(getattr(state, "information_judgment_history", ()))
        summary: dict[str, Any] = {
            "protocol": "single_turn",
            "phase": state.phase,
            "stop_mode": getattr(self.policy, "stop_mode", "full_replay"),
            "answered_question_count": len(state.answered_question_ids),
            "answered_question_ids": list(state.answered_question_ids),
            "asked_question_ids": list(state.asked_question_ids),
            "remaining_questions": [
                self.question_bank.get(question_id).to_dict()
                for question_id in executor._remaining_ids()
            ],
            "remaining_question_ids": list(executor._remaining_ids()),
            "current_turn": None,
            "theory_metadata": None,
            "candidate_ranking": list(state.candidate_ranking),
            "candidate_ledger": [
                {
                    "candidate_type": candidate.candidate_type,
                    "status": candidate.status,
                    "tier": candidate.tier,
                    "score": candidate.score,
                    "support_evidence_count": len(candidate.support_evidence_ids),
                    "counter_evidence_count": len(candidate.counter_evidence_ids),
                    "unresolved_questions": list(candidate.unresolved_questions),
                }
                for candidate in state.candidate_ledger.values()
            ],
            "key_evidence": [
                evidence.to_dict(include_reasoning=True)
                for evidence in list(state.evidence_ledger.values())[-8:]
            ],
            "open_discriminations": list(state.open_discriminations),
            "convergence": policy_summary.get("score_summary"),
            "quadra_assessment": deepcopy(getattr(state, "quadra_assessment", None)),
            "quadra_signal_count": len(getattr(state, "quadra_signal_ledger", {})),
            "quadra_conflict_count": len(getattr(state, "quadra_conflict_history", ())),
            "information_assessment": deepcopy(getattr(state, "information_assessment", None)),
            "information_observations": [
                observation.to_dict(include_reasoning=True)
                for observation in list(getattr(state, "information_observation_ledger", {}).values())[-8:]
            ],
            "information_answer_streak": getattr(state, "information_answer_streak", 0),
            "information_judgment_history": deepcopy(judgment_history[-4:]),
            "information_theory": policy_summary.get("information_theory"),
            "stop_latched": state.threshold_stop_latched,
            "decision_repair_attempts": (
                state.current_turn.decision_attempts
                if state.current_turn is not None
                else 0
            ),
        }
        turn = state.current_turn
        if turn is not None:
            current: dict[str, Any] = {
                "turn_id": turn.turn_id,
                "question_id": turn.question_id,
                "question": self.question_bank.get(turn.question_id).to_dict(),
                "status": turn.status,
                "answer_id": turn.answer_id,
                "decision_attempts": turn.decision_attempts,
            }
            if turn.answer_id is not None:
                try:
                    answer = executor._visible_single_answer(turn)
                except (ToolExecutionError, KeyError):
                    # A live process restart may retain the opaque answer ID
                    # but not its text.  The caller turns this into a safe
                    # pause instead of querying for any other answer.
                    current["answer_unavailable"] = True
                else:
                    current["answer"] = answer.to_public_dict(include_text=True)
                    current["answer_text"] = answer.text
            current["question_text"] = self.question_bank.get(turn.question_id).text
            if getattr(executor, "theory_metadata", None) is not None:
                current["theory_metadata"] = executor.theory_metadata.question(turn.question_id).to_dict()
                summary["theory_metadata"] = current["theory_metadata"]
            summary["current_turn"] = current
        # The policy summary contains convergence counters and stop mode.  It
        # is copied only for known compact fields; no batch history or tool
        # log is ever put into a single-turn prompt.
        for key in (
            "candidate_scores",
            "scored_answer_ids_by_candidate",
            "scored_evidence_ids_by_candidate",
            "score_application_count",
            "convergence_count",
            "first_convergence",
        ):
            if key in policy_summary:
                summary[key] = deepcopy(policy_summary[key])
        return summary

    @staticmethod
    def _provider_attempt_summary(
        *,
        model_turn_index: int,
        attempt_index: int,
        http_attempt_index: int,
        phase: str,
        started: float,
        started_at: str,
        request_bytes: int,
        error: Exception | None = None,
        returned_tool_names: Sequence[str] = (),
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "model_turn_index": model_turn_index,
            "attempt_index": attempt_index,
            "http_attempt_index": http_attempt_index,
            "phase": phase,
            "started_at": started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            "request_bytes": request_bytes,
            "retry_count": attempt_index,
            "returned_tool_names": list(returned_tool_names),
        }
        if error is None:
            entry["provider_status"] = "ok"
        else:
            status_code = getattr(error, "status_code", None)
            if isinstance(status_code, int) and 100 <= status_code <= 599:
                entry["status_code"] = status_code
                entry["provider_status"] = status_code
            else:
                entry["provider_status"] = "error"
            entry["safe_error_code"] = ToolLoop._provider_error_code(error)
        usage = getattr(error, "usage", None) if error is not None else None
        if isinstance(usage, Mapping):
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                if isinstance(usage.get(key), int):
                    entry[key] = usage[key]
        return entry

    @staticmethod
    def _is_response_parse_error(error: Exception) -> bool:
        """Return whether an adapter error came from parsing a response.

        Response parsing is deterministic and cannot be repaired by repeating
        the same HTTP request.  OpenAI's adapter marks wrapped parse failures
        with one of these stable codes; direct provider-neutral adapters may
        raise ``SchemaError`` themselves.
        """

        code = getattr(error, "code", None)
        return code in {"invalid_provider_response", "invalid_agent_response"} or isinstance(error, SchemaError)

    def _run_single_turn(
        self,
        state: RunState,
        executor: ToolExecutor,
        source: AnswerSource,
        respondent_id: str,
        *,
        results: list[ToolResult],
        resume: bool,
        allow_repair_reset: bool = False,
    ) -> ToolLoopResult:
        """Run the one-question/one-answer protocol without touching legacy batches."""

        if state.phase == "completed":
            return ToolLoopResult(
                run_id=state.run_id,
                status="completed",
                state=state,
                report=self._report_from_state(state),
                tool_results=results,
            )
        if state.phase == "failed" and not resume:
            return ToolLoopResult(
                run_id=state.run_id,
                status="failed",
                state=state,
                tool_results=results,
                failure_code="run_already_failed",
                failure_message="resume is required to continue a failed run",
            )
        if state.phase == "failed" and resume:
            turn = state.current_turn
            if turn is not None and turn.status == "pending_decision":
                if turn.decision_attempts >= getattr(self.policy, "max_decision_repairs", 4) + 1:
                    if not allow_repair_reset:
                        return ToolLoopResult(
                            run_id=state.run_id,
                            status="failed",
                            state=state,
                            tool_results=results,
                            failure_code="decision_repair_exhausted",
                            failure_message="decision repair attempts are exhausted; explicit repair reset is required",
                        )
                    # Exhaustion is intentionally not cleared by an ordinary
                    # ``resume=True``.  The caller must opt into a new repair
                    # window explicitly; the same current turn/answer and all
                    # checkpoint identity fields are retained.
                    before_reset = RunState.from_dict(state.to_dict(include_reasoning=True))
                    turn.decision_attempts = 0
                    state.phase = "analyzing"
                    state.stop_reason = None
                    try:
                        executor.persist_checkpoint(reason="decision_repair_budget_reset")
                    except Exception:
                        executor._restore_state(before_reset)
                        executor._checkpoint_sequence = len(before_reset.checkpoint_history)
                        return ToolLoopResult(
                            run_id=state.run_id,
                            status="failed",
                            state=state,
                            tool_results=results,
                            failure_code="checkpoint_error",
                            failure_message="decision repair reset could not be checkpointed",
                        )
                else:
                    state.phase = "analyzing"
            elif turn is not None and turn.status == "awaiting_answer":
                state.phase = "awaiting_answers"
            else:
                state.phase = "selecting_seed" if not state.asked_question_ids else "finalizing"
            state.stop_reason = None
            if not (
                turn is not None
                and turn.status == "pending_decision"
                and turn.decision_attempts == 0
                and allow_repair_reset
            ):
                try:
                    executor.persist_checkpoint(reason="resumed_after_failure")
                except Exception:
                    return ToolLoopResult(
                        run_id=state.run_id,
                        status="failed",
                        state=state,
                        tool_results=results,
                        failure_code="checkpoint_error",
                        failure_message="failed-run resume could not be checkpointed",
                    )
        if state.phase == "awaiting_answers":
            return ToolLoopResult(
                run_id=state.run_id,
                status="paused",
                state=state,
                tool_results=results,
            )

        previous_results: tuple[Mapping[str, Any], ...] = ()
        max_repairs = getattr(self.policy, "max_decision_repairs", 4)
        previous_model_turn = max(
            (
                int(item.get("model_turn_index", 0))
                for item in state.provider_telemetry
                if isinstance(item, Mapping)
                and isinstance(item.get("model_turn_index"), int)
                and not isinstance(item.get("model_turn_index"), bool)
            ),
            default=0,
        )
        model_turn_index = previous_model_turn + 1
        previous_http_attempt = max(
            (
                int(item.get("http_attempt_index", 0))
                for item in state.provider_telemetry
                if isinstance(item, Mapping)
                and isinstance(item.get("http_attempt_index"), int)
                and not isinstance(item.get("http_attempt_index"), bool)
            ),
            default=0,
        )
        http_attempt_index = previous_http_attempt + 1
        for _model_turn_offset in range(self.max_model_turns):
            current_model_turn_index = model_turn_index + _model_turn_offset
            if state.phase == "awaiting_answers":
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="paused",
                    state=state,
                    tool_results=results,
                )
            if state.phase == "completed":
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="completed",
                    state=state,
                    report=self._report_from_state(state),
                    tool_results=results,
                )
            state_summary = self._single_turn_summary(executor, state)
            if (
                state.current_turn is not None
                and state.current_turn.status == "pending_decision"
                and state_summary.get("current_turn", {}).get("answer_unavailable")
            ):
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="paused",
                    state=state,
                    tool_results=results,
                    failure_code="live_answer_rehydration_required",
                    failure_message="the current answer must be resubmitted after restart",
                )
            request = ToolLoopRequest(
                run_id=state.run_id,
                respondent_id=respondent_id,
                protocol_version=self.protocol_version,
                protocol_text=frozen_tool_protocol(version=self.protocol_version),
                state_summary=state_summary,
                tools=self._single_turn_tools(state),
                tool_results=previous_results,
            )
            request_bytes = len(json.dumps(request.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            raw_response: Any = None
            last_error: Exception | None = None
            response: ToolAgentResponse | None = None
            for attempt_index in range(self.max_retries + 1):
                started = time.perf_counter()
                started_at = datetime.now(timezone.utc).isoformat()
                try:
                    method = getattr(self.adapter, "respond", None) or getattr(self.adapter, "step")
                    raw_response = method(request)
                except Exception as exc:  # provider and response parsing boundary
                    last_error = exc
                    state.provider_telemetry.append(
                        self._provider_attempt_summary(
                            model_turn_index=current_model_turn_index,
                            attempt_index=attempt_index,
                            http_attempt_index=http_attempt_index,
                            phase=state.phase,
                            started=started,
                            started_at=started_at,
                            request_bytes=request_bytes,
                            error=exc,
                        )
                    )
                    http_attempt_index += 1
                    # A malformed provider response cannot be fixed by
                    # repeating the request.  Count the one actual attempt,
                    # then fail immediately instead of treating parsing as an
                    # HTTP retry.
                    if self._is_response_parse_error(exc):
                        break
                    continue
                try:
                    response = ToolAgentResponse.from_value(raw_response)
                except (SchemaError, TypeError, ValueError) as exc:
                    parse_error = AdapterError(
                        "adapter returned an invalid tool response",
                        code="invalid_agent_response",
                    )
                    last_error = parse_error
                    state.provider_telemetry.append(
                        self._provider_attempt_summary(
                            model_turn_index=current_model_turn_index,
                            attempt_index=attempt_index,
                            http_attempt_index=http_attempt_index,
                            phase=state.phase,
                            started=started,
                            started_at=started_at,
                            request_bytes=request_bytes,
                            error=parse_error,
                        )
                    )
                    http_attempt_index += 1
                    break
                telemetry = self._provider_attempt_summary(
                    model_turn_index=current_model_turn_index,
                    attempt_index=attempt_index,
                    http_attempt_index=http_attempt_index,
                    phase=state.phase,
                    started=started,
                    started_at=started_at,
                    request_bytes=request_bytes,
                    returned_tool_names=[call.name for call in response.tool_calls],
                )
                state.provider_telemetry.append(telemetry)
                adapter_usage = getattr(self.adapter, "last_usage", None)
                if isinstance(adapter_usage, Mapping):
                    for key in ("input_tokens", "output_tokens", "total_tokens"):
                        if isinstance(adapter_usage.get(key), int):
                            telemetry[key] = adapter_usage[key]
                request_id = getattr(self.adapter, "last_request_id", None)
                if isinstance(request_id, str) and request_id:
                    telemetry["provider_request_id"] = request_id
                last_error = None
                http_attempt_index += 1
                break
            if last_error is not None:
                state.phase = "failed"
                state.stop_reason = "data_error"
                try:
                    executor.persist_checkpoint(reason="provider_error")
                except Exception:
                    pass
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="failed",
                    state=state,
                    tool_results=results,
                    failure_code=self._provider_error_code(last_error),
                    failure_message=type(last_error).__name__,
                )
            if response is None or not response.tool_calls:
                if state.phase == "awaiting_answers":
                    return ToolLoopResult(run_id=state.run_id, status="paused", state=state, tool_results=results)
                state.phase = "failed"
                state.stop_reason = "data_error"
                executor.persist_checkpoint(reason="agent_no_tool_call")
                return ToolLoopResult(
                    run_id=state.run_id,
                    status="failed",
                    state=state,
                    tool_results=results,
                    failure_code="agent_no_tool_call",
                    failure_message="adapter returned no tool call",
                )

            # The new protocol is one decision per model turn.  Preserve any
            # extra provider calls as rejected audit records, but only the
            # first call can mutate workflow state.
            turn_results: list[Mapping[str, Any]] = []
            first_tool_result: ToolResult | None = None
            for index, call in enumerate(response.tool_calls):
                if index == 0:
                    tool_result = executor.execute(call)
                    first_tool_result = tool_result
                else:
                    tool_result = executor.reject(
                        call,
                        error_code="single_turn_call_boundary",
                        error_message="only one tool call is allowed per model turn",
                    )
                results.append(tool_result)
                if self.progress_callback is not None:
                    remaining_repairs = max(
                        0,
                        max_repairs
                        + 1
                        - (
                            state.current_turn.decision_attempts
                            if state.current_turn is not None
                            else 0
                        ),
                    )
                    self.progress_callback(
                        "tool_result",
                        {
                            "tool_name": call.name,
                            "ok": tool_result.ok,
                            "error_code": tool_result.error_code,
                            "error_message": tool_result.error_message,
                            "remaining_repairs": remaining_repairs,
                        },
                    )
                value = tool_result.to_dict()
                value["_function_call"] = call.to_dict()
                turn_results.append(value)
                # A persistence failure means the semantic transaction did
                # not commit.  Stop processing the provider response at once;
                # in particular do not ask the model to re-analyze the same
                # answer in this invocation.
                if index == 0 and tool_result.error_code == "checkpoint_error":
                    break
            previous_results = (turn_results[0],)
            # ``first_tool_result`` is the first call from this response even
            # when a persistence failure caused us to stop before processing
            # provider-emitted extra calls.
            if first_tool_result is None:  # pragma: no cover - response always has a call
                continue
            first_result = first_tool_result
            if not first_result.ok:
                if first_result.error_code == "checkpoint_error":
                    state.phase = "failed"
                    state.stop_reason = "data_error"
                    return ToolLoopResult(
                        run_id=state.run_id,
                        status="failed",
                        state=state,
                        tool_results=results,
                        failure_code="checkpoint_error",
                        failure_message="tool transaction could not be checkpointed",
                    )
                if (
                    response.tool_calls[0].name == "submit_turn_decision"
                    and state.current_turn is not None
                    and state.current_turn.status == "pending_decision"
                    and state.current_turn.decision_attempts >= max_repairs + 1
                ):
                    state.phase = "failed"
                    state.stop_reason = "data_error"
                    try:
                        executor.persist_checkpoint(reason="decision_repair_exhausted")
                    except Exception:
                        pass
                    return ToolLoopResult(
                        run_id=state.run_id,
                        status="failed",
                        state=state,
                        tool_results=results,
                        failure_code="decision_repair_exhausted",
                        failure_message="decision repair attempts are exhausted",
                    )
                # The rejected transaction is intentionally fed back with the
                # same turn projection so the model can repair the full call.
                continue
            if state.phase == "awaiting_answers":
                return ToolLoopResult(run_id=state.run_id, status="paused", state=state, tool_results=results)

        state.phase = "failed"
        state.stop_reason = "data_error"
        try:
            executor.persist_checkpoint(reason="model_turn_budget_exhausted")
        except Exception:
            pass
        return ToolLoopResult(
            run_id=state.run_id,
            status="failed",
            state=state,
            tool_results=results,
            failure_code="model_turn_budget_exhausted",
            failure_message="model turn budget exhausted",
        )

    def resume_after_decision_repair_exhaustion(
        self,
        case: AgentCase | None = None,
        *,
        run_id: str,
        respondent_id: str | None = None,
        nonce: str = "",
    ) -> ToolLoopResult:
        """Explicitly open one new repair window for the same pending answer.

        An ordinary ``resume=True`` never clears a consumed repair budget.
        This opt-in entry point records a durable reset checkpoint, preserves
        the current turn/answer and run identity, and then resumes the model
        loop.  It never re-selects a question or reads a future answer.
        """

        return self.run(
            case,
            run_id=run_id,
            respondent_id=respondent_id,
            nonce=nonce,
            resume=True,
            allow_repair_reset=True,
        )

    # Short alias for integrations that use the task's repair terminology.
    resume_after_repair_exhaustion = resume_after_decision_repair_exhaustion

    def _respondent_id(self, case: AgentCase | None) -> str:
        if case is not None:
            return case.respondent_id
        source_case = getattr(self.answer_source, "case", None)
        respondent_id = getattr(source_case, "respondent_id", None)
        if respondent_id is None:
            raise ValueError("respondent_id is required when answer_source has no case")
        return respondent_id

    def _load_or_initialize(self, run_id: str, respondent_id: str, *, resume: bool) -> RunState:
        if resume and self.checkpoint_store is not None:
            checkpoint = self.checkpoint_store.load(run_id)
            if checkpoint is not None:
                if checkpoint.state.run_id != run_id:
                    raise ValidationError("checkpoint run_id mismatch")
                expected_model = str(getattr(self.adapter, "model_version", type(self.adapter).__name__))
                expected_digest = self._question_bank_digest()
                if checkpoint.state.respondent_id != respondent_id:
                    raise ValidationError("checkpoint respondent mismatch")
                if checkpoint.state.protocol_version != self.protocol_version:
                    raise ValidationError("checkpoint protocol mismatch")
                if checkpoint.state.model_version != expected_model:
                    raise ValidationError("checkpoint model version mismatch")
                expected_synthetic = bool(getattr(self.adapter, "synthetic", False))
                if checkpoint.state.synthetic != expected_synthetic:
                    raise ValidationError("checkpoint synthetic provenance mismatch")
                if checkpoint.state.question_bank_version != self.question_bank.version:
                    raise ValidationError("checkpoint question bank version mismatch")
                if checkpoint.state.question_bank_digest != expected_digest:
                    raise ValidationError("checkpoint question bank content mismatch")
                expected_policy_config = dict(self.policy.semantic_config())
                expected_policy_digest = self._policy_digest(expected_policy_config)
                expected_tool_digest = self._tool_schema_digest()
                if checkpoint.state.runtime_policy_name != self.policy.name:
                    raise ValidationError("checkpoint assessment policy mismatch")
                if checkpoint.state.runtime_policy_version != self.policy.version:
                    raise ValidationError("checkpoint assessment policy version mismatch")
                if checkpoint.state.runtime_policy_config != expected_policy_config:
                    raise ValidationError("checkpoint assessment policy config mismatch")
                if checkpoint.state.runtime_policy_digest != expected_policy_digest:
                    raise ValidationError("checkpoint assessment policy digest mismatch")
                if checkpoint.state.tool_schema_digest != expected_tool_digest:
                    raise ValidationError("checkpoint tool schema mismatch")
                return checkpoint.state
        model_version = str(getattr(self.adapter, "model_version", type(self.adapter).__name__))
        policy_config = dict(self.policy.semantic_config())
        return RunState.new(
            run_id=run_id,
            protocol_version=self.protocol_version,
            model_version=model_version,
            mode="adaptive_24q_tools",
            synthetic=bool(getattr(self.adapter, "synthetic", False)),
            respondent_id=respondent_id,
            question_bank_version=self.question_bank.version,
            question_bank_digest=self._question_bank_digest(),
            runtime_policy_name=self.policy.name,
            runtime_policy_version=self.policy.version,
            runtime_policy_config=policy_config,
            runtime_policy_digest=self._policy_digest(policy_config),
            tool_schema_digest=self._tool_schema_digest(),
        )

    def submit_answers(
        self,
        answers: Sequence[Answer],
        *,
        run_id: str,
        respondent_id: str,
    ) -> ToolResult:
        """Commit one pending live batch to the latest durable checkpoint."""

        if self.checkpoint_store is None:
            raise ValidationError("live answer submission requires a checkpoint store")
        if self.answer_source is None:
            raise ValidationError("live answer submission requires an answer source")
        state = self._load_or_initialize(run_id, respondent_id, resume=True)
        executor = ToolExecutor(
            question_bank=self.question_bank,
            state=state,
            answer_source=self.answer_source,
            checkpoint_store=self.checkpoint_store,
            initial_batch_size=self.initial_batch_size,
            max_batch_size=self.max_batch_size,
            policy=self.policy,
        )
        return executor.submit_answers(answers)

    @staticmethod
    def _policy_digest(config: Mapping[str, Any]) -> str:
        payload = json.dumps(
            config,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"policy_{hashlib.sha256(payload).hexdigest()[:24]}"

    def _tool_schema_digest(self) -> str:
        payload = json.dumps(
            self.policy.tool_definitions(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"tools_{hashlib.sha256(payload).hexdigest()[:24]}"

    def _question_bank_digest(self) -> str:
        payload = json.dumps(
            self.question_bank.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"qb_{hashlib.sha256(payload).hexdigest()[:24]}"

    def _validate_replay_case(self, case: AgentCase, respondent_id: str) -> None:
        if case.respondent_id != respondent_id:
            raise ValidationError("replay respondent does not match requested respondent")
        if case.questionnaire_version != self.question_bank.version:
            raise ValidationError("case questionnaire version does not match question bank")
        if set(case.available_question_ids(self.question_bank)) != set(QUESTION_IDS):
            raise ValidationError("adaptive replay requires all frozen 24Q answers")

    @staticmethod
    def _provider_error_code(error: Exception) -> str:
        code = getattr(error, "code", None)
        if isinstance(code, str) and code:
            return code
        return "provider_request_error"

    def _report_from_state(self, state: RunState) -> FinalReport:
        ranking = tuple(state.candidate_ranking)
        if len(ranking) != len(SOCIONICS_TYPES) or set(ranking) != set(SOCIONICS_TYPES):
            raise ValidationError("completed tool run must have a complete candidate ranking")
        ranked = state.ranked_candidates()
        return FinalReport(
            candidate_ranking=ranking,
            top_candidates=ranked[:4],
            excluded_candidates=tuple(candidate for candidate in ranked if candidate.status == "soft_excluded"),
            key_uncertainties=tuple(state.open_discriminations),
            recommended_followups=tuple(state.open_discriminations),
            stop_reason=state.stop_reason or "all_24_completed",
            synthetic=state.synthetic,
        )


class ScriptedToolCallingAdapter:
    """Replay a fixed sequence of provider-neutral tool-call responses."""

    model_version = "scripted-tool-adapter"
    synthetic = True

    def __init__(self, responses: Sequence[Any], *, model_version: str | None = None) -> None:
        self.responses = tuple(responses)
        self.requests: list[ToolLoopRequest] = []
        self._index = 0
        if model_version is not None:
            self.model_version = model_version

    def respond(self, request: ToolLoopRequest) -> Any:
        self.requests.append(request)
        if self._index >= len(self.responses):
            raise AdapterError("scripted tool adapter exhausted")
        response = self.responses[self._index]
        self._index += 1
        if isinstance(response, Exception):
            raise response
        return response

    step = respond


class DeterministicToolCallingAdapter:
    """No-network adapter that exercises a complete 24Q tool loop."""

    model_version = "deterministic-tool-fake-v0"
    synthetic = True

    def __init__(
        self,
        *,
        batch_size: int = 3,
        propose_stop_after: int | None = None,
        model_version: str | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self.batch_size = batch_size
        self.propose_stop_after = propose_stop_after
        if model_version is not None:
            self.model_version = model_version
        self.requests: list[ToolLoopRequest] = []
        self._turn = 0

    def respond(self, request: ToolLoopRequest) -> ToolAgentResponse:
        self.requests.append(request)
        self._turn += 1
        summary = request.state_summary
        answered_ids = tuple(summary.get("answered_question_ids", ()))
        remaining_ids = tuple(summary.get("remaining_question_ids", ()))
        calls: list[ToolCall] = []
        if not answered_ids and not remaining_ids:
            return ToolAgentResponse()
        if not answered_ids:
            calls.append(ToolCall(f"fake-inspect-{self._turn}", "inspect_state", {}))
            calls.append(ToolCall(f"fake-list-{self._turn}", "list_remaining_questions", {}))

        current_batch = summary.get("current_batch")
        if not isinstance(current_batch, Mapping):
            current_batch = None
        pending_answer_ids = tuple(
            current_batch.get("pending_answer_ids", ())
            if current_batch is not None
            else ()
        )
        current_question_ids = tuple(
            current_batch.get("question_ids", ())
            if current_batch is not None
            else ()
        )
        batch_status = current_batch.get("status") if current_batch is not None else None

        # A stateless adapter must reacquire the current batch after process
        # restart/provider failure.  The immediately preceding ask result is
        # enough during an uninterrupted run; otherwise use get_answer_refs
        # and analyze on the following turn.
        visible_result_names = {
            result.get("name")
            for result in request.tool_results
            if isinstance(result, Mapping) and result.get("ok") is True
        }
        if batch_status == "pending_analysis" and pending_answer_ids and not (
            {"ask_questions", "get_answer_refs"} & visible_result_names
        ):
            return ToolAgentResponse(
                tool_calls=(
                    ToolCall(
                        f"fake-refs-{self._turn}",
                        "get_answer_refs",
                        {"question_ids": list(current_question_ids)},
                    ),
                )
            )

        if batch_status == "pending_analysis":
            if pending_answer_ids:
                calls.append(
                    ToolCall(
                        f"fake-observe-{self._turn}",
                        "record_observations",
                        {
                            "observations": [
                                {
                                    "answer_id": answer_id,
                                    "observation": "Synthetic fixture observation for tool-loop plumbing.",
                                    "effect": "ambiguous",
                                    "candidate_scope": list(SOCIONICS_TYPES[:2]),
                                    "alternative_explanations": ["The answer may be context-dependent."],
                                    "strength": "weak",
                                }
                                for answer_id in pending_answer_ids
                            ]
                        },
                    )
                )
            calls.append(
                ToolCall(
                    f"fake-rank-{self._turn}",
                    "set_current_ranking",
                    {
                        "candidate_order": list(SOCIONICS_TYPES),
                        "rationale": "Synthetic explicit ranking for runtime verification.",
                    },
                )
            )
            calls.append(
                ToolCall(
                    f"fake-open-{self._turn}",
                    "record_open_discriminations",
                    {"items": ["Synthetic fixture differences remain unresolved."]},
                )
            )
            if self.propose_stop_after is not None and len(answered_ids) >= self.propose_stop_after:
                calls.append(
                    ToolCall(
                        f"fake-stop-{self._turn}",
                        "propose_stop",
                        {"reason": "Synthetic adapter believes the current ranking is stable."},
                    )
                )

        if remaining_ids and batch_status in {None, "pending_analysis", "analyzed"}:
            batch = remaining_ids[: self.batch_size]
            calls.append(
                ToolCall(
                    f"fake-ask-{self._turn}",
                    "ask_questions",
                    {
                        "question_ids": list(batch),
                        "discrimination_intent": {
                            "candidate_scope": list(SOCIONICS_TYPES[:2]),
                            "observation_target": "Synthetic comparison of current leading candidates.",
                        },
                    },
                )
            )
        else:
            calls.append(
                ToolCall(
                    f"fake-finalize-{self._turn}",
                    "finalize_assessment",
                    {
                        "candidate_order": list(SOCIONICS_TYPES),
                        "uncertainty": ["Synthetic fixture; no substantive classification is performed."],
                        "stop_reason": "insufficient_information",
                    },
                )
            )
        return ToolAgentResponse(tool_calls=tuple(calls))


class DeterministicScoringToolCallingAdapter:
    """Deterministic, no-network scoring fixtures for runtime validation.

    The adapter intentionally scores a tiny synthetic signal rather than
    attempting to model Socionics.  Its three scenarios exercise the workflow
    only:

    ``steady_convergence``
        Gives IEE two ``+2`` applications on the first two batches.
    ``reversal_after_convergence``
        Converges on IEE, then gives ILI three ``+2`` applications so the
        full-replay history records a leader reversal.
    ``ambiguous_no_convergence``
        Records only ambiguous observations and finishes with zero scores.

    Evidence IDs are read from the workflow state after the observation tool
    commits.  This keeps the fixture honest about the same tool sequencing a
    provider must follow and makes every score application auditable.
    """

    model_version = "deterministic-scoring-fake-v1"
    synthetic = True
    SCENARIOS = (
        "steady_convergence",
        "reversal_after_convergence",
        "ambiguous_no_convergence",
    )

    def __init__(
        self,
        *,
        batch_size: int = 3,
        scenario: str = "steady_convergence",
        model_version: str | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if scenario not in self.SCENARIOS:
            raise ValueError(f"unknown scoring scenario: {scenario}")
        self.batch_size = batch_size
        self.scenario = scenario
        self.requests: list[ToolLoopRequest] = []
        self._turn = 0
        if model_version is not None:
            self.model_version = model_version

    @staticmethod
    def _batch_number(question_ids: Sequence[str], batch_size: int) -> int:
        if not question_ids:
            return 0
        try:
            first = int(str(question_ids[0]).lstrip("q"))
        except (TypeError, ValueError):
            return 0
        return max(0, (first - 1) // batch_size)

    def _score_target(
        self,
        question_ids: Sequence[str],
    ) -> tuple[str, int] | None:
        batch_number = self._batch_number(question_ids, self.batch_size)
        if self.scenario == "steady_convergence" and batch_number in {0, 1}:
            return ("IEE", 2)
        if self.scenario == "reversal_after_convergence" and batch_number in {0, 1}:
            return ("IEE", 2)
        if self.scenario == "reversal_after_convergence" and batch_number in {2, 3, 4}:
            return ("ILI", 2)
        return None

    @staticmethod
    def _ranking(leader: str | None = None) -> list[str]:
        from .constants import SOCIONICS_TYPES

        if leader is None:
            return list(SOCIONICS_TYPES)
        return [leader] + [candidate for candidate in SOCIONICS_TYPES if candidate != leader]

    @staticmethod
    def _current_evidence(
        summary: Mapping[str, Any],
        answer_ids: Sequence[str],
    ) -> dict[str, str]:
        evidence = summary.get("evidence_ledger", ())
        by_answer: dict[str, str] = {}
        if isinstance(evidence, Sequence) and not isinstance(evidence, (str, bytes)):
            for item in evidence:
                if not isinstance(item, Mapping):
                    continue
                answer_id = item.get("answer_id")
                evidence_id = item.get("evidence_id")
                if answer_id in answer_ids and isinstance(evidence_id, str):
                    by_answer[str(answer_id)] = evidence_id
        return by_answer

    @staticmethod
    def _scored_answers(summary: Mapping[str, Any], candidate: str) -> set[str]:
        ledger = summary.get("candidate_ledger", ())
        if isinstance(ledger, Sequence) and not isinstance(ledger, (str, bytes)):
            for item in ledger:
                if isinstance(item, Mapping) and item.get("candidate_type") == candidate:
                    values = item.get("scored_answer_ids", ())
                    if isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
                        return {str(value) for value in values}
        return set()

    def respond(self, request: ToolLoopRequest) -> ToolAgentResponse:
        self.requests.append(request)
        self._turn += 1
        summary = request.state_summary
        answered_ids = tuple(summary.get("answered_question_ids", ()))
        remaining_ids = tuple(summary.get("remaining_question_ids", ()))
        current = summary.get("current_batch")
        if not isinstance(current, Mapping):
            current = None
        batch_status = current.get("status") if current else None
        current_questions = tuple(current.get("question_ids", ())) if current else ()
        current_answers = tuple(current.get("answer_ids", ())) if current else ()

        if batch_status == "pending_analysis":
            evidence_by_answer = self._current_evidence(summary, current_answers)
            missing_answers = [answer_id for answer_id in current_answers if answer_id not in evidence_by_answer]
            if missing_answers:
                target = self._score_target(current_questions)
                support_answer = current_answers[0] if target is not None and current_answers else None
                return ToolAgentResponse(
                    tool_calls=(
                        ToolCall(
                            f"score-observe-{self._turn}",
                            "record_observations",
                            {
                                "observations": [
                                    {
                                        "answer_id": answer_id,
                                        "observation": "Synthetic scoring fixture observation.",
                                        "effect": "supports" if answer_id == support_answer else "ambiguous",
                                        "candidate_scope": ["IEE", "ILI"],
                                        "alternative_explanations": ["Fixture is not a type judgment."],
                                        "strength": "weak",
                                    }
                                    for answer_id in current_answers
                                ]
                            },
                        ),
                    )
                )

            target = self._score_target(current_questions)
            if target is not None:
                candidate, delta = target
                scored = self._scored_answers(summary, candidate)
                # One source answer per batch is enough to make the trajectory
                # predictable while all answers still receive observations.
                answer_id = current_answers[0] if current_answers else None
                evidence_id = evidence_by_answer.get(answer_id) if answer_id else None
                if answer_id and evidence_id and answer_id not in scored:
                    return ToolAgentResponse(
                        tool_calls=(
                            ToolCall(
                                f"score-revise-{self._turn}",
                                "revise_candidates",
                                {
                                    "changes": [
                                        {
                                            "candidate_type": candidate,
                                            "score_delta": delta,
                                            "support_evidence_ids": [evidence_id],
                                            "reason": "Synthetic fixture score application for plumbing verification.",
                                        }
                                    ]
                                },
                            ),
                        )
                    )

            score_summary = summary.get("score_summary")
            threshold_reached = isinstance(score_summary, Mapping) and score_summary.get("threshold_reached") is True
            leader = score_summary.get("leader_type") if isinstance(score_summary, Mapping) else None
            if not isinstance(leader, str):
                target = self._score_target(current_questions)
                leader = target[0] if target is not None else None
            calls = [
                ToolCall(
                    f"score-rank-{self._turn}",
                    "set_current_ranking",
                    {
                        "candidate_order": self._ranking(leader),
                        "rationale": "Synthetic fixture explicit ranking for workflow verification.",
                    },
                )
            ]
            # Refreshing the ranking after a score application lets the policy
            # validate alignment before deciding whether to continue.
            if self.scenario == "ambiguous_no_convergence":
                calls.append(
                    ToolCall(
                        f"score-open-{self._turn}",
                        "record_open_discriminations",
                        {"items": ["Synthetic fixture remains intentionally ambiguous."]},
                    )
                )
            should_threshold_stop = (
                request.protocol_version == SCORING_TOOL_PROTOCOL_VERSION
                and summary.get("stop_mode") == "threshold_stop"
            )
            # The stop mode is carried by policy summary in normal runs; use
            # an explicit adapter flag as a fallback for hand-built requests.
            if should_threshold_stop and threshold_reached:
                calls.append(
                    ToolCall(
                        f"score-finalize-{self._turn}",
                        "finalize_assessment",
                        {
                            "candidate_order": self._ranking(leader),
                            "uncertainty": [],
                            "stop_reason": "score_threshold_reached",
                        },
                    )
                )
                return ToolAgentResponse(tool_calls=tuple(calls))
            if remaining_ids:
                calls.append(
                    ToolCall(
                        f"score-ask-{self._turn}",
                        "ask_questions",
                        {
                            "question_ids": list(remaining_ids[: self.batch_size]),
                            "discrimination_intent": {
                                "candidate_scope": ["IEE", "ILI"],
                                "observation_target": "Synthetic fixture candidate comparison.",
                            },
                        },
                    )
                )
            else:
                calls.append(
                    ToolCall(
                        f"score-finalize-{self._turn}",
                        "finalize_assessment",
                        {
                            "candidate_order": self._ranking(leader),
                            "uncertainty": (
                                ["Synthetic fixture intentionally provides no substantive classification."]
                                if self.scenario == "ambiguous_no_convergence"
                                else []
                            ),
                            "stop_reason": (
                                "insufficient_information"
                                if self.scenario == "ambiguous_no_convergence"
                                else "all_24_completed"
                            ),
                        },
                    )
                )
            return ToolAgentResponse(tool_calls=tuple(calls))

        if batch_status == "analyzed":
            score_summary = summary.get("score_summary")
            threshold_reached = isinstance(score_summary, Mapping) and score_summary.get("threshold_reached") is True
            leader = score_summary.get("leader_type") if isinstance(score_summary, Mapping) else None
            if not isinstance(leader, str):
                leader = None
            calls = [
                ToolCall(
                    f"score-rank-{self._turn}",
                    "set_current_ranking",
                    {
                        "candidate_order": self._ranking(leader),
                        "rationale": "Synthetic fixture explicit ranking for workflow verification.",
                    },
                )
            ]
            should_threshold_stop = (
                request.protocol_version == SCORING_TOOL_PROTOCOL_VERSION
                and summary.get("stop_mode") == "threshold_stop"
            )
            if should_threshold_stop and threshold_reached:
                calls.append(
                    ToolCall(
                        f"score-finalize-{self._turn}",
                        "finalize_assessment",
                        {
                            "candidate_order": self._ranking(leader),
                            "uncertainty": [],
                            "stop_reason": "score_threshold_reached",
                        },
                    )
                )
                return ToolAgentResponse(tool_calls=tuple(calls))
            if remaining_ids:
                calls.append(
                    ToolCall(
                        f"score-ask-{self._turn}",
                        "ask_questions",
                        {
                            "question_ids": list(remaining_ids[: self.batch_size]),
                            "discrimination_intent": {
                                "candidate_scope": ["IEE", "ILI"],
                                "observation_target": "Synthetic fixture candidate comparison.",
                            },
                        },
                    )
                )
                return ToolAgentResponse(tool_calls=tuple(calls))
            calls.append(
                ToolCall(
                    f"score-finalize-{self._turn}",
                    "finalize_assessment",
                    {
                        "candidate_order": self._ranking(leader),
                        "uncertainty": (
                            ["Synthetic fixture intentionally provides no substantive classification."]
                            if self.scenario == "ambiguous_no_convergence"
                            else []
                        ),
                        "stop_reason": (
                            "insufficient_information"
                            if self.scenario == "ambiguous_no_convergence"
                            else "all_24_completed"
                        ),
                    },
                )
            )
            return ToolAgentResponse(tool_calls=tuple(calls))

        if not answered_ids and remaining_ids:
            return ToolAgentResponse(
                tool_calls=(
                    ToolCall(
                        f"score-ask-{self._turn}",
                        "ask_questions",
                        {
                            "question_ids": list(remaining_ids[: self.batch_size]),
                            "discrimination_intent": {
                                "candidate_scope": ["IEE", "ILI"],
                                "observation_target": "Synthetic fixture candidate comparison.",
                            },
                        },
                    ),
                )
            )
        if not remaining_ids and answered_ids:
            leader = None
            score_summary = summary.get("score_summary")
            if isinstance(score_summary, Mapping):
                leader = score_summary.get("leader_type")
            return ToolAgentResponse(
                tool_calls=(
                    ToolCall(
                        f"score-finalize-{self._turn}",
                        "finalize_assessment",
                        {
                            "candidate_order": self._ranking(leader if isinstance(leader, str) else None),
                            "uncertainty": ["Synthetic fixture completed."],
                            "stop_reason": "insufficient_information",
                        },
                    ),
                )
            )
        return ToolAgentResponse()


class DeterministicSingleTurnToolCallingAdapter:
    """Deterministic no-network adapter for the single-turn protocol.

    It deliberately emits one tool call per request and contains no
    Socionics interpretation.  The scenarios only exercise runtime
    transitions: convergence, leader reversal, insufficient information,
    cross-layer Quadra conflict, bounded decision repair, and persistence
    failure.  They are deterministic fixtures for the compiled-graph
    evaluator; they are not production model behaviours.
    """

    model_version = "deterministic-single-turn-fake-v3"
    synthetic = True
    SCENARIOS = (
        "steady_convergence",
        "reversal_after_convergence",
        "ambiguous_no_convergence",
        "quadra_conflict",
        "decision_repair_exhaustion",
        "persistence_failure",
    )

    def __init__(self, *, scenario: str = "steady_convergence", model_version: str | None = None) -> None:
        if scenario not in self.SCENARIOS:
            raise ValueError(f"unknown single-turn scenario: {scenario}")
        self.scenario = scenario
        self.requests: list[ToolLoopRequest] = []
        self._turn = 0
        if model_version is not None:
            self.model_version = model_version

    @staticmethod
    def _ranking(leader: str | None = None) -> list[str]:
        if leader is None:
            return list(SOCIONICS_TYPES)
        return [leader] + [candidate for candidate in SOCIONICS_TYPES if candidate != leader]

    def _target(self, answered_count: int) -> tuple[str, int] | None:
        if self.scenario == "steady_convergence" and answered_count in {1, 2, 3}:
            return "IEE", 2
        if self.scenario == "reversal_after_convergence" and answered_count in {1, 2}:
            return "IEE", 2
        if self.scenario == "reversal_after_convergence" and answered_count in {3, 4, 5}:
            return "ILI", 2
        if self.scenario == "quadra_conflict" and answered_count in {1, 2, 3}:
            return "IEE", 2
        return None

    def respond(self, request: ToolLoopRequest) -> ToolAgentResponse:
        self.requests.append(request)
        self._turn += 1
        summary = request.state_summary
        phase = summary.get("phase")
        if phase == "selecting_seed":
            remaining = summary.get("remaining_questions", ())
            if not remaining:
                return ToolAgentResponse()
            first = remaining[0]
            question_id = first.get("question_id") if isinstance(first, Mapping) else first
            return ToolAgentResponse(
                tool_calls=(
                    ToolCall(
                        f"single-select-{question_id}",
                        "select_question",
                        {
                            "question_id": question_id,
                            "discrimination_intent": {
                                "target": "Synthetic seed selection",
                                "reason": "Exercise one-question selection plumbing.",
                            },
                        },
                    ),
                )
            )
        if phase == "analyzing":
            current = summary.get("current_turn")
            if not isinstance(current, Mapping) or current.get("answer_id") is None:
                return ToolAgentResponse()
            if self.scenario == "decision_repair_exhaustion":
                # ``candidate_changes`` is deliberately forbidden by the
                # single-turn policy.  The compiled graph must route this
                # same answer through its bounded repair edge and terminate
                # with ``decision_repair_exhausted`` without committing a
                # partial decision.
                return ToolAgentResponse(
                    tool_calls=(
                        ToolCall(
                            f"single-invalid-decision-{self._turn}",
                            "submit_turn_decision",
                            {"candidate_changes": [{"candidate_type": "IEE", "score_delta": 2}]},
                        ),
                    )
                )
            answer = current.get("answer", {})
            answer_text = answer.get("text") if isinstance(answer, Mapping) else None
            target = self._target(int(summary.get("answered_question_count", 0)))
            latest_convergence = summary.get("convergence")
            prior_leader = (
                latest_convergence.get("leader_type")
                if isinstance(latest_convergence, Mapping)
                else None
            )
            leader = target[0] if target is not None else prior_leader
            observation: dict[str, Any] = {
                "observation": "Synthetic fixture observation.",
                "effect": "supports" if target is not None else "ambiguous",
                "candidate_scope": [target[0]] if target is not None else ["IEE", "ILI"],
                "alternative_explanations": ["Fixture is not a type judgment."],
                "strength": "strong" if target is not None else "weak",
                "source_quote": answer_text if target is not None and isinstance(answer_text, str) else None,
            }
            if self.scenario in {"steady_convergence", "quadra_conflict"}:
                feature_by_turn = {
                    1: "focus_roles_relationships",
                    2: "emphasizes_facts_risk_limits",
                    3: "compares_options_preserves_possibilities",
                }
                if self.scenario == "quadra_conflict":
                    # These three axes vote Alpha while the synthetic score
                    # ranking leads with IEE (Delta).  A score threshold
                    # alone must therefore not latch the stop gate.
                    feature_by_turn = {
                        1: "focus_individual_attributes",
                        2: "creates_shared_mood",
                        3: "compares_options_preserves_possibilities",
                    }
                feature = feature_by_turn.get(int(summary.get("answered_question_count", 0)))
                if feature is not None:
                    observation["observable_features"] = [
                        {"feature_id": feature, "strength": "moderate"}
                    ]
            remaining = summary.get("remaining_questions", ())
            next_question = None
            if remaining:
                next_item = remaining[0]
                next_id = next_item.get("question_id") if isinstance(next_item, Mapping) else next_item
                next_question = {
                    "question_id": next_id,
                    "discrimination_intent": {
                        "target": "Synthetic follow-up",
                        "reason": "Exercise one-question continuation plumbing.",
                    },
                }
            return ToolAgentResponse(
                tool_calls=(
                    ToolCall(
                        f"single-decision-{current['answer_id']}",
                        "submit_turn_decision",
                        {
                            "observations": [observation],
                            "candidate_order": self._ranking(leader),
                            "ranking_rationale": "Synthetic explicit ranking for runtime verification.",
                            "open_discriminations": (
                                ["Synthetic fixture remains intentionally ambiguous."]
                                if target is None
                                else []
                            ),
                            "next_question": next_question,
                            "agent_would_stop": False,
                            "stop_rationale": None,
                        },
                    ),
                )
            )
        if phase == "finalizing":
            score_summary = summary.get("convergence")
            leader = score_summary.get("leader_type") if isinstance(score_summary, Mapping) else None
            reason = "score_threshold_reached" if summary.get("stop_mode") == "threshold_stop" and summary.get("stop_latched") else (
                "insufficient_information"
                if self.scenario in {"ambiguous_no_convergence", "quadra_conflict"}
                else "all_24_completed"
            )
            return ToolAgentResponse(
                tool_calls=(
                    ToolCall(
                        f"single-finalize-{summary.get('answered_question_count', 0)}",
                        "finalize_assessment",
                        {
                            "candidate_order": self._ranking(leader if isinstance(leader, str) else None),
                            "uncertainty": (
                                ["Synthetic fixture intentionally provides no substantive classification."]
                                if self.scenario == "ambiguous_no_convergence"
                                else []
                            ),
                            "stop_reason": reason,
                        },
                    ),
                )
            )
        return ToolAgentResponse()

    step = respond


# Names used by callers that prefer to emphasize the adaptive flow.
AdaptiveToolLoop = ToolLoop
ScriptedToolAdapter = ScriptedToolCallingAdapter


__all__ = [
    "AdaptiveToolLoop",
    "DeterministicSingleTurnToolCallingAdapter",
    "DeterministicToolCallingAdapter",
    "DeterministicScoringToolCallingAdapter",
    "ScriptedToolAdapter",
    "ScriptedToolCallingAdapter",
    "ToolAgentResponse",
    "ToolCallingAdapter",
    "ToolLoop",
    "ToolLoopRequest",
    "ToolLoopResult",
]
