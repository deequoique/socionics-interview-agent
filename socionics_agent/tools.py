"""Provider-neutral tools for the A1 loop/state runtime.

The model can only act through :class:`ToolExecutor`.  Tool arguments are
small deltas; the executor owns IDs, question visibility, candidate
transitions, idempotency and checkpoints.  This module has no network or
model-provider dependency.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Any, Mapping, Protocol, Sequence

from .constants import (
    EFFECT_VALUES,
    FULL_REPLAY_TOOL_PROTOCOL_VERSION,
    QUESTION_IDS,
    RUN_PHASE_VALUES,
    SCORING_TOOL_PROTOCOL_VERSION,
    SINGLE_TURN_TOOL_PROTOCOL_VERSION,
    SCORE_DELTA_VALUES,
    SOCIONICS_TYPES,
    STATUS_VALUES,
    STRENGTH_VALUES,
    TIER_VALUES,
    TOOL_PROTOCOL_VERSION,
)
from .errors import SchemaError, ValidationError
from .information_theory import InformationTheoryRules, InformationSignal
from .theory_metadata import TheoryMetadataRegistry, load_theory_metadata
from .policy import AssessmentPolicy, BaseFullReplayPolicy
from .quadra import QuadraRules, QuadraSignal
from .schemas import (
    AgentCase,
    Answer,
    AssessmentTurnState,
    CandidateUpdate,
    Checkpoint,
    DiscriminationIntent,
    EvidenceItem,
    InformationObservation,
    INFORMATION_OBSERVATION_KINDS,
    INFORMATION_OBSERVATION_STATUSES,
    INFORMATION_PARAMETERS,
    FinalReport,
    QuestionBank,
    RunState,
    ToolCallRecord,
    normalize_question_id,
    validate_candidate_ranking,
)
from .state_store import CheckpointStore


TOOL_NAMES: tuple[str, ...] = (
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
)

SINGLE_TURN_TOOL_NAMES: tuple[str, ...] = (
    "select_question",
    "record_information_observations",
    "submit_turn_decision",
    "finalize_assessment",
)


class AnswersPending(RuntimeError):
    """Raised by a live answer source while a respondent is answering."""

    def __init__(self, question_ids: Sequence[str]) -> None:
        self.question_ids = tuple(question_ids)
        super().__init__("answers are pending")


class AnswerSource(Protocol):
    """Common answer-source boundary for replay and future live sessions."""

    def get_answers(self, question_ids: Sequence[str]) -> Sequence[Answer] | None:
        """Return answers for a successfully requested batch, or wait."""


@dataclass
class ReplayAnswerSource:
    """Return historical answers only when the executor has accepted a batch."""

    case: AgentCase

    def get_answers(self, question_ids: Sequence[str]) -> tuple[Answer, ...]:
        # This method is intentionally called only from ``ask_questions``;
        # callers should not pass the source directly to an Agent.
        return tuple(self.case.answer_for(question_id) for question_id in question_ids)


@dataclass
class LiveAnswerSource:
    """Small in-memory seam for a UI that pauses between question batches."""

    _submitted: dict[str, Answer] = field(default_factory=dict)
    _pending: tuple[str, ...] = ()

    def get_answers(self, question_ids: Sequence[str]) -> tuple[Answer, ...]:
        requested = tuple(normalize_question_id(question_id) for question_id in question_ids)
        if all(question_id in self._submitted for question_id in requested):
            return tuple(self._submitted[question_id] for question_id in requested)
        if self._pending and self._pending != requested:
            raise ValidationError("a different live question batch is already pending")
        self._pending = requested
        raise AnswersPending(requested)

    def prepare_pending(self, question_ids: Sequence[str]) -> None:
        """Restore a pending batch from workflow state after process restart."""

        requested = tuple(normalize_question_id(question_id) for question_id in question_ids)
        if self._pending and self._pending != requested:
            raise ValidationError("a different live question batch is already pending")
        self._pending = requested

    def cancel_pending(self, question_ids: Sequence[str]) -> None:
        """Rollback an uncommitted question batch after transaction failure."""

        requested = tuple(normalize_question_id(question_id) for question_id in question_ids)
        if self._pending == requested:
            self._pending = ()

    def submit_answers(self, answers: Sequence[Answer]) -> tuple[Answer, ...]:
        if not self._pending:
            raise ValidationError("there is no live question batch awaiting answers")
        by_question = {answer.question_id: answer for answer in answers}
        if set(by_question) != set(self._pending) or len(by_question) != len(answers):
            raise ValidationError("live answers must exactly match the pending question batch")
        self._submitted.update(by_question)
        result = tuple(by_question[question_id] for question_id in self._pending)
        self._pending = ()
        return result


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A provider-neutral function/tool call emitted by an Agent."""

    call_id: str
    name: str
    arguments: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.call_id, str) or not self.call_id.strip():
            raise SchemaError("tool call requires call_id")
        if not isinstance(self.name, str) or not self.name.strip():
            raise SchemaError("tool call requires name")
        if not isinstance(self.arguments, Mapping):
            raise SchemaError("tool call arguments must be an object")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ToolCall":
        if not isinstance(value, Mapping):
            raise SchemaError("tool call must be an object")
        arguments = value.get("arguments", value.get("input", {}))
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except (TypeError, json.JSONDecodeError) as exc:
                raise SchemaError("tool call arguments must be valid JSON") from exc
        return cls(
            call_id=value.get("call_id", value.get("id")),
            name=value.get("name", value.get("tool_name")),
            arguments=dict(arguments),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "name": self.name,
            "arguments": deepcopy(dict(self.arguments)),
        }


@dataclass(frozen=True, slots=True)
class ToolResult:
    """A compact result returned to the Agent after one tool transaction."""

    call_id: str
    name: str
    ok: bool
    result: Mapping[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    error_details: Mapping[str, Any] | None = None

    @property
    def tool_name(self) -> str:
        return self.name

    @property
    def is_error(self) -> bool:
        return not self.ok

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)

    def to_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "call_id": self.call_id,
            "name": self.name,
            "ok": self.ok,
        }
        if self.result is not None:
            value["result"] = deepcopy(dict(self.result))
        if self.error_code is not None:
            value["error_code"] = self.error_code
        if self.error_message is not None:
            value["error_message"] = self.error_message
        if self.error_details is not None:
            value["error_details"] = deepcopy(dict(self.error_details))
        return value


class ToolExecutionError(ValidationError):
    """A safe, public tool failure with a stable error code."""

    def __init__(self, code: str, message: str, details: Mapping[str, Any] | None = None) -> None:
        self.code = code
        self.public_message = message
        self.details = None if details is None else deepcopy(dict(details))
        super().__init__(message)


# These are deliberately kept local to the tool boundary.  The state model
# still contains score fields for compatibility with the older prototype, but
# a full-replay policy must not expose those fields to an Agent (or to a tool
# result) until a scoring policy explicitly opts in.
_FULL_REPLAY_SCORING_KEYS = frozenset(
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
        "scored_evidence_ids",
        "scored_answer_ids",
    }
)


def _strip_full_replay_scoring(value: Any) -> Any:
    """Remove legacy scoring fields from FullReplay-facing payloads."""

    if isinstance(value, Mapping):
        return {
            str(key): _strip_full_replay_scoring(child)
            for key, child in value.items()
            if str(key).strip().lower() not in _FULL_REPLAY_SCORING_KEYS
        }
    if isinstance(value, list):
        return [_strip_full_replay_scoring(child) for child in value]
    if isinstance(value, tuple):
        return [_strip_full_replay_scoring(child) for child in value]
    # A stop reason is a value rather than a field name.  It is not a legal
    # FullReplay reason, so omit it from list-shaped result payloads instead
    # of allowing the old scoring vocabulary to cross the policy boundary.
    if isinstance(value, str) and value.strip().lower() == "score_threshold_reached":
        return None
    return value


def tool_definitions(*, protocol_version: str = TOOL_PROTOCOL_VERSION) -> list[dict[str, Any]]:
    """Return strict Responses API function-tool definitions.

    OpenAI strict mode requires every object to set
    ``additionalProperties: false`` and every declared property to appear in
    ``required``.  Values that are logically optional are therefore nullable
    but still required in the wire schema.  The executor remains the source
    of truth for semantic validation.
    """

    def text(*, max_length: int = 2000) -> dict[str, Any]:
        return {"type": "string", "minLength": 1, "maxLength": max_length}

    def nullable_text(*, max_length: int = 2000) -> dict[str, Any]:
        return {"type": ["string", "null"], "minLength": 1, "maxLength": max_length}

    def strings(*, max_items: int = 16, min_items: int = 0, max_length: int = 512) -> dict[str, Any]:
        return {
            "type": "array",
            "items": text(max_length=max_length),
            "minItems": min_items,
            "maxItems": max_items,
        }

    def candidate_types(*, min_items: int = 1, max_items: int = 16) -> dict[str, Any]:
        return {
            "type": "array",
            "items": {"type": "string", "enum": list(SOCIONICS_TYPES)},
            "minItems": min_items,
            "maxItems": max_items,
        }

    def question_ids(*, max_items: int = 24, min_items: int = 1) -> dict[str, Any]:
        return {
            "type": "array",
            "items": {
                "type": "string",
                "pattern": r"^q(?:0[1-9]|1[0-9]|2[0-4])$",
            },
            "minItems": min_items,
            "maxItems": max_items,
        }

    def ids(*, max_items: int = 16) -> dict[str, Any]:
        return {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 128},
            "minItems": 0,
            "maxItems": max_items,
        }

    def obj(properties: dict[str, Any], *, required: Sequence[str] | None = None) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
            "required": list(properties) if required is None else list(required),
        }

    intent = obj(
        {
            "candidate_scope": candidate_types(),
            "observation_target": text(max_length=1000),
        }
    )
    observation = obj(
        {
            "answer_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "observation": text(max_length=2000),
            "effect": {"type": "string", "enum": ["supports", "contradicts", "ambiguous"]},
            "candidate_scope": candidate_types(),
            "alternative_explanations": strings(max_items=4),
            "strength": {"type": "string", "enum": ["weak", "moderate", "strong"]},
            "source_start": {"type": ["integer", "null"], "minimum": 0},
            "source_end": {"type": ["integer", "null"], "minimum": 0},
        }
    )
    candidate_change_properties = {
            "candidate_type": {"type": "string", "enum": list(SOCIONICS_TYPES)},
            "status": {
                "type": ["string", "null"],
                "enum": ["active", "weak", "soft_excluded", "reintroduced", None],
            },
            "tier": {
                "type": ["string", "null"],
                "enum": ["leading", "plausible", "unlikely", None],
            },
            "reason": nullable_text(max_length=2000),
            "support_evidence_ids": ids(),
            "counter_evidence_ids": ids(),
            "unresolved_questions": question_ids(),
    }
    if protocol_version in {TOOL_PROTOCOL_VERSION, SCORING_TOOL_PROTOCOL_VERSION}:
        candidate_change_properties["score_delta"] = {
            "type": "integer",
            "enum": list(SCORE_DELTA_VALUES),
        }
    candidate_change = obj(candidate_change_properties)
    definitions = [
        {
            "type": "function",
            "name": "inspect_state",
            "description": "Inspect safe current run state without answer text or labels.",
            "parameters": obj(
                {
                    "view": {
                        "type": ["string", "null"],
                        "enum": ["summary", "detail", None],
                    }
                }
            ),
        },
        {
            "type": "function",
            "name": "list_remaining_questions",
            "description": "List unused questions in the frozen 24Q bank.",
            "parameters": obj({}),
        },
        {
            "type": "function",
            "name": "get_answer_refs",
            "description": "Read answers only after their questions were successfully asked.",
            "parameters": obj({"question_ids": question_ids()}),
        },
        {
            "type": "function",
            "name": "ask_questions",
            "description": "Ask a small batch from the unused frozen 24Q bank.",
            "parameters": obj(
                {
                    # The experiment's configured batch limit is enforced by
                    # ToolExecutor; the wire schema permits any subset of the
                    # frozen bank so a later frozen configuration can choose
                    # a different small-batch size without a provider schema
                    # change.
                    "question_ids": question_ids(max_items=24),
                    "discrimination_intent": intent,
                }
            ),
        },
        {
            "type": "function",
            "name": "record_observations",
            "description": "Record answer-grounded observations; the workflow creates evidence IDs.",
            "parameters": obj(
                {"observations": {"type": "array", "items": observation, "minItems": 1, "maxItems": 8}}
            ),
        },
        {
            "type": "function",
            "name": "revise_candidates",
            "description": "Submit candidate state deltas with evidence references and reasons.",
            "parameters": obj(
                {"changes": {"type": "array", "items": candidate_change, "minItems": 1, "maxItems": 16}}
            ),
        },
        {
            "type": "function",
            "name": "set_current_ranking",
            "description": "Set an explicit current candidate prefix or complete ranking.",
            "parameters": obj(
                {
                    "candidate_order": candidate_types(),
                    "rationale": text(max_length=2000),
                }
            ),
        },
        {
            "type": "function",
            "name": "record_open_discriminations",
            "description": "Record the few candidate differences that remain unresolved.",
            "parameters": obj({"items": strings(max_items=8)}),
        },
        {
            "type": "function",
            "name": "propose_stop",
            "description": "Record that the Agent currently believes it could stop; replay continues.",
            "parameters": obj({"reason": text(max_length=2000)}),
        },
        {
            "type": "function",
            "name": "finalize_assessment",
            "description": "Finalize after all required answers are available with a complete ranking.",
            "parameters": obj(
                {
                    "candidate_order": candidate_types(min_items=16, max_items=16),
                    "uncertainty": strings(max_items=8),
                    "stop_reason": {
                        "type": ["string", "null"],
                        "enum": (
                            ["all_24_completed", "insufficient_information", "score_threshold_reached", None]
                            if protocol_version in {TOOL_PROTOCOL_VERSION, SCORING_TOOL_PROTOCOL_VERSION}
                            else ["all_24_completed", "insufficient_information", None]
                        ),
                    },
                }
            ),
        },
    ]
    for definition in definitions:
        # Responses API function tools take strict at the function-tool level,
        # while the nested parameters object is also strict as required above.
        definition["strict"] = True
    return definitions


def single_turn_tool_definitions() -> tuple[dict[str, Any], ...]:
    """Return the strict, phase-independent single-turn tool union.

    ``SingleTurn*Policy.tool_definitions_for_state`` narrows this union to
    the one action legal in a phase.  Keeping a stable union here gives
    checkpoint identities a deterministic schema digest while the provider
    request itself never exposes the legacy batch tools.
    """

    def text(*, max_length: int = 2000) -> dict[str, Any]:
        return {"type": "string", "minLength": 1, "maxLength": max_length}

    def nullable_text(*, max_length: int = 2000) -> dict[str, Any]:
        return {"type": ["string", "null"], "minLength": 1, "maxLength": max_length}

    def strings(*, max_items: int = 16, max_length: int = 512) -> dict[str, Any]:
        return {
            "type": "array",
            "items": text(max_length=max_length),
            "minItems": 0,
            "maxItems": max_items,
        }

    def candidates(*, min_items: int = 1, max_items: int = 16) -> dict[str, Any]:
        return {
            "type": "array",
            "items": {"type": "string", "enum": list(SOCIONICS_TYPES)},
            "minItems": min_items,
            "maxItems": max_items,
        }

    def question_id() -> dict[str, Any]:
        return {
            "type": "string",
            "pattern": r"^q(?:0[1-9]|1[0-9]|2[0-4])$",
        }

    def question_or_null() -> dict[str, Any]:
        return {"type": ["string", "null"], "pattern": r"^q(?:0[1-9]|1[0-9]|2[0-4])$"}

    def obj(
        properties: dict[str, Any],
        *,
        required: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
            "required": list(properties) if required is None else list(required),
        }

    intent = obj({"target": text(max_length=1000), "reason": text(max_length=2000)})
    # The model reports only answer-observable style features.  Axis names and
    # polarities are deliberately absent: QuadraRules owns that mapping at
    # runtime so the model cannot directly label a respondent's Quadra.
    feature_ids = [
        str(item["feature_id"])
        for item in QuadraRules().registry["observable_features"]
    ]
    information_rules = InformationTheoryRules()
    information_feature_ids = [
        str(item["feature_id"])
        for item in information_rules.registry["observable_features"]
    ]
    information_routes = list(information_rules.registry["question_routes"])
    observable_feature = obj(
        {
            "feature_id": {
                "type": "string",
                "enum": feature_ids,
            },
            "strength": {"type": "string", "enum": list(STRENGTH_VALUES)},
        }
    )
    information_feature = obj(
        {
            "feature_id": {"type": "string", "enum": information_feature_ids},
            "strength": {"type": "string", "enum": list(STRENGTH_VALUES)},
        }
    )
    shadow_observation = obj(
        {
            "kind": {"type": "string", "enum": list(INFORMATION_OBSERVATION_KINDS)},
            "status": {"type": "string", "enum": list(INFORMATION_OBSERVATION_STATUSES)},
            "element": text(max_length=32),
            "parameter": {"type": ["string", "null"], "enum": list(INFORMATION_PARAMETERS) + [None]},
            "source_quote": nullable_text(max_length=1000),
            "alternative_explanations": strings(max_items=4),
            "importance_level": nullable_text(max_length=32),
            "notes": nullable_text(max_length=2000),
        }
    )
    observation = obj(
        {
            "observation": text(max_length=2000),
            "effect": {"type": "string", "enum": list(EFFECT_VALUES)},
            "candidate_scope": candidates(),
            "alternative_explanations": strings(max_items=4),
            "strength": {"type": "string", "enum": list(STRENGTH_VALUES)},
            # Keep the nullable field in the strict provider schema.  The
            # runtime also accepts an omitted value; null means no citation.
            "source_quote": nullable_text(max_length=1000),
            "observable_features": {"type": "array", "items": observable_feature, "minItems": 0, "maxItems": 3},
            "information_features": {"type": "array", "items": information_feature, "minItems": 0, "maxItems": 3},
        },
        required=(
            "observation",
            "effect",
            "candidate_scope",
            "alternative_explanations",
            "strength",
            "source_quote",
            "observable_features",
            "information_features",
        ),
    )
    information_judgment = obj(
        {
            "level": {"type": "string", "enum": ["low", "moderate", "high"]},
            "reason": text(max_length=1000),
            "recommended_route": {
                "type": ["string", "null"],
                "enum": information_routes + [None],
            },
        }
    )
    information_judgment["type"] = ["object", "null"]
    next_question = {
        "type": ["object", "null"],
        "additionalProperties": False,
        "properties": {
            "question_id": question_id(),
            "discrimination_intent": intent,
        },
        "required": ["question_id", "discrimination_intent"],
    }
    select = {
        "type": "function",
        "name": "select_question",
        "description": "Select exactly one unused question from the frozen 24Q bank.",
        "parameters": obj({"question_id": question_id(), "discrimination_intent": intent}),
        "strict": True,
    }
    submit = {
        "type": "function",
        "name": "submit_turn_decision",
        "description": "Atomically analyze the current answer, rank all 16 types, and suggest one next question. The runtime applies observations to their candidate scopes and computes scores.",
        "parameters": obj(
            {
                "observations": {"type": "array", "items": observation, "minItems": 0, "maxItems": 8},
                "candidate_order": candidates(min_items=16, max_items=16),
                "ranking_rationale": text(max_length=2000),
                "open_discriminations": strings(max_items=8),
                "information_judgment": information_judgment,
                "next_question": next_question,
                "agent_would_stop": {"type": "boolean"},
                "stop_rationale": nullable_text(max_length=2000),
            }
        ),
        "strict": True,
    }
    shadow = {
        "type": "function",
        "name": "record_information_observations",
        "description": "Record answer-grounded information observations in a shadow ledger; never changes type evidence, scores, ranking, convergence, or stopping.",
        "parameters": obj({"observations": {"type": "array", "items": shadow_observation, "minItems": 1, "maxItems": 8}}),
        "strict": True,
    }
    finalize = {
        "type": "function",
        "name": "finalize_assessment",
        "description": "Finalize the assessment with a complete 16-type ranking.",
        "parameters": obj(
            {
                "candidate_order": candidates(min_items=16, max_items=16),
                "uncertainty": strings(max_items=8),
                "stop_reason": {
                    "type": ["string", "null"],
                    "enum": ["all_24_completed", "insufficient_information", "score_threshold_reached", None],
                },
            }
        ),
        "strict": True,
    }
    return (select, shadow, submit, finalize)


def _as_list(value: Any, field_name: str) -> list[Any]:
    if value is None or isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ToolExecutionError("invalid_arguments", f"{field_name} must be a list")
    return list(value)


def _safe_text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ToolExecutionError("invalid_arguments", f"{field_name} must not be empty")
    return value.strip()


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ToolExecutionError("invalid_arguments", "tool arguments must be JSON-compatible") from exc


def _strip_answer_text(value: Any) -> Any:
    """Remove answer text from persisted transaction snapshots."""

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


class ToolExecutor:
    """Execute and persist small state-changing Agent actions."""

    tool_names = TOOL_NAMES

    def __init__(
        self,
        *,
        question_bank: QuestionBank,
        state: RunState,
        answer_source: AnswerSource,
        checkpoint_store: CheckpointStore | None = None,
        initial_batch_size: int = 3,
        max_batch_size: int = 3,
        policy: AssessmentPolicy | None = None,
        theory_metadata: TheoryMetadataRegistry | None = None,
    ) -> None:
        if getattr(policy, "single_turn", False):
            # The single-turn contract cannot be configured with a batch
            # width.  Normalize before validating the legacy size arguments
            # so callers that still pass the old defaults (or a stale width)
            # get the fixed one-question behavior.
            initial_batch_size = 1
            max_batch_size = 1
        if initial_batch_size < 1:
            raise ValueError("initial_batch_size must be positive")
        if max_batch_size < initial_batch_size:
            raise ValueError("max_batch_size must be at least initial_batch_size")
        if state.question_budget != len(question_bank.questions):
            raise ValidationError("state question budget does not match question bank")
        if state.protocol_version not in {
            FULL_REPLAY_TOOL_PROTOCOL_VERSION,
            TOOL_PROTOCOL_VERSION,
            SCORING_TOOL_PROTOCOL_VERSION,
            SINGLE_TURN_TOOL_PROTOCOL_VERSION,
            "a1-tools.v0.2",
            "a1-skeleton.v0.1",
        }:
            raise ValidationError("unsupported tool-loop protocol version")
        self.question_bank = question_bank
        self.state = state
        self.answer_source = answer_source
        self.checkpoint_store = checkpoint_store
        self.policy = policy or BaseFullReplayPolicy(
            initial_batch_size=initial_batch_size,
            max_batch_size=max_batch_size,
            question_budget=state.question_budget,
        )
        if theory_metadata is None:
            try:
                theory_metadata = load_theory_metadata(question_bank=question_bank)
            except (SchemaError, ValidationError, OSError):
                theory_metadata = None
        self.theory_metadata = theory_metadata
        # A single-turn policy owns a fixed one-question boundary.  Normalize
        # the legacy constructor defaults here as well as in ``ToolLoop`` so a
        # directly constructed executor cannot fail merely because its caller
        # omitted the new policy's explicit size arguments.
        if getattr(self.policy, "single_turn", False):
            initial_batch_size = 1
            max_batch_size = 1
        self.initial_batch_size = initial_batch_size
        self.max_batch_size = max_batch_size
        self.last_checkpoint: Checkpoint | None = None
        self._checkpoint_sequence = len(state.checkpoint_history)
        self._last_batch_question_ids: tuple[str, ...] = ()
        self._last_turn_question_id: str | None = None
        self._single_turn = bool(getattr(self.policy, "single_turn", False))
        if self._single_turn and state.protocol_version != SINGLE_TURN_TOOL_PROTOCOL_VERSION:
            raise ValidationError("single-turn policies require the single-turn tool protocol")
        if self._uses_full_replay_policy() and state.protocol_version != FULL_REPLAY_TOOL_PROTOCOL_VERSION:
            raise ValidationError("BaseFullReplayPolicy requires the full-replay tool protocol")
        if not self._uses_full_replay_policy() and getattr(self.policy, "scoring_enabled", False):
            if not self._single_turn and state.protocol_version != SCORING_TOOL_PROTOCOL_VERSION:
                raise ValidationError("scoring policies require the scoring tool protocol")
        self._validate_policy_contract()
        self._bind_policy_state()

    def _validate_policy_contract(self) -> None:
        """Validate the small policy seam before accepting a run state."""

        required = (
            "name",
            "version",
            "tool_definitions",
            "validate_tool_call",
            "on_tool_committed",
            "semantic_config",
            "state_summary",
        )
        if any(not hasattr(self.policy, attribute) for attribute in required):
            raise ValidationError("assessment policy does not implement the runtime policy contract")
        if not isinstance(self.policy.name, str) or not self.policy.name.strip():
            raise ValidationError("assessment policy name is invalid")
        if not isinstance(self.policy.version, str) or not self.policy.version.strip():
            raise ValidationError("assessment policy version is invalid")
        try:
            config = self._policy_semantic_config()
            definitions = self._policy_tool_definitions()
        except Exception as exc:
            raise ValidationError("assessment policy configuration is invalid") from exc
        if config.get("initial_batch_size") not in {None, self.initial_batch_size}:
            raise ValidationError("policy batch configuration does not match executor")
        if config.get("max_batch_size") not in {None, self.max_batch_size}:
            raise ValidationError("policy batch configuration does not match executor")
        if config.get("question_budget") not in {None, self.state.question_budget}:
            raise ValidationError("policy question budget does not match executor")
        if not isinstance(definitions, tuple):  # pragma: no cover - helper normalizes this
            raise ValidationError("assessment policy tool definitions are invalid")

    def _policy_semantic_config(self) -> dict[str, Any]:
        if self.policy is None:
            return {}
        raw = self.policy.semantic_config()
        if not isinstance(raw, Mapping):
            raise ValidationError("assessment policy semantic config must be an object")
        try:
            # Round-tripping also rejects provider objects and other values
            # that cannot be included in a checkpoint identity.
            config = json.loads(_canonical_json(dict(raw)))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValidationError("assessment policy semantic config is not JSON-compatible") from exc
        if not isinstance(config, dict):  # pragma: no cover - guarded above
            raise ValidationError("assessment policy semantic config must be an object")
        return config

    def _policy_tool_definitions(self) -> tuple[dict[str, Any], ...]:
        if self.policy is None:
            return tuple(deepcopy(item) for item in tool_definitions())
        raw = self.policy.tool_definitions()
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
            raise ValidationError("assessment policy tool definitions must be a sequence")
        definitions: list[dict[str, Any]] = []
        for definition in raw:
            if not isinstance(definition, Mapping):
                raise ValidationError("assessment policy tool definitions must contain objects")
            definitions.append(deepcopy(dict(definition)))
        return tuple(definitions)

    def tool_definitions(self) -> tuple[dict[str, Any], ...]:
        """Return the schema selected by this executor's policy."""

        return self._policy_tool_definitions()

    def _policy_digest(self) -> str:
        return f"policy_{hashlib.sha256(_canonical_json(self._policy_semantic_config()).encode('utf-8')).hexdigest()[:24]}"

    def _tool_schema_digest(self) -> str:
        return f"tools_{hashlib.sha256(_canonical_json(self._policy_tool_definitions()).encode('utf-8')).hexdigest()[:24]}"

    def _uses_full_replay_policy(self) -> bool:
        # Scoring policies may subclass BaseFullReplayPolicy for batch-gate
        # reuse, but they must not inherit FullReplay's schema redaction or
        # protocol requirements.
        return (
            self.policy is None
            or not getattr(self.policy, "scoring_enabled", False)
            and (
                isinstance(self.policy, BaseFullReplayPolicy)
                or getattr(self.policy, "name", None) == "base_full_replay"
            )
        )

    def _bind_policy_state(self) -> None:
        """Bind policy semantics to a fresh state/checkpoint identity.

        ``ToolLoop`` normally performs this binding while creating/loading a
        run.  Keeping it here too makes a directly constructed executor safe
        and ensures its first checkpoint is self-describing.
        """

        if self.policy is None:
            return
        config = self._policy_semantic_config()
        expected = {
            "runtime_policy_name": self.policy.name,
            "runtime_policy_version": self.policy.version,
            "runtime_policy_config": config,
            "runtime_policy_digest": self._policy_digest(),
            "tool_schema_digest": self._tool_schema_digest(),
        }
        has_existing_identity = any(
            getattr(self.state, field_name, None) not in (None, {}, [])
            for field_name in (
                "runtime_policy_name",
                "runtime_policy_version",
                "runtime_policy_config",
                "runtime_policy_digest",
                "tool_schema_digest",
            )
        )
        if has_existing_identity:
            for field_name, value in expected.items():
                if getattr(self.state, field_name, None) != value:
                    raise ValidationError("assessment policy checkpoint identity mismatch")
            return
        for field_name, value in expected.items():
            setattr(self.state, field_name, deepcopy(value))

    def persist_checkpoint(
        self,
        *,
        reason: str,
        committed_tool_call_id: str | None = None,
    ) -> Checkpoint:
        """Persist the current state and return an immutable snapshot."""

        self._checkpoint_sequence += 1
        checkpoint_id = f"cp_{self.state.run_id}_{self._checkpoint_sequence:06d}"
        self.state.checkpoint_history.append(checkpoint_id)
        snapshot = RunState.from_dict(self.state.to_dict(include_reasoning=True))
        checkpoint = Checkpoint(
            checkpoint_id=checkpoint_id,
            run_id=snapshot.run_id,
            sequence=self._checkpoint_sequence,
            phase=snapshot.phase,
            state=snapshot,
            committed_tool_call_id=committed_tool_call_id,
            reason=reason,
        )
        if self.checkpoint_store is not None:
            try:
                self.checkpoint_store.save(checkpoint)
            except Exception:
                # Do not leave an in-memory checkpoint ID that was never
                # durably committed.  The state mutation that prompted this
                # checkpoint is still visible to the caller, so persistence
                # failures remain fatal to the enclosing loop rather than
                # being reported as a successful tool transaction.
                if self.state.checkpoint_history[-1:] == [checkpoint_id]:
                    self.state.checkpoint_history.pop()
                self._checkpoint_sequence -= 1
                raise
        self.last_checkpoint = checkpoint
        return checkpoint

    def execute(
        self,
        call: ToolCall | Mapping[str, Any] | str,
        arguments: Mapping[str, Any] | None = None,
        *,
        call_id: str | None = None,
    ) -> ToolResult:
        """Execute a call exactly once, returning the same result on replay."""

        try:
            normalized = self._normalize_call(call, arguments, call_id=call_id)
        except (SchemaError, ValidationError, TypeError, ValueError) as exc:
            if not isinstance(exc, ToolExecutionError):
                exc = ToolExecutionError("invalid_call", "tool call is malformed")
            return ToolResult(
                call_id=call_id or "invalid-call",
                name=call if isinstance(call, str) else "unknown",
                ok=False,
                error_code=exc.code,
                error_message=exc.public_message,
                error_details=getattr(exc, "details", None),
            )

        existing = next(
            (record for record in self.state.tool_call_log if record.call_id == normalized.call_id),
            None,
        )
        if existing is not None:
            if existing.tool_name != normalized.name or _canonical_json(existing.arguments) != _canonical_json(normalized.arguments):
                return ToolResult(
                    call_id=normalized.call_id,
                    name=normalized.name,
                    ok=False,
                    error_code="idempotency_conflict",
                    error_message="call_id was already used with different arguments",
                )
            return self._result_from_record(existing)

        state_before = RunState.from_dict(self.state.to_dict(include_reasoning=True))
        sequence_before = self._checkpoint_sequence
        if self.policy is not None:
            try:
                self.policy.validate_tool_call(state_before, normalized)
            except Exception as exc:
                self._restore_state(state_before)
                self._checkpoint_sequence = sequence_before
                code, message, details = self._safe_policy_error(exc, default_code="policy_rejected")
                return self._record_result(
                    normalized,
                    state_before=state_before,
                    sequence_before=sequence_before,
                    status="rejected",
                    result=None,
                    error_code=code,
                    error_message=message,
                    error_details=details,
                )
        try:
            result = self._dispatch(normalized)
        except ToolExecutionError as exc:
            self._restore_state(state_before)
            self._checkpoint_sequence = sequence_before
            return self._record_result(
                normalized,
                state_before=state_before,
                sequence_before=sequence_before,
                status="rejected",
                result=None,
                error_code=exc.code,
                error_message=exc.public_message,
                error_details=getattr(exc, "details", None),
            )
        except (SchemaError, ValidationError, TypeError, KeyError) as exc:
            self._restore_state(state_before)
            self._checkpoint_sequence = sequence_before
            return self._record_result(
                normalized,
                state_before=state_before,
                sequence_before=sequence_before,
                status="rejected",
                result=None,
                error_code="invalid_tool_state",
                error_message=type(exc).__name__,
            )
        except Exception as exc:  # provider-independent safety boundary
            self._restore_state(state_before)
            self._checkpoint_sequence = sequence_before
            return self._record_result(
                normalized,
                state_before=state_before,
                sequence_before=sequence_before,
                status="rejected",
                result=None,
                error_code="tool_error",
                error_message=type(exc).__name__,
            )
        if self.policy is not None:
            try:
                self.policy.on_tool_committed(state_before, self.state, normalized, result)
                if self._single_turn and normalized.name == "submit_turn_decision":
                    result = self._finish_single_turn(normalized, result)
                result = self._with_batch_result_metadata(normalized, result)
            except Exception as exc:
                # A policy hook runs after the handler and may have mutated
                # the state.  Treat its failure as a rejected transaction;
                # never checkpoint a half-applied policy transition.
                self._cancel_uncommitted_live_batch(normalized, state_before)
                self._restore_state(state_before)
                self._checkpoint_sequence = sequence_before
                code, message, details = self._safe_policy_error(exc, default_code="policy_error")
                return self._record_result(
                    normalized,
                    state_before=state_before,
                    sequence_before=sequence_before,
                    status="rejected",
                    result=None,
                    error_code=code,
                    error_message=message,
                    error_details=details,
                )
        return self._record_result(
            normalized,
            state_before=state_before,
            sequence_before=sequence_before,
            status="committed",
            result=_strip_answer_text(result),
            public_result=result,
        )

    @staticmethod
    def _safe_policy_error(
        exc: Exception,
        *,
        default_code: str,
    ) -> tuple[str, str, Mapping[str, Any] | None]:
        """Convert policy failures to stable, non-sensitive tool errors."""

        code = getattr(exc, "code", None)
        if not isinstance(code, str) or not code.strip():
            code = default_code
        public_message = getattr(exc, "public_message", None)
        if not isinstance(public_message, str) or not public_message.strip():
            public_message = type(exc).__name__
        details = getattr(exc, "details", None)
        if not isinstance(details, Mapping):
            details = None
        return code.strip(), public_message.strip(), details

    def _with_batch_result_metadata(
        self,
        call: ToolCall,
        result: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Expose the policy-owned batch identity without answer text."""

        normalized = deepcopy(dict(result))
        if call.name in {"ask_questions", "submit_answers"}:
            batch = self.state.current_batch
            if batch is not None:
                normalized.setdefault("batch_id", batch.batch_id)
                normalized.setdefault("batch_status", batch.status)
                normalized.setdefault("batch_question_ids", list(batch.question_ids))
                normalized.setdefault("batch_answer_ids", list(batch.answer_ids))
        if self._uses_full_replay_policy():
            normalized = _strip_full_replay_scoring(normalized)
        return normalized

    def _cancel_uncommitted_live_batch(
        self,
        call: ToolCall,
        state_before: RunState,
    ) -> None:
        """Rollback answer-source pending state when an ask never commits."""

        if call.name not in {"ask_questions", "select_question", "submit_turn_decision"}:
            return
        pending_after = tuple(self.state.pending_question_ids)
        if not pending_after or pending_after == tuple(state_before.pending_question_ids):
            return
        cancel = getattr(self.answer_source, "cancel_pending", None)
        if callable(cancel):
            try:
                cancel(pending_after)
            except (SchemaError, ValidationError, TypeError):
                # The RunState rollback remains authoritative. A custom live
                # source that cannot cancel must surface the mismatch on its
                # next operation rather than compromise checkpoint state.
                pass

    def reject(
        self,
        call: ToolCall,
        *,
        error_code: str,
        error_message: str,
        error_details: Mapping[str, Any] | None = None,
    ) -> ToolResult:
        """Record a policy rejection without dispatching the tool.

        The loop uses this for provider-emitted calls that occur after the
        first ``ask_questions`` call in one response.  Such calls must be
        visible to the Agent and audit trail, but must never reach a tool
        handler (otherwise a second question batch could cross the answer
        visibility boundary).  Rejections still get their own checkpoint so
        preceding successful transactions remain committed independently.
        """

        if not isinstance(call, ToolCall):
            raise TypeError("policy rejection requires a normalized ToolCall")
        existing = next(
            (record for record in self.state.tool_call_log if record.call_id == call.call_id),
            None,
        )
        if existing is not None:
            if (
                existing.tool_name == call.name
                and _canonical_json(existing.arguments) == _canonical_json(call.arguments)
                and existing.status == "rejected"
            ):
                return self._result_from_record(existing)
            return ToolResult(
                call_id=call.call_id,
                name=call.name,
                ok=False,
                error_code="idempotency_conflict",
                error_message="call_id was already used with a different tool transaction",
            )

        state_before = RunState.from_dict(self.state.to_dict(include_reasoning=True))
        sequence_before = self._checkpoint_sequence
        return self._record_result(
            call,
            state_before=state_before,
            sequence_before=sequence_before,
            status="rejected",
            result=None,
            error_code=error_code,
            error_message=error_message,
            error_details=error_details,
        )

    def submit_answers(self, answers: Sequence[Answer]) -> ToolResult:
        """Commit a live batch after the UI has collected respondent answers."""

        if self._single_turn:
            return self._submit_single_answer(answers)

        if self.state.phase != "awaiting_answers" or not self.state.pending_question_ids:
            return self._rehydrate_live_answers(answers)
        pending_question_ids = tuple(self.state.pending_question_ids)
        by_question = {answer.question_id: answer for answer in answers}
        expected = set(self.state.pending_question_ids)
        if set(by_question) != expected or len(by_question) != len(answers):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_batch_mismatch",
                error_message="submitted answers do not match the pending question batch",
            )
        answer_ids = [answer.answer_id for answer in answers]
        if len(answer_ids) != len(set(answer_ids)) or set(answer_ids) & set(self.state.answered_answer_ids):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="duplicate_answer_id",
                error_message="submitted answer IDs must be unique within the run",
            )
        submit = getattr(self.answer_source, "submit_answers", None)
        if not callable(submit):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="unsupported_answer_submission",
                error_message="the configured answer source does not accept live answers",
            )
        prepare = getattr(self.answer_source, "prepare_pending", None)
        if callable(prepare):
            try:
                prepare(self.state.pending_question_ids)
            except (SchemaError, ValidationError, TypeError) as exc:
                return ToolResult(
                    call_id="answer-submission",
                    name="submit_answers",
                    ok=False,
                    error_code="answer_source_error",
                    error_message=type(exc).__name__,
                )
        try:
            submitted = tuple(submit(answers))
        except (SchemaError, ValidationError, TypeError) as exc:
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_source_error",
                error_message=type(exc).__name__,
            )
        if len(submitted) != len(expected) or {answer.question_id for answer in submitted} != expected:
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_source_mismatch",
                error_message="answer source returned an unexpected live batch",
            )
        state_before = RunState.from_dict(self.state.to_dict(include_reasoning=True))
        sequence_before = self._checkpoint_sequence
        for question_id in pending_question_ids:
            answer = by_question[question_id]
            self.state.answered_question_ids.append(question_id)
            self.state.answered_answer_ids.append(answer.answer_id)
        self.state.pending_question_ids.clear()
        self.state.phase = "analyzing"
        result: dict[str, Any] = {
            "status": "answered",
            "question_ids": list(pending_question_ids),
            "answer_ids": [by_question[qid].answer_id for qid in pending_question_ids],
            "answers": [
                by_question[qid].to_public_dict(include_text=True)
                for qid in pending_question_ids
            ],
        }
        if self.policy is not None:
            try:
                policy_call = self._submission_policy_call(state_before)
                self.policy.on_tool_committed(state_before, self.state, policy_call, result)
                result = self._with_batch_result_metadata(
                    ToolCall("answer-submission", "submit_answers", {}),
                    result,
                )
            except Exception as exc:
                self._restore_state(state_before)
                self._checkpoint_sequence = sequence_before
                code, message, details = self._safe_policy_error(exc, default_code="policy_error")
                return ToolResult(
                    call_id="answer-submission",
                    name="submit_answers",
                    ok=False,
                    error_code=code,
                    error_message=message,
                    error_details=details,
                )
        state_after_answers = RunState.from_dict(self.state.to_dict(include_reasoning=True))
        try:
            self.persist_checkpoint(reason="live_answers_submitted")
        except Exception:
            durable = self._load_durable_state()
            if durable is not None and durable.answered_question_ids == state_after_answers.answered_question_ids:
                self._restore_state(durable)
                self._checkpoint_sequence = len(durable.checkpoint_history)
            else:
                # The answer source may already hold these answers.  Restore
                # the exact pre-submission state so a retry remains safe.
                self._restore_state(state_before)
                self._checkpoint_sequence = sequence_before
                return ToolResult(
                    call_id="answer-submission",
                    name="submit_answers",
                    ok=False,
                    error_code="checkpoint_error",
                    error_message="live answers could not be checkpointed",
                )
        return ToolResult(
            call_id="answer-submission",
            name="submit_answers",
            ok=True,
            result=result,
        )

    def _submit_single_answer(self, answers: Sequence[Answer]) -> ToolResult:
        """Commit exactly one live answer for the current assessment turn."""

        turn = self.state.current_turn
        if turn is not None and turn.status == "pending_decision":
            return self._rehydrate_single_answer(answers)
        if (
            turn is None
            or turn.status != "awaiting_answer"
            or self.state.phase != "awaiting_answers"
            or tuple(self.state.pending_question_ids) != (turn.question_id,)
        ):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="no_pending_answer",
                error_message="there is no single question awaiting an answer",
            )
        if len(answers) != 1 or answers[0].question_id != turn.question_id:
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_question_mismatch",
                error_message="exactly one answer for the pending question is required",
            )
        answer = answers[0]
        if answer.answer_id in self.state.answered_answer_ids:
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="duplicate_answer_id",
                error_message="answer ID was already submitted",
            )
        submit = getattr(self.answer_source, "submit_answers", None)
        if not callable(submit):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="unsupported_answer_submission",
                error_message="the configured answer source does not accept live answers",
            )
        prepare = getattr(self.answer_source, "prepare_pending", None)
        if callable(prepare):
            try:
                prepare((turn.question_id,))
            except (SchemaError, ValidationError, TypeError):
                return ToolResult(
                    call_id="answer-submission",
                    name="submit_answers",
                    ok=False,
                    error_code="answer_source_error",
                    error_message="answer source could not prepare the pending question",
                )
        try:
            submitted = tuple(submit((answer,)))
        except (SchemaError, ValidationError, TypeError):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_source_error",
                error_message="answer source rejected the answer",
            )
        if len(submitted) != 1 or submitted[0].question_id != turn.question_id or submitted[0].answer_id != answer.answer_id:
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_source_mismatch",
                error_message="answer source returned a different answer",
            )
        before = RunState.from_dict(self.state.to_dict(include_reasoning=True))
        sequence_before = self._checkpoint_sequence
        self.state.answered_question_ids.append(turn.question_id)
        self.state.answered_answer_ids.append(answer.answer_id)
        self.state.pending_question_ids.clear()
        turn.answer_id = answer.answer_id
        turn.status = "pending_decision"
        self.state.phase = "analyzing"
        result = {
            "status": "answered",
            "question_id": turn.question_id,
            "answer_id": answer.answer_id,
            "answer": answer.to_public_dict(include_text=True),
        }
        try:
            self.persist_checkpoint(reason="live_answer_submitted")
        except Exception:
            self._cancel_uncommitted_live_batch(
                ToolCall("answer-submission", "select_question", {"question_id": turn.question_id}),
                before,
            )
            durable = self._load_durable_state()
            if durable is not None and durable.answered_question_ids == self.state.answered_question_ids:
                self._restore_state(durable)
                self._checkpoint_sequence = len(durable.checkpoint_history)
            else:
                self._restore_state(before)
                self._checkpoint_sequence = sequence_before
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="checkpoint_error",
                error_message="live answer could not be checkpointed",
            )
        return ToolResult(call_id="answer-submission", name="submit_answers", ok=True, result=result)

    def _rehydrate_single_answer(self, answers: Sequence[Answer]) -> ToolResult:
        """Reattach answer text after a process restart without changing state."""

        turn = self.state.current_turn
        if turn is None or turn.answer_id is None or len(answers) != 1:
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_identity_mismatch",
                error_message="the submitted answer does not match the current turn",
            )
        answer = answers[0]
        if answer.question_id != turn.question_id or answer.answer_id != turn.answer_id:
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_identity_mismatch",
                error_message="the submitted answer does not match the checkpoint",
            )
        submit = getattr(self.answer_source, "submit_answers", None)
        prepare = getattr(self.answer_source, "prepare_pending", None)
        if not callable(submit) or not callable(prepare):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="unsupported_answer_submission",
                error_message="the configured answer source does not accept answer rehydration",
            )
        try:
            prepare((turn.question_id,))
            submitted = tuple(submit((answer,)))
        except (SchemaError, ValidationError, TypeError):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_source_error",
                error_message="answer source could not rehydrate the answer",
            )
        if len(submitted) != 1 or submitted[0].answer_id != answer.answer_id:
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_source_mismatch",
                error_message="answer source returned a different answer",
            )
        return ToolResult(
            call_id="answer-submission",
            name="submit_answers",
            ok=True,
            result={
                "status": "rehydrated",
                "question_id": turn.question_id,
                "answer_id": turn.answer_id,
                "answer": answer.to_public_dict(include_text=True),
            },
        )

    def _rehydrate_live_answers(self, answers: Sequence[Answer]) -> ToolResult:
        """Restore raw live answers after state committed but process memory was lost.

        Checkpoints deliberately retain answer IDs, not answer text.  A UI may
        therefore resubmit the exact current batch after restart so
        ``get_answer_refs`` can continue analysis without asking the
        respondent again or changing durable workflow state.
        """

        batch = self.state.current_batch
        if (
            batch is None
            or batch.status != "pending_analysis"
            or self.state.pending_question_ids
        ):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="no_pending_answers",
                error_message="there is no pending question batch",
            )
        by_question = {answer.question_id: answer for answer in answers}
        if set(by_question) != set(batch.question_ids) or len(by_question) != len(answers):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_batch_mismatch",
                error_message="submitted answers do not match the current analysis batch",
            )
        expected_answer_ids = dict(zip(batch.question_ids, batch.answer_ids))
        if any(
            by_question[question_id].answer_id != expected_answer_ids[question_id]
            for question_id in batch.question_ids
        ):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_identity_mismatch",
                error_message="submitted answer identities do not match the checkpoint",
            )
        prepare = getattr(self.answer_source, "prepare_pending", None)
        submit = getattr(self.answer_source, "submit_answers", None)
        if not callable(prepare) or not callable(submit):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="unsupported_answer_submission",
                error_message="the configured answer source does not accept live answers",
            )
        try:
            prepare(batch.question_ids)
            submitted = tuple(submit(answers))
        except (SchemaError, ValidationError, TypeError) as exc:
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_source_error",
                error_message=type(exc).__name__,
            )
        submitted_by_question = {answer.question_id: answer for answer in submitted}
        if any(
            submitted_by_question.get(question_id) is None
            or submitted_by_question[question_id].answer_id != expected_answer_ids[question_id]
            for question_id in batch.question_ids
        ):
            return ToolResult(
                call_id="answer-submission",
                name="submit_answers",
                ok=False,
                error_code="answer_source_mismatch",
                error_message="answer source returned an unexpected live batch",
            )
        return ToolResult(
            call_id="answer-submission",
            name="submit_answers",
            ok=True,
            result={
                "status": "rehydrated",
                "batch_id": batch.batch_id,
                "question_ids": list(batch.question_ids),
                "answer_ids": list(batch.answer_ids),
                "answers": [
                    submitted_by_question[question_id].to_public_dict(include_text=True)
                    for question_id in batch.question_ids
                ],
            },
        )

    def _submission_policy_call(self, state_before: RunState) -> ToolCall:
        """Build the semantic event sent to a policy for live submissions.

        ``submit_answers`` is a runtime/UI operation rather than one of the
        provider-visible ten tools.  BaseFullReplayPolicy already defines the
        question-batch transition on ``ask_questions``; replaying that event
        with the original ask call ID preserves the stable batch identity from
        ``pending_answers`` to ``pending_analysis`` without widening the
        provider tool protocol.
        """

        call_id = "answer-submission"
        batch = state_before.current_batch
        if self._uses_full_replay_policy() and batch is not None:
            for record in reversed(state_before.tool_call_log):
                if record.tool_name != "ask_questions":
                    continue
                question_ids = (record.result or {}).get("question_ids", ())
                if tuple(question_ids) == tuple(batch.question_ids):
                    call_id = record.call_id
                    break
            return ToolCall(
                call_id,
                "ask_questions",
                {"question_ids": list(batch.question_ids)},
            )
        return ToolCall(
            call_id,
            "submit_answers",
            {"question_ids": list(self.state.answered_question_ids)},
        )

    def _normalize_call(
        self,
        call: ToolCall | Mapping[str, Any] | str,
        arguments: Mapping[str, Any] | None,
        *,
        call_id: str | None,
    ) -> ToolCall:
        if isinstance(call, ToolCall):
            return call
        if isinstance(call, Mapping):
            try:
                return ToolCall.from_dict(call)
            except (SchemaError, TypeError, ValueError) as exc:
                raise ToolExecutionError("invalid_call", "tool call is malformed") from exc
        if not isinstance(call, str) or not call.strip():
            raise ToolExecutionError("invalid_call", "tool call name is required")
        if arguments is None:
            arguments = {}
        resolved_id = call_id
        if resolved_id is None:
            digest = hashlib.sha256(
                f"{call}\0{_canonical_json(arguments)}".encode("utf-8")
            ).hexdigest()[:20]
            resolved_id = f"tc_{digest}"
        return ToolCall(call_id=resolved_id, name=call, arguments=dict(arguments))

    def _dispatch(self, call: ToolCall) -> dict[str, Any]:
        allowed_names = SINGLE_TURN_TOOL_NAMES if self._single_turn else TOOL_NAMES
        if call.name not in allowed_names:
            raise ToolExecutionError("unknown_tool", "unknown tool name")
        handler = getattr(self, f"_tool_{call.name}")
        return handler(dict(call.arguments), call_id=call.call_id)

    def _append_record(
        self,
        call: ToolCall,
        *,
        status: str,
        result: Mapping[str, Any] | None,
        error_code: str | None = None,
        error_message: str | None = None,
        error_details: Mapping[str, Any] | None = None,
    ) -> None:
        record = ToolCallRecord(
            call_id=call.call_id,
            tool_name=call.name,
            arguments=deepcopy(dict(call.arguments)),
            status=status,
            result=None if result is None else deepcopy(dict(result)),
            error_code=error_code,
            error_message=error_message,
            error_details=error_details,
            sequence=len(self.state.tool_call_log) + 1,
        )
        self.state.tool_call_log.append(record)
        self.persist_checkpoint(reason=f"tool_{status}", committed_tool_call_id=call.call_id)

    def _record_result(
        self,
        call: ToolCall,
        *,
        state_before: RunState,
        sequence_before: int,
        status: str,
        result: Mapping[str, Any] | None,
        public_result: Mapping[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        error_details: Mapping[str, Any] | None = None,
    ) -> ToolResult:
        # Handlers and policy hooks are expected to validate before mutating,
        # but restoring here makes the rejection boundary defensive as well.
        # In particular, a policy hook can fail after changing batch state;
        # the audit record must be written against the pre-call snapshot.
        if status == "rejected":
            self._restore_state(state_before)
            self._checkpoint_sequence = sequence_before
            if (
                self._single_turn
                and call.name == "submit_turn_decision"
                and error_code != "decision_repair_exhausted"
            ):
                turn = self.state.current_turn
                if turn is not None and turn.status == "pending_decision":
                    # Rejected semantic submissions consume a durable repair
                    # attempt.  The successful submission increments the
                    # same counter in the policy hook, so a restart cannot
                    # reset the per-answer budget.
                    turn.decision_attempts += 1
                    if turn.decision_attempts >= getattr(self.policy, "max_decision_repairs", 4) + 1:
                        # Keep the failed run resumable at the same answer,
                        # but stop the loop from issuing another provider
                        # request until an explicit recovery path is used.
                        self.state.phase = "failed"
                        self.state.stop_reason = "data_error"
        try:
            self._append_record(
                call,
                status=status,
                result=result,
                error_code=error_code,
                error_message=error_message,
                error_details=error_details,
            )
        except Exception:
            durable = self._load_durable_state()
            if durable is not None:
                record = next(
                    (item for item in durable.tool_call_log if item.call_id == call.call_id),
                    None,
                )
                if record is not None:
                    self._restore_state(durable)
                    self._checkpoint_sequence = len(durable.checkpoint_history)
                    return self._result_from_record(record)
            self._cancel_uncommitted_live_batch(call, state_before)
            self._restore_state(state_before)
            self._checkpoint_sequence = sequence_before
            return ToolResult(
                call_id=call.call_id,
                name=call.name,
                ok=False,
                error_code="checkpoint_error",
                error_message="tool transaction could not be checkpointed",
            )
        if status == "rejected":
            return ToolResult(
                call_id=call.call_id,
                name=call.name,
                ok=False,
                error_code=error_code or "tool_rejected",
                error_message=error_message or "tool call was rejected",
                error_details=error_details,
            )
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            ok=True,
            result=public_result if public_result is not None else result,
        )

    def _load_durable_state(self) -> RunState | None:
        if self.checkpoint_store is None:
            return None
        try:
            checkpoint = self.checkpoint_store.load(self.state.run_id)
        except Exception:
            return None
        if checkpoint is None:
            return None
        self.last_checkpoint = checkpoint
        return checkpoint.state

    def _restore_state(self, snapshot: RunState) -> None:
        restored = RunState.from_dict(snapshot.to_dict(include_reasoning=True))
        self.state.__dict__.clear()
        self.state.__dict__.update(restored.__dict__)

    def _result_from_record(self, record: ToolCallRecord) -> ToolResult:
        if record.status == "rejected":
            return ToolResult(
                call_id=record.call_id,
                name=record.tool_name,
                ok=False,
                error_code=record.error_code or "tool_rejected",
                error_message=record.error_message or "tool call was rejected",
                error_details=record.error_details,
            )
        result = deepcopy(dict(record.result or {}))
        if record.tool_name == "get_answer_refs" or (
            record.tool_name == "ask_questions" and result.get("status") == "answered"
        ):
            # Answer text is intentionally not persisted in a ToolCallRecord;
            # rehydrate it from the answer source after idempotency lookup.
            question_ids = result.get("question_ids", ())
            try:
                answers = self._read_visible_answers(question_ids)
            except ToolExecutionError:
                return ToolResult(
                    call_id=record.call_id,
                    name=record.tool_name,
                    ok=False,
                    error_code="answer_rehydration_failed",
                    error_message="previously exposed answers could not be restored",
                )
            result["answers"] = [answer.to_public_dict(include_text=True) for answer in answers]
        return ToolResult(call_id=record.call_id, name=record.tool_name, ok=True, result=result)

    def _remaining_ids(self) -> tuple[str, ...]:
        unavailable = set(self.state.asked_question_ids) | set(self.state.answered_question_ids) | set(
            self.state.pending_question_ids
        )
        return tuple(question_id for question_id in QUESTION_IDS if question_id not in unavailable)

    def _question_ids(self, value: Any, field_name: str = "question_ids") -> tuple[str, ...]:
        values = _as_list(value, field_name)
        if not values:
            raise ToolExecutionError("invalid_arguments", f"{field_name} must not be empty")
        result = tuple(normalize_question_id(item) for item in values)
        if len(result) != len(set(result)):
            raise ToolExecutionError("duplicate_question", f"{field_name} contains duplicates")
        return result

    def _read_visible_answers(self, question_ids: Sequence[str]) -> tuple[Answer, ...]:
        canonical = tuple(normalize_question_id(question_id) for question_id in question_ids)
        answered = set(self.state.answered_question_ids)
        if not set(canonical) <= answered:
            raise ToolExecutionError("answer_not_visible", "answer is not visible before a successful ask")
        try:
            values = self.answer_source.get_answers(canonical)
        except AnswersPending as exc:
            raise ToolExecutionError("answers_pending", "answers are not available yet") from exc
        if values is None:
            raise ToolExecutionError("answers_pending", "answers are not available yet")
        answers = tuple(values)
        if len(answers) != len(canonical) or {answer.question_id for answer in answers} != set(canonical):
            raise ToolExecutionError("answer_source_mismatch", "answer source returned an unexpected batch")
        by_question = {answer.question_id: answer for answer in answers}
        expected_answer_ids = dict(zip(self.state.answered_question_ids, self.state.answered_answer_ids))
        if any(by_question[question_id].answer_id != expected_answer_ids.get(question_id) for question_id in canonical):
            raise ToolExecutionError("answer_source_mismatch", "answer source returned a different answer identity")
        return tuple(by_question[question_id] for question_id in canonical)

    # ------------------------------------------------------------------
    # Single-turn protocol
    # ------------------------------------------------------------------

    def _single_turn_id(self, question_id: str, call_id: str) -> str:
        digest = hashlib.sha256(
            f"{self.state.run_id}\0{question_id}\0{call_id}".encode("utf-8")
        ).hexdigest()[:20]
        return f"turn_{digest}"

    def _turn_intent(self, raw: Any, *, field_name: str = "discrimination_intent") -> dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise ToolExecutionError("missing_intent", f"{field_name} is required", {"field": field_name})
        target = raw.get("target", raw.get("observation_target"))
        reason = raw.get("reason", raw.get("why"))
        try:
            target = _safe_text(target, f"{field_name}.target")
            reason = _safe_text(reason, f"{field_name}.reason")
        except ToolExecutionError as exc:
            raise ToolExecutionError("invalid_intent", f"{field_name} is invalid", {"field": field_name}) from exc
        result = {"target": target, "reason": reason}
        # Candidate scope is optional in the new wire shape.  Preserve it if
        # a caller supplies the legacy field so trace consumers can still
        # display the intended comparison without making it authoritative.
        if "candidate_scope" in raw:
            scope = raw.get("candidate_scope")
            if not isinstance(scope, Sequence) or isinstance(scope, (str, bytes)) or not scope:
                raise ToolExecutionError(
                    "invalid_intent",
                    f"{field_name}.candidate_scope is invalid",
                    {"field": f"{field_name}.candidate_scope"},
                )
            if any(candidate not in SOCIONICS_TYPES for candidate in scope):
                raise ToolExecutionError(
                    "invalid_intent",
                    f"{field_name}.candidate_scope is invalid",
                    {"field": f"{field_name}.candidate_scope"},
                )
            result["candidate_scope"] = list(dict.fromkeys(scope))
        return result

    def _visible_single_answer(self, turn: AssessmentTurnState) -> Answer:
        if turn.answer_id is None:
            raise ToolExecutionError("answer_not_visible", "the current turn has no answer")
        return self._read_visible_answers((turn.question_id,))[0]

    def _set_single_answer(self, turn: AssessmentTurnState, answer: Answer) -> None:
        if answer.question_id != turn.question_id:
            raise ToolExecutionError("answer_source_mismatch", "answer source returned another question")
        if answer.answer_id in self.state.answered_answer_ids:
            raise ToolExecutionError("answer_source_mismatch", "answer source returned a duplicate answer")
        if turn.question_id not in self.state.asked_question_ids:
            self.state.asked_question_ids.append(turn.question_id)
        self.state.answered_question_ids.append(turn.question_id)
        self.state.answered_answer_ids.append(answer.answer_id)
        self.state.pending_question_ids.clear()
        turn.answer_id = answer.answer_id
        turn.status = "pending_decision"
        self.state.phase = "analyzing"

    def _resolve_single_turn_answer(self, turn: AssessmentTurnState) -> bool:
        """Resolve one replay answer, or leave a live turn awaiting input."""

        try:
            values = self.answer_source.get_answers((turn.question_id,))
        except AnswersPending as exc:
            if tuple(exc.question_ids) != (turn.question_id,):
                raise ToolExecutionError("answer_source_mismatch", "live source pending question differs") from exc
            self.state.phase = "awaiting_answers"
            self.state.pending_question_ids[:] = [turn.question_id]
            return False
        except (SchemaError, ValidationError, KeyError) as exc:
            raise ToolExecutionError("answer_source_error", "answer source rejected the question") from exc
        if values is None:
            self.state.phase = "awaiting_answers"
            self.state.pending_question_ids[:] = [turn.question_id]
            return False
        answers = tuple(values)
        if len(answers) != 1:
            raise ToolExecutionError("answer_source_mismatch", "answer source returned more than one answer")
        self._set_single_answer(turn, answers[0])
        return True

    def _tool_select_question(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        if self.state.phase != "selecting_seed" or self.state.current_turn is not None:
            raise ToolExecutionError(
                "question_selection_not_allowed",
                "only the initial question may be selected here",
                {"field": "question_id"},
            )
        raw_question_id = arguments.get("question_id")
        try:
            question_id = normalize_question_id(raw_question_id)
        except (SchemaError, ValidationError, TypeError) as exc:
            raise ToolExecutionError(
                "invalid_question",
                "question_id is invalid",
                {"field": "question_id"},
            ) from exc
        if question_id not in self._remaining_ids():
            raise ToolExecutionError(
                "question_not_available",
                "question is missing or already used",
                {
                    "field": "question_id",
                    "allowed_question_ids": list(self._remaining_ids()),
                },
            )
        intent = self._turn_intent(arguments.get("discrimination_intent"))
        turn = AssessmentTurnState(
            turn_id=self._single_turn_id(question_id, call_id),
            question_id=question_id,
            status="awaiting_answer",
            created_sequence=len(self.state.tool_call_log) + 1,
        )
        self.state.asked_question_ids.append(question_id)
        self.state.current_turn = turn
        self.state.pending_question_ids[:] = [question_id]
        # A replay source answers immediately; a live source intentionally
        # raises AnswersPending and leaves this durable awaiting state intact.
        self.state.phase = "awaiting_answers"
        try:
            values = self.answer_source.get_answers((question_id,))
        except AnswersPending as exc:
            if tuple(exc.question_ids) != (question_id,):
                raise ToolExecutionError("answer_source_mismatch", "live source pending question differs") from exc
            return {
                "status": "awaiting_answer",
                "question_id": question_id,
                "question": self.question_bank.get(question_id).to_dict(),
                "theory_metadata": None if self.theory_metadata is None else self.theory_metadata.question(question_id).to_dict(),
                "discrimination_intent": intent,
            }
        except (SchemaError, ValidationError, KeyError) as exc:
            raise ToolExecutionError("answer_source_error", "answer source rejected the question") from exc
        if values is None:
            return {
                "status": "awaiting_answer",
                "question_id": question_id,
                "question": self.question_bank.get(question_id).to_dict(),
                "theory_metadata": None if self.theory_metadata is None else self.theory_metadata.question(question_id).to_dict(),
                "discrimination_intent": intent,
            }
        answers = tuple(values)
        if len(answers) != 1:
            raise ToolExecutionError("answer_source_mismatch", "answer source returned more than one answer")
        answer = answers[0]
        self._set_single_answer(turn, answer)
        return {
            "status": "answered",
            "question_id": question_id,
            "question": self.question_bank.get(question_id).to_dict(),
            "theory_metadata": None if self.theory_metadata is None else self.theory_metadata.question(question_id).to_dict(),
            "answer_id": answer.answer_id,
            "answer": answer.to_public_dict(include_text=True),
            "discrimination_intent": intent,
        }

    def _tool_record_information_observations(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        """Record shadow observations without entering the evidence/scoring path."""
        turn = self.state.current_turn
        if self._single_turn:
            if self.state.phase != "analyzing" or turn is None or turn.status != "pending_decision" or turn.answer_id is None:
                raise ToolExecutionError("observation_not_allowed", "there is no visible answer to observe")
            question_id, answer_id = turn.question_id, turn.answer_id
        else:
            question_id = arguments.get("question_id")
            answer_id = arguments.get("answer_id")
            try:
                question_id = normalize_question_id(question_id)
            except (SchemaError, ValidationError, TypeError) as exc:
                raise ToolExecutionError("invalid_question", "question_id is invalid") from exc
            if not isinstance(answer_id, str) or not answer_id.strip():
                raise ToolExecutionError("invalid_answer", "answer_id is required")
        if self.theory_metadata is None:
            raise ToolExecutionError("metadata_unavailable", "question theory metadata is unavailable")
        metadata = self.theory_metadata.question(question_id)
        try:
            answer = self._read_visible_answers((question_id,))[0]
        except ToolExecutionError:
            raise ToolExecutionError("answer_not_visible", "the answer is not visible for this observation")
        if answer.answer_id != answer_id:
            raise ToolExecutionError("answer_source_mismatch", "answer_id does not match the visible answer")
        raw = _as_list(arguments.get("observations"), "observations")
        if not raw or len(raw) > 8:
            raise ToolExecutionError("invalid_observations", "observations must contain one to eight items")
        pending: list[InformationObservation] = []
        allowed_keys = {
            "kind", "status", "element", "parameter", "source_quote",
            "alternative_explanations", "importance_level", "notes",
        }
        for index, item in enumerate(raw):
            if not isinstance(item, Mapping) or set(item) - allowed_keys:
                raise ToolExecutionError("invalid_information_observation", "unsupported information observation field")
            kind, status, element = item.get("kind"), item.get("status"), item.get("element")
            if element not in metadata.primary_elements:
                raise ToolExecutionError("metadata_element_mismatch", "element is not listed for this question")
            parameter = item.get("parameter")
            if parameter is not None and parameter not in INFORMATION_PARAMETERS:
                raise ToolExecutionError("invalid_information_parameter", "parameter is invalid")
            quote = item.get("source_quote")
            if status in {"clear", "ambiguous"}:
                start, end = self._quote_span(answer, quote)
            else:
                if quote not in (None, ""):
                    raise ToolExecutionError("invalid_source_span", "non-observed observations cannot cite a source span")
                start = end = None
            digest = hashlib.sha256(
                f"{self.state.run_id}\0{question_id}\0{answer_id}\0{call_id}\0{index}".encode("utf-8")
            ).hexdigest()[:20]
            try:
                observation = InformationObservation.from_dict({
                    "observation_id": f"io_{digest}",
                    "kind": kind,
                    "status": status,
                    "element": element,
                    "parameter": parameter,
                    "source_question_id": question_id,
                    "source_answer_id": answer_id,
                    "source_start": start,
                    "source_end": end,
                    "source_quote": quote.strip() if isinstance(quote, str) and quote.strip() else None,
                    "alternative_explanations": item.get("alternative_explanations", ()),
                    "importance_level": item.get("importance_level"),
                    "notes": item.get("notes"),
                })
            except (SchemaError, ValidationError, TypeError) as exc:
                raise ToolExecutionError("invalid_information_observation", "information observation is invalid") from exc
            if observation.observation_id in self.state.information_observation_ledger:
                raise ToolExecutionError("duplicate_information_observation", "generated observation ID already exists")
            pending.append(observation)
        for observation in pending:
            self.state.information_observation_ledger[observation.observation_id] = observation

        observed_parameters = {
            item.parameter for item in self.state.information_observation_ledger.values()
            if item.source_question_id == question_id and item.status in {"clear", "ambiguous"} and item.parameter
        }
        gap_parameters = [parameter for parameter in ("EX", "NR", "ST", "TM") if parameter not in observed_parameters]
        used = set(self.state.asked_question_ids) | set(self.state.answered_question_ids) | set(self.state.pending_question_ids)
        next_question = None
        for candidate in QUESTION_IDS:
            if candidate in used:
                continue
            candidate_meta = self.theory_metadata.question(candidate)
            if set(candidate_meta.explicit_demands) & set(gap_parameters):
                next_question = candidate
                break
        return {
            "status": "information_observations_recorded",
            "observation_ids": [item.observation_id for item in pending],
            "metadata_version": self.theory_metadata.version,
            "metadata_digest": self.theory_metadata.digest,
            "observation_gap": {
                "parameters": gap_parameters,
                "reason": "current_answer_material_is_insufficient_for_structural_check",
            },
            "next_question": next_question,
            "scores_changed": False,
            "ranking_changed": False,
            "convergence_changed": False,
            "stop_changed": False,
        }

    @staticmethod
    def _observation_refs(raw: Any, field_name: str) -> tuple[int, ...]:
        if raw is None:
            return ()
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            raise ToolExecutionError("invalid_arguments", f"{field_name} must be a list")
        refs: list[int] = []
        for value in raw:
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ToolExecutionError("invalid_arguments", f"{field_name} must contain non-negative indexes")
            refs.append(value)
        if len(refs) != len(set(refs)):
            raise ToolExecutionError("duplicate_observation_reference", f"{field_name} contains duplicates")
        return tuple(refs)

    def _quote_span(self, answer: Answer, raw_quote: Any) -> tuple[int | None, int | None]:
        if raw_quote is None or (isinstance(raw_quote, str) and not raw_quote.strip()):
            return None, None
        if not isinstance(raw_quote, str):
            raise ToolExecutionError("invalid_source_span", "source_quote must be a string")
        quote = raw_quote.strip()
        start = answer.text.find(quote)
        if start >= 0:
            return start, start + len(quote)

        # Models commonly abbreviate a verbatim quote with an ellipsis.  It
        # remains auditable only when every non-empty segment is an exact
        # substring of the answer and appears in the supplied order.  Store
        # the real contiguous span covering those segments; never fuzzy-match
        # or accept a paraphrase.
        parts = [part.strip() for part in re.split(r"(?:\.{3,}|…+)", quote)]
        parts = [part for part in parts if part]
        if len(parts) >= 2:
            cursor = 0
            span_start: int | None = None
            span_end: int | None = None
            for part in parts:
                part_start = answer.text.find(part, cursor)
                if part_start < 0:
                    break
                if span_start is None:
                    span_start = part_start
                span_end = part_start + len(part)
                cursor = span_end
            else:
                if span_start is not None and span_end is not None:
                    return span_start, span_end
        raise ToolExecutionError(
            "invalid_source_span",
            "source_quote must be verbatim; ellipsis-separated segments must all appear in order",
        )

    def _tool_submit_turn_decision(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        turn = self.state.current_turn
        if (
            self.state.phase != "analyzing"
            or turn is None
            or turn.status != "pending_decision"
            or turn.answer_id is None
        ):
            raise ToolExecutionError("decision_not_allowed", "there is no answered turn awaiting a decision")
        answer = self._visible_single_answer(turn)
        raw_observations = arguments.get("observations", ())
        observations = _as_list(raw_observations, "observations")
        if len(observations) > 8:
            raise ToolExecutionError("too_many_observations", "a turn may contain at most eight observations")
        pending_evidence: list[EvidenceItem] = []
        pending_quadra_signals: list[tuple[str, QuadraSignal]] = []
        pending_information_signals: list[tuple[str, InformationSignal]] = []
        quadra_rules = QuadraRules()
        information_rules = InformationTheoryRules()
        information_judgment: dict[str, Any] | None = None
        raw_judgment = arguments.get("information_judgment")
        if raw_judgment is not None:
            if not isinstance(raw_judgment, Mapping):
                raise ToolExecutionError("invalid_information_judgment", "information_judgment must be an object or null")
            level = raw_judgment.get("level")
            if level not in {"low", "moderate", "high"}:
                raise ToolExecutionError("invalid_information_judgment", "information_judgment.level is invalid")
            try:
                reason = _safe_text(raw_judgment.get("reason"), "information_judgment.reason")
            except ToolExecutionError as exc:
                raise ToolExecutionError("invalid_information_judgment", "information_judgment.reason is required") from exc
            route = raw_judgment.get("recommended_route")
            allowed_routes = set(information_rules.registry.get("question_routes", {}))
            if route is not None and route not in allowed_routes:
                raise ToolExecutionError("invalid_information_judgment", "information_judgment.recommended_route is invalid")
            information_judgment = {
                "level": level,
                "reason": reason,
                "recommended_route": route,
                "question_id": turn.question_id,
                "answer_id": turn.answer_id,
            }
        for index, raw_item in enumerate(observations):
            if not isinstance(raw_item, Mapping):
                raise ToolExecutionError("invalid_observation", "each observation must be an object")
            effect = raw_item.get("effect", "ambiguous")
            quote_start, quote_end = self._quote_span(
                answer,
                raw_item.get("source_quote"),
            )
            try:
                scope = tuple(raw_item.get("candidate_scope", SOCIONICS_TYPES))
            except TypeError as exc:
                raise ToolExecutionError("invalid_observation", "candidate_scope must be a list") from exc
            digest = hashlib.sha256(
                f"{self.state.run_id}\0{turn.turn_id}\0{call_id}\0{index}".encode("utf-8")
            ).hexdigest()[:20]
            try:
                evidence = EvidenceItem.from_dict(
                    {
                        "evidence_id": f"ev_{digest}",
                        "answer_id": turn.answer_id,
                        "observation": raw_item.get("observation"),
                        "effect": effect,
                        "candidate_scope": list(scope),
                        "alternative_explanations": raw_item.get("alternative_explanations", ()),
                        "strength": raw_item.get("strength", "moderate"),
                        "source_start": quote_start,
                        "source_end": quote_end,
                    }
                )
            except (SchemaError, ValidationError, TypeError) as exc:
                raise ToolExecutionError("invalid_observation", "observation does not satisfy evidence schema") from exc
            if evidence.evidence_id in self.state.evidence_ledger:
                raise ToolExecutionError("duplicate_evidence", "generated evidence ID already exists")
            pending_evidence.append(evidence)
            # ``language_signals`` remains a read/restore compatibility path
            # for pre-v5 local checkpoints and hand-authored fixtures. It is
            # absent from the provider schema, so new model turns can only
            # supply observable feature IDs.
            legacy_signals = raw_item.get("language_signals", ())
            raw_features = raw_item.get("observable_features", ())
            if legacy_signals and raw_features:
                raise ToolExecutionError("invalid_observable_features", "provide observable_features only")
            if legacy_signals:
                if isinstance(legacy_signals, (str, bytes)) or not isinstance(legacy_signals, Sequence):
                    raise ToolExecutionError("invalid_language_signals", "language_signals must be a list")
                for signal_index, raw_signal in enumerate(legacy_signals):
                    if not isinstance(raw_signal, Mapping):
                        raise ToolExecutionError("invalid_language_signal", "each language signal must be an object")
                    try:
                        signal = QuadraSignal.from_dict(raw_signal)
                    except (SchemaError, ValidationError, TypeError) as exc:
                        raise ToolExecutionError("invalid_language_signal", "language signal is invalid") from exc
                    signal_id = hashlib.sha256(
                        f"{self.state.run_id}\0{turn.turn_id}\0{call_id}\0{index}\0legacy\0{signal_index}".encode("utf-8")
                    ).hexdigest()[:20]
                    signal = QuadraSignal(
                        axis_id=signal.axis_id,
                        polarity=signal.polarity,
                        strength=signal.strength,
                        source_question_id=turn.question_id,
                        source_answer_id=turn.answer_id,
                        signal_id=f"qs_{signal_id}",
                    )
                    pending_quadra_signals.append((signal.signal_id or f"qs_{signal_id}", signal))
            if raw_features is None or isinstance(raw_features, (str, bytes)) or not isinstance(raw_features, Sequence):
                raise ToolExecutionError("invalid_observable_features", "observable_features must be a list")
            for feature_index, raw_feature in enumerate(raw_features):
                if not isinstance(raw_feature, Mapping):
                    raise ToolExecutionError("invalid_observable_feature", "each observable feature must be an object")
                if set(raw_feature) - {"feature_id", "strength"}:
                    raise ToolExecutionError("invalid_observable_feature", "observable feature contains unsupported fields")
                feature_id = raw_feature.get("feature_id")
                strength = raw_feature.get("strength", "moderate")
                if not isinstance(feature_id, str):
                    raise ToolExecutionError("invalid_observable_feature", "observable feature_id is invalid")
                try:
                    signal = quadra_rules.signal_for_feature(
                        feature_id,
                        strength=strength,
                        source_question_id=turn.question_id,
                        source_answer_id=turn.answer_id,
                    )
                except (SchemaError, ValidationError, TypeError) as exc:
                    raise ToolExecutionError("invalid_observable_feature", "observable feature is not registered") from exc
                signal_id = hashlib.sha256(
                    f"{self.state.run_id}\0{turn.turn_id}\0{call_id}\0{index}\0{feature_index}".encode("utf-8")
                ).hexdigest()[:20]
                signal = QuadraSignal(
                    axis_id=signal.axis_id,
                    polarity=signal.polarity,
                    strength=signal.strength,
                    source_question_id=turn.question_id,
                    source_answer_id=turn.answer_id,
                    signal_id=f"qs_{signal_id}",
                    feature_id=signal.feature_id,
                )
                pending_quadra_signals.append((signal.signal_id or f"qs_{signal_id}", signal))
            raw_information = raw_item.get("information_features", ())
            if raw_information is None or isinstance(raw_information, (str, bytes)) or not isinstance(raw_information, Sequence):
                raise ToolExecutionError("invalid_information_features", "information_features must be a list")
            for feature_index, raw_feature in enumerate(raw_information):
                if not isinstance(raw_feature, Mapping) or set(raw_feature) - {"feature_id", "strength"}:
                    raise ToolExecutionError("invalid_information_feature", "information feature is invalid")
                try:
                    signal = information_rules.signal(
                        raw_feature.get("feature_id"),
                        strength=raw_feature.get("strength", "moderate"),
                        source_question_id=turn.question_id,
                        source_answer_id=turn.answer_id,
                    )
                except (SchemaError, ValidationError, TypeError) as exc:
                    raise ToolExecutionError("invalid_information_feature", "information feature is not registered") from exc
                signal_id = hashlib.sha256(
                    f"{self.state.run_id}\0{turn.turn_id}\0{call_id}\0{index}\0info\0{feature_index}".encode("utf-8")
                ).hexdigest()[:20]
                signal = InformationSignal(
                    feature_id=signal.feature_id,
                    strength=signal.strength,
                    source_question_id=turn.question_id,
                    source_answer_id=turn.answer_id,
                    signal_id=f"is_{signal_id}",
                )
                pending_information_signals.append((signal.signal_id or f"is_{signal_id}", signal))

        for evidence in pending_evidence:
            self.state.evidence_ledger[evidence.evidence_id] = evidence
        for signal_id, signal in pending_quadra_signals:
            if signal_id in self.state.quadra_signal_ledger:
                raise ToolExecutionError("duplicate_language_signal", "generated language signal ID already exists")
            self.state.quadra_signal_ledger[signal_id] = signal.to_dict()
        for signal_id, signal in pending_information_signals:
            if signal_id in self.state.information_signal_ledger:
                raise ToolExecutionError("duplicate_information_signal", "generated information signal ID already exists")
            self.state.information_signal_ledger[signal_id] = signal.to_dict()
        # A turn without any information-element feature is low-information;
        # a turn with at least one feature resets the consecutive streak. This
        # is deliberately a coarse routing signal, not negative evidence.
        if information_judgment is not None:
            self.state.information_answer_streak = (
                self.state.information_answer_streak + 1
                if information_judgment["level"] == "low"
                else 0
            )
            self.state.information_judgment_history.append(deepcopy(information_judgment))
        else:
            self.state.information_answer_streak = (
                0 if pending_information_signals else self.state.information_answer_streak + 1
            )
        by_index = {index: evidence.evidence_id for index, evidence in enumerate(pending_evidence)}

        if "candidate_changes" in arguments:
            raise ToolExecutionError(
                "model_candidate_updates_forbidden",
                "candidate evidence links and score updates are computed by the runtime",
            )
        updates: list[CandidateUpdate] = []
        scoring_rules = getattr(self.policy, "scoring_rules", None)
        derive_score = getattr(scoring_rules, "derive_system_score_delta", None)
        apply_scoring = getattr(scoring_rules, "apply_candidate_updates", None)
        if not callable(derive_score) or not callable(apply_scoring):
            raise ToolExecutionError("scoring_unavailable", "single-turn protocol requires system scoring rules")
        by_candidate: dict[str, list[EvidenceItem]] = {}
        for evidence in pending_evidence:
            if evidence.effect == "ambiguous":
                continue
            for candidate_type in evidence.candidate_scope:
                by_candidate.setdefault(candidate_type, []).append(evidence)
        for candidate_type in SOCIONICS_TYPES:
            referenced = by_candidate.get(candidate_type, [])
            if not referenced:
                continue
            updates.append(
                CandidateUpdate(
                    candidate_type=candidate_type,
                    reason="System-derived from current-turn evidence scope.",
                    support_evidence_ids=tuple(
                        evidence.evidence_id
                        for evidence in referenced
                        if evidence.effect == "supports"
                    ),
                    counter_evidence_ids=tuple(
                        evidence.evidence_id
                        for evidence in referenced
                        if evidence.effect == "contradicts"
                    ),
                    score_delta=derive_score(referenced),
                )
            )

        try:
            score_result = apply_scoring(
                self.state,
                tuple(updates),
                call_id=call_id,
                # A repair attempt is a model transaction, not a new
                # assessment turn.  Keep candidate revision metadata aligned
                # with the one answered question even when the model needed
                # one or two validation repairs.
                turn=len(self.state.turn_history) + 1
                if self._single_turn
                else len(self.state.tool_call_log) + 1,
            ) if updates else {"changed_candidate_types": [], "revisions": [], "score_applications": []}
        except (SchemaError, ValidationError, TypeError) as exc:
            code = getattr(exc, "code", None) or "invalid_candidate_update"
            message = getattr(exc, "public_message", None) or "candidate change is invalid"
            raise ToolExecutionError(code, message, {"field": "observations"}) from exc

        try:
            ranking = validate_candidate_ranking(
                arguments.get("candidate_order", arguments.get("ranking")),
                require_complete=True,
            )
        except (SchemaError, ValidationError, TypeError) as exc:
            raise ToolExecutionError(
                "invalid_ranking",
                "candidate_order must rank all 16 types",
                {"field": "candidate_order"},
            ) from exc
        rationale = _safe_text(arguments.get("ranking_rationale"), "ranking_rationale")
        raw_open = _as_list(arguments.get("open_discriminations", ()), "open_discriminations")
        open_discriminations: list[str] = []
        for item in raw_open:
            open_discriminations.append(_safe_text(item, "open_discrimination"))
        raw_stop = arguments.get("agent_would_stop", False)
        if not isinstance(raw_stop, bool):
            raise ToolExecutionError("invalid_arguments", "agent_would_stop must be boolean")
        stop_rationale = arguments.get("stop_rationale")
        if stop_rationale is not None:
            stop_rationale = _safe_text(stop_rationale, "stop_rationale")
        if raw_stop and stop_rationale is None:
            raise ToolExecutionError("invalid_arguments", "agent_would_stop requires stop_rationale")
        raw_next = arguments.get("next_question")
        next_question: dict[str, Any] | None = None
        if raw_next is not None:
            if not isinstance(raw_next, Mapping):
                raise ToolExecutionError(
                    "invalid_next_question",
                    "next_question must be an object or null",
                    {"field": "next_question"},
                )
            try:
                next_id = normalize_question_id(raw_next.get("question_id"))
            except (SchemaError, ValidationError, TypeError) as exc:
                raise ToolExecutionError(
                    "invalid_next_question",
                    "next_question.question_id is invalid",
                    {"field": "next_question.question_id"},
                ) from exc
            next_intent = self._turn_intent(raw_next.get("discrimination_intent"), field_name="next_question.discrimination_intent")
            next_question = {
                "question_id": next_id,
                "discrimination_intent": next_intent,
            }

        # The ranking and current-answer bookkeeping happen in the same
        # transaction as evidence and score application.  Policy validation
        # decides whether the proposal is accepted and whether the current
        # turn moves to history.
        self.state.candidate_ranking = list(ranking)
        self.state.ranking_rationale = rationale
        self.state.open_discriminations = open_discriminations
        if self.state.quadra_signal_ledger:
            try:
                assessment = QuadraRules().evaluate(
                    self.state.quadra_signal_ledger.values(),
                    candidate_ranking=ranking,
                )
            except (SchemaError, ValidationError, TypeError) as exc:
                raise ToolExecutionError("invalid_quadra_assessment", "Quadra signals could not be evaluated") from exc
            previous_assessment = self.state.quadra_assessment
            next_assessment = assessment.to_dict()
            self.state.quadra_assessment = next_assessment
            if assessment.conflict_reasons and next_assessment != previous_assessment:
                self.state.quadra_conflict_history.append(next_assessment)
        if self.state.information_signal_ledger or self.state.information_answer_streak:
            try:
                information_assessment = InformationTheoryRules().assess(
                    self.state.information_signal_ledger.values(),
                    answered_routes=(
                        item.get("route")
                        for item in self.state.information_assessment.get("history", ())
                    ) if isinstance(self.state.information_assessment, Mapping) else (),
                    low_information_streak=self.state.information_answer_streak,
                ).to_dict()
            except (SchemaError, ValidationError, TypeError) as exc:
                raise ToolExecutionError("invalid_information_assessment", "information features could not be evaluated") from exc
                if information_judgment is not None:
                    information_assessment["model_judgment"] = deepcopy(information_judgment)
                self.state.information_assessment = information_assessment
        self.state.agent_would_stop = raw_stop
        self.state.agent_stop_rationale = stop_rationale
        turn.evidence_ids = [evidence.evidence_id for evidence in pending_evidence]
        turn.decision_call_id = call_id
        turn.next_question_id = None if next_question is None else next_question["question_id"]
        return {
            "status": "decision_submitted",
            "turn_id": turn.turn_id,
            "question_id": turn.question_id,
            "answer_id": turn.answer_id,
            "evidence_ids": list(turn.evidence_ids),
            "quadra_signal_ids": [signal_id for signal_id, _signal in pending_quadra_signals],
            "quadra_assessment": deepcopy(self.state.quadra_assessment),
            "information_signal_ids": [signal_id for signal_id, _signal in pending_information_signals],
            "information_assessment": deepcopy(self.state.information_assessment),
            "information_judgment": deepcopy(information_judgment),
            "changed_candidate_types": list(score_result.get("changed_candidate_types", ())),
            "score_applications": list(score_result.get("score_applications", ())),
            "candidate_order": list(ranking),
            "open_discriminations": list(open_discriminations),
            "next_question": next_question,
            "agent_would_stop": raw_stop,
        }

    def _finish_single_turn(self, call: ToolCall, result: Mapping[str, Any]) -> dict[str, Any]:
        """Apply policy's next-turn decision and resolve only that one answer."""

        normalized = deepcopy(dict(result))
        turn = self.state.current_turn
        if self.state.phase != "awaiting_answers" and turn is not None and turn.status == "awaiting_answer":
            raise ToolExecutionError("invalid_turn_state", "next turn is awaiting an answer but phase is inconsistent")
        if turn is None or turn.status != "awaiting_answer":
            return normalized
        normalized["next_question_id"] = turn.question_id
        normalized["next_question"] = {
            "question_id": turn.question_id,
            "question": self.question_bank.get(turn.question_id).to_dict(),
        }
        resolved = self._resolve_single_turn_answer(turn)
        normalized["next_question_status"] = "answered" if resolved else "awaiting_answer"
        # Do not put the next answer into the previous decision's tool result.
        # The next stateless model request obtains it from the current turn
        # projection, preventing future answers from leaking into this turn.
        return normalized

    def _tool_inspect_state(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        view = arguments.get("view") or "summary"
        if view not in {"summary", "detail"}:
            raise ToolExecutionError("invalid_arguments", "view must be summary or detail")
        result: dict[str, Any] = {
            "phase": self.state.phase,
            "question_budget": self.state.question_budget,
            "answered_question_ids": list(self.state.answered_question_ids),
            "pending_question_ids": list(self.state.pending_question_ids),
            "remaining_question_ids": list(self._remaining_ids()),
            "candidate_ranking": list(self.state.candidate_ranking),
            "candidate_count": len(self.state.candidate_ledger),
            "evidence_count": len(self.state.evidence_ledger),
            "evidence_ids": list(self.state.evidence_ledger),
            "answered_answer_ids": list(self.state.answered_answer_ids),
            "open_discriminations": list(self.state.open_discriminations),
            "agent_would_stop": self.state.agent_would_stop,
        }
        policy_summary = self.policy.state_summary(self.state)
        if not isinstance(policy_summary, Mapping):
            raise ToolExecutionError("invalid_policy_state", "policy state summary must be an object")
        result.update(deepcopy(dict(policy_summary)))
        if view == "detail":
            candidate_ledger = [
                candidate.to_dict(include_reasoning=True)
                for candidate in self.state.candidate_ledger.values()
            ]
            result["candidate_ledger"] = (
                _strip_full_replay_scoring(candidate_ledger)
                if self._uses_full_replay_policy()
                else candidate_ledger
            )
            result["evidence_ledger"] = [
                evidence.to_dict(include_reasoning=True)
                for evidence in self.state.evidence_ledger.values()
            ]
            result["ranking_rationale"] = self.state.ranking_rationale
            result["agent_stop_rationale"] = self.state.agent_stop_rationale
        return result

    def _tool_list_remaining_questions(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        return {
            "questionnaire_version": self.question_bank.version,
            "questions": [
                self.question_bank.get(question_id).to_dict()
                for question_id in self._remaining_ids()
            ],
        }

    def _tool_get_answer_refs(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        question_ids = self._question_ids(arguments.get("question_ids"))
        answers = self._read_visible_answers(question_ids)
        return {
            "question_ids": list(question_ids),
            "answers": [answer.to_public_dict(include_text=True) for answer in answers],
        }

    def _tool_ask_questions(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        if self.state.pending_question_ids or self.state.phase == "awaiting_answers":
            raise ToolExecutionError("answers_pending", "cannot ask another batch while answers are pending")
        question_ids = self._question_ids(arguments.get("question_ids"))
        remaining = set(self._remaining_ids())
        if not set(question_ids) <= remaining:
            raise ToolExecutionError("question_not_available", "question is missing or already used")
        first_batch = not self.state.asked_question_ids and not self.state.answered_question_ids
        limit = self.initial_batch_size if first_batch else self.max_batch_size
        if len(question_ids) > limit:
            raise ToolExecutionError("batch_too_large", "question batch exceeds the frozen runtime limit")
        raw_intent = arguments.get("discrimination_intent")
        if not isinstance(raw_intent, Mapping):
            raise ToolExecutionError("missing_intent", "question batch requires discrimination_intent")
        try:
            intent = DiscriminationIntent.from_dict(raw_intent)
        except (SchemaError, ValidationError, TypeError) as exc:
            raise ToolExecutionError("invalid_intent", "discrimination_intent is invalid") from exc

        # Validate every condition before asking the source.  An invalid call
        # therefore cannot accidentally expose any answer text.
        self._last_batch_question_ids = question_ids
        try:
            values = self.answer_source.get_answers(question_ids)
        except AnswersPending as exc:
            if tuple(exc.question_ids) != question_ids:
                raise ToolExecutionError("answer_source_mismatch", "live source pending batch differs") from exc
            self.state.asked_question_ids.extend(question_ids)
            self.state.pending_question_ids.extend(question_ids)
            self.state.phase = "awaiting_answers"
            return {
                "status": "awaiting_answers",
                "question_ids": list(question_ids),
                "discrimination_intent": intent.to_dict(include_reasoning=True),
            }
        except (SchemaError, ValidationError, KeyError) as exc:
            raise ToolExecutionError("answer_source_error", "answer source rejected the question batch") from exc
        if values is None:
            self.state.asked_question_ids.extend(question_ids)
            self.state.pending_question_ids.extend(question_ids)
            self.state.phase = "awaiting_answers"
            return {"status": "awaiting_answers", "question_ids": list(question_ids)}
        answers = tuple(values)
        if len(answers) != len(question_ids) or {answer.question_id for answer in answers} != set(question_ids):
            raise ToolExecutionError("answer_source_mismatch", "answer source returned an unexpected batch")
        by_question = {answer.question_id: answer for answer in answers}
        answer_ids = [by_question[question_id].answer_id for question_id in question_ids]
        if len(answer_ids) != len(set(answer_ids)) or set(answer_ids) & set(self.state.answered_answer_ids):
            raise ToolExecutionError("answer_source_mismatch", "answer source returned duplicate answer IDs")
        self.state.asked_question_ids.extend(question_ids)
        self.state.answered_question_ids.extend(question_ids)
        self.state.answered_answer_ids.extend(by_question[question_id].answer_id for question_id in question_ids)
        self.state.phase = "analyzing"
        return {
            "status": "answered",
            "question_ids": list(question_ids),
            "answer_ids": [by_question[question_id].answer_id for question_id in question_ids],
            "answers": [by_question[question_id].to_public_dict(include_text=True) for question_id in question_ids],
        }

    def _tool_record_observations(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        raw_items = arguments.get("observations", arguments.get("items"))
        items = _as_list(raw_items, "observations")
        if not items:
            raise ToolExecutionError("invalid_arguments", "observations must not be empty")
        known_answers = set(self.state.answered_answer_ids)
        pending: list[EvidenceItem] = []
        for index, raw_item in enumerate(items):
            if not isinstance(raw_item, Mapping):
                raise ToolExecutionError("invalid_arguments", "each observation must be an object")
            answer_id = raw_item.get("answer_id")
            if not isinstance(answer_id, str) or answer_id not in known_answers:
                raise ToolExecutionError("unverifiable_evidence", "observation cites an unavailable answer")
            candidate_scope = raw_item.get("candidate_scope", raw_item.get("candidates", SOCIONICS_TYPES))
            try:
                scope = tuple(candidate_scope)
            except TypeError as exc:
                raise ToolExecutionError("invalid_arguments", "candidate_scope must be a list") from exc
            digest = hashlib.sha256(
                f"{self.state.run_id}\0{call_id}\0{index}\0{answer_id}".encode("utf-8")
            ).hexdigest()[:20]
            source_span = raw_item.get("source_span")
            source_start = raw_item.get("source_start")
            source_end = raw_item.get("source_end")
            if isinstance(source_span, Mapping):
                source_start = source_span.get("start", source_start)
                source_end = source_span.get("end", source_end)
            elif isinstance(source_span, Sequence) and not isinstance(source_span, (str, bytes)) and len(source_span) == 2:
                source_start, source_end = source_span
            try:
                evidence = EvidenceItem.from_dict(
                    {
                        "evidence_id": f"ev_{digest}",
                        "answer_id": answer_id,
                        "observation": raw_item.get("observation"),
                        "effect": raw_item.get("effect", "ambiguous"),
                        "candidate_scope": list(scope),
                        "alternative_explanations": raw_item.get("alternative_explanations", raw_item.get("alternatives", ())),
                        "strength": raw_item.get("strength", "moderate"),
                        "source_start": source_start,
                        "source_end": source_end,
                    }
                )
            except (SchemaError, ValidationError, TypeError) as exc:
                raise ToolExecutionError("invalid_observation", "observation does not satisfy evidence schema") from exc
            question_by_answer = dict(zip(self.state.answered_answer_ids, self.state.answered_question_ids))
            source_answer = self._read_visible_answers((question_by_answer[answer_id],))[0]
            if source_start is not None and source_start > len(source_answer.text):
                raise ToolExecutionError("invalid_source_span", "source span starts outside the cited answer")
            if source_end is not None and source_end > len(source_answer.text):
                raise ToolExecutionError("invalid_source_span", "source span ends outside the cited answer")
            if evidence.evidence_id in self.state.evidence_ledger:
                raise ToolExecutionError("duplicate_evidence", "generated evidence ID already exists")
            pending.append(evidence)
        for evidence in pending:
            self.state.evidence_ledger[evidence.evidence_id] = evidence
        self.state.phase = "analyzing"
        return {
            "evidence_ids": [evidence.evidence_id for evidence in pending],
            "count": len(pending),
        }

    def _validate_candidate_transition(self, update: CandidateUpdate) -> None:
        candidate = self.state.candidate_ledger.get(update.candidate_type)
        if candidate is None:
            raise ToolExecutionError("unknown_candidate", "candidate type is not in the 16-type ledger")
        refs = set(update.support_evidence_ids) | set(update.counter_evidence_ids)
        if set(update.support_evidence_ids) & set(update.counter_evidence_ids):
            raise ToolExecutionError("conflicting_evidence_use", "one evidence item cannot be both support and counterevidence")
        if not refs <= set(self.state.evidence_ledger):
            raise ToolExecutionError("unknown_evidence", "candidate update cites unknown evidence")
        for evidence_id in refs:
            evidence = self.state.evidence_ledger[evidence_id]
            if update.candidate_type not in evidence.candidate_scope:
                raise ToolExecutionError("evidence_scope_mismatch", "candidate is outside the cited evidence scope")
        if any(self.state.evidence_ledger[evidence_id].effect != "supports" for evidence_id in update.support_evidence_ids):
            raise ToolExecutionError("evidence_effect_mismatch", "support evidence must have a supports effect")
        if any(self.state.evidence_ledger[evidence_id].effect != "contradicts" for evidence_id in update.counter_evidence_ids):
            raise ToolExecutionError("evidence_effect_mismatch", "counterevidence must have a contradicts effect")
        if update.score_delta > 0 and not update.support_evidence_ids:
            raise ToolExecutionError("score_evidence_mismatch", "a positive score delta requires support evidence")
        if update.score_delta < 0 and not update.counter_evidence_ids:
            raise ToolExecutionError("score_evidence_mismatch", "a negative score delta requires counterevidence")
        previously_used = set(candidate.support_evidence_ids) | set(candidate.counter_evidence_ids)
        if update.score_delta and refs <= previously_used:
            raise ToolExecutionError("already_scored_evidence", "a score delta requires newly attached evidence")
        next_status = update.status or candidate.status
        next_tier = update.tier or candidate.tier
        state_change = (
            next_status != candidate.status
            or next_tier != candidate.tier
            or update.score_delta != 0
        )
        if state_change and not refs:
            raise ToolExecutionError("ungrounded_update", "candidate state changes require evidence")
        if state_change and not update.reason:
            raise ToolExecutionError("unjustified_update", "candidate state changes require a reason")
        if candidate.status == "soft_excluded" and next_status not in {"soft_excluded", "reintroduced"}:
            raise ToolExecutionError("invalid_recovery", "soft-excluded candidates need explicit reintroduction")
        if candidate.status not in {"soft_excluded", "reintroduced"} and next_status == "reintroduced":
            raise ToolExecutionError("invalid_recovery", "reintroduced requires a prior soft exclusion")

    def _tool_revise_candidates(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        raw_changes = arguments.get("changes", arguments.get("updates"))
        changes = _as_list(raw_changes, "changes")
        if not changes:
            raise ToolExecutionError("invalid_arguments", "changes must not be empty")
        updates: list[CandidateUpdate] = []
        seen: set[str] = set()
        for raw_change in changes:
            if not isinstance(raw_change, Mapping):
                raise ToolExecutionError("invalid_arguments", "each candidate change must be an object")
            try:
                update = CandidateUpdate.from_dict(raw_change)
            except (SchemaError, ValidationError, TypeError) as exc:
                raise ToolExecutionError("invalid_candidate_update", "candidate change is invalid") from exc
            if update.candidate_type in seen:
                raise ToolExecutionError("duplicate_candidate_update", "candidate may be changed once per call")
            seen.add(update.candidate_type)
            updates.append(update)

        # Scoring policies hand the complete mutation to the shared domain
        # rules.  The rules validate every update before mutating anything,
        # append score applications, and enforce candidate×answer idempotency
        # inside this executor transaction.  BaseFullReplay continues through
        # the legacy non-scoring transition below for compatibility.
        scoring_rules = getattr(self.policy, "scoring_rules", None)
        apply_scoring = getattr(scoring_rules, "apply_candidate_updates", None)
        if callable(apply_scoring):
            try:
                return apply_scoring(
                    self.state,
                    tuple(updates),
                    call_id=call_id,
                    turn=len(self.state.tool_call_log) + 1,
                )
            except (SchemaError, ValidationError, TypeError) as exc:
                code = getattr(exc, "code", None)
                message = getattr(exc, "public_message", None)
                if not isinstance(code, str) or not code:
                    code = "invalid_candidate_update"
                if not isinstance(message, str) or not message:
                    message = "candidate change is invalid"
                raise ToolExecutionError(code, message) from exc

        for update in updates:
            self._validate_candidate_transition(update)

        changed: list[str] = []
        revisions: list[dict[str, Any]] = []
        turn = len(self.state.tool_call_log) + 1
        for update in updates:
            candidate = self.state.candidate_ledger[update.candidate_type]
            before = candidate.clone()
            for evidence_id in update.support_evidence_ids:
                if evidence_id not in candidate.support_evidence_ids:
                    candidate.support_evidence_ids.append(evidence_id)
            for evidence_id in update.counter_evidence_ids:
                if evidence_id not in candidate.counter_evidence_ids:
                    candidate.counter_evidence_ids.append(evidence_id)
            if update.status is not None:
                candidate.status = update.status
            if update.tier is not None:
                candidate.tier = update.tier
            if update.unresolved_questions:
                candidate.unresolved_questions = list(dict.fromkeys(update.unresolved_questions))
            if update.reason is not None:
                candidate.exclusion_reason = update.reason
            if update.score_delta:
                candidate.score += update.score_delta
            candidate.last_updated_turn = turn
            if candidate.to_dict(include_reasoning=True) != before.to_dict(include_reasoning=True):
                changed.append(candidate.candidate_type)
                revision = {
                    "turn_index": turn,
                    "candidate_type": candidate.candidate_type,
                    "before_status": before.status,
                    "after_status": candidate.status,
                    "before_tier": before.tier,
                    "after_tier": candidate.tier,
                    "before_score": before.score,
                    "after_score": candidate.score,
                    "score_delta": update.score_delta,
                    "evidence_ids": sorted(
                        set(update.support_evidence_ids) | set(update.counter_evidence_ids)
                    ),
                    "reason": update.reason,
                    "tool_call_id": call_id,
                }
                self.state.revision_history.append(revision)
                revisions.append(revision)
        self.state.phase = "analyzing"
        return {"changed_candidate_types": changed, "revisions": revisions}

    def _tool_set_current_ranking(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        raw_order = arguments.get("candidate_order", arguments.get("ranking"))
        values = _as_list(raw_order, "candidate_order")
        if len(values) < 4 or len(values) > len(SOCIONICS_TYPES):
            raise ToolExecutionError("invalid_ranking", "candidate_order must contain 4..16 types")
        if any(not isinstance(candidate, str) or candidate not in SOCIONICS_TYPES for candidate in values):
            raise ToolExecutionError("invalid_ranking", "candidate_order contains an unknown type")
        if len(set(values)) != len(values):
            raise ToolExecutionError("invalid_ranking", "candidate_order contains duplicates")
        rationale = _safe_text(arguments.get("rationale"), "rationale")
        previous = tuple(self.state.candidate_ranking)
        ranking = tuple(values)
        self.state.candidate_ranking = list(ranking)
        self.state.ranking_rationale = rationale
        self.state.stability_counter = self.state.stability_counter + 1 if previous == ranking else 1
        self.state.phase = "selecting_followup" if self._remaining_ids() else "finalizing"
        return {
            "candidate_order": list(ranking),
            "complete": len(ranking) == len(SOCIONICS_TYPES),
            "stability_counter": self.state.stability_counter,
        }

    def _tool_record_open_discriminations(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        raw_items = arguments.get("items", arguments.get("open_discriminations"))
        items = _as_list(raw_items, "items")
        normalized: list[str] = []
        for item in items:
            if isinstance(item, Mapping):
                item = item.get("summary", item.get("question", ""))
            normalized.append(_safe_text(item, "open_discrimination"))
        self.state.open_discriminations = normalized
        self.state.phase = "selecting_followup" if self._remaining_ids() else "finalizing"
        return {"open_discriminations": list(normalized), "count": len(normalized)}

    def _tool_propose_stop(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        reason = _safe_text(arguments.get("reason"), "reason")
        self.state.agent_would_stop = True
        self.state.agent_stop_rationale = reason
        if self.state.first_would_stop_question_count is None:
            self.state.first_would_stop_question_count = len(self.state.answered_question_ids)
        return {
            "would_stop": True,
            "answered_question_count": len(self.state.answered_question_ids),
        }

    def _tool_finalize_assessment(self, arguments: dict[str, Any], *, call_id: str) -> dict[str, Any]:
        raw_order = arguments.get("candidate_order", arguments.get("ranking"))
        values = _as_list(raw_order, "candidate_order")
        try:
            ranking = validate_candidate_ranking(values, require_complete=True)
        except (SchemaError, ValidationError, TypeError) as exc:
            raise ToolExecutionError("incomplete_ranking", "finalization requires a complete explicit ranking") from exc
        raw_uncertainty = arguments.get("uncertainty", arguments.get("key_uncertainties", ()))
        uncertainty = []
        for item in _as_list(raw_uncertainty, "uncertainty") if raw_uncertainty is not None else []:
            if isinstance(item, Mapping):
                item = item.get("summary", item.get("question", ""))
            uncertainty.append(_safe_text(item, "uncertainty"))
        requested_reason = arguments.get("stop_reason")
        if requested_reason is not None:
            requested_reason = _safe_text(requested_reason, "stop_reason")
        self.state.candidate_ranking = list(ranking)
        self.state.ranking_rationale = self.state.ranking_rationale or "Final explicit candidate ranking."
        self.state.open_discriminations = uncertainty
        self.state.stop_reason = requested_reason or (
            "insufficient_information" if uncertainty else "all_24_completed"
        )
        self.state.phase = "completed"
        ranked = self.state.ranked_candidates()
        report = FinalReport(
            candidate_ranking=ranking,
            top_candidates=ranked[:4],
            excluded_candidates=tuple(candidate for candidate in ranked if candidate.status == "soft_excluded"),
            key_uncertainties=tuple(uncertainty),
            recommended_followups=tuple(uncertainty),
            stop_reason=self.state.stop_reason,
            synthetic=self.state.synthetic,
        )
        return {"report": report.to_dict(include_reasoning=True), "status": "completed"}


__all__ = [
    "AnswerSource",
    "AnswersPending",
    "LiveAnswerSource",
    "ReplayAnswerSource",
    "SINGLE_TURN_TOOL_NAMES",
    "single_turn_tool_definitions",
    "TOOL_NAMES",
    "ToolCall",
    "ToolExecutionError",
    "ToolExecutor",
    "ToolResult",
    "tool_definitions",
]
