"""Provider-neutral runners for the B0/B1 full-questionnaire baselines."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Mapping

from .adapters import BaselineAdapter, BaselineRequest, BaselineResponse
from .errors import SchemaError
from .protocol import frozen_protocol
from .schemas import AgentCase, QuestionBank, derive_run_id


@dataclass(frozen=True, slots=True)
class BaselineResult:
    run_id: str
    baseline_id: str
    model_version: str
    response: BaselineResponse
    telemetry: Mapping[str, int | float] = field(default_factory=dict)

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "baseline_id": self.baseline_id,
            "model_version": self.model_version,
            "response": self.response.to_dict(include_reasoning=include_reasoning),
            "telemetry": dict(self.telemetry),
        }


def run_baseline(
    case: AgentCase,
    adapter: BaselineAdapter,
    question_bank: QuestionBank,
    *,
    baseline_id: str = "B0",
    include_protocol: bool = False,
    run_id: str | None = None,
) -> BaselineResult:
    """Run B0/B1 with full answers while keeping labels outside the request."""

    if baseline_id not in {"B0", "B1"}:
        raise ValueError("baseline_id must be B0 or B1")
    if case.questionnaire_version != question_bank.version:
        raise ValueError("case questionnaire version does not match question bank")
    if {answer.question_id for answer in case.answers} != {question.question_id for question in question_bank.questions}:
        raise ValueError("baseline requires a complete 24Q case")
    resolved_run_id = run_id or derive_run_id(case.respondent_id, nonce=baseline_id)
    request = BaselineRequest(
        run_id=resolved_run_id,
        respondent_id=case.respondent_id,
        questions=question_bank.questions,
        answers=case.answers,
        protocol_text=frozen_protocol() if include_protocol else None,
    )
    try:
        started = time.perf_counter()
        raw = adapter.classify(request)
        response = raw if isinstance(raw, BaselineResponse) else BaselineResponse.from_dict(raw)
    except (SchemaError, TypeError, ValueError) as exc:
        raise SchemaError(f"invalid {baseline_id} response: {type(exc).__name__}") from exc
    telemetry: dict[str, int | float] = {
        "model_turns": 1,
        "http_attempts": 1,
        "latency_ms": round((time.perf_counter() - started) * 1000, 3),
    }
    usage = getattr(adapter, "last_usage", None)
    if isinstance(usage, Mapping):
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            if isinstance(usage.get(key), int) and not isinstance(usage.get(key), bool):
                telemetry[key] = int(usage[key])
    return BaselineResult(
        run_id=resolved_run_id,
        baseline_id=baseline_id,
        model_version=str(getattr(adapter, "model_version", type(adapter).__name__)),
        response=response,
        telemetry=telemetry,
    )


__all__ = ["BaselineResult", "run_baseline"]
