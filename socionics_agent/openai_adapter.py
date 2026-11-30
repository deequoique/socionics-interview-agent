"""OpenAI Responses API adapter for the adaptive 24Q controller.

The adapter is stateless between calls: the controller supplies the complete
Agent-visible state on every turn. API keys are read from the environment and
are never included in prompts or results.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Mapping

from . import config
from .adapters import AdapterError, BaselineRequest, BaselineResponse
from .constants import SOCIONICS_TYPES, STATUS_VALUES, STRENGTH_VALUES, TIER_VALUES
from .errors import SchemaError
from .schemas import AdapterRequest, AgentResponse


DEFAULT_OPENAI_MODEL = config.DEFAULT_OPENAI_MODEL
DEFAULT_REASONING_EFFORT = config.DEFAULT_REASONING_EFFORT


def _load_local_env() -> None:
    """Load a local .env without replacing already exported variables.

    Thin alias kept because ``openai_tools_adapter``, ``interview/extractor.py``,
    ``interview/judge.py``, and ``interview/observation_extractor.py`` still
    import this name; the actual loading (and the source-tracking ``describe()``
    needs) now lives in ``config.load_local_env()``. Unlike that shared,
    best-effort helper, this provider-path entry point still hard-fails when
    ``python-dotenv`` is not installed, since building an OpenAI client
    requires it.
    """

    try:
        import dotenv  # noqa: F401
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise AdapterError("python-dotenv is not installed; install the 'openai' project extra") from exc
    config.load_local_env()


def _base_url_from_env() -> str | None:
    """Kept as a thin wrapper: ``interview/extractor.py``, ``interview/judge.py``
    and ``interview/observation_extractor.py`` still import this name."""

    return config.base_url()


def agent_response_json_schema() -> dict[str, Any]:
    """Return the strict JSON Schema used for one model step."""

    type_codes = list(SOCIONICS_TYPES)
    nullable_string = {"type": ["string", "null"]}
    candidate_array = {
        "type": "array",
        "items": {"type": "string", "enum": type_codes},
        "minItems": 1,
        "maxItems": 16,
    }
    string_array = {"type": "array", "items": {"type": "string"}}
    evidence_id_array = {
        "type": "array",
        "items": {"type": "string", "minLength": 1},
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "selected_question_id": {
                "type": ["string", "null"],
                "pattern": r"^q(?:0[1-9]|1[0-9]|2[0-4])$",
            },
            "discrimination_intent": {
                "anyOf": [
                    {"type": "null"},
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "candidate_scope": candidate_array,
                            "observation_target": {"type": "string", "minLength": 1},
                        },
                        "required": ["candidate_scope", "observation_target"],
                    },
                ]
            },
            "candidate_ranking": {
                "type": "array",
                "items": {"type": "string", "enum": type_codes},
                "minItems": 16,
                "maxItems": 16,
            },
            "evidence": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "evidence_id": {"type": "string", "minLength": 1},
                        "answer_id": {"type": "string", "minLength": 1},
                        "observation": {"type": "string", "minLength": 1},
                        "effect": {
                            "type": "string",
                            "enum": ["supports", "contradicts", "ambiguous"],
                        },
                        "candidate_scope": candidate_array,
                        "alternative_explanations": string_array,
                        "strength": {"type": "string", "enum": list(STRENGTH_VALUES)},
                        "source_start": {"type": ["integer", "null"], "minimum": 0},
                        "source_end": {"type": ["integer", "null"], "minimum": 0},
                    },
                    "required": [
                        "evidence_id", "answer_id", "observation", "effect",
                        "candidate_scope", "alternative_explanations", "strength",
                        "source_start", "source_end",
                    ],
                },
            },
            "candidate_updates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "candidate_type": {"type": "string", "enum": type_codes},
                        "status": {"type": ["string", "null"], "enum": [*STATUS_VALUES, None]},
                        "tier": {"type": ["string", "null"], "enum": [*TIER_VALUES, None]},
                        "reason": nullable_string,
                        "support_evidence_ids": evidence_id_array,
                        "counter_evidence_ids": evidence_id_array,
                        "unresolved_questions": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "pattern": r"^q(?:0[1-9]|1[0-9]|2[0-4])$",
                            },
                        },
                    },
                    "required": [
                        "candidate_type", "status", "tier", "reason",
                        "support_evidence_ids", "counter_evidence_ids",
                        "unresolved_questions",
                    ],
                },
            },
            "open_discriminations": string_array,
            "agent_would_stop": {"type": "boolean"},
            "stop_rationale": nullable_string,
        },
        "required": [
            "selected_question_id", "discrimination_intent", "candidate_ranking",
            "evidence", "candidate_updates", "open_discriminations",
            "agent_would_stop", "stop_rationale",
        ],
    }


def _visible_payload(request: AdapterRequest) -> dict[str, Any]:
    """Serialize full Agent-visible state, including auditable reasoning."""

    return {
        "run_id": request.run_id,
        "respondent_id": request.respondent_id,
        "protocol_version": request.protocol_version,
        "question_bank": [question.to_dict() for question in request.question_bank.questions],
        "available_questions": [question.to_dict() for question in request.available_questions],
        "known_answers": [answer.to_public_dict(include_text=True) for answer in request.known_answers],
        "candidate_ledger": [candidate.to_dict(include_reasoning=True) for candidate in request.candidate_ledger],
        "candidate_ranking": list(request.candidate_ranking),
        "evidence_ledger": [evidence.to_dict(include_reasoning=True) for evidence in request.evidence_ledger],
        "open_discriminations": list(request.open_discriminations),
        "last_answer_id": None if request.last_answer is None else request.last_answer.answer_id,
        "finalization": request.finalization,
    }


@dataclass
class OpenAIResponsesAdapter:
    """Call an OpenAI text model with strict schema-constrained output."""

    client: Any
    model: str = DEFAULT_OPENAI_MODEL
    reasoning_effort: str | None = DEFAULT_REASONING_EFFORT
    max_output_tokens: int = 4096

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("OpenAI model must not be empty")
        if self.max_output_tokens < 512:
            raise ValueError("max_output_tokens must be at least 512")

    @property
    def model_version(self) -> str:
        return self.model

    @classmethod
    def from_env(
        cls,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_output_tokens: int | None = None,
    ) -> "OpenAIResponsesAdapter":
        _load_local_env()
        api_key = config.api_key()
        if not api_key:
            raise AdapterError("OPENAI_API_KEY is not set")
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError("OpenAI SDK is not installed; install the 'openai' project extra") from exc

        resolved_model = config.model(model)
        resolved_effort = config.legacy_reasoning_effort(reasoning_effort)
        resolved_tokens = max_output_tokens or config.max_output_tokens()
        timeout_seconds = config.timeout_seconds()
        client_options: dict[str, Any] = {
            "api_key": api_key,
            "timeout": timeout_seconds,
            "max_retries": 2,
        }
        base_url = _base_url_from_env()
        if base_url is not None:
            client_options["base_url"] = base_url
        client = OpenAI(**client_options)
        return cls(
            client=client,
            model=resolved_model,
            reasoning_effort=resolved_effort,
            max_output_tokens=resolved_tokens,
        )

    def step(self, request: AdapterRequest) -> AgentResponse:
        call: dict[str, Any] = {
            "model": self.model,
            "instructions": request.protocol_text,
            "input": json.dumps(_visible_payload(request), ensure_ascii=False, separators=(",", ":")),
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "socionics_agent_step",
                    "strict": True,
                    "schema": agent_response_json_schema(),
                }
            },
            "max_output_tokens": self.max_output_tokens,
            "store": False,
        }
        if self.reasoning_effort:
            call["reasoning"] = {"effort": self.reasoning_effort}
        try:
            response = self.client.responses.create(**call)
            output_text = getattr(response, "output_text", None)
            if not isinstance(output_text, str) or not output_text.strip():
                raise AdapterError("OpenAI response contained no structured text")
            return AgentResponse.from_dict(json.loads(output_text))
        except AdapterError:
            raise
        except (SchemaError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise AdapterError(
                f"invalid OpenAI structured response: {type(exc).__name__}",
                code="invalid_provider_response",
            ) from exc
        except Exception as exc:  # provider details may contain request metadata
            status_code = getattr(exc, "status_code", None)
            if isinstance(status_code, int) and 100 <= status_code <= 599:
                raise AdapterError(
                    f"OpenAI request failed: HTTP {status_code}",
                    code=f"provider_http_{status_code}",
                ) from exc
            raise AdapterError(
                f"OpenAI request failed: {type(exc).__name__}",
                code="provider_request_error",
            ) from exc


def baseline_response_json_schema() -> dict[str, Any]:
    """Strict B0 output: one complete 16-type ranking, nothing else."""

    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "candidate_ranking": {
                "type": "array",
                "items": {"type": "string", "enum": list(SOCIONICS_TYPES)},
                "minItems": 16,
                "maxItems": 16,
            }
        },
        "required": ["candidate_ranking"],
    }


def _baseline_payload(request: BaselineRequest) -> dict[str, Any]:
    return {
        "run_id": request.run_id,
        "respondent_id": request.respondent_id,
        "questionnaire": [
            {
                "question": question.to_dict(),
                "answer": answer.to_public_dict(include_text=True),
            }
            for question, answer in zip(request.questions, request.answers)
        ],
    }


def _usage_value(usage: Any, key: str) -> int | None:
    value = usage.get(key) if isinstance(usage, Mapping) else getattr(usage, key, None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass
class OpenAIResponsesBaselineAdapter:
    """One-shot full-24Q B0 adapter with no analysis protocol or label input."""

    client: Any
    model: str = DEFAULT_OPENAI_MODEL
    reasoning_effort: str | None = DEFAULT_REASONING_EFFORT
    max_output_tokens: int = 1024
    last_usage: Mapping[str, int] | None = None
    last_request_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("OpenAI model must not be empty")
        if not isinstance(self.max_output_tokens, int) or self.max_output_tokens < 256:
            raise ValueError("max_output_tokens must be at least 256")

    @property
    def model_version(self) -> str:
        return self.model

    @classmethod
    def from_env(
        cls,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_output_tokens: int | None = None,
    ) -> "OpenAIResponsesBaselineAdapter":
        _load_local_env()
        api_key = config.api_key()
        if not api_key:
            raise AdapterError("OPENAI_API_KEY is not set")
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError("OpenAI SDK is not installed; install the 'openai' project extra") from exc
        resolved_model = config.model(model)
        resolved_effort = config.legacy_reasoning_effort(reasoning_effort)
        # SOCIONICS_OPENAI_BASELINE_MAX_OUTPUT_TOKENS was folded into the one
        # shared cap (C4): the legacy baseline now reads the same variable as
        # every other stage.
        resolved_tokens = max_output_tokens or config.max_output_tokens()
        timeout_seconds = config.timeout_seconds()
        options: dict[str, Any] = {
            "api_key": api_key,
            "timeout": timeout_seconds,
            # Hidden SDK retries would make B0 costs incomparable with A1.
            "max_retries": 0,
        }
        base_url = _base_url_from_env()
        if base_url is not None:
            options["base_url"] = base_url
        return cls(
            client=OpenAI(**options),
            model=resolved_model,
            reasoning_effort=resolved_effort,
            max_output_tokens=resolved_tokens,
        )

    def classify(self, request: BaselineRequest) -> BaselineResponse:
        if request.protocol_text is not None:
            raise AdapterError(
                "B0 request must not contain an analysis protocol",
                code="invalid_baseline_request",
            )
        self.last_usage = None
        self.last_request_id = None
        call: dict[str, Any] = {
            "model": self.model,
            "instructions": (
                "Classify the respondent's Socionics type from the complete 24-question questionnaire. "
                "Return exactly these 16 type codes, each exactly once, ordered from most to least likely: "
                + ", ".join(SOCIONICS_TYPES)
                + ". Do not duplicate or omit any code. Do not ask follow-up questions."
            ),
            "input": json.dumps(_baseline_payload(request), ensure_ascii=False, separators=(",", ":")),
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "socionics_b0_ranking",
                    "strict": True,
                    "schema": baseline_response_json_schema(),
                }
            },
            "max_output_tokens": self.max_output_tokens,
            "store": False,
        }
        if self.reasoning_effort:
            call["reasoning"] = {"effort": self.reasoning_effort}
        try:
            response = self.client.responses.create(**call)
            output_text = getattr(response, "output_text", None)
            if not isinstance(output_text, str) or not output_text.strip():
                raise AdapterError(
                    "OpenAI baseline response contained no structured text",
                    code="invalid_provider_response",
                )
            baseline = BaselineResponse.from_dict(json.loads(output_text))
            usage = getattr(response, "usage", None)
            observed = {
                key: value
                for key in ("input_tokens", "output_tokens", "total_tokens")
                if (value := _usage_value(usage, key)) is not None
            }
            self.last_usage = observed or None
            request_id = getattr(response, "id", None)
            self.last_request_id = request_id if isinstance(request_id, str) else None
            return baseline
        except AdapterError:
            raise
        except (SchemaError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise AdapterError(
                f"invalid OpenAI baseline response: {type(exc).__name__}",
                code="invalid_provider_response",
            ) from exc
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if isinstance(status_code, int) and 100 <= status_code <= 599:
                raise AdapterError(
                    f"OpenAI request failed: HTTP {status_code}",
                    code=f"provider_http_{status_code}",
                ) from exc
            raise AdapterError(
                f"OpenAI request failed: {type(exc).__name__}",
                code="provider_request_error",
            ) from exc


__all__ = [
    "DEFAULT_OPENAI_MODEL",
    "DEFAULT_REASONING_EFFORT",
    "OpenAIResponsesAdapter",
    "OpenAIResponsesBaselineAdapter",
    "agent_response_json_schema",
    "baseline_response_json_schema",
]
