"""Shared construction of the four interview-pipeline adapters.

Moved out of ``cli.py`` (see ``.trellis/tasks/09-26-web-foundation/prd.md``
R5) so the CLI's ``interview`` command and the future web service build the
same runtime identically. This module never prints.

There is no silent offline mode: ``openai`` without a model key raises
``AdapterError(code="provider_credentials_missing")``. The fake adapters are
reachable only through the explicit test-only ``SOCIONICS_INTERVIEW_ADAPTER=fake``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..adapters import AdapterError


@dataclass(frozen=True)
class InterviewAdapters:
    """The four adapters ``InterviewCoordinator`` needs, plus a display label."""

    extractor: Any
    theory_adapter: Any
    judge: Any
    observation_extractor: Any
    label: str
    # LLM guardrail judge (Gemini panel slot); ``None`` unless the provider
    # adapter is active and the Gemini panel key is set.
    guardrail_judge: Any = None
    # Free-conversation agents. ``None`` lets ``FreeInterviewCoordinator`` derive
    # them from the extractor (provider client -> provider agents, else offline
    # fixtures); tests inject blocking or scripted ones here.
    analyst: Any = None
    interviewer: Any = None
    reviewer: Any = None


MISSING_KEY_MESSAGE = (
    "No model key configured. Set SOCIONICS_SILICONFLOW_API_KEY and "
    "OPENAI_BASE_URL=https://api.siliconflow.cn/v1 (or OPENAI_API_KEY for another "
    "OpenAI-compatible endpoint) in .env. The offline fake adapter is for "
    "automated tests only."
)


def require_model_key() -> None:
    """Raise a readable ``AdapterError`` when no core model key is configured."""

    from .. import config

    config.load_local_env()
    if not config.api_key():
        raise AdapterError(MISSING_KEY_MESSAGE, code="provider_credentials_missing")


def build_interview_adapters(adapter: str) -> InterviewAdapters:
    """Construct the four interview-pipeline adapters for ``adapter`` (openai|fake).

    ``openai`` with no credential raises ``AdapterError`` (no silent fallback);
    ``fake`` is the explicit test-only fixture.
    """

    from .extractor import DeterministicFactExtractor, ProviderFactExtractor
    from .judge import DeterministicJudge, ProviderJudge
    from .observation_extractor import (
        DeterministicObservationExtractor,
        ProviderObservationExtractor,
    )
    from .theory import DeterministicTheoryAdapter, RegistryTheoryAdapter

    if adapter == "openai":
        try:
            extractor = ProviderFactExtractor.from_env()
            theory_adapter = RegistryTheoryAdapter.from_env()
            judge = ProviderJudge.from_env()
            observation_extractor = ProviderObservationExtractor.from_env()
        except AdapterError as exc:
            if exc.code == "provider_credentials_missing":
                raise AdapterError(MISSING_KEY_MESSAGE, code=exc.code) from exc
            raise
        from ..guardrails.judge import GuardrailJudge

        return InterviewAdapters(
            guardrail_judge=GuardrailJudge.from_env(),
            extractor=extractor,
            theory_adapter=theory_adapter,
            judge=judge,
            observation_extractor=observation_extractor,
            label=f"openai provider（judge: {judge.model_version}）",
        )
    return InterviewAdapters(
        extractor=DeterministicFactExtractor(),
        theory_adapter=DeterministicTheoryAdapter(),
        judge=DeterministicJudge(),
        observation_extractor=DeterministicObservationExtractor(),
        label="fake offline fixture",
    )


__all__ = ["MISSING_KEY_MESSAGE", "InterviewAdapters", "build_interview_adapters", "require_model_key"]
