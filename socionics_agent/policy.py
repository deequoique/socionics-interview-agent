"""Provider-neutral assessment policy contracts.

The tool runtime owns provider calls, answer visibility, transactions and
checkpoint persistence.  This module owns the workflow decisions that are
specific to an assessment mode.  In particular, ``BaseFullReplayPolicy`` is
the deliberately boring development policy: every frozen question must be
replayed before finalization and no score/convergence semantics are exposed.

The policy module does not import the loop or execute tools.  It can therefore
be used by a future ``ToolExecutor`` integration without making the executor
the source of assessment rules.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from typing import Any, ClassVar, Mapping, Protocol, Sequence, TYPE_CHECKING

from .constants import (
    QUESTION_IDS,
    SCORING_TOOL_PROTOCOL_VERSION,
    SINGLE_TURN_TOOL_PROTOCOL_VERSION,
    SOCIONICS_TYPES,
)
from .errors import SchemaError, ValidationError
from .quadra import QuadraRules
from .theory_metadata import load_theory_metadata
from .information_theory import InformationTheoryRules
from .schemas import (
    AnalysisBatchState,
    AssessmentTurnState,
    RunState,
    normalize_question_id,
    validate_candidate_ranking,
)

if TYPE_CHECKING:  # pragma: no cover - imports are for static type checkers only
    from .tools import ToolCall


class AssessmentPolicyError(ValidationError):
    """A safe, stable policy rejection.

    Runtime code can turn this exception into its normal ``ToolResult`` error
    boundary without exposing model/provider payloads.  Keeping the error
    independent from ``ToolExecutor`` also prevents an import cycle when the
    runtime later starts delegating calls to a policy.
    """

    def __init__(
        self,
        code: str,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.public_message = message
        self.details = None if details is None else deepcopy(dict(details))
        super().__init__(message)


# A compatibility-friendly short alias for callers that prefer the generic
# spelling while retaining the descriptive public class above.
PolicyError = AssessmentPolicyError


class AssessmentPolicy(Protocol):
    """Minimal contract implemented by every assessment workflow policy."""

    name: str
    version: str

    def tool_definitions(self) -> tuple[dict[str, Any], ...]:
        """Return provider-neutral strict function-tool definitions."""

    def validate_tool_call(self, state: RunState, call: "ToolCall") -> None:
        """Reject a call that is illegal for the current policy/state."""

    def on_tool_committed(
        self,
        before: RunState,
        after: RunState,
        call: "ToolCall",
        result: Mapping[str, Any],
    ) -> None:
        """Apply policy-owned semantic state after a committed tool call."""

    def semantic_config(self) -> Mapping[str, Any]:
        """Return canonical semantic settings included in checkpoint identity."""

    def state_summary(self, state: RunState) -> Mapping[str, Any]:
        """Return policy-owned fields for the Agent-visible state summary."""


_FORBIDDEN_SCORING_KEYS = frozenset(
    {
        "score",
        "score_delta",
        "score_threshold",
        "score_threshold_reached",
        "candidate_scores",
        "score_summary",
        "leader_score",
        "runner_up_score",
        "convergence",
        "converged",
        "convergence_min_score",
        "convergence_min_margin",
        "threshold",
    }
)


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensive boundary
        raise SchemaError("policy semantic config must be JSON-compatible") from exc


def _digest(prefix: str, value: Any) -> str:
    return f"{prefix}_{hashlib.sha256(_canonical_json(value).encode('utf-8')).hexdigest()[:24]}"


def _iter_forbidden_scoring(value: Any, path: str = "arguments") -> tuple[str, ...]:
    """Find scoring keys/stop reasons in an arbitrary JSON-like payload."""

    found: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = str(key).strip().lower()
            if normalized in _FORBIDDEN_SCORING_KEYS:
                found.append(f"{path}.{key}")
            found.extend(_iter_forbidden_scoring(child, f"{path}.{key}"))
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            found.extend(_iter_forbidden_scoring(child, f"{path}[{index}]"))
    elif isinstance(value, str) and value.strip().lower() == "score_threshold_reached":
        found.append(path)
    return tuple(found)


def _call_parts(call: Any) -> tuple[str, Mapping[str, Any]]:
    name = getattr(call, "name", None)
    arguments = getattr(call, "arguments", None)
    if name is None and isinstance(call, Mapping):
        name = call.get("name", call.get("tool_name"))
        arguments = call.get("arguments", call.get("input", {}))
    if not isinstance(name, str) or not name.strip():
        raise AssessmentPolicyError("invalid_call", "tool call name is required")
    if not isinstance(arguments, Mapping):
        raise AssessmentPolicyError("invalid_call", "tool call arguments must be an object")
    return name.strip(), arguments


def _state_value(state: Any, name: str, default: Any = None) -> Any:
    if isinstance(state, Mapping):
        return state.get(name, default)
    return getattr(state, name, default)


def _current_batch(state: Any) -> AnalysisBatchState | None:
    batch = _state_value(state, "current_batch")
    if batch is None:
        return None
    if isinstance(batch, AnalysisBatchState):
        return batch
    if isinstance(batch, Mapping):
        try:
            return AnalysisBatchState.from_dict(batch)
        except (SchemaError, ValidationError, TypeError) as exc:
            raise AssessmentPolicyError("invalid_batch_state", "current batch state is invalid") from exc
    raise AssessmentPolicyError("invalid_batch_state", "current batch state is invalid")


def _set_current_batch(state: RunState, batch: AnalysisBatchState | None) -> None:
    """Set the durable batch and keep legacy compatibility flags synchronized."""

    state.current_batch = batch
    if batch is None:
        state.current_batch_answer_ids = []
        state.current_batch_observed = False
        state.current_batch_analyzed = False
    else:
        state.current_batch_answer_ids = list(batch.answer_ids)
        state.current_batch_observed = batch.is_observed
        state.current_batch_analyzed = batch.is_analyzed


def _append_unique(values: list[str], additions: Sequence[str]) -> None:
    for value in additions:
        if value not in values:
            values.append(value)


@dataclass(frozen=True, slots=True)
class BaseFullReplayPolicy:
    """Policy that always replays all 24 frozen questions.

    This class intentionally has no score fields and no convergence threshold.
    A future threshold policy can implement those semantics behind the same
    ``AssessmentPolicy`` contract without changing runtime state machinery.
    """

    initial_batch_size: int = 3
    max_batch_size: int = 3
    question_budget: int = 24
    name: str = "base_full_replay"
    version: str = "1"
    # Used by the runtime to distinguish the no-scoring baseline from
    # scoring policies that intentionally subclass it for batch semantics.
    scoring_enabled: ClassVar[bool] = False

    def __post_init__(self) -> None:
        for field_name in ("initial_batch_size", "max_batch_size", "question_budget"):
            value = getattr(self, field_name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"{field_name} must be a positive integer")
        if self.question_budget != len(QUESTION_IDS):
            raise ValueError("BaseFullReplayPolicy uses the frozen 24-question budget")
        if self.max_batch_size < self.initial_batch_size:
            raise ValueError("max_batch_size must be at least initial_batch_size")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("policy name must not be empty")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("policy version must not be empty")

    def tool_definitions(self) -> tuple[dict[str, Any], ...]:
        """Return the frozen non-scoring tool protocol.

        ``tools.tool_definitions`` remains the compatibility source for the
        wire shape in this contract slice, while the policy explicitly selects
        its no-scoring protocol variant and verifies that no scoring semantic
        can leak into the returned schema.  The import is lazy so a future
        executor can import this module without a circular dependency.
        """

        from .tools import tool_definitions

        definitions = tuple(deepcopy(item) for item in tool_definitions(protocol_version="a1-tools.v0.2"))
        forbidden = _iter_forbidden_scoring(definitions, path="tools")
        if forbidden:
            raise RuntimeError("full-replay tool schema contains scoring fields")
        return definitions

    @property
    def tool_schema_digest(self) -> str:
        return _digest("tools", self.tool_definitions())

    def semantic_config(self) -> Mapping[str, Any]:
        """Return the semantic settings that must identify a checkpoint."""

        return {
            "policy": self.name,
            "policy_version": self.version,
            "question_budget": self.question_budget,
            "initial_batch_size": self.initial_batch_size,
            "max_batch_size": self.max_batch_size,
            "tool_schema_digest": self.tool_schema_digest,
        }

    def state_summary(self, state: RunState) -> Mapping[str, Any]:
        """Expose FullReplay progress without score/convergence semantics."""

        current = _current_batch(state)
        return {
            "current_batch": (
                None
                if current is None
                else {
                    **current.to_dict(),
                    "pending_answer_ids": list(current.pending_answer_ids),
                }
            ),
            "analysis_required": bool(current is not None and not current.is_analyzed),
        }

    @property
    def semantic_config_digest(self) -> str:
        return _digest("policy", self.semantic_config())

    # Names used by checkpoint callers that prefer an explicit method.
    checkpoint_semantics = semantic_config
    config_digest = semantic_config_digest

    def validate_tool_call(self, state: RunState, call: "ToolCall") -> None:
        name, arguments = _call_parts(call)
        if name not in {
            "inspect_state",
            "list_remaining_questions",
            "get_answer_refs",
            "ask_questions",
            "record_observations",
            "record_information_observations",
            "revise_candidates",
            "set_current_ranking",
            "record_open_discriminations",
            "propose_stop",
            "finalize_assessment",
        }:
            raise AssessmentPolicyError("unknown_tool", "tool is not available in full-replay policy")
        forbidden = _iter_forbidden_scoring(arguments)
        if forbidden:
            raise AssessmentPolicyError(
                "scoring_argument_forbidden",
                "scoring arguments are not available in full-replay policy",
            )
        if name == "ask_questions":
            self.validate_before_followup(state, arguments.get("question_ids"))
        elif name == "record_information_observations":
            # Shadow observations are allowed only for already-visible
            # answers and never count as a batch analysis action.
            if _state_value(state, "phase") not in {"analyzing", "pending_analysis"}:
                raise AssessmentPolicyError("observation_not_allowed", "there is no visible answer to observe")
        elif name == "finalize_assessment":
            self.validate_before_finalize(state, arguments)

    def validate_before_ask(
        self,
        state: RunState,
        question_ids: Sequence[str] | None = None,
    ) -> None:
        """Validate the question boundary before an ``ask_questions`` call."""

        self.validate_before_followup(state, question_ids)

    def validate_before_followup(
        self,
        state: RunState,
        question_ids: Sequence[str] | None = None,
    ) -> None:
        pending_questions = tuple(_state_value(state, "pending_question_ids", ()))
        if pending_questions or _state_value(state, "phase") == "awaiting_answers":
            raise AssessmentPolicyError("answers_pending", "cannot ask while answers are pending")

        current = _current_batch(state)
        answered = set(_state_value(state, "answered_question_ids", ()))
        asked = set(_state_value(state, "asked_question_ids", ()))
        if current is not None and not current.is_analyzed:
            raise AssessmentPolicyError(
                "analysis_required_before_next_questions",
                "analyze the current question batch before asking another batch",
            )
        if current is None and (answered or asked):
            # A state with answered questions but no durable batch cannot safely
            # prove that the latest answers were analyzed.
            raise AssessmentPolicyError(
                "analysis_required_before_next_questions",
                "the latest question batch has no durable analysis checkpoint",
            )

        if question_ids is None:
            return
        if isinstance(question_ids, (str, bytes)):
            raise AssessmentPolicyError("invalid_arguments", "question_ids must be a list")
        try:
            normalized = tuple(normalize_question_id(value) for value in question_ids)
        except (SchemaError, ValidationError, TypeError) as exc:
            raise AssessmentPolicyError("invalid_question", "question_ids are invalid") from exc
        if not normalized:
            raise AssessmentPolicyError("invalid_arguments", "question_ids must not be empty")
        if len(normalized) != len(set(normalized)):
            raise AssessmentPolicyError("duplicate_question", "question_ids contains duplicates")
        remaining = set(QUESTION_IDS) - asked - answered - set(pending_questions)
        if not set(normalized) <= remaining:
            raise AssessmentPolicyError("question_not_available", "question is missing or already used")
        limit = self.initial_batch_size if not asked and not answered else self.max_batch_size
        if len(normalized) > limit:
            raise AssessmentPolicyError("batch_too_large", "question batch exceeds the policy limit")

    def validate_before_finalize(
        self,
        state: RunState,
        arguments: Mapping[str, Any] | None = None,
    ) -> None:
        pending_questions = tuple(_state_value(state, "pending_question_ids", ()))
        if pending_questions or _state_value(state, "phase") == "awaiting_answers":
            raise AssessmentPolicyError("answers_pending", "cannot finalize while answers are pending")
        answered = set(_state_value(state, "answered_question_ids", ()))
        if answered != set(QUESTION_IDS):
            raise AssessmentPolicyError(
                "incomplete_run",
                "full-replay finalization requires all 24 questions",
            )
        current = _current_batch(state)
        if current is None or not current.is_analyzed:
            raise AssessmentPolicyError(
                "analysis_required_before_finalize",
                "the final question batch must be fully analyzed before finalization",
            )
        if arguments is None:
            return
        raw_order = arguments.get("candidate_order", arguments.get("ranking"))
        try:
            validate_candidate_ranking(raw_order, require_complete=True)
        except (SchemaError, ValidationError, TypeError) as exc:
            raise AssessmentPolicyError(
                "incomplete_ranking",
                "finalization requires a complete explicit ranking",
            ) from exc
        reason = arguments.get("stop_reason")
        if reason not in {None, "all_24_completed", "insufficient_information"}:
            raise AssessmentPolicyError("invalid_stop_reason", "stop_reason is invalid for full replay")

    def on_tool_committed(
        self,
        before: RunState,
        after: RunState,
        call: "ToolCall",
        result: Mapping[str, Any],
    ) -> None:
        """Update durable batch analysis state after a successful tool call.

        This hook is intentionally side-effect free beyond the supplied
        ``after`` state: it never writes a checkpoint or calls an answer/model
        provider.  The runtime remains responsible for committing the updated
        state atomically.
        """

        name, arguments = _call_parts(call)
        if name == "ask_questions":
            question_ids = tuple(
                normalize_question_id(value)
                for value in result.get("question_ids", arguments.get("question_ids", ()))
            )
            raw_answer_ids = result.get("answer_ids", arguments.get("answer_ids", ()))
            answer_ids = tuple(str(value) for value in raw_answer_ids)
            status = "pending_analysis" if answer_ids else "pending_answers"
            previous = _current_batch(after)
            if previous is not None and previous.is_analyzed:
                history = getattr(after, "batch_history", None)
                if isinstance(history, list) and all(item.batch_id != previous.batch_id for item in history):
                    history.append(previous.clone())
            sequence = len(getattr(after, "tool_call_log", ())) + 1
            batch_id = _digest("batch", {
                "run_id": after.run_id,
                "question_ids": list(question_ids),
                "tool_call_id": getattr(call, "call_id", ""),
            })
            if previous is not None and previous.batch_id == batch_id:
                sequence = previous.created_sequence
            batch = AnalysisBatchState(
                batch_id=batch_id,
                question_ids=question_ids,
                answer_ids=answer_ids,
                status=status,
                created_sequence=sequence,
            )
            _set_current_batch(after, batch)
            return

        current = _current_batch(after)
        if current is None:
            return
        if name == "record_observations":
            observations = arguments.get("observations", arguments.get("items", ()))
            observed = [item.get("answer_id") for item in observations if isinstance(item, Mapping)]
            current.observed_answer_ids.extend(
                answer_id
                for answer_id in observed
                if isinstance(answer_id, str)
                and answer_id in current.answer_ids
                and answer_id not in current.observed_answer_ids
            )
        elif name in {"revise_candidates", "set_current_ranking", "record_open_discriminations"}:
            # The analysis checkpoint must occur after observation coverage;
            # an earlier ranking/action cannot be reused to unlock a batch.
            if not current.is_observed:
                return
            if name == "revise_candidates" and not result.get("changed_candidate_types"):
                return
            if name == "record_open_discriminations" and not result.get("count"):
                return
            call_id = getattr(call, "call_id", None)
            if isinstance(call_id, str) and call_id and call_id not in current.analysis_action_call_ids:
                current.analysis_action_call_ids.append(call_id)
        elif name == "propose_stop" and isinstance(result, dict):
            # FullReplay records the counterfactual judgment but never grants
            # early completion.  A future threshold policy owns a different
            # continued/finalize decision behind the same runtime hook.
            result["continued"] = True
        if current.is_observed and current.analysis_action_call_ids and not current.is_analyzed:
            current.status = "analyzed"
            current.analyzed_sequence = len(getattr(after, "tool_call_log", ())) + 1
        _set_current_batch(after, current)


@dataclass(frozen=True, slots=True)
class _ScoringPolicyBase(BaseFullReplayPolicy):
    """Shared policy plumbing for the two scoring stop modes."""

    scoring_enabled: ClassVar[bool] = True
    scoring_config: "EvidenceScoringConfig" = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        # Base validates question/batch identity and names.  The concrete
        # scoring config is validated by EvidenceScoringConfig itself; the
        # None fallback is only for defensive construction by old callers.
        BaseFullReplayPolicy.__post_init__(self)
        from .scoring import EvidenceScoringConfig

        config = self.scoring_config or EvidenceScoringConfig()
        if not isinstance(config, EvidenceScoringConfig):
            raise ValueError("scoring_config must be an EvidenceScoringConfig")
        object.__setattr__(self, "scoring_config", config)

    @property
    def scoring_rules(self):
        from .scoring import EvidenceScoringRules

        return EvidenceScoringRules(self.scoring_config)

    def tool_definitions(self) -> tuple[dict[str, Any], ...]:
        from .tools import tool_definitions

        definitions = tuple(
            deepcopy(item)
            for item in tool_definitions(protocol_version=SCORING_TOOL_PROTOCOL_VERSION)
        )
        return definitions

    def semantic_config(self) -> Mapping[str, Any]:
        base = dict(BaseFullReplayPolicy.semantic_config(self))
        base.update(
            {
                "policy": self.name,
                "policy_version": self.version,
                "protocol_version": SCORING_TOOL_PROTOCOL_VERSION,
                "scoring_enabled": True,
                "scoring_config": self.scoring_config.to_dict(),
                "stop_mode": getattr(self, "stop_mode", "scored_full_replay"),
            }
        )
        return base

    def _validate_scoring_tool_call(self, state: RunState, call: "ToolCall") -> None:
        name, arguments = _call_parts(call)
        if name not in {
            "inspect_state",
            "list_remaining_questions",
            "get_answer_refs",
            "ask_questions",
            "record_observations",
            "revise_candidates",
            "set_current_ranking",
            "record_open_discriminations",
            "propose_stop",
            "finalize_assessment",
        }:
            raise AssessmentPolicyError("unknown_tool", "tool is not available in scoring policy")
        if name == "ask_questions":
            self.validate_before_followup(state, arguments.get("question_ids"))
        elif name == "finalize_assessment":
            self.validate_before_finalize(state, arguments)

    def validate_tool_call(self, state: RunState, call: "ToolCall") -> None:
        self._validate_scoring_tool_call(state, call)

    def validate_before_finalize(
        self,
        state: RunState,
        arguments: Mapping[str, Any] | None = None,
    ) -> None:
        # ScoredFullReplay uses the same all-24 finalization gate as Base.
        BaseFullReplayPolicy.validate_before_finalize(self, state, arguments)
        if arguments is not None and arguments.get("stop_reason") == "score_threshold_reached":
            raise AssessmentPolicyError(
                "invalid_stop_reason",
                "full replay records threshold convergence but does not stop early",
            )

    def on_tool_committed(
        self,
        before: RunState,
        after: RunState,
        call: "ToolCall",
        result: Mapping[str, Any],
    ) -> None:
        BaseFullReplayPolicy.on_tool_committed(self, before, after, call, result)
        before_batch = _current_batch(before)
        current = _current_batch(after)
        if current is not None and current.is_analyzed:
            newly_analyzed = (
                before_batch is None
                or before_batch.batch_id != current.batch_id
                or not before_batch.is_analyzed
            )
            analysis_action = call.name in {
                "revise_candidates",
                "set_current_ranking",
                "record_open_discriminations",
            }
            if newly_analyzed:
                snapshot = self.scoring_rules.record_convergence(
                    after,
                    batch_id=current.batch_id,
                    answered_question_count=len(after.answered_question_ids),
                )
            elif analysis_action:
                snapshot = self.scoring_rules.refresh_convergence(
                    after,
                    batch_id=current.batch_id,
                    answered_question_count=len(after.answered_question_ids),
                )
            else:
                snapshot = None
            if snapshot is not None:
                self._after_convergence(after, snapshot)

    def _after_convergence(self, state: RunState, snapshot: Mapping[str, Any]) -> None:
        """Hook for stop-mode-specific phase transitions."""

    def state_summary(self, state: RunState) -> Mapping[str, Any]:
        base = dict(BaseFullReplayPolicy.state_summary(self, state))
        base.update(self.scoring_rules.latest_summary(state))
        base["stop_mode"] = getattr(self, "stop_mode", "scored_full_replay")
        base["scoring_enabled"] = True
        return base


@dataclass(frozen=True, slots=True)
class ScoredFullReplayPolicy(_ScoringPolicyBase):
    """Apply coarse evidence scores while always replaying all 24 questions."""

    name: str = "scored_full_replay"
    version: str = "1"
    stop_mode: str = "full_replay"


@dataclass(frozen=True, slots=True)
class ThresholdStopPolicy(_ScoringPolicyBase):
    """Stop asking once workflow-derived score convergence is valid."""

    name: str = "threshold_stop"
    version: str = "1"
    stop_mode: str = "threshold_stop"

    def _latest_convergence(self, state: RunState) -> Mapping[str, Any] | None:
        if not state.convergence_history:
            return None
        return state.convergence_history[-1]

    def _latch_threshold(self, state: RunState) -> bool:
        """Return whether questioning has durably stopped for this run.

        ``threshold_stop_latched`` is intentionally one-way.  A later score
        or ranking correction may make finalization invalid, but it must not
        reopen the question boundary.
        """

        latched = bool(getattr(state, "threshold_stop_latched", False))
        latest = self._latest_convergence(state)
        if latest is not None and latest.get("threshold_reached") is True:
            latched = True
            state.threshold_stop_latched = True
        if latched:
            # ``completed`` is the only terminal phase that may follow the
            # finalizing phase.  Validation methods repair any accidental
            # phase mutation before checking the next tool call.
            if state.phase != "completed":
                state.phase = "finalizing"
        return latched

    def _threshold_reached(self, state: RunState) -> bool:
        return self._latch_threshold(state)

    def validate_before_followup(
        self,
        state: RunState,
        question_ids: Sequence[str] | None = None,
    ) -> None:
        if self._threshold_reached(state):
            raise AssessmentPolicyError(
                "questions_stopped_after_convergence",
                "questioning stopped after the score threshold was reached",
            )
        BaseFullReplayPolicy.validate_before_followup(self, state, question_ids)

    def validate_before_finalize(
        self,
        state: RunState,
        arguments: Mapping[str, Any] | None = None,
    ) -> None:
        latched = self._threshold_reached(state)
        latest = self._latest_convergence(state)
        if latched:
            if latest is None or latest.get("threshold_reached") is not True:
                raise AssessmentPolicyError(
                    "convergence_not_valid",
                    "the current convergence is no longer valid for finalization",
                )
            pending_questions = tuple(_state_value(state, "pending_question_ids", ()))
            if pending_questions or _state_value(state, "phase") == "awaiting_answers":
                raise AssessmentPolicyError("answers_pending", "cannot finalize while answers are pending")
            current = _current_batch(state)
            if current is None or not current.is_analyzed:
                raise AssessmentPolicyError(
                    "analysis_required_before_finalize",
                    "the converged question batch must be fully analyzed before finalization",
                )
            if latest.get("batch_id") != current.batch_id:
                raise AssessmentPolicyError(
                    "convergence_not_current",
                    "finalization requires convergence for the current question batch",
                )
            raw_order = None if arguments is None else arguments.get("candidate_order", arguments.get("ranking"))
            try:
                ranking = validate_candidate_ranking(raw_order, require_complete=True)
            except (SchemaError, ValidationError, TypeError) as exc:
                raise AssessmentPolicyError(
                    "incomplete_ranking",
                    "finalization requires a complete explicit ranking",
                ) from exc
            leader = latest.get("leader_type")
            if not leader or ranking[0] != leader:
                raise AssessmentPolicyError(
                    "ranking_leader_mismatch",
                    "final ranking Top-1 must match the active score leader",
                )
            if arguments is None or arguments.get("stop_reason") != "score_threshold_reached":
                raise AssessmentPolicyError(
                    "invalid_stop_reason",
                    "converged threshold-stop runs require score_threshold_reached",
                )
            return
        # Before convergence, threshold stop falls back to the complete
        # replay gate when the question budget is exhausted.
        BaseFullReplayPolicy.validate_before_finalize(self, state, arguments)

    def _after_convergence(self, state: RunState, snapshot: Mapping[str, Any]) -> None:
        if snapshot.get("threshold_reached") is True:
            state.threshold_stop_latched = True
        if getattr(state, "threshold_stop_latched", False):
            state.phase = "finalizing"

    def on_tool_committed(
        self,
        before: RunState,
        after: RunState,
        call: "ToolCall",
        result: Mapping[str, Any],
    ) -> None:
        # Explicit base dispatch is required for ``@dataclass(slots=True)``
        # subclasses, whose generated class cell makes zero-argument
        # ``super()`` unreliable on supported Python versions.
        _ScoringPolicyBase.on_tool_committed(self, before, after, call, result)
        if getattr(after, "threshold_stop_latched", False) and after.phase != "completed":
            after.phase = "finalizing"


@dataclass(frozen=True, slots=True)
class _SingleTurnScoringPolicyBase(_ScoringPolicyBase):
    """Shared policy semantics for one-question/one-decision runs.

    The legacy scoring policies above intentionally retain their batch tool
    surface.  This class owns a new protocol identity and never delegates a
    single decision to the legacy ``record_observations``/``revise`` tools.
    """

    initial_batch_size: int = 1
    max_batch_size: int = 1
    single_turn: ClassVar[bool] = True
    max_decision_repairs: int = 4
    shadow_observation_mode: bool = False

    def __post_init__(self) -> None:
        _ScoringPolicyBase.__post_init__(self)
        if (
            not isinstance(self.max_decision_repairs, int)
            or isinstance(self.max_decision_repairs, bool)
            or self.max_decision_repairs < 0
        ):
            raise ValueError("max_decision_repairs must be a non-negative integer")
        if not isinstance(self.shadow_observation_mode, bool):
            raise ValueError("shadow_observation_mode must be boolean")

    def tool_definitions(self) -> tuple[dict[str, Any], ...]:
        from .tools import single_turn_tool_definitions

        return tuple(deepcopy(item) for item in single_turn_tool_definitions())

    def tool_definitions_for_state(self, state: RunState) -> tuple[dict[str, Any], ...]:
        definitions = self.tool_definitions()
        by_name = {definition.get("name"): definition for definition in definitions}
        phase = _state_value(state, "phase")
        if phase == "selecting_seed":
            names = ("select_question",)
        elif phase == "analyzing":
            names = (("record_information_observations", "submit_turn_decision")
                     if self.shadow_observation_mode else ("submit_turn_decision",))
        elif phase == "finalizing":
            names = ("finalize_assessment",)
        else:
            names = ()
        return tuple(deepcopy(by_name[name]) for name in names)

    def semantic_config(self) -> Mapping[str, Any]:
        # The scoring value object predates the single-turn protocol and keeps
        # ``min_stable_batches`` for legacy checkpoint compatibility.  Do not
        # carry that batch vocabulary into the new protocol identity.
        base = dict(self.scoring_config.to_dict())
        base["min_stable_turns"] = base.pop("min_stable_batches")
        metadata = load_theory_metadata()
        return {
            "policy": self.name,
            "policy_version": self.version,
            "protocol_version": SINGLE_TURN_TOOL_PROTOCOL_VERSION,
            "scoring_enabled": True,
            "scoring_config": base,
            "stop_mode": getattr(self, "stop_mode", "full_replay"),
            "question_budget": self.question_budget,
            "initial_batch_size": 1,
            "max_batch_size": 1,
            "max_decision_repairs": self.max_decision_repairs,
            "shadow_observation_mode": self.shadow_observation_mode,
            "turn_mode": "one_question_one_answer_one_decision",
            "score_owner": "runtime",
            "system_scoring": {
                "weak": 1,
                "moderate": 1,
                "strong": 2,
                "mixed_direction": 0,
                "aggregation": "maximum_strength_per_candidate_answer",
            },
            "tool_schema_digest": _digest("tools", self.tool_definitions()),
            "theory_metadata_version": metadata.version,
            "theory_metadata_digest": metadata.digest,
            "quadra_rules_version": QuadraRules().version,
            "quadra_rules_digest": QuadraRules().digest,
            "quadra_gate": "provisional_type_convergence_then_language_verification",
            "quadra_question_source": "frozen_bank_only",
            "information_theory_rules_version": InformationTheoryRules().version,
            "information_theory_rules_digest": InformationTheoryRules().digest,
            "information_theory": "inline_observations_only_no_dimension_inference",
        }

    def _turn(self, state: Any) -> AssessmentTurnState | None:
        turn = _state_value(state, "current_turn")
        if turn is None:
            return None
        if isinstance(turn, AssessmentTurnState):
            return turn
        if isinstance(turn, Mapping):
            try:
                return AssessmentTurnState.from_dict(turn)
            except (SchemaError, ValidationError, TypeError) as exc:
                raise AssessmentPolicyError("invalid_turn_state", "current assessment turn is invalid") from exc
        raise AssessmentPolicyError("invalid_turn_state", "current assessment turn is invalid")

    def _remaining_question_ids(self, state: Any) -> tuple[str, ...]:
        asked = set(_state_value(state, "asked_question_ids", ()))
        answered = set(_state_value(state, "answered_question_ids", ()))
        pending = set(_state_value(state, "pending_question_ids", ()))
        return tuple(question_id for question_id in QUESTION_IDS if question_id not in asked | answered | pending)

    def _validate_intent(self, arguments: Mapping[str, Any], field_name: str) -> None:
        raw = arguments.get(field_name)
        if not isinstance(raw, Mapping):
            raise AssessmentPolicyError("missing_intent", f"{field_name} is required", {"field": field_name})
        target = raw.get("target", raw.get("observation_target"))
        reason = raw.get("reason", raw.get("why"))
        if not isinstance(target, str) or not target.strip() or not isinstance(reason, str) or not reason.strip():
            raise AssessmentPolicyError("invalid_intent", f"{field_name} is invalid", {"field": field_name})

    def validate_tool_call(self, state: RunState, call: "ToolCall") -> None:
        name, arguments = _call_parts(call)
        phase = _state_value(state, "phase")
        if name == "select_question":
            if phase != "selecting_seed" or self._turn(state) is not None:
                raise AssessmentPolicyError(
                    "question_selection_not_allowed",
                    "only the initial question may be selected",
                    {"field": "question_id"},
                )
            raw_id = arguments.get("question_id")
            try:
                question_id = normalize_question_id(raw_id)
            except (SchemaError, ValidationError, TypeError) as exc:
                raise AssessmentPolicyError(
                    "invalid_question",
                    "question_id is invalid",
                    {"field": "question_id"},
                ) from exc
            if question_id not in self._remaining_question_ids(state):
                raise AssessmentPolicyError(
                    "question_not_available",
                    "question is missing or already used",
                    {
                        "field": "question_id",
                        "allowed_question_ids": list(self._remaining_question_ids(state)),
                    },
                )
            self._validate_intent(arguments, "discrimination_intent")
            return
        if name == "submit_turn_decision":
            turn = self._turn(state)
            if turn is None or turn.status != "pending_decision":
                raise AssessmentPolicyError("decision_not_allowed", "no answered turn is awaiting a decision")
            if turn.decision_attempts >= self.max_decision_repairs + 1:
                raise AssessmentPolicyError(
                    "decision_repair_exhausted",
                    "decision repair attempts are exhausted for this answer",
                )
            if phase != "analyzing":
                raise AssessmentPolicyError("decision_not_allowed", "no answered turn is awaiting a decision")
            # The new protocol binds every observation to the current answer;
            # model-authored IDs would make it possible to cite a future or
            # unrelated answer and are therefore rejected explicitly.
            if _iter_forbidden_turn_ids(arguments):
                raise AssessmentPolicyError(
                    "answer_id_forbidden",
                    "submit_turn_decision must not include answer or evidence IDs",
                )
            if "candidate_changes" in arguments:
                raise AssessmentPolicyError(
                    "model_candidate_updates_forbidden",
                    "candidate updates are computed from observation scopes by the runtime",
                )
            if _iter_forbidden_scoring(arguments):
                raise AssessmentPolicyError(
                    "model_scoring_forbidden",
                    "submit_turn_decision scores are computed by the runtime",
                )
            return
        if name == "record_information_observations":
            turn = self._turn(state)
            if phase != "analyzing" or turn is None or turn.status != "pending_decision" or turn.answer_id is None:
                raise AssessmentPolicyError("observation_not_allowed", "there is no visible answer to observe")
            return
        if name == "finalize_assessment":
            if phase != "finalizing":
                raise AssessmentPolicyError("finalization_not_allowed", "the run is not ready for finalization")
            self._validate_finalize(state, arguments)
            return
        raise AssessmentPolicyError("unknown_tool", "tool is not available in the single-turn policy")

    def _validate_finalize(self, state: Any, arguments: Mapping[str, Any]) -> None:
        try:
            ranking = validate_candidate_ranking(
                arguments.get("candidate_order", arguments.get("ranking")),
                require_complete=True,
            )
        except (SchemaError, ValidationError, TypeError) as exc:
            raise AssessmentPolicyError(
                "incomplete_ranking",
                "finalization requires a complete explicit ranking",
                {"field": "candidate_order"},
            ) from exc
        latched = bool(_state_value(state, "threshold_stop_latched", False))
        reason = arguments.get("stop_reason")
        if latched:
            if reason != "score_threshold_reached":
                raise AssessmentPolicyError(
                    "invalid_stop_reason",
                    "threshold-stop finalization requires score_threshold_reached",
                    {"field": "stop_reason", "allowed": ["score_threshold_reached"]},
                )
            history = _state_value(state, "convergence_history", ())
            latest = history[-1] if history else None
            leader = latest.get("leader_type") if isinstance(latest, Mapping) else getattr(latest, "leader_type", None)
            if not leader or ranking[0] != leader:
                raise AssessmentPolicyError(
                    "ranking_leader_mismatch",
                    "final Top-1 must match the score leader",
                    {"field": "candidate_order[0]", "required": leader},
                )
            return
        if set(_state_value(state, "answered_question_ids", ())) != set(QUESTION_IDS):
            raise AssessmentPolicyError("incomplete_run", "full replay requires all 24 questions")
        quadra_signals = _state_value(state, "quadra_signal_ledger", {})
        quadra_assessment = _state_value(state, "quadra_assessment")
        if quadra_signals and (
            not isinstance(quadra_assessment, Mapping)
            or not quadra_assessment.get("gate_eligible", False)
        ) and reason == "all_24_completed":
            raise AssessmentPolicyError(
                "quadra_verification_incomplete",
                "24Q completed with unresolved Quadra verification; finalize as uncertain",
                {"field": "stop_reason", "allowed": ["insufficient_information"]},
            )
        if reason not in {None, "all_24_completed", "insufficient_information"}:
            raise AssessmentPolicyError("invalid_stop_reason", "stop_reason is invalid for full replay")

    def _decision_snapshot(self, state: RunState, turn: AssessmentTurnState) -> Mapping[str, Any]:
        # EvidenceScoringRules keeps the historical ``batch_id`` field for
        # old checkpoints; in this protocol it is the durable turn ID.
        before_count = len(getattr(state, "convergence_history", ()))
        snapshot = self.scoring_rules.record_convergence(
            state,
            batch_id=turn.turn_id,
            answered_question_count=len(state.answered_question_ids),
        )
        # ``record_convergence`` is idempotent by identity.  A turn is always
        # scored once, so this assertion catches accidental duplicate use in
        # a custom executor without changing state.
        if len(state.convergence_history) < before_count:
            raise AssessmentPolicyError("invalid_convergence_state", "convergence history moved backwards")
        return snapshot

    def on_tool_committed(
        self,
        before: RunState,
        after: RunState,
        call: "ToolCall",
        result: Mapping[str, Any],
    ) -> None:
        name, _arguments = _call_parts(call)
        if name != "submit_turn_decision":
            return
        turn = self._turn(after)
        if turn is None or turn.status != "pending_decision":
            raise AssessmentPolicyError("invalid_turn_state", "decision commit requires a pending current turn")
        snapshot = self._decision_snapshot(after, turn)
        turn.decision_attempts += 1
        turn.status = "decided"
        turn.decided_sequence = len(after.tool_call_log) + 1
        next_value = result.get("next_question")
        next_question_id = None
        if isinstance(next_value, Mapping):
            next_question_id = next_value.get("question_id")
            try:
                next_question_id = normalize_question_id(next_question_id)
            except (SchemaError, ValidationError, TypeError) as exc:
                raise AssessmentPolicyError(
                    "invalid_next_question",
                    "next_question.question_id is invalid",
                    {"field": "next_question.question_id"},
                ) from exc
        remaining = self._remaining_question_ids(after)
        threshold_reached = bool(snapshot.get("threshold_reached") is True)
        quadra_assessment = getattr(after, "quadra_assessment", None)
        quadra_gate_passed = (
            isinstance(quadra_assessment, Mapping)
            and bool(quadra_assessment.get("gate_eligible", False))
        )
        if (
            getattr(self, "stop_mode", "full_replay") == "threshold_stop"
            and threshold_reached
            and quadra_gate_passed
        ):
            after.threshold_stop_latched = True
            after.final_convergence_turn_id = turn.turn_id
        if after.threshold_stop_latched:
            # The current decision is complete; the proposal is deliberately
            # ignored after the first accepted threshold snapshot.
            after.turn_history.append(turn.clone())
            after.current_turn = None
            after.pending_question_ids.clear()
            after.phase = "finalizing"
            return
        if not remaining:
            if next_question_id is not None:
                raise AssessmentPolicyError("question_not_available", "no questions remain for the next turn")
            after.turn_history.append(turn.clone())
            after.current_turn = None
            after.phase = "finalizing"
            return
        if next_question_id is None:
            raise AssessmentPolicyError(
                "next_question_required",
                "an uncompleted turn must propose exactly one next question",
            )
        if next_question_id not in remaining:
                raise AssessmentPolicyError(
                    "question_not_available",
                    "next question is missing or already used",
                    {
                        "field": "next_question.question_id",
                        "allowed_question_ids": list(remaining),
                    },
                )
        # Reserve the proposed question before the answer source is touched.
        # ToolExecutor then resolves one replay answer or leaves the turn in
        # awaiting_answer for a live respondent.
        after.turn_history.append(turn.clone())
        after.asked_question_ids.append(next_question_id)
        after.current_turn = AssessmentTurnState(
            turn_id=_digest(
                "turn",
                {"run_id": after.run_id, "question_id": next_question_id, "after_turn": turn.turn_id},
            ),
            question_id=next_question_id,
            status="awaiting_answer",
            created_sequence=len(after.tool_call_log) + 1,
        )
        after.pending_question_ids[:] = [next_question_id]
        after.phase = "awaiting_answers"

    def state_summary(self, state: RunState) -> Mapping[str, Any]:
        latest = self.scoring_rules.latest_summary(state)
        score_summary = dict(latest.get("score_summary", {}))
        if "stable_leader_batches" in score_summary:
            score_summary["stable_leader_turns"] = score_summary.pop("stable_leader_batches")
        latest["score_summary"] = score_summary
        judgment_history = list(getattr(state, "information_judgment_history", ()))
        turn = self._turn(state)
        return {
            "phase": state.phase,
            "stop_mode": getattr(self, "stop_mode", "full_replay"),
            "scoring_enabled": True,
            "current_turn": None if turn is None else turn.to_dict(),
            "answered_question_count": len(state.answered_question_ids),
            "quadra_assessment": deepcopy(getattr(state, "quadra_assessment", None)),
            "quadra_conflict_count": len(getattr(state, "quadra_conflict_history", ())),
            "information_assessment": deepcopy(getattr(state, "information_assessment", None)),
            "information_answer_streak": getattr(state, "information_answer_streak", 0),
            "information_judgment_history": deepcopy(judgment_history[-4:]),
            "information_theory": InformationTheoryRules().model_reference(),
            **latest,
        }


def _iter_forbidden_turn_ids(value: Any, path: str = "arguments") -> tuple[str, ...]:
    """Find model-authored answer/evidence IDs in a single-turn decision."""

    found: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = str(key).strip().lower()
            if normalized in {"answer_id", "answer_ids", "evidence_id", "evidence_ids", "support_evidence_ids", "counter_evidence_ids"}:
                found.append(f"{path}.{key}")
            found.extend(_iter_forbidden_turn_ids(child, f"{path}.{key}"))
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            found.extend(_iter_forbidden_turn_ids(child, f"{path}[{index}]"))
    return tuple(found)


@dataclass(frozen=True, slots=True)
class SingleTurnScoredFullReplayPolicy(_SingleTurnScoringPolicyBase):
    """Score each answer independently while replaying every frozen question."""

    name: str = "single_turn_scored_full_replay"
    version: str = "3"
    stop_mode: str = "full_replay"


@dataclass(frozen=True, slots=True)
class SingleTurnThresholdStopPolicy(_SingleTurnScoringPolicyBase):
    """Stop after the first valid single-turn score convergence."""

    name: str = "single_turn_threshold_stop"
    version: str = "3"
    stop_mode: str = "threshold_stop"

    def validate_tool_call(self, state: RunState, call: "ToolCall") -> None:
        # A durable latch never permits a new question or answer decision;
        # finalization remains the only legal model action.
        name, _arguments = _call_parts(call)
        if getattr(state, "threshold_stop_latched", False) and name != "finalize_assessment":
            raise AssessmentPolicyError(
                "questions_stopped_after_convergence",
                "questioning stopped after score convergence",
            )
        _SingleTurnScoringPolicyBase.validate_tool_call(self, state, call)


__all__ = [
    "AssessmentPolicy",
    "AssessmentPolicyError",
    "BaseFullReplayPolicy",
    "PolicyError",
    "ScoredFullReplayPolicy",
    "ThresholdStopPolicy",
    "SingleTurnScoredFullReplayPolicy",
    "SingleTurnThresholdStopPolicy",
]
