"""Dedicated element-observation extraction, run off the turn path.

Live finding (main session, 2026-09-19, task ``09-19-deferred-judge-planner``):
embedding ``element_observations`` inside the fact-extraction call starved
coverage (10 rich events yielded only 9 observations and never any
Ti/Ni/Ne) and slowed the already-slowest stage. This module extracts
observations for one already-accepted fact in a dedicated, smaller call,
executed on a background thread exactly like ``judge.JudgeRunner`` (see this
task's ``design.md``, "Amendment 2: background observation extraction").

Nothing here imports ``InterviewState``/``orchestrator``: ``extract_observations``
takes plain values (a request built by :func:`build_observation_request`),
mirroring ``judge.py``'s provider seam.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
import json
import threading
from typing import Any, Protocol

from ..prompt_roles import data_only, system_text
from .. import config
from ..openai_structured import build_openai_client
from ..adapters import AdapterError
from ..errors import SchemaError
from ..facts import RawElementObservation
from ..information_theory import InformationTheoryRules
from ..theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS
from .candidate_validation import warn_non_user_language
from .diagnostics import measured
from .trace import background_context

__all__ = [
    "DeterministicObservationExtractor",
    "OBSERVATION_EXTRACTION_CONTRACT_VERSION",
    "OBSERVATION_EXTRACTION_JSON_SCHEMA",
    "ObservationExtractor",
    "ObservationRunner",
    "ProviderObservationExtractor",
    "build_observation_request",
]

OBSERVATION_EXTRACTION_CONTRACT_VERSION = "observation-extraction.v1"


def _element_glossary() -> str:
    elements = InformationTheoryRules().model_reference()["elements"]
    return "; ".join(f"{code}: {elements[code]}" for code in ELEMENTS)


def _attitude_and_dimension_glossary() -> str:
    """The attitude/dimension_marker catalogue shared by every observation extractor.

    Factored out so ``scripts/extract_24q_observations.py`` (09-20-bayes-24q-calibration)
    can build a questionnaire-shaped instruction from the exact same catalogue instead of
    duplicating this prose.
    """

    return (
        "attitude: acted_with "
        "(decided and acted alone, e.g. \"我自己做主处理了\"), sought_from_others (asked someone else to decide, "
        "e.g. \"我请教了朋友该怎么办\"), avoided (put it off or dodged it, e.g. \"我尽量不去想这件事\"), "
        "silent_competent (handled it smoothly, unprompted and unexplained, e.g. \"我很自然地就处理好了，没多想\"), "
        "or unclear when none is legible. dimension_marker: precedent_only (only past experience cited, e.g. "
        "\"上次也是这样处理的\"), cites_norms (a rule or convention cited, e.g. \"按规矩应该这样做\"), "
        "situational_adaptation (adapts the general approach to this case, e.g. \"虽然一般是这样，但这次情况不同我"
        "就换了个做法\"), temporal_framing (frames it as a stage that will change over time, e.g. \"现在这样做没问"
        "题，但以后情况会变\"), or unknown when no such marker is present."
    )


_OBSERVATION_INSTRUCTION = (
    "You extract element observations from one already-confirmed event, given as fact fields plus the "
    "verbatim user source text(s) it came from. Elements: " + _element_glossary() + ". "
    + _attitude_and_dimension_glossary() + " Return between 1 and 4 observations; "
    "cover every element that is clearly expressed in this event. evidence_span must be an exact, verbatim, "
    "contiguous fragment of one of the source texts, in the user's own language; never paraphrase, translate, "
    "or invent. Do not infer a personality trait or type; only report attitude/dimension the text itself "
    "shows. If nothing is clearly expressed, return an empty list."
)


def _element_observation_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "element": {"type": "string", "enum": list(ELEMENTS)},
            "attitude": {"type": "string", "enum": list(ATTITUDES)},
            "dimension_marker": {"type": "string", "enum": list(DIMENSION_MARKERS)},
            "evidence_span": {"type": "string", "minLength": 1},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["element", "attitude", "dimension_marker", "evidence_span", "confidence"],
    }


OBSERVATION_EXTRACTION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "observations": {"type": "array", "items": _element_observation_schema(), "maxItems": 4},
    },
    "required": ["observations"],
}


def build_observation_request(
    *,
    situation: str | None,
    actual_action: str | None,
    decision_factors: Sequence[str] | None,
    outcome: str | None,
    source_texts: Sequence[str],
) -> dict[str, Any]:
    """Build one observation-extraction request for an accepted fact."""

    return {
        "contract": OBSERVATION_EXTRACTION_CONTRACT_VERSION,
        "output_schema": OBSERVATION_EXTRACTION_JSON_SCHEMA,
        "fact": {
            "situation": situation,
            "actual_action": actual_action,
            "decision_factors": list(decision_factors or ()),
            "outcome": outcome,
        },
        "source_texts": list(source_texts),
    }


class ObservationExtractor(Protocol):
    """Provider seam for background observation extraction."""

    model_version: str

    def extract_observations(self, request: Mapping[str, Any]) -> tuple[RawElementObservation, ...]:
        """Return the (unvalidated-span) observations for one accepted fact."""


def _as_mapping(value: Any, *, error: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise SchemaError(error) from exc
        if isinstance(parsed, Mapping):
            return parsed
    raise SchemaError(error)


def _parse_observation_result(result: Any) -> tuple[RawElementObservation, ...]:
    payload = _as_mapping(result, error="observation provider output must be a JSON object")
    raw_list = payload.get("observations", ())
    if isinstance(raw_list, (str, bytes, bytearray)) or not isinstance(raw_list, Sequence):
        raise SchemaError("observation provider output.observations must be a list")
    observations: list[RawElementObservation] = []
    for item in raw_list:
        raw = item if isinstance(item, RawElementObservation) else RawElementObservation.from_dict(item)
        warn_non_user_language(raw.evidence_span, field="evidence_span")
        observations.append(raw)
    return tuple(observations)


def _call_observation_provider(
    client: Any,
    request: Mapping[str, Any],
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> Any:
    extract = getattr(client, "extract_observations", None)
    if callable(extract):
        return extract(request)
    if callable(client):
        return client(request)
    responses = getattr(client, "responses", None)
    create = getattr(responses, "create", None)
    if callable(create):
        kwargs: dict[str, Any] = {
            "input": [
                {"role": "system", "content": system_text(_OBSERVATION_INSTRUCTION)},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": json.dumps(data_only(request), ensure_ascii=False, sort_keys=True),
                        }
                    ],
                },
            ],
            "store": False,
        }
        if model:
            kwargs["model"] = model
        if reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": reasoning_effort}
        kwargs["text"] = {
            "format": {
                "type": "json_schema",
                "name": "socionics_element_observations",
                "strict": True,
                "schema": OBSERVATION_EXTRACTION_JSON_SCHEMA,
            }
        }
        return create(**kwargs)
    raise AdapterError("observation provider client is not callable", code="observation_provider_unavailable")


class ProviderObservationExtractor:
    """Provider-backed background observation extractor with injectable client."""

    def __init__(
        self,
        client: Any,
        *,
        model: str = "observation-extractor",
        model_version: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        if client is None or isinstance(client, Mapping):
            raise SchemaError("observation extractor client must be an injectable provider client")
        self.client = client
        self.model = model
        self.model_version = model_version or getattr(client, "model_version", model)
        self.reasoning_effort = reasoning_effort
        self.requests: list[Mapping[str, Any]] = []

    @classmethod
    def from_env(cls, *, model: str | None = None) -> "ProviderObservationExtractor":
        from ..openai_adapter import _load_local_env
        from .extractor import _bounded_retry_count, _bounded_timeout_seconds

        _load_local_env()
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError(
                "OpenAI SDK is required for the provider observation extractor", code="provider_sdk_missing"
            ) from exc

        api_key = config.api_key()
        if not api_key:
            raise AdapterError(
                "OPENAI_API_KEY is required for the provider observation extractor",
                code="provider_credentials_missing",
            )
        kwargs: dict[str, Any] = {
            "api_key": api_key,
            "timeout": _bounded_timeout_seconds(),
            "max_retries": _bounded_retry_count(),
        }
        base_url = config.base_url()
        if base_url is not None:
            kwargs["base_url"] = base_url
        selected_model = config.model(model)
        return cls(build_openai_client(**kwargs), model=selected_model, model_version=selected_model)

    def extract_observations(self, request: Mapping[str, Any]) -> tuple[RawElementObservation, ...]:
        from .extractor import _extract_response_text

        self.requests.append(request)
        reasoning_effort = (
            self.reasoning_effort
            if self.reasoning_effort is not None
            else config.reasoning_effort("observation")
        )
        try:
            result = _call_observation_provider(
                self.client, request, model=self.model, reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="observation_provider_error") from exc
        return _parse_observation_result(_extract_response_text(result))


class DeterministicObservationExtractor:
    """Injectable fake observation extractor for deterministic tests.

    Returns ``()`` unless a fixture response was queued via ``fixtures``; it
    never invents observations.
    """

    model_version = "fake-observation-extractor.v1"

    def __init__(
        self,
        fixtures: Sequence[Sequence[RawElementObservation]] | None = None,
        *,
        function: Callable[[Mapping[str, Any]], Sequence[RawElementObservation]] | None = None,
    ) -> None:
        self._fixtures = list(fixtures or ())
        self._function = function
        self.requests: list[Mapping[str, Any]] = []

    def extract_observations(self, request: Mapping[str, Any]) -> tuple[RawElementObservation, ...]:
        self.requests.append(request)
        if self._function is not None:
            return tuple(self._function(request))
        if self._fixtures:
            return tuple(self._fixtures.pop(0))
        return ()


class ObservationRunner:
    """Run observation extraction off the turn path, one call per confirmation id.

    Unlike :class:`~socionics_agent.interview.judge.JudgeRunner`'s single
    outstanding slot (which only ever needs the freshest profile), several
    facts can be accepted in the same turn and each needs its own
    observations, so this tracks one future per ``confirmation_id`` and
    ``poll()`` drains every future that has completed since the last call.
    """

    def __init__(self, extractor: ObservationExtractor, *, max_workers: int = 1) -> None:
        self._extractor = extractor
        self._executor = ThreadPoolExecutor(max_workers=max_workers)
        self._lock = threading.Lock()
        self._futures: dict[str, Future] = {}
        self._closed = False

    def submit(self, confirmation_id: str, request: Mapping[str, Any]) -> None:
        with self._lock:
            if self._closed:
                return
            existing = self._futures.get(confirmation_id)
            if existing is not None and not existing.done():
                existing.cancel()
            # Context propagation (design R2): see JudgeRunner._start_locked's
            # matching comment -- the worker thread's own call runs tagged
            # with the submitting turn's trace and ``thread_role="observation"``.
            ctx = background_context("observation")
            self._futures[confirmation_id] = self._executor.submit(
                ctx.run, self._timed_extract, request,
            )

    def _timed_extract(self, request: Mapping[str, Any]) -> Any:
        with measured("observation_infer"):
            return self._extractor.extract_observations(request)

    def poll(self) -> tuple[tuple[str, Any], ...]:
        """Non-blocking; returns every newly completed ``(confirmation_id, result)``.

        ``result`` is either the extractor's return value or the raised
        exception (never re-raised here, mirroring ``JudgeRunner.poll``).
        Each completed future is only ever returned once.
        """

        with self._lock:
            done = [
                (confirmation_id, future)
                for confirmation_id, future in self._futures.items()
                if future.done()
            ]
            for confirmation_id, _ in done:
                del self._futures[confirmation_id]
        results: list[tuple[str, Any]] = []
        for confirmation_id, future in done:
            try:
                results.append((confirmation_id, future.result()))
            except Exception as exc:  # noqa: BLE001 - surfaced to the caller, not raised here
                results.append((confirmation_id, exc))
        return tuple(results)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for future in self._futures.values():
                future.cancel()
            self._futures.clear()
        self._executor.shutdown(wait=False, cancel_futures=True)
