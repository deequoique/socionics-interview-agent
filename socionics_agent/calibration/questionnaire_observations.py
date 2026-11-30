"""Extraction core for tagged-answer element observations (24Q corpus and product import).

Moved out of ``scripts/extract_24q_observations.py`` (R1, ``09-26-questionnaire-import``;
that script now imports from here and keeps its own per-respondent caching/CLI/
concurrency plumbing) so ``socionics_agent/web/imports.py`` can reuse the exact
same request shape, chunking-with-timeout-halving, and verbatim-span
validation for a live user's questionnaire import, instead of duplicating it.

One provider call per chunk of answers: each answer is tagged with
``primary_elements`` (a hint of where to look, not a constraint); the
response is one ``element``/``attitude``/``dimension_marker``/
``evidence_span``/``confidence`` observation per answer that clearly
expresses one, verified verbatim against that answer's own text exactly like
the interview runtime's observation extractor
(``socionics_agent.interview.observation_extractor``, ``locate_verbatim_span``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from typing import Any

from .. import config
from ..adapters import AdapterError
from ..errors import SchemaError
from ..facts import RawElementObservation
from ..interview.observation_extractor import _attitude_and_dimension_glossary, _element_glossary
from ..interview.observations import locate_verbatim_span
from ..theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS
from ..constants import QUESTION_IDS

__all__ = [
    "CORPUS_OBSERVATION_CONTRACT_VERSION",
    "CORPUS_OBSERVATION_JSON_SCHEMA",
    "DeterministicCorpusObservationExtractor",
    "ProviderCorpusObservationExtractor",
    "build_extraction_request",
    "extract_tagged_observations",
    "questionnaire_extractor_from_env",
]

CORPUS_OBSERVATION_CONTRACT_VERSION = "24q-corpus-observation-extraction.v1"

_CORPUS_INSTRUCTION = (
    "You extract element observations from one respondent's answers to a 24-question socionics "
    "questionnaire. Each answer is tagged with primary_elements: the elements this question is "
    "designed to elicit, as a hint of where to look -- not a constraint; report whichever element the "
    "answer's text actually shows, even if it is not among the listed primary_elements, and skip an "
    "answer that shows none clearly. Elements: " + _element_glossary() + ". "
    + _attitude_and_dimension_glossary() + " For every answer that clearly expresses at least one "
    "element, return one observation naming that answer's question_id. evidence_span must be an exact, "
    "verbatim, contiguous fragment of that answer's own text, in the respondent's own language; never "
    "paraphrase, translate, or invent. Do not infer a personality trait or type; only report "
    "attitude/dimension the text itself shows. Return at most one observation per answer; skip an answer "
    "with nothing clearly expressed."
)


def _observation_item_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "question_id": {"type": "string", "enum": list(QUESTION_IDS)},
            "element": {"type": "string", "enum": list(ELEMENTS)},
            "attitude": {"type": "string", "enum": list(ATTITUDES)},
            "dimension_marker": {"type": "string", "enum": list(DIMENSION_MARKERS)},
            "evidence_span": {"type": "string", "minLength": 1},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["question_id", "element", "attitude", "dimension_marker", "evidence_span", "confidence"],
    }


CORPUS_OBSERVATION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "observations": {"type": "array", "items": _observation_item_schema()},
    },
    "required": ["observations"],
}


def build_extraction_request(
    respondent_id: str,
    answers: Sequence[tuple[str, Sequence[str], str]],
) -> dict[str, Any]:
    """Build one tagged-answer extraction request: ``answers`` is ``(question_id, primary_elements, text)``."""

    return {
        "contract": CORPUS_OBSERVATION_CONTRACT_VERSION,
        "output_schema": CORPUS_OBSERVATION_JSON_SCHEMA,
        "respondent_id": respondent_id,
        "answers": [
            {"question_id": question_id, "primary_elements": list(primary_elements), "text": text}
            for question_id, primary_elements, text in answers
        ],
    }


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


def _call_corpus_provider(
    client: Any,
    request: Mapping[str, Any],
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> Any:
    extract = getattr(client, "extract", None)
    if callable(extract):
        return extract(request)
    if callable(client):
        return client(request)
    responses = getattr(client, "responses", None)
    create = getattr(responses, "create", None)
    if callable(create):
        kwargs: dict[str, Any] = {
            "input": [
                {"role": "system", "content": _CORPUS_INSTRUCTION},
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": json.dumps(request, ensure_ascii=False, sort_keys=True)}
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
                "name": "socionics_24q_corpus_observations",
                "strict": True,
                "schema": CORPUS_OBSERVATION_JSON_SCHEMA,
            }
        }
        return create(**kwargs)
    raise AdapterError("corpus observation provider client is not callable", code="corpus_provider_unavailable")


class ProviderCorpusObservationExtractor:
    """Provider-backed tagged-answer observation extractor, mirroring ``ProviderObservationExtractor``."""

    def __init__(
        self,
        client: Any,
        *,
        model: str = "corpus-observation-extractor",
        model_version: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        if client is None or isinstance(client, Mapping):
            raise SchemaError("corpus observation extractor client must be an injectable provider client")
        self.client = client
        self.model = model
        self.model_version = model_version or getattr(client, "model_version", model)
        self.reasoning_effort = reasoning_effort
        self.requests: list[Mapping[str, Any]] = []

    @classmethod
    def from_env(cls, *, model: str | None = None) -> "ProviderCorpusObservationExtractor":
        from ..openai_adapter import _load_local_env
        from ..interview.extractor import _bounded_retry_count, _bounded_timeout_seconds

        _load_local_env()
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError(
                "OpenAI SDK is required for the provider corpus observation extractor",
                code="provider_sdk_missing",
            ) from exc

        api_key = config.api_key()
        if not api_key:
            raise AdapterError(
                "OPENAI_API_KEY is required for the provider corpus observation extractor",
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
        return cls(OpenAI(**kwargs), model=selected_model, model_version=selected_model)

    def extract(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        from ..interview.extractor import _extract_response_text

        self.requests.append(request)
        reasoning_effort = (
            self.reasoning_effort if self.reasoning_effort is not None else config.reasoning_effort("observation")
        )
        try:
            result = _call_corpus_provider(
                self.client, request, model=self.model, reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="corpus_observation_provider_error") from exc
        return _extract_response_text(result)


class DeterministicCorpusObservationExtractor:
    """Injectable fake corpus extractor for deterministic tests.

    Thread-safe (a lock guards ``requests``/``fixtures`` mutation) so the
    same instance can be shared across a worker pool in tests, matching how a
    real provider client is shared in production.
    """

    model_version = "fake-24q-observation-extractor.v1"

    def __init__(
        self,
        fixtures: Sequence[Mapping[str, Any] | str] | None = None,
        *,
        function: Any = None,
    ) -> None:
        import threading

        self._fixtures = list(fixtures or ())
        self._function = function
        self.requests: list[Mapping[str, Any]] = []
        self._lock = threading.Lock()

    def extract(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        with self._lock:
            self.requests.append(request)
            if self._function is not None:
                function = self._function
            elif self._fixtures:
                return self._fixtures.pop(0)
            else:
                return {"observations": []}
        # The injected function runs outside the lock so it may itself
        # recurse into ``extract`` (not needed today, but avoids deadlock).
        return function(request)


def _is_timeout_error(exc: BaseException) -> bool:
    """True when ``exc`` is (or wraps, via ``__cause__``) a timeout error.

    Recognized by exception *class name* only (``APITimeoutError``, matching
    both the real ``openai.APITimeoutError`` and a same-named test double)
    -- never by message text, so this works whether the caller passed a raw
    exception (fake extractors) or one already wrapped by
    ``ProviderCorpusObservationExtractor.extract`` (``AdapterError`` with
    the original exception as ``__cause__``).
    """

    if type(exc).__name__ == "APITimeoutError":
        return True
    cause = exc.__cause__
    return cause is not None and type(cause).__name__ == "APITimeoutError"


def _extract_chunk_observations(
    extractor: Any,
    respondent_id: str,
    chunk: Sequence[tuple[str, Sequence[str], str]],
    chunk_sizes: list[int],
) -> list[Mapping[str, Any]]:
    """One provider call for ``chunk`` of tagged answers.

    On a timeout, the chunk is halved into two sub-chunks and each is
    retried through this same function (so a persistent timeout keeps
    halving down to a single answer) instead of retrying the identical
    request; ``chunk_sizes`` collects every attempted request size, in
    order, for diagnostics. A non-timeout failure propagates immediately.
    """

    if not chunk:
        return []
    chunk_sizes.append(len(chunk))
    request = build_extraction_request(respondent_id, chunk)
    try:
        raw_result = extractor.extract(request)
    except Exception as exc:
        if len(chunk) > 1 and _is_timeout_error(exc):
            mid = len(chunk) // 2
            first_half, second_half = list(chunk[:mid]), list(chunk[mid:])
            return _extract_chunk_observations(
                extractor, respondent_id, first_half, chunk_sizes,
            ) + _extract_chunk_observations(
                extractor, respondent_id, second_half, chunk_sizes,
            )
        raise
    payload = _as_mapping(raw_result, error="corpus observation provider output must be a JSON object")
    raw_observations = payload.get("observations", ())
    if isinstance(raw_observations, (str, bytes, bytearray)) or not isinstance(raw_observations, Sequence):
        raise SchemaError("corpus observation provider output.observations must be a list")
    return list(raw_observations)


def extract_tagged_observations(
    extractor: Any,
    respondent_id: str,
    answers: Sequence[tuple[str, Sequence[str], str]],
    *,
    chunk_answers: int | None = None,
    chunk_sizes: list[int] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Chunk ``answers``, extract, and verify every returned span verbatim.

    ``answers`` is ``(question_id, primary_elements, text)``; shared by
    ``scripts/extract_24q_observations.py`` (a ``NormalizedRecord``'s
    answers, tagged from the theory-metadata sidecar) and
    ``socionics_agent.web.imports`` (a live import's answers, tagged the
    same way). Answers are split into chunks of at most ``chunk_answers``
    (default ``config.corpus_chunk_answers()``), one provider call per
    chunk, merged back together before verification (question ids stay
    attached throughout). ``chunk_sizes``, if given, is appended in place
    with every attempted request size (including a chunk that was later
    halved) for the caller's diagnostics.

    Returns ``(kept_observations, dropped_non_verbatim_count)``; each kept
    observation is ``{question_id, element, attitude, dimension_marker,
    evidence_span, confidence}`` with ``evidence_span`` rewritten to the
    exact source substring when it only matched after normalization (see
    ``locate_verbatim_span``); a span that still cannot be located verbatim
    is dropped and counted instead of raising.
    """

    size = chunk_answers if chunk_answers is not None else config.corpus_chunk_answers()
    sizes_log = chunk_sizes if chunk_sizes is not None else []
    chunks = [answers[i : i + size] for i in range(0, len(answers), size)]

    raw_observations: list[Mapping[str, Any]] = []
    for chunk in chunks:
        raw_observations.extend(
            _extract_chunk_observations(extractor, respondent_id, chunk, sizes_log)
        )

    text_by_question = {question_id: text for question_id, _primary_elements, text in answers}
    kept: list[dict[str, Any]] = []
    dropped_non_verbatim = 0
    for item in raw_observations:
        if not isinstance(item, Mapping):
            raise SchemaError("corpus observation item must be an object")
        question_id = item.get("question_id")
        source_text = text_by_question.get(question_id)
        if source_text is None:
            raise SchemaError("corpus observation item references an unknown question_id")
        raw = RawElementObservation.from_dict(
            {key: value for key, value in item.items() if key != "question_id"}
        )
        located = locate_verbatim_span(raw.evidence_span, source_text)
        if located is None:
            dropped_non_verbatim += 1
            continue
        kept.append(
            {
                "question_id": question_id,
                "element": raw.element,
                "attitude": raw.attitude,
                "dimension_marker": raw.dimension_marker,
                "evidence_span": located,
                "confidence": raw.confidence,
            }
        )
    return kept, dropped_non_verbatim


def questionnaire_extractor_from_env(adapter: str) -> Any:
    """Mirror ``interview.factory.build_interview_adapters``'s fallback rule.

    ``adapter == "openai"`` tries a provider-backed extractor and falls back
    to the deterministic one only when no credential is configured (the same
    ``provider_credentials_missing`` check ``build_interview_adapters`` uses);
    any other configuration failure still raises. Any other ``adapter``
    value goes straight to the deterministic extractor.
    """

    if adapter == "openai":
        try:
            return ProviderCorpusObservationExtractor.from_env()
        except AdapterError as exc:
            if exc.code != "provider_credentials_missing":
                raise
    return DeterministicCorpusObservationExtractor()
