"""Panel slots: which vendors sit on the review panel and how each is called.

Model names and structured-output modes are constants chosen from the
2026-11-27 aispot and 2026-11-28 SiliconFlow probes (see the task PRD): GPT accepts Chat
``response_format`` json_schema, Gemini a forced tool, Claude only a tool with
``tool_choice: "auto"``. A slot whose key is unset is simply absent.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Callable

from ... import config

MODE_JSON_SCHEMA = "chat_json_schema"
MODE_FORCED_TOOL = "chat_forced_tool"
MODE_AUTO_TOOL = "chat_auto_tool"
MODES = (MODE_JSON_SCHEMA, MODE_FORCED_TOOL, MODE_AUTO_TOOL)


# Explicit completion budgets. Without one the relay's per-vendor default
# applies, and Claude's is small enough to cut a tool call off (live finding,
# 2026-11-27: finish_reason "length" with empty output on a ~2.7k-char document).
PANEL_MAX_TOKENS = 4096
SCRIBE_MAX_TOKENS = 4096
JUDGE_MAX_TOKENS = 512


def budget_kwargs(vendor: str, max_tokens: int) -> dict[str, int]:
    """The token-limit keyword for a vendor: ``max_completion_tokens`` for GPT, ``max_tokens`` otherwise."""
    return {"max_completion_tokens": max_tokens} if vendor == "gpt" else {"max_tokens": max_tokens}


@dataclass(frozen=True)
class PanelSlot:
    """One vendor seat on the panel: model, structured-output mode and lazily resolved credentials."""

    vendor: str
    model: str
    mode: str
    # Resolvers, not values, so env changes are seen at call time.
    key: Callable[[], str | None]
    base_url: Callable[[], str | None]
    reasoning_effort: Callable[[], str | None]
    # Provider-specific body fields sent on every request of this slot (repair,
    # scribe and judge requests included), e.g. SiliconFlow's thinking switch.
    extra_body: Mapping[str, object] | None = None

    def api_key(self) -> str | None:
        """The API key resolved now, or ``None`` when the slot is not configured."""
        return self.key()

    def budget_kwargs(self, max_tokens: int) -> dict[str, int]:
        """The vendor's spelling of a completion limit: GPT reasoning models
        expect ``max_completion_tokens``; Claude and Gemini take ``max_tokens``."""

        return budget_kwargs(self.vendor, max_tokens)


def _gpt_key() -> str | None:
    # gpt-6.1-sol does not exist on SiliconFlow, so the seat is absent there.
    if config.base_url() == config.SILICONFLOW_BASE_URL:
        return None
    return config.api_key()


# GPT shares the product's OPENAI_* credentials and reasoning effort.
GPT_SLOT = PanelSlot(
    vendor="gpt",
    model="gpt-6.1-sol",
    mode=MODE_JSON_SCHEMA,
    key=_gpt_key,
    base_url=config.base_url,
    reasoning_effort=lambda: config.reasoning_effort("report"),
)

# Claude on the relay rejects forced tool_choice, so it gets one tool with
# tool_choice "auto" plus an instruction to call it.
# Model: claude-sonnet-4-6, not claude-sonnet-5-5. On the aispot relay the 5.x
# Claude models (sonnet-5-5, haiku-5-5) always run extended thinking that cannot
# be disabled ("requires adaptive thinking"); on a 2.7k-char 24Q document they
# spent ~10k hidden tokens and were truncated at a 4096 budget (2026-11-27).
# sonnet-4-6 answered the same document in ~18 s with ~2.3k tokens.
CLAUDE_SLOT = PanelSlot(
    vendor="claude",
    model="claude-sonnet-4-6",
    mode=MODE_AUTO_TOOL,
    key=config.anthropic_api_key,
    base_url=config.anthropic_base_url,
    reasoning_effort=lambda: None,
)

# Gemini returns empty content for response_format; a forced tool works.
GEMINI_SLOT = PanelSlot(
    vendor="gemini",
    model="gemini-3.8-flash",
    mode=MODE_FORCED_TOOL,
    key=config.gemini_api_key,
    base_url=config.gemini_base_url,
    reasoning_effort=lambda: None,
)

# SiliconFlow (OpenAI-compatible) replaced the unreliable aispot Claude/Gemini
# channels (503 "no available channel" / 502 "Upstream access forbidden").
# Live probe 2026-11-28, see the task PRD: with thinking on, DeepSeek's tool
# arguments carry trailing junk and response_format output is truncated, so every
# SiliconFlow slot turns thinking off.
# The constants live in ``config`` (the client layer needs them too).
SILICONFLOW_BASE_URL = config.SILICONFLOW_BASE_URL
NO_THINKING = config.NO_THINKING

DEEPSEEK_SLOT = PanelSlot(
    vendor="deepseek",
    model="deepseek-ai/DeepSeek-V4.1-Flash",
    mode=MODE_FORCED_TOOL,
    key=config.siliconflow_api_key,
    base_url=lambda: SILICONFLOW_BASE_URL,
    reasoning_effort=lambda: None,
    extra_body=NO_THINKING,
)

QWEN_SLOT = PanelSlot(
    vendor="qwen",
    model="Qwen/Qwen3.6-35B-A3B",
    mode=MODE_JSON_SCHEMA,
    key=config.siliconflow_api_key,
    base_url=lambda: SILICONFLOW_BASE_URL,
    reasoning_effort=lambda: None,
    extra_body=NO_THINKING,
)

# Third SiliconFlow seat (2026-11-30 probe on 3 real documents, thinking off):
# GLM-4.5-Air gave 3/3 valid first tries with a forced tool (json_schema is
# rejected with 400), ahead of GLM-5.2, Hy4-preview and Kimi-K2.6.
GLM_SLOT = PanelSlot(
    vendor="glm",
    model="zai-org/GLM-4.5-Air",
    mode=MODE_FORCED_TOOL,
    key=config.siliconflow_api_key,
    base_url=lambda: SILICONFLOW_BASE_URL,
    reasoning_effort=lambda: None,
    extra_body=NO_THINKING,
)

# Small and fast; used by the input-guardrail judge (not a panel seat).
JUDGE_SLOT = PanelSlot(
    vendor="qwen",
    model="Qwen/Qwen3.5-9B",
    mode=MODE_JSON_SCHEMA,
    key=config.siliconflow_api_key,
    base_url=lambda: SILICONFLOW_BASE_URL,
    reasoning_effort=lambda: None,
    extra_body=NO_THINKING,
)

# Panel seats: the first three of these whose key is set, in this order.
PANEL_PREFERENCE = ("deepseek", "qwen", "glm", "gpt", "claude", "gemini")
PANEL_SIZE = 3

ALL_SLOTS = (GPT_SLOT, DEEPSEEK_SLOT, QWEN_SLOT, GLM_SLOT, CLAUDE_SLOT, GEMINI_SLOT)


def available_slots() -> list[PanelSlot]:
    """Slots whose API key is set, in fixed order."""

    return [slot for slot in ALL_SLOTS if slot.api_key()]


def panel_slots() -> list[PanelSlot]:
    """The review panel's seats: the first ``PANEL_SIZE`` keyed slots in ``PANEL_PREFERENCE`` order."""

    by_vendor = {slot.vendor: slot for slot in ALL_SLOTS}
    keyed = [by_vendor[vendor] for vendor in PANEL_PREFERENCE if by_vendor[vendor].api_key()]
    return keyed[:PANEL_SIZE]


def judge_slot() -> PanelSlot | None:
    """Guardrail judge: the SiliconFlow small model, else the Gemini slot, else none."""

    for slot in (JUDGE_SLOT, GEMINI_SLOT):
        if slot.api_key():
            return slot
    return None
