"""Shared construction of the four interview-pipeline adapters.

Moved out of ``cli.py`` (see ``.trellis/tasks/09-26-web-foundation/prd.md``
R5) so the CLI's ``interview`` command and the future web service build the
same runtime identically. This module never prints: a caller (the CLI, or
later the web service) decides how -- or whether -- to surface
``InterviewAdapters.fallback_notice``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..adapters import AdapterError


@dataclass(frozen=True)
class InterviewAdapters:
    """The four adapters ``InterviewCoordinator`` needs, plus a display label.

    ``fallback_notice`` is ``None`` unless ``adapter="openai"`` was requested
    but no credential was configured, in which case it carries the exact
    stderr notice the CLI has always printed in that case.
    """

    extractor: Any
    theory_adapter: Any
    judge: Any
    observation_extractor: Any
    label: str
    fallback_notice: str | None = None
    # LLM guardrail judge (Gemini panel slot); ``None`` unless the provider
    # adapter is active and the Gemini panel key is set.
    guardrail_judge: Any = None
    # Free-conversation agents. ``None`` lets ``FreeInterviewCoordinator`` derive
    # them from the extractor (provider client -> provider agents, else offline
    # fixtures); tests inject blocking or scripted ones here.
    analyst: Any = None
    interviewer: Any = None
    reviewer: Any = None


def build_interview_adapters(adapter: str) -> InterviewAdapters:
    """Construct the four interview-pipeline adapters for ``adapter`` (openai|fake).

    ``openai`` falls back to ``fake`` with ``fallback_notice`` set when no
    OpenAI credential is configured (``SOCIONICS_INTERVIEW_ADAPTER`` default
    is ``openai``; C1). Any other provider-configuration failure (e.g. a
    missing SDK) is not swallowed: it still raises.
    """

    from .extractor import DeterministicFactExtractor, ProviderFactExtractor
    from .judge import DeterministicJudge, ProviderJudge
    from .observation_extractor import (
        DeterministicObservationExtractor,
        ProviderObservationExtractor,
    )
    from .theory import DeterministicTheoryAdapter, RegistryTheoryAdapter

    fallback_notice: str | None = None
    if adapter == "openai":
        try:
            extractor = ProviderFactExtractor.from_env()
            theory_adapter = RegistryTheoryAdapter.from_env()
            judge = ProviderJudge.from_env()
            observation_extractor = ProviderObservationExtractor.from_env()
        except AdapterError as exc:
            if exc.code != "provider_credentials_missing":
                raise
            fallback_notice = (
                "未配置 OPENAI_API_KEY；SOCIONICS_INTERVIEW_ADAPTER=openai 回退到 fake 离线适配器。"
            )
        else:
            from ..guardrails.judge import GuardrailJudge

            return InterviewAdapters(
                guardrail_judge=GuardrailJudge.from_env(),
                extractor=extractor,
                theory_adapter=theory_adapter,
                judge=judge,
                observation_extractor=observation_extractor,
                label=f"openai provider（judge: {judge.model_version}）",
                fallback_notice=None,
            )
    return InterviewAdapters(
        extractor=DeterministicFactExtractor(),
        theory_adapter=DeterministicTheoryAdapter(),
        judge=DeterministicJudge(),
        observation_extractor=DeterministicObservationExtractor(),
        label="fake offline fixture",
        fallback_notice=fallback_notice,
    )


__all__ = ["InterviewAdapters", "build_interview_adapters"]
