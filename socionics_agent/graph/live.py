"""Live assessment runner backed by LangGraph-owned domain snapshots."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import time
from typing import Any, Mapping

from ..adapters import AdapterError
from ..constants import SINGLE_TURN_TOOL_PROTOCOL_VERSION, SOCIONICS_TYPES
from ..errors import SchemaError, ValidationError
from ..loop import (
    DeterministicSingleTurnToolCallingAdapter,
    ToolAgentResponse,
    ToolLoopRequest,
)
from ..policy import SingleTurnScoredFullReplayPolicy, SingleTurnThresholdStopPolicy
from ..protocol import frozen_tool_protocol
from ..schemas import Answer, Checkpoint, FinalReport, QuestionBank, RunState, derive_answer_id
from ..tools import (
    AnswerSource,
    LiveAnswerSource,
    ReplayAnswerSource,
    ToolCall,
    ToolExecutor,
    ToolResult,
)
from .langchain_adapter import LangChainToolCallingAdapter
from .state import AnswerSubmission, GraphIdentity, GraphState


_PRIVATE_CHECKPOINT_KEYS = frozenset({"answer", "text", "answer_text", "source_quote"})


def _graph_checkpoint_payload(checkpoint: Checkpoint) -> dict[str, Any]:
    """Keep replay metadata while removing respondent-authored text."""

    def scrub(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {
                str(key): ("[redacted]" if str(key) in _PRIVATE_CHECKPOINT_KEYS else scrub(child))
                for key, child in value.items()
            }
        if isinstance(value, list):
            return [scrub(child) for child in value]
        return value

    return scrub(checkpoint.to_dict(include_reasoning=True))


class GraphCheckpointStore:
    """One-thread store that lets domain transactions checkpoint into graph state."""

    def __init__(self, value: Mapping[str, Any] | None = None) -> None:
        self._latest = None if value is None else Checkpoint.from_dict(value)

    def save(self, checkpoint: Checkpoint) -> None:
        if self._latest is not None and checkpoint.sequence < self._latest.sequence:
            raise ValueError("checkpoint sequence would move backwards")
        if self._latest is not None and checkpoint.sequence == self._latest.sequence:
            before = _graph_checkpoint_payload(self._latest)
            after = _graph_checkpoint_payload(checkpoint)
            if before == after:
                return
            raise ValueError("checkpoint sequence collision")
        self._latest = Checkpoint.from_dict(
            deepcopy(_graph_checkpoint_payload(checkpoint))
        )

    def load(self, run_id: str) -> Checkpoint | None:
        if self._latest is None:
            return None
        if self._latest.run_id != run_id:
            raise ValueError("checkpoint run_id mismatch")
        return Checkpoint.from_dict(
            deepcopy(_graph_checkpoint_payload(self._latest))
        )

    def to_dict(self) -> dict[str, Any] | None:
        return None if self._latest is None else _graph_checkpoint_payload(self._latest)


def _live_components(request: Mapping[str, Any]):
    bank_value = request.get("question_bank")
    bank = (
        QuestionBank.from_dict(bank_value)
        if isinstance(bank_value, Mapping)
        else QuestionBank.default()
    )
    scenario = str(request.get("scenario", "steady_convergence"))
    adapter_name = str(request.get("adapter", "fake"))
    if adapter_name == "openai":
        reasoning_effort = str(request.get("reasoning_effort", "low"))
        adapter = LangChainToolCallingAdapter.from_env(
            model=request.get("model"),
            reasoning_effort=reasoning_effort,
        )
        identity_model = (
            f"{adapter.model_version}@reasoning="
            f"{reasoning_effort}"
        )
    elif adapter_name == "fake":
        adapter = DeterministicSingleTurnToolCallingAdapter(scenario=scenario)
        identity_model = f"{adapter.model_version}@scenario={scenario}"
    else:
        raise ValueError("unsupported_adapter")
    policy = (
        SingleTurnScoredFullReplayPolicy(shadow_observation_mode=True)
        if request.get("mode") == "full-replay"
        else SingleTurnThresholdStopPolicy(shadow_observation_mode=True)
    )
    return bank, adapter, policy, identity_model


def live_graph_identity(request: Mapping[str, Any], *, run_id: str) -> GraphIdentity:
    """Build the behavior identity checked by local invoke and every resume."""

    bank, adapter, policy, identity_model = _live_components(request)
    runtime_policy = {
        "policy": dict(policy.semantic_config()),
        "max_model_turns": int(request.get("max_model_turns", 8)),
        "max_retries": int(request.get("max_retries", 1)),
    }
    policy_digest = "policy_" + hashlib.sha256(
        json.dumps(runtime_policy, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:24]
    return GraphIdentity(
        run_id=run_id,
        respondent_id=str(request.get("respondent_id", "")),
        protocol_version=SINGLE_TURN_TOOL_PROTOCOL_VERSION,
        question_bank_version=bank.version,
        question_bank_digest=_digest("qb", bank.to_dict()),
        model_version=identity_model,
        policy_name=policy.name,
        policy_version=policy.version,
        policy_digest=policy_digest,
        tool_schema_digest=_digest("tools", policy.tool_definitions()),
    )


def _digest(prefix: str, value: Any) -> str:
    # Keep graph identity bytes aligned with the evaluator's canonical JSON
    # digest.  The frozen question bank contains non-ASCII text, so changing
    # ensure_ascii here would otherwise produce a different identity for the
    # same logical bank and make a valid A1 result fail evaluation binding.
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return f"{prefix}_{hashlib.sha256(payload).hexdigest()[:24]}"


def _safe_projection(value: Any) -> Any:
    """Strip answer/private prose from graph-visible result values."""

    if isinstance(value, Mapping):
        return {
            str(key): _safe_projection(child)
            for key, child in value.items()
            if str(key) not in {"answer", "answer_text", "text", "source_quote", "_domain_checkpoint"}
        }
    if isinstance(value, (list, tuple)):
        return [_safe_projection(child) for child in value]
    return value


def _safe_tool_result(result: ToolResult) -> dict[str, Any]:
    return _safe_projection(result.to_dict())


class GraphSingleTurnEngine:
    """Graph-native live single-turn engine.

    This is intentionally a small orchestration session, not another policy
    implementation.  ``ToolExecutor`` remains the sole owner of validation,
    idempotency, atomic mutation, repair-attempt accounting, and domain
    checkpoints.  The engine owns only provider calls, bounded retries, and
    deciding whether the graph should pause or terminate after one action.
    """

    def __init__(
        self,
        state: GraphState,
        request: Mapping[str, Any],
        *,
        answer_source: AnswerSource | None = None,
    ) -> None:
        self.state = state
        self.request = request
        self.run_id = str(state.get("run_id") or request.get("run_id") or "")
        self.respondent_id = str(request.get("respondent_id", ""))
        self.store = GraphCheckpointStore(state.get("domain_checkpoint"))
        self.bank, self.adapter, self.policy, self.identity_model = _live_components(request)
        self.source = answer_source if answer_source is not None else LiveAnswerSource()
        existing = self.store.load(self.run_id) if self.run_id else None
        if existing is not None:
            self.domain_state = existing.state
        else:
            self.domain_state = RunState.new(
                run_id=self.run_id,
                protocol_version=SINGLE_TURN_TOOL_PROTOCOL_VERSION,
                model_version=str(getattr(self.adapter, "model_version", type(self.adapter).__name__)),
                mode="adaptive_24q_tools",
                synthetic=bool(getattr(self.adapter, "synthetic", False)),
                respondent_id=self.respondent_id,
                question_bank_version=self.bank.version,
                question_bank_digest=_digest("qb", self.bank.to_dict()),
                runtime_policy_name=self.policy.name,
                runtime_policy_version=self.policy.version,
                runtime_policy_config=dict(self.policy.semantic_config()),
                runtime_policy_digest=_digest("policy", self.policy.semantic_config()),
                tool_schema_digest=_digest("tools", self.policy.tool_definitions()),
            )
        self.executor = ToolExecutor(
            question_bank=self.bank,
            state=self.domain_state,
            answer_source=self.source,
            checkpoint_store=self.store,
            initial_batch_size=1,
            max_batch_size=1,
            policy=self.policy,
        )

    def _result(
        self,
        status: str,
        *,
        results: list[ToolResult] | None = None,
        failure_code: str | None = None,
    ) -> dict[str, Any]:
        rendered: dict[str, Any] = {
            "run_id": self.run_id,
            "status": status,
            "state": self.domain_state.to_dict(),
            "report": self._report() if status == "completed" else None,
            "tool_results": [_safe_tool_result(item) for item in (results or ())],
            "_domain_checkpoint": self.store.to_dict(),
        }
        if failure_code:
            rendered["failure_code"] = failure_code
        return rendered

    def _report(self) -> dict[str, Any] | None:
        try:
            ranked = self.domain_state.ranked_candidates()
        except (SchemaError, ValidationError):
            return None
        report = FinalReport(
            candidate_ranking=tuple(self.domain_state.candidate_ranking),
            top_candidates=ranked[:4],
            excluded_candidates=tuple(item for item in ranked if item.status == "soft_excluded"),
            key_uncertainties=tuple(self.domain_state.open_discriminations),
            recommended_followups=tuple(self.domain_state.open_discriminations),
            stop_reason=self.domain_state.stop_reason or "all_24_completed",
            synthetic=self.domain_state.synthetic,
        )
        return report.to_dict()

    def _summary(self) -> dict[str, Any]:
        policy_summary = dict(self.policy.state_summary(self.domain_state))
        remaining = [
            self.bank.get(question_id).to_dict()
            for question_id in self.executor._remaining_ids()
        ]
        summary: dict[str, Any] = {
            "protocol": "single_turn",
            "phase": self.domain_state.phase,
            "stop_mode": getattr(self.policy, "stop_mode", "full_replay"),
            "answered_question_count": len(self.domain_state.answered_question_ids),
            "answered_question_ids": list(self.domain_state.answered_question_ids),
            "asked_question_ids": list(self.domain_state.asked_question_ids),
            "remaining_questions": remaining,
            "remaining_question_ids": list(self.executor._remaining_ids()),
            "candidate_ranking": list(self.domain_state.candidate_ranking),
            "candidate_ledger": [
                {
                    "candidate_type": item.candidate_type,
                    "status": item.status,
                    "tier": item.tier,
                    "score": item.score,
                    "support_evidence_count": len(item.support_evidence_ids),
                    "counter_evidence_count": len(item.counter_evidence_ids),
                    "unresolved_questions": list(item.unresolved_questions),
                }
                for item in self.domain_state.candidate_ledger.values()
            ],
            "key_evidence": [item.to_dict(include_reasoning=True) for item in list(self.domain_state.evidence_ledger.values())[-8:]],
            "open_discriminations": list(self.domain_state.open_discriminations),
            "convergence": policy_summary.get("score_summary"),
            "quadra_assessment": deepcopy(getattr(self.domain_state, "quadra_assessment", None)),
            "quadra_signal_count": len(getattr(self.domain_state, "quadra_signal_ledger", {})),
            "quadra_conflict_count": len(getattr(self.domain_state, "quadra_conflict_history", ())),
            "information_assessment": deepcopy(getattr(self.domain_state, "information_assessment", None)),
            "information_observations": [item.to_dict(include_reasoning=True) for item in list(getattr(self.domain_state, "information_observation_ledger", {}).values())[-8:]],
            "information_answer_streak": getattr(self.domain_state, "information_answer_streak", 0),
            "information_judgment_history": deepcopy(getattr(self.domain_state, "information_judgment_history", [])[-4:]),
            "stop_latched": self.domain_state.threshold_stop_latched,
            "decision_repair_attempts": self.domain_state.current_turn.decision_attempts if self.domain_state.current_turn is not None else 0,
        }
        for key in ("candidate_scores", "scored_answer_ids_by_candidate", "scored_evidence_ids_by_candidate", "score_application_count", "convergence_count", "first_convergence"):
            if key in policy_summary:
                summary[key] = deepcopy(policy_summary[key])
        turn = self.domain_state.current_turn
        if turn is not None:
            current: dict[str, Any] = {
                "turn_id": turn.turn_id,
                "question_id": turn.question_id,
                "question": self.bank.get(turn.question_id).to_dict(),
                "status": turn.status,
                "answer_id": turn.answer_id,
                "decision_attempts": turn.decision_attempts,
                "question_text": self.bank.get(turn.question_id).text,
            }
            if turn.answer_id is not None:
                try:
                    answer = self.executor._visible_single_answer(turn)
                except Exception:
                    current["answer_unavailable"] = True
                else:
                    current["answer"] = answer.to_public_dict(include_text=True)
                    current["answer_text"] = answer.text
            summary["current_turn"] = current
        summary.update({key: deepcopy(value) for key, value in policy_summary.items() if key in {"information_theory"}})
        return summary

    def _request(self, previous: tuple[Mapping[str, Any], ...] = ()) -> ToolLoopRequest:
        resolver = getattr(self.policy, "tool_definitions_for_state", None)
        tools = resolver(self.domain_state) if callable(resolver) else self.policy.tool_definitions()
        return ToolLoopRequest(
            run_id=self.run_id,
            respondent_id=self.respondent_id,
            protocol_version=SINGLE_TURN_TOOL_PROTOCOL_VERSION,
            protocol_text=frozen_tool_protocol(version=SINGLE_TURN_TOOL_PROTOCOL_VERSION),
            state_summary=self._summary(),
            tools=tuple(tools),
            tool_results=previous,
        )

    def _persist_initial(self) -> bool:
        if self.domain_state.checkpoint_history:
            return True
        try:
            self.executor.persist_checkpoint(reason="initialized")
            return True
        except Exception:
            return False

    def _ingest_pending_answer(self) -> ToolResult | None:
        """Commit exactly the answer handed to this live turn, if any.

        This is deliberately separate from provider work: a rejected model
        decision must repair the same pending turn and must never submit the
        respondent answer a second time.
        """

        answer_text = self.request.get("answer")
        if answer_text is None:
            return None
        checkpoint = self.store.load(self.run_id)
        if checkpoint is None or not checkpoint.state.pending_question_ids:
            return ToolResult(
                call_id="answer-handoff",
                name="submit_answers",
                ok=False,
                error_code="answer_not_expected",
                error_message="no answer is currently expected",
            )
        question_id = checkpoint.state.pending_question_ids[0]
        if not isinstance(answer_text, str) or not answer_text.strip():
            return ToolResult(
                call_id="answer-handoff",
                name="submit_answers",
                ok=False,
                error_code="answer_must_not_be_empty",
                error_message="answer must not be empty",
            )
        return self.executor.submit_answers(
            [Answer(derive_answer_id(self.respondent_id, question_id), question_id, answer_text)]
        )

    def _provider_response(
        self, request: ToolLoopRequest, *, max_retries: int
    ) -> tuple[ToolAgentResponse | None, Exception | None]:
        """Call the provider with the bounded retry policy for one action.

        Parsing/validation errors are deterministic response failures and are
        intentionally not retried as if they were transient provider errors.
        """

        response: ToolAgentResponse | None = None
        error: Exception | None = None
        model_turn_index = self._next_provider_index("model_turn_index", default=0)
        http_attempt_index = self._next_provider_index("http_attempt_index", default=0) + 1
        request_bytes = self._request_size(request)
        for attempt_index in range(max_retries + 1):
            started = time.perf_counter()
            started_at = datetime.now(timezone.utc).isoformat()
            try:
                method = getattr(self.adapter, "respond", None) or getattr(self.adapter, "step", None)
                if not callable(method):
                    raise AdapterError(
                        "adapter does not provide a tool response method",
                        code="provider_request_error",
                    )
                raw_response = method(request)
            except Exception as exc:
                error = exc
                self._record_provider_attempt(
                    model_turn_index=model_turn_index,
                    attempt_index=attempt_index,
                    http_attempt_index=http_attempt_index,
                    phase=self.domain_state.phase,
                    started=started,
                    started_at=started_at,
                    request_bytes=request_bytes,
                    error=exc,
                )
                # Provider response/schema failures are deterministic.  The
                # adapter already classifies these as invalid_*; retry only
                # errors which represent a potentially transient request.
                if self._is_response_parse_error(exc):
                    break
                http_attempt_index += 1
                continue
            try:
                response = ToolAgentResponse.from_value(raw_response)
            except (SchemaError, ValidationError, TypeError, ValueError) as exc:
                # A response which cannot be normalized is deterministic and
                # cannot be repaired by issuing the same request again.  Use
                # the same stable code as the provider adapters so graph live
                # runs have the legacy ToolLoop retry boundary.
                error = AdapterError(
                    "adapter returned an invalid tool response",
                    code="invalid_agent_response",
                )
                self._record_provider_attempt(
                    model_turn_index=model_turn_index,
                    attempt_index=attempt_index,
                    http_attempt_index=http_attempt_index,
                    phase=self.domain_state.phase,
                    started=started,
                    started_at=started_at,
                    request_bytes=request_bytes,
                    error=error,
                )
                break
            self._record_provider_attempt(
                model_turn_index=model_turn_index,
                attempt_index=attempt_index,
                http_attempt_index=http_attempt_index,
                phase=self.domain_state.phase,
                started=started,
                started_at=started_at,
                request_bytes=request_bytes,
                returned_tool_names=[call.name for call in response.tool_calls],
            )
            error = None
            return response, None
        return None, error

    @staticmethod
    def _request_size(request: ToolLoopRequest) -> int:
        """Return a safe request size for provider telemetry."""

        try:
            return len(
                json.dumps(
                    request.to_dict(),
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
        except (TypeError, ValueError):
            # The request is provider-neutral and should already be JSON
            # compatible.  Telemetry must never turn that boundary into a
            # second failure or expose a serialized provider object.
            return 0

    def _next_provider_index(self, key: str, *, default: int) -> int:
        values = (
            int(item[key])
            for item in self.domain_state.provider_telemetry
            if isinstance(item, Mapping)
            and isinstance(item.get(key), int)
            and not isinstance(item.get(key), bool)
        )
        return max(values, default=default) + (1 if key == "model_turn_index" else 0)

    def _provider_model_turn_index(self, attempt_index: int) -> int:
        """Keep retries attached to the same semantic model turn."""

        if attempt_index > 0:
            for item in reversed(self.domain_state.provider_telemetry):
                value = item.get("model_turn_index") if isinstance(item, Mapping) else None
                if isinstance(value, int) and not isinstance(value, bool):
                    return value
        return self._next_provider_index("model_turn_index", default=0)

    @staticmethod
    def _usage_fields(value: Any) -> dict[str, int]:
        if isinstance(value, Mapping):
            get_value = value.get
        else:
            get_value = lambda key, default=None: getattr(value, key, default)
        usage: dict[str, int] = {}
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            candidate = get_value(key)
            if isinstance(candidate, int) and not isinstance(candidate, bool):
                usage[key] = candidate
        return usage

    def _record_provider_attempt(
        self,
        *,
        model_turn_index: int,
        attempt_index: int,
        http_attempt_index: int,
        phase: str,
        started: float,
        started_at: str,
        request_bytes: int,
        error: Exception | None = None,
        returned_tool_names: tuple[str, ...] | list[str] = (),
    ) -> dict[str, Any]:
        """Append provider-safe telemetry for one adapter attempt.

        This mirrors the legacy loop's operational fields but intentionally
        copies only numeric/status metadata.  Provider request/response
        bodies, credentials, and respondent text never cross this boundary.
        """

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
            provider_status = getattr(self.adapter, "last_provider_status", None)
            if isinstance(provider_status, (str, int)) and not isinstance(provider_status, bool):
                entry["provider_status"] = provider_status
            else:
                entry["provider_status"] = "ok"
        else:
            status_code = getattr(error, "status_code", None)
            if not (isinstance(status_code, int) and 100 <= status_code <= 599):
                status_code = getattr(self.adapter, "last_status_code", None)
            if isinstance(status_code, int) and 100 <= status_code <= 599:
                entry["status_code"] = status_code
                entry["provider_status"] = status_code
            else:
                entry["provider_status"] = "error"
            code = getattr(error, "code", None)
            entry["safe_error_code"] = code if isinstance(code, str) and code else "provider_request_error"

        usage = self._usage_fields(getattr(self.adapter, "last_usage", None))
        if error is not None and not usage:
            usage = self._usage_fields(getattr(error, "usage", None))
        entry.update(usage)
        request_id = getattr(self.adapter, "last_request_id", None)
        if isinstance(request_id, str) and request_id:
            entry["provider_request_id"] = request_id
        self.domain_state.provider_telemetry.append(entry)
        return entry

    @staticmethod
    def _is_response_parse_error(error: Exception) -> bool:
        """Return whether a provider failure is a deterministic parse error."""

        code = getattr(error, "code", None)
        return code in {"invalid_provider_response", "invalid_agent_response"} or isinstance(
            error, (SchemaError, ValidationError)
        )

    def _fail(self, code: str, *, results: list[ToolResult]) -> dict[str, Any]:
        """Persist one safe terminal domain state without exposing input."""

        self.domain_state.phase = "failed"
        self.domain_state.stop_reason = "data_error"
        try:
            self.executor.persist_checkpoint(reason=code)
        except Exception:
            pass
        return self._result("failed", results=results, failure_code=code)

    def _execute_transaction(
        self, response: ToolAgentResponse
    ) -> ToolResult:
        """Execute one validated provider call through the atomic executor."""

        return self.executor.execute(response.tool_calls[0])

    def run(self) -> dict[str, Any]:
        if not self.run_id or not self.respondent_id:
            return {"status": "failed", "failure_code": "invalid_graph_request", "state": {"phase": "failed"}}
        if not self._persist_initial():
            return self._result("failed", failure_code="checkpoint_error")
        results: list[ToolResult] = []
        previous: tuple[Mapping[str, Any], ...] = ()
        submitted = self._ingest_pending_answer()
        if submitted is not None and not submitted.ok:
            return self._result(
                "failed",
                results=[submitted],
                failure_code=submitted.error_code or "answer_submission_failed",
            )

        # ToolExecutor durably latches this state on the rejection which
        # consumes the final repair attempt.  A graph resume must observe the
        # latch before asking the provider for another decision.  This also
        # covers a fresh process which reconstructs the engine from SQLite.
        if self._repair_budget_exhausted():
            return self._result(
                "failed",
                results=results,
                failure_code="decision_repair_exhausted",
            )

        max_turns = int(self.request.get("max_model_turns", 8))
        max_retries = int(self.request.get("max_retries", 1))
        for _turn in range(max_turns):
            request = self._request(previous)
            response, error = self._provider_response(request, max_retries=max_retries)
            if error is not None or response is None:
                return self._fail(
                    str(getattr(error, "code", "provider_request_error")), results=results
                )
            if not response.tool_calls:
                return self._fail("agent_no_tool_call", results=results)
            # A single provider response is one semantic turn.  Execute only
            # its first call; every extra call is still durably audited as a
            # boundary rejection so it cannot disappear between provider and
            # graph checkpoints.
            turn_results: list[Mapping[str, Any]] = []
            first_tool_result: ToolResult | None = None
            for index, call in enumerate(response.tool_calls):
                if index == 0:
                    tool_result = self._execute_transaction(response)
                    first_tool_result = tool_result
                else:
                    tool_result = self.executor.reject(
                        call,
                        error_code="single_turn_call_boundary",
                        error_message="only one tool call is allowed per model turn",
                    )
                results.append(tool_result)
                value = _safe_tool_result(tool_result)
                value["_function_call"] = call.to_dict()
                turn_results.append(value)
                # A failed checkpoint means the first transaction's durable
                # boundary is unknown.  Do not append or process provider
                # extras after that point; a caller can safely retry the
                # original idempotent call instead.
                if index == 0 and tool_result.error_code == "checkpoint_error":
                    break

            if first_tool_result is None:  # pragma: no cover - defensive
                continue
            tool_result = first_tool_result
            previous = tuple(turn_results)
            if not tool_result.ok:
                if tool_result.error_code == "checkpoint_error":
                    self.domain_state.phase = "failed"
                    self.domain_state.stop_reason = "data_error"
                    return self._result("failed", results=results, failure_code="checkpoint_error")
                if self._repair_budget_exhausted():
                    # The rejected transaction above is the final repair
                    # attempt.  Return now: in particular, never issue the
                    # provider call that would only receive a second
                    # ``decision_repair_exhausted`` rejection.
                    return self._result(
                        "failed",
                        results=results,
                        failure_code="decision_repair_exhausted",
                    )
                # ToolExecutor has already recorded the rejection and consumed
                # a repair attempt.  Ask the provider to repair the same turn.
                continue
            if self.domain_state.phase == "completed":
                return self._result("completed", results=results)
            if self.domain_state.phase == "awaiting_answers":
                return self._result("paused", results=results)
        return self._fail("model_turn_budget_exhausted", results=results)

    def _repair_budget_exhausted(self) -> bool:
        turn = self.domain_state.current_turn
        if turn is None or turn.status != "pending_decision":
            return False
        return (
            self.domain_state.phase == "failed"
            and turn.decision_attempts
            >= getattr(self.policy, "max_decision_repairs", 4) + 1
        )

    # ------------------------------------------------------------------
    # LangGraph step boundary
    # ------------------------------------------------------------------
    # These methods intentionally perform one durable operation each.  The
    # compiled graph calls them through ``run_live_assessment``; callers must
    # not use them to build a second orchestration loop.  Keeping the domain
    # context here is useful because it makes ToolExecutor/AssessmentPolicy
    # the sole source of semantic behavior while the graph owns sequencing.

    def _answer_value(self, value: Any) -> tuple[str, str] | None:
        """Return ``(question_id, text)`` from a transient answer envelope."""

        if isinstance(value, AnswerSubmission):
            return value.question_id, value.answer
        if isinstance(value, Mapping):
            try:
                submission = AnswerSubmission.from_mapping(value)
            except (TypeError, ValueError):
                # The node layer owns strict transport validation.  Returning
                # None here keeps this domain helper fail-closed and avoids
                # copying malformed payloads into an error message.
                return None
            return submission.question_id, submission.answer
        if isinstance(value, str) and value.strip():
            turn = self.domain_state.current_turn
            return (turn.question_id if turn is not None else "", value)
        return None

    def _attach_transient_answer(self, value: Any) -> ToolResult | None:
        """Attach one answer to the ephemeral source for provider/tool work.

        The graph never stores the returned ``Answer``.  A fresh engine can
        therefore resume after a process boundary when the transport sends
        the exact current question and answer again, while the checkpoint
        continues to retain only the opaque answer ID.
        """

        parsed = self._answer_value(value)
        if parsed is None:
            return ToolResult(
                call_id="answer-handoff",
                name="submit_answers",
                ok=False,
                error_code="answer_must_not_be_empty",
                error_message="answer must not be empty",
            )
        question_id, text = parsed
        turn = self.domain_state.current_turn
        if turn is None or not question_id or question_id != turn.question_id:
            return ToolResult(
                call_id="answer-handoff",
                name="submit_answers",
                ok=False,
                error_code="answer_identity_mismatch",
                error_message="the submitted answer does not match the current turn",
            )
        answer_id = derive_answer_id(self.respondent_id, question_id)
        answer = Answer(answer_id, question_id, text)
        if turn.status == "awaiting_answer":
            return self.executor.submit_answers((answer,))
        if turn.status == "pending_decision":
            # The answer was already committed to the domain checkpoint by
            # the ingest node.  Rehydration only repopulates this process's
            # private source; it does not mutate the scoring ledger.
            return self.executor._rehydrate_single_answer((answer,))
        return ToolResult(
            call_id="answer-handoff",
            name="submit_answers",
            ok=False,
            error_code="answer_not_expected",
            error_message="there is no answer awaiting processing",
        )

    @staticmethod
    def _tool_call(value: Any) -> ToolCall | None:
        if isinstance(value, ToolCall):
            return value
        if isinstance(value, Mapping):
            try:
                return ToolCall.from_dict(value)
            except (SchemaError, ValidationError, TypeError, ValueError):
                return None
        return None

    def graph_initialize(self) -> dict[str, Any]:
        """Initialize the domain checkpoint exactly once."""

        if self.domain_state.checkpoint_history:
            return {
                "outcome": "domain_ready",
                "status": self._graph_status(),
                "state": self.domain_state.to_dict(),
                "_domain_checkpoint": self.store.to_dict(),
            }
        if not self._persist_initial():
            return {
                "outcome": "persistence_error",
                "status": "failed",
                "failure_code": "checkpoint_error",
                "state": self.domain_state.to_dict(),
                "_domain_checkpoint": self.store.to_dict(),
            }
        return {
            "outcome": "domain_ready",
            "status": self._graph_status(),
            "state": self.domain_state.to_dict(),
            "_domain_checkpoint": self.store.to_dict(),
        }

    def _graph_status(self) -> str:
        if self.domain_state.phase == "completed":
            return "completed"
        if self.domain_state.phase == "awaiting_answers":
            return "paused"
        if self.domain_state.phase == "failed":
            return "failed"
        return "running"

    def graph_ingest_answer(self, value: Any) -> dict[str, Any]:
        """Commit the currently resumed answer as one domain transaction."""

        result = self._attach_transient_answer(value)
        if result is None or not result.ok:
            return {
                "outcome": "answer_rejected",
                "status": "failed",
                "failure_code": (result.error_code if result is not None else "answer_must_not_be_empty"),
                "tool_result": {} if result is None else _safe_tool_result(result),
                "state": self.domain_state.to_dict(),
                "_domain_checkpoint": self.store.to_dict(),
            }
        # Keep the process-local source populated for the subsequent model
        # call.  The node/dependency layer removes the transient hand-off
        # only once the action has reached a terminal or committed boundary.
        return {
            "outcome": "answer_committed",
            "status": "running",
            "tool_result": _safe_tool_result(result),
            "state": self.domain_state.to_dict(),
            "_domain_checkpoint": self.store.to_dict(),
        }

    def graph_provider_call(
        self,
        value: Any = None,
        *,
        previous: tuple[Mapping[str, Any], ...] = (),
        max_retries: int | None = None,
        attempt_index: int = 0,
    ) -> dict[str, Any]:
        """Perform exactly one provider HTTP/model attempt.

        Retry decisions are graph edges.  This method never repeats a
        provider call and records only safe telemetry in the domain snapshot.
        """

        if self.domain_state.current_turn is not None and self.domain_state.current_turn.status == "pending_decision":
            attached = self._attach_transient_answer(value)
            if attached is None or not attached.ok:
                return {
                    "outcome": "answer_resubmission_required",
                    "status": "paused",
                    "failure_code": "answer_resubmission_required",
                    "_domain_checkpoint": self.store.to_dict(),
                    "state": self.domain_state.to_dict(),
                }
        if not self.domain_state.checkpoint_history and not self._persist_initial():
            return {
                "outcome": "persistence_error",
                "status": "failed",
                "failure_code": "checkpoint_error",
                "state": self.domain_state.to_dict(),
                "_domain_checkpoint": self.store.to_dict(),
            }
        request = self._request(previous)
        # Keep the phase-narrowed tool surface alongside the provider result
        # so the graph audit can evaluate selection legality without ever
        # persisting request arguments or provider payloads.
        allowed_tool_names = [
            str(item.get("name"))
            for item in request.tools
            if isinstance(item, Mapping) and isinstance(item.get("name"), str)
        ]
        if not isinstance(attempt_index, int) or isinstance(attempt_index, bool) or attempt_index < 0:
            attempt_index = 0
        model_turn_index = self._provider_model_turn_index(attempt_index)
        http_attempt_index = self._next_provider_index("http_attempt_index", default=0) + 1
        started = time.perf_counter()
        started_at = datetime.now(timezone.utc).isoformat()
        request_bytes = self._request_size(request)
        try:
            method = getattr(self.adapter, "respond", None) or getattr(self.adapter, "step", None)
            if not callable(method):
                raise AdapterError("adapter does not provide a tool response method", code="provider_request_error")
            raw = method(request)
            response = ToolAgentResponse.from_value(raw)
        except Exception as exc:
            self._record_provider_attempt(
                model_turn_index=model_turn_index,
                attempt_index=attempt_index,
                http_attempt_index=http_attempt_index,
                phase=self.domain_state.phase,
                started=started,
                started_at=started_at,
                request_bytes=request_bytes,
                error=exc,
            )
            # Keep telemetry durable independently of semantic transactions.
            try:
                self.executor.persist_checkpoint(reason="provider_attempt")
            except Exception:
                return {
                    "outcome": "persistence_error",
                    "status": "failed",
                    "failure_code": "checkpoint_error",
                    "allowed_tool_names": allowed_tool_names,
                    "state": self.domain_state.to_dict(),
                    "_domain_checkpoint": self.store.to_dict(),
                }
            code = str(getattr(exc, "code", "provider_request_error"))
            retryable = not self._is_response_parse_error(exc)
            return {
                "outcome": "provider_error",
                "status": "failed" if not retryable else "running",
                "failure_code": code,
                "retryable": retryable,
                "allowed_tool_names": allowed_tool_names,
                "state": self.domain_state.to_dict(),
                "_domain_checkpoint": self.store.to_dict(),
            }
        self._record_provider_attempt(
            model_turn_index=model_turn_index,
            attempt_index=attempt_index,
            http_attempt_index=http_attempt_index,
            phase=self.domain_state.phase,
            started=started,
            started_at=started_at,
            request_bytes=request_bytes,
            returned_tool_names=[call.name for call in response.tool_calls],
        )
        try:
            self.executor.persist_checkpoint(reason="provider_attempt")
        except Exception:
            return {
                "outcome": "persistence_error",
                "status": "failed",
                "failure_code": "checkpoint_error",
                "allowed_tool_names": allowed_tool_names,
                "state": self.domain_state.to_dict(),
                "_domain_checkpoint": self.store.to_dict(),
            }
        return {
            "outcome": "provider_response",
            "status": "running",
            "tool_calls": [call.to_dict() for call in response.tool_calls],
            "allowed_tool_names": allowed_tool_names,
            "state": self.domain_state.to_dict(),
            "_domain_checkpoint": self.store.to_dict(),
        }

    def graph_validate_action(self, value: Any) -> dict[str, Any]:
        """Validate one proposed action without applying domain mutation."""

        call = self._tool_call(value)
        if call is None:
            return {"outcome": "validation_rejected", "failure_code": "invalid_tool_call"}
        try:
            self.policy.validate_tool_call(self.domain_state, call)
        except Exception as exc:
            code, message, details = self.executor._safe_policy_error(exc, default_code="policy_rejected")
            return {
                "outcome": "validation_rejected",
                "failure_code": code,
                "failure_message": message,
                "failure_details": details,
                "tool_call": call.to_dict(),
            }
        return {"outcome": "validation_ok", "tool_call": call.to_dict()}

    def graph_execute_transaction(
        self,
        value: Any,
        *,
        answer: Any = None,
        extra_calls: tuple[Mapping[str, Any], ...] = (),
    ) -> dict[str, Any]:
        """Execute one action and audit any provider-emitted extra calls."""

        call = self._tool_call(value)
        if call is None:
            return {
                "outcome": "action_rejected",
                "status": "failed",
                "failure_code": "invalid_tool_call",
                "state": self.domain_state.to_dict(),
                "_domain_checkpoint": self.store.to_dict(),
            }
        if call.name == "submit_turn_decision" and self.domain_state.current_turn is not None:
            attached = self._attach_transient_answer(value=answer)
            if attached is None or not attached.ok:
                return {
                    "outcome": "answer_resubmission_required",
                    "status": "paused",
                    "failure_code": "answer_resubmission_required",
                    "state": self.domain_state.to_dict(),
                    "_domain_checkpoint": self.store.to_dict(),
                }
        result = self.executor.execute(call)
        tool_results = [result]
        # Every extra call is rejected through ToolExecutor so it receives an
        # immutable audit record/checkpoint, while only the first call can
        # mutate the assessment turn.
        if result.error_code != "checkpoint_error":
            for extra in extra_calls:
                extra_call = self._tool_call(extra)
                if extra_call is None:
                    continue
                extra_result = self.executor.reject(
                    extra_call,
                    error_code="single_turn_call_boundary",
                    error_message="only one tool call is allowed per model turn",
                )
                tool_results.append(extra_result)
        all_results = [_safe_tool_result(item) for item in tool_results]
        persistence_failure = next(
            (item for item in tool_results if item.error_code == "checkpoint_error"),
            None,
        )
        try:
            checkpoint = self.store.to_dict()
        finally:
            # The source remains usable for repairs; the graph node decides
            # when to discard the hand-off after this result is checkpointed.
            pass
        if persistence_failure is not None:
            outcome = "persistence_error"
            status = "failed"
        elif result.ok:
            outcome = "action_committed"
            status = self._graph_status()
        else:
            outcome = "action_rejected"
            status = "failed" if self._repair_budget_exhausted() else "running"
        failure_code = (
            "checkpoint_error"
            if persistence_failure is not None
            else result.error_code
        )
        if outcome == "action_rejected" and status == "failed" and self._repair_budget_exhausted():
            failure_code = "decision_repair_exhausted"
        return {
            "outcome": outcome,
            "status": status,
            "failure_code": failure_code,
            "failure_message": (
                persistence_failure.error_message
                if persistence_failure is not None
                else result.error_message
            ),
            "tool_result": all_results[0],
            "tool_results": all_results,
            "state": self.domain_state.to_dict(),
            "_domain_checkpoint": checkpoint,
        }

    def graph_finalize(self) -> dict[str, Any]:
        """Finalization is represented by the normal ToolExecutor action."""

        return {
            "outcome": "finalization_ready",
            "status": self._graph_status(),
            "state": self.domain_state.to_dict(),
            "_domain_checkpoint": self.store.to_dict(),
        }


def run_live_assessment(state: GraphState) -> dict[str, Any]:
    """Dispatch exactly one graph-owned live operation.

    ``build_graph`` supplies ``_graph_action`` for every call.  Keeping the
    dispatcher provider-neutral means the compiled topology, rather than a
    runner-local loop, determines which operation may execute next.  The
    no-action fallback is a legacy test-only seam and is deliberately outside
    the supported CLI and Agent Server graph paths.
    """

    request = state.get("request", {})
    if not isinstance(request, Mapping):
        return {"status": "failed", "failure_code": "invalid_graph_request", "state": {"phase": "failed"}}
    action = state.get("_graph_action")
    private_answer = state.get("_graph_private_answer")
    if private_answer is None and isinstance(request, Mapping):
        private_answer = request.get("_graph_private_answer")
    try:
        engine = GraphSingleTurnEngine(state, request)
        if action in (None, "legacy_run"):
            return engine.run()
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
        if action == "execute_transaction":
            pending = state.get("pending_tool_calls", ())
            extras = tuple(item for item in pending[1:] if isinstance(item, Mapping)) if isinstance(pending, list) else ()
            return engine.graph_execute_transaction(
                state.get("pending_tool_call"),
                answer=private_answer,
                extra_calls=extras,
            )
        return {
            "outcome": "unsupported_graph_action",
            "status": "failed",
            "failure_code": "unsupported_graph_action",
            "state": engine.domain_state.to_dict(),
            "_domain_checkpoint": engine.store.to_dict(),
        }
    except ValueError as exc:
        return {"status": "failed", "failure_code": "unsupported_adapter", "state": {"phase": "failed"}}
    except (SchemaError, ValidationError):
        return {"status": "failed", "failure_code": "invalid_graph_request", "state": {"phase": "failed"}}


__all__ = ["GraphCheckpointStore", "GraphSingleTurnEngine", "live_graph_identity", "run_live_assessment"]
