"""Model-provider seams and deterministic adapters used by tests.

Adapters are intentionally tiny.  A production integration can implement
``AgentAdapter.step`` with an SDK call, while the controller remains
responsible for all safety and state invariants.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from typing import Any, Callable, Mapping, Protocol, Sequence

from .constants import SOCIONICS_TYPES
from .errors import SchemaError
from .schemas import (
    AdapterRequest,
    AgentResponse,
    Answer,
    CandidateState,
    Question,
    validate_candidate_ranking,
)


class AgentAdapter(Protocol):
    """Provider-neutral interface for one A1-skeleton model step."""

    model_version: str

    def step(self, request: AdapterRequest) -> AgentResponse | Mapping[str, Any]:
        """Return a structured response for the visible request."""


class AdapterError(RuntimeError):
    """Raised by an adapter when the provider cannot complete a call."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "adapter_error",
        status_code: int | None = None,
    ) -> None:
        # Adapter messages are deliberately provider-safe: callers may write
        # them to a run artifact, so adapters must not put request bodies,
        # credentials, or participant text here.
        super().__init__(message)
        self.code = code
        self.public_message = message
        # Numeric HTTP status is safe operational metadata.  Keep it separate
        # from the stable error code so telemetry can report it without
        # retaining a provider exception body.
        self.status_code = status_code


@dataclass
class CallableAdapter:
    """Wrap a plain callable as an :class:`AgentAdapter`."""

    function: Callable[[AdapterRequest], AgentResponse | Mapping[str, Any]]
    model_version: str = "callable-adapter"

    def step(self, request: AdapterRequest) -> AgentResponse | Mapping[str, Any]:
        try:
            return self.function(request)
        except Exception as exc:  # provider exceptions are normalized at the boundary
            raise AdapterError(type(exc).__name__) from exc


@dataclass
class ScriptedAdapter:
    """Replay responses in order; useful for controller and recovery tests."""

    responses: Sequence[AgentResponse | Mapping[str, Any]]
    model_version: str = "scripted-adapter"
    requests: list[AdapterRequest] = field(default_factory=list)
    _index: int = 0

    def step(self, request: AdapterRequest) -> AgentResponse | Mapping[str, Any]:
        self.requests.append(request)
        if self._index >= len(self.responses):
            raise AdapterError("scripted adapter exhausted")
        response = self.responses[self._index]
        self._index += 1
        return response


@dataclass
class DeterministicFakeAdapter:
    """A no-network adapter that exercises the complete 24Q protocol.

    It deliberately performs no Socionics classification.  It chooses the
    first available question, emits a neutral evidence record for already
    answered questions, and leaves the 16 candidates intact.  This is a
    plumbing fixture, not a quality baseline.
    """

    model_version: str = "deterministic-fake-v0"
    stop_after_answers: int | None = None
    requests: list[AdapterRequest] = field(default_factory=list)

    def step(self, request: AdapterRequest) -> AgentResponse:
        self.requests.append(request)
        if request.finalization:
            return AgentResponse(
                selected_question_id=None,
                discrimination_intent=None,
                candidate_ranking=SOCIONICS_TYPES,
                agent_would_stop=True,
                stop_rationale="All frozen questions have been replayed.",
            )

        available = request.available_questions
        if not available:
            raise AdapterError("no available question in non-finalization request")
        scope = tuple(candidate.candidate_type for candidate in request.candidate_ledger[:2])
        if not scope:
            scope = SOCIONICS_TYPES[:2]
        evidence: list[dict[str, Any]] = []
        if request.last_answer is not None:
            digest = hashlib.sha256(request.last_answer.answer_id.encode("utf-8")).hexdigest()[:16]
            evidence.append(
                {
                    "evidence_id": f"ev_{digest}",
                    "answer_id": request.last_answer.answer_id,
                    "observation": "A previously selected response is available for review.",
                    "effect": "ambiguous",
                    "candidate_scope": list(scope),
                    "alternative_explanations": ["The response may be topic- or context-dependent."],
                    "strength": "weak",
                }
            )
        should_stop = (
            self.stop_after_answers is not None
            and len(request.known_answers) >= self.stop_after_answers
        )
        return AgentResponse.from_dict(
            {
                "selected_question_id": available[0].question_id,
                "discrimination_intent": {
                    "candidate_scope": list(scope),
                    "observation_target": "Check whether this response distinguishes the current leading candidates.",
                },
                "candidate_ranking": list(SOCIONICS_TYPES),
                "evidence": evidence,
                "agent_would_stop": should_stop,
                "stop_rationale": "The current candidate ranking appears stable." if should_stop else None,
            }
        )


@dataclass(frozen=True, slots=True)
class BaselineRequest:
    """Full-questionnaire input for B0/B1 adapters.

    This request contains all answer text by design, but no reference label,
    source file, or type directory.  It must only be passed to a baseline
    adapter, never to the adaptive controller.
    """

    run_id: str
    respondent_id: str
    questions: tuple[Question, ...]
    answers: tuple[Answer, ...]
    protocol_text: str | None = None


@dataclass(frozen=True, slots=True)
class BaselineResponse:
    # ``candidate_ranking`` is canonical.  ``top_candidates`` is retained as
    # an input/property-compatible alias for early callers, but both values
    # are normalized to the same explicit model-provided order.
    candidate_ranking: tuple[str, ...] = ()
    rationale: str | None = None
    top_candidates: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        ranking = self.candidate_ranking or self.top_candidates
        if self.candidate_ranking and self.top_candidates and self.candidate_ranking != self.top_candidates:
            raise SchemaError("candidate_ranking and top_candidates disagree")
        ranking = validate_candidate_ranking(ranking, require_complete=True)
        object.__setattr__(self, "candidate_ranking", ranking)
        object.__setattr__(self, "top_candidates", ranking)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "BaselineResponse":
        return cls(
            candidate_ranking=tuple(
                value.get("candidate_ranking", value.get("top_candidates", value.get("candidates", ())))
            ),
            rationale=value.get("rationale"),
        )

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {"candidate_ranking": list(self.candidate_ranking)}
        if include_reasoning and self.rationale is not None:
            result["rationale"] = self.rationale
        return result


class BaselineAdapter(Protocol):
    model_version: str

    def classify(self, request: BaselineRequest) -> BaselineResponse | Mapping[str, Any]:
        """Return a Top-k classification for a complete questionnaire."""


@dataclass
class DeterministicBaselineAdapter:
    """Provider-free ranking fixture for B0/B1 plumbing tests."""

    ranking: tuple[str, ...] = SOCIONICS_TYPES
    model_version: str = "deterministic-baseline-v0"
    requests: list[BaselineRequest] = field(default_factory=list)

    def classify(self, request: BaselineRequest) -> BaselineResponse:
        self.requests.append(request)
        return BaselineResponse(top_candidates=self.ranking)


__all__ = [
    "AdapterError",
    "AgentAdapter",
    "BaselineAdapter",
    "BaselineRequest",
    "BaselineResponse",
    "CallableAdapter",
    "DeterministicBaselineAdapter",
    "DeterministicFakeAdapter",
    "ScriptedAdapter",
]
