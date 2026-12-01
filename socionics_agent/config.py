"""Single place that reads, validates, and defaults every operational
environment variable used by the interview pipeline (and the legacy 24Q /
``graph-interactive`` adapters, which keep reading the same kept names).

Other modules import typed accessors from here instead of calling
``os.getenv``/``os.environ`` directly. Every accessor is a plain function
(no caching) so tests can freely mutate ``os.environ`` between calls.

See ``.trellis/tasks/09-20-interview-config-consolidation/prd.md`` for the
consolidation rules (C1-C5) this module implements.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Literal


DEFAULT_OPENAI_MODEL = "gpt-5.6-luna"
DEFAULT_REASONING_EFFORT = "low"
DEFAULT_MAX_OUTPUT_TOKENS = 4096
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_MAX_RETRIES = 1
DEFAULT_JUDGE_FINISH_WAIT_SECONDS = 25.0
DEFAULT_INTERVIEW_ADAPTER = "openai"
DEFAULT_INTERVIEW_STYLE = "warm"
DEFAULT_CHECKPOINT_DIR = "data/checkpoints-fact-gated"
DEFAULT_POSTERIOR_MODE = "shadow"
DEFAULT_CALIBRATION_DIR = "data/calibration"
DEFAULT_CORPUS_CHUNK_ANSWERS = 8
DEFAULT_CORPUS_WORKERS = 2
DEFAULT_SIGNAL_REPEATS = 5
DEFAULT_CONTEXT_BUDGET_CHARS = 12000
DEFAULT_SESSION_DAYS = 30
DEFAULT_CONSENT_VERSION = "v4"

# SiliconFlow (OpenAI-compatible, Chat Completions only). Thinking is always off:
# 2026-11-30 probe, with it on Qwen took 19-29 s per route call and DeepSeek returned
# unparseable JSON, and ``reasoning_effort`` does not switch it off.
SILICONFLOW_BASE_URL = "https://api.siliconflow.cn/v1"
NO_THINKING = {"enable_thinking": False}
DEFAULT_CODE_SENDER = "log"
DEFAULT_SMTP_PORT = 587
DEFAULT_AUTH_IP_DAY_LIMIT = 100
DEFAULT_WEB_POLL_WAIT_SECONDS = 20.0
DEFAULT_WEB_RUN_IDLE_SECONDS = 900.0
DEFAULT_WEB_TURN_WORKERS = 4
DEFAULT_WEB_THINKING_PANEL = "full"
DEFAULT_REPORT_SAMPLES = 5
DEFAULT_REPORT_MIN_SHARE = 0.6
DEFAULT_REPORT_ENABLED = True

_REASONING_EFFORTS = ("minimal", "low", "medium", "high")
# Per-stage reasoning-effort variables. An unset stage inherits
# ``reasoning_effort(None)`` (the general default) instead of the provider's
# own default (C4): the caller always gets a concrete value back.
_STAGE_EFFORT_ENV = {
    "route": "SOCIONICS_ROUTE_REASONING_EFFORT",
    "response": "SOCIONICS_RESPONSE_REASONING_EFFORT",
    "extraction": "SOCIONICS_EXTRACTION_REASONING_EFFORT",
    "observation": "SOCIONICS_OBSERVATION_REASONING_EFFORT",
    "judge": "SOCIONICS_JUDGE_REASONING_EFFORT",
    "report": "SOCIONICS_REPORT_REASONING_EFFORT",
    "signal": "SOCIONICS_SIGNAL_REASONING_EFFORT",
}
_INTERVIEW_ADAPTERS = ("openai", "fake")
_INTERVIEW_STYLES = ("warm", "concise")
_POSTERIOR_MODES = ("shadow", "advisory", "primary")
_CALIBRATION_REPORT_DIR = "data/calibration/reports/"
_CODE_SENDERS = ("log", "smtp")
_THINKING_PANEL_MODES = ("full", "timings", "off")


class ConfigurationError(ValueError):
    """An environment variable has an invalid value or is not yet usable."""


_ENV_FILE_LOADED = False


def load_local_env() -> None:
    """Load a local ``.env`` file without overriding an already-exported
    variable (idempotent per process).

    This is the single place every entry point -- ``describe()`` and every
    CLI subcommand -- goes through so a value set only in ``.env`` (not the
    shell) is actually visible to ``os.environ`` before anything reads it.
    Best-effort: when ``python-dotenv`` is not installed this quietly does
    nothing (``openai_adapter._load_local_env`` is the provider-path entry
    point that still hard-fails when the package is missing, since building
    an OpenAI client requires it).
    """

    global _ENV_FILE_LOADED
    if _ENV_FILE_LOADED:
        return
    _ENV_FILE_LOADED = True
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(override=False)


def _dotenv_file_values() -> dict[str, str]:
    """Parse the local ``.env`` file (if any) without mutating the
    environment; used only so :func:`describe` can attribute a variable's
    effective value to the file vs. the shell environment."""

    try:
        from dotenv import dotenv_values
    except ImportError:
        return {}
    return {key: value for key, value in dotenv_values().items() if value is not None}


def _raw(name: str) -> str | None:
    return os.environ.get(name)


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def language_fallback() -> str | None:
    """Internal channel: language used when no request language is set.

    Set by our own code (MCP subprocess env) and tests, never documented in
    ``.env.example``; ``locale.language()`` validates it.
    """

    return _blank_to_none(_raw("SOCIONICS_LANGUAGE"))


# --- Connection ------------------------------------------------------------
STRUCTURED_OUTPUT_MODES = ("json_schema", "tool", "chat")


def structured_output_mode() -> str:
    """``json_schema`` (default), ``tool`` (forced function tool, for relays
    that drop the Responses ``text.format`` parameter) or ``chat`` (Chat
    Completions ``response_format``, for relays that reject structured
    Responses requests)."""

    value = _blank_to_none(_raw("SOCIONICS_OPENAI_STRUCTURED_OUTPUT"))
    if value is None:
        return "json_schema"
    if value not in STRUCTURED_OUTPUT_MODES:
        raise ConfigurationError(
            "SOCIONICS_OPENAI_STRUCTURED_OUTPUT must be one of: " + ", ".join(STRUCTURED_OUTPUT_MODES)
        )
    return value


def api_key() -> str | None:
    # When the main provider is SiliconFlow its key lives in one variable
    # (SOCIONICS_SILICONFLOW_API_KEY); OPENAI_API_KEY (the relay key) is ignored
    # so it is never sent to SiliconFlow.
    if base_url() == SILICONFLOW_BASE_URL:
        return siliconflow_api_key()
    return _blank_to_none(_raw("OPENAI_API_KEY"))


def base_url() -> str | None:
    """The API root, or ``None``. Only ``OPENAI_BASE_URL`` is read; the
    removed ``API_URL`` alias is never consulted (C4)."""

    value = _blank_to_none(_raw("OPENAI_BASE_URL"))
    if value is None:
        return None
    resolved = value.rstrip("/")
    # OpenAI's client appends the resource path. Accept a commonly copied
    # full Responses endpoint while storing only the API root.
    if resolved.endswith("/responses"):
        resolved = resolved[: -len("/responses")]
    return resolved or None


def _normalize_base_url(value: str | None) -> str | None:
    if value is None:
        return None
    resolved = value.rstrip("/")
    if resolved.endswith("/responses"):
        resolved = resolved[: -len("/responses")]
    return resolved or None


def _relay_base_url() -> str | None:
    # Never fall back to SiliconFlow: that would send the relay's Gemini/Claude keys there.
    resolved = base_url()
    return None if resolved == SILICONFLOW_BASE_URL else resolved


def gemini_api_key() -> str | None:
    return _blank_to_none(_raw("SOCIONICS_PANEL_GEMINI_API_KEY"))


def gemini_base_url() -> str | None:
    """``SOCIONICS_PANEL_GEMINI_BASE_URL`` when set, otherwise the shared ``base_url()``."""

    return _normalize_base_url(_blank_to_none(_raw("SOCIONICS_PANEL_GEMINI_BASE_URL"))) or _relay_base_url()


def siliconflow_api_key() -> str | None:
    """Key for SiliconFlow: the main model when ``OPENAI_BASE_URL`` is SiliconFlow,
    the DeepSeek/Qwen/GLM panel seats, the scribe and the guardrail judge; the
    base URL is the code constant ``SILICONFLOW_BASE_URL``."""

    return _blank_to_none(_raw("SOCIONICS_SILICONFLOW_API_KEY"))


def anthropic_api_key() -> str | None:
    return _blank_to_none(_raw("SOCIONICS_PANEL_CLAUDE_API_KEY"))


def anthropic_base_url() -> str | None:
    """``SOCIONICS_PANEL_CLAUDE_BASE_URL`` when set, otherwise the shared ``base_url()``."""

    return _normalize_base_url(_blank_to_none(_raw("SOCIONICS_PANEL_CLAUDE_BASE_URL"))) or _relay_base_url()


# --- Model and reasoning effort ---------------------------------------------


def model(override: str | None = None) -> str:
    if override:
        return override
    return _blank_to_none(_raw("SOCIONICS_OPENAI_MODEL")) or DEFAULT_OPENAI_MODEL


def _validate_effort(raw: str, name: str) -> str:
    value = raw.strip().lower()
    if value not in _REASONING_EFFORTS:
        raise ConfigurationError(f"{name} must be one of {_REASONING_EFFORTS}, got {raw!r}")
    return value


def reasoning_effort(stage: str | None = None, *, override: str | None = None) -> str:
    """Resolve the reasoning effort for ``stage`` (or the general default).

    ``stage`` is one of ``route``/``response``/``extraction``/``observation``/
    ``judge``, or ``None`` for the general default (also what the legacy
    theory adapter reads: ``SOCIONICS_THEORY_REASONING_EFFORT`` was removed).
    """

    if override is not None:
        return _validate_effort(override, "reasoning_effort override")
    default_raw = _blank_to_none(_raw("SOCIONICS_OPENAI_REASONING_EFFORT"))
    default = (
        _validate_effort(default_raw, "SOCIONICS_OPENAI_REASONING_EFFORT")
        if default_raw is not None
        else DEFAULT_REASONING_EFFORT
    )
    if stage is None:
        return default
    env_name = _STAGE_EFFORT_ENV.get(stage)
    if env_name is None:
        raise ValueError(f"unknown reasoning-effort stage: {stage!r}")
    raw = _blank_to_none(_raw(env_name))
    if raw is None:
        return default
    return _validate_effort(raw, env_name)


def legacy_reasoning_effort(override: str | None = None) -> str:
    """Unvalidated general reasoning effort for the legacy 24Q/tool-calling
    adapters (``openai_adapter``, ``openai_tools_adapter``,
    ``graph.langchain_adapter``), which historically accept any string --
    including values like ``xhigh``/``max`` that ``reasoning_effort()``'s
    strict interview-stage validator would reject."""

    if override is not None:
        return override
    return _blank_to_none(_raw("SOCIONICS_OPENAI_REASONING_EFFORT")) or DEFAULT_REASONING_EFFORT


def max_output_tokens() -> int:
    raw = _blank_to_none(_raw("SOCIONICS_OPENAI_MAX_OUTPUT_TOKENS"))
    if raw is None:
        return DEFAULT_MAX_OUTPUT_TOKENS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_OPENAI_MAX_OUTPUT_TOKENS must be an integer") from exc
    if value < 256:
        raise ConfigurationError("SOCIONICS_OPENAI_MAX_OUTPUT_TOKENS must be at least 256")
    return value


def timeout_seconds() -> float:
    raw = _blank_to_none(_raw("SOCIONICS_OPENAI_TIMEOUT_SECONDS"))
    if raw is None:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_OPENAI_TIMEOUT_SECONDS must be a number") from exc
    if not 1 <= value <= 300:
        raise ConfigurationError("SOCIONICS_OPENAI_TIMEOUT_SECONDS must be between 1 and 300")
    return value


def max_retries() -> int:
    """0-5 as documented; a stricter runtime clamp (if any) is the caller's
    concern (``interview.extractor._bounded_retry_count``)."""

    raw = _blank_to_none(_raw("SOCIONICS_OPENAI_MAX_RETRIES"))
    if raw is None:
        return DEFAULT_MAX_RETRIES
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_OPENAI_MAX_RETRIES must be an integer") from exc
    if not 0 <= value <= 5:
        raise ConfigurationError("SOCIONICS_OPENAI_MAX_RETRIES must be between 0 and 5")
    return value


# --- Interview behaviour -----------------------------------------------------


def judge_finish_wait_seconds() -> float:
    raw = _blank_to_none(_raw("SOCIONICS_JUDGE_FINISH_WAIT_SECONDS"))
    if raw is None:
        return DEFAULT_JUDGE_FINISH_WAIT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        # This only ever delays how promptly an interview closes, never a
        # turn-path error; an invalid value falls back instead of raising.
        return DEFAULT_JUDGE_FINISH_WAIT_SECONDS
    return max(0.0, value)


def interview_adapter() -> str:
    raw = _blank_to_none(_raw("SOCIONICS_INTERVIEW_ADAPTER"))
    if raw is None:
        return DEFAULT_INTERVIEW_ADAPTER
    value = raw.strip().lower()
    if value not in _INTERVIEW_ADAPTERS:
        raise ConfigurationError(f"SOCIONICS_INTERVIEW_ADAPTER must be one of {_INTERVIEW_ADAPTERS}")
    return value


def interview_style() -> str:
    raw = _blank_to_none(_raw("SOCIONICS_INTERVIEW_STYLE"))
    if raw is None:
        return DEFAULT_INTERVIEW_STYLE
    value = raw.strip().lower()
    if value not in _INTERVIEW_STYLES:
        raise ConfigurationError(f"SOCIONICS_INTERVIEW_STYLE must be one of {_INTERVIEW_STYLES}")
    return value


def checkpoint_dir() -> Path:
    raw = _blank_to_none(_raw("SOCIONICS_CHECKPOINT_DIR"))
    return Path(raw) if raw else Path(DEFAULT_CHECKPOINT_DIR)


def calibration_dir() -> Path:
    """Directory the calibration-export dataset is written under (PRD R6).

    Git-ignored, local data only; overridable so a run can be pointed at a
    scratch location without touching the repo's own ``data/calibration``.
    """

    raw = _blank_to_none(_raw("SOCIONICS_CALIBRATION_DIR"))
    return Path(raw) if raw else Path(DEFAULT_CALIBRATION_DIR)


def corpus_chunk_answers() -> int:
    """Max answers per provider call in ``scripts/extract_24q_observations.py``.

    A respondent's answers are split into chunks of at most this many so a
    single request stays small enough to avoid timing out; validated 1-24
    (24Q has at most 24 answers per respondent, so a value above that would
    never actually chunk anything).
    """

    raw = _blank_to_none(_raw("SOCIONICS_CORPUS_CHUNK_ANSWERS"))
    if raw is None:
        return DEFAULT_CORPUS_CHUNK_ANSWERS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_CORPUS_CHUNK_ANSWERS must be an integer") from exc
    if not 1 <= value <= 24:
        raise ConfigurationError("SOCIONICS_CORPUS_CHUNK_ANSWERS must be between 1 and 24")
    return value


def corpus_workers() -> int:
    """Number of respondents processed concurrently by
    ``scripts/extract_24q_observations.py``; validated 1-8."""

    raw = _blank_to_none(_raw("SOCIONICS_CORPUS_WORKERS"))
    if raw is None:
        return DEFAULT_CORPUS_WORKERS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_CORPUS_WORKERS must be an integer") from exc
    if not 1 <= value <= 8:
        raise ConfigurationError("SOCIONICS_CORPUS_WORKERS must be between 1 and 8")
    return value


def signal_repeats() -> int:
    """Independent labeling calls per answer for the element-signal probe's
    pilot/full stages (``scripts/label_element_signals.py``); validated 1-10."""

    raw = _blank_to_none(_raw("SOCIONICS_SIGNAL_REPEATS"))
    if raw is None:
        return DEFAULT_SIGNAL_REPEATS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_SIGNAL_REPEATS must be an integer") from exc
    if not 1 <= value <= 10:
        raise ConfigurationError("SOCIONICS_SIGNAL_REPEATS must be between 1 and 10")
    return value


def signal_alt_model() -> str | None:
    """Second model name for the element-signal probe's V4 perturbation
    variant; ``None`` (blank/unset) skips V4 entirely."""

    return _blank_to_none(_raw("SOCIONICS_SIGNAL_ALT_MODEL"))


def signal_model() -> str:
    """Model used by the element-signal probe for labeling and paraphrasing
    -- pilot/full/perturb, every variant except V4's ``alt_model`` (which
    always reads :func:`signal_alt_model` instead). Blank/unset inherits
    :func:`model` (``SOCIONICS_OPENAI_MODEL`` / its default), so the probe
    can be pinned to a dedicated model (e.g. for the pilot) without moving
    the rest of the product off its own configured model."""

    raw = _blank_to_none(_raw("SOCIONICS_SIGNAL_MODEL"))
    if raw is not None:
        return raw
    return model(None)


def context_budget_chars() -> int:
    """Character budget for one rendered context document (PRD R7,
    ``09-26-context-document``): ``socionics_agent.context.render.render_full``
    takes this as an explicit ``budget_chars`` argument rather than reading
    it itself, so only callers (the corpus CLI, later the report generator)
    need this accessor."""

    raw = _blank_to_none(_raw("SOCIONICS_CONTEXT_BUDGET_CHARS"))
    if raw is None:
        return DEFAULT_CONTEXT_BUDGET_CHARS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_CONTEXT_BUDGET_CHARS must be an integer") from exc
    if value < 1:
        raise ConfigurationError("SOCIONICS_CONTEXT_BUDGET_CHARS must be a positive integer")
    return value


def reveal_type() -> bool:
    raw = _blank_to_none(_raw("SOCIONICS_REVEAL_TYPE"))
    if raw is None:
        return False
    if raw.strip() not in {"0", "1"}:
        raise ConfigurationError("SOCIONICS_REVEAL_TYPE must be 0 or 1")
    return raw.strip() == "1"


# --- Judgement and posterior -------------------------------------------------


def reference_type() -> str | None:
    """Owner-only calibration label for this run (PRD R6), or ``None`` unset.

    Same effect as the ``:label`` command -- set once at startup rather than
    mid-conversation. Never surfaced to the user; an unknown code fails
    fast rather than silently no-op'ing, matching
    ``InterviewCoordinator.set_reference_type``'s own validation.
    """

    from .constants import SOCIONICS_TYPES

    raw = _blank_to_none(_raw("SOCIONICS_REFERENCE_TYPE"))
    if raw is None:
        return None
    value = raw.strip().upper()
    if value not in SOCIONICS_TYPES:
        raise ConfigurationError(f"SOCIONICS_REFERENCE_TYPE must be one of {SOCIONICS_TYPES}")
    return value


def posterior_mode() -> str:
    """Validated posterior mode; ``primary`` fails fast (reserved, C2).

    The Bayesian shadow-posterior task consumes this value; this task only
    validates it.
    """

    raw = _blank_to_none(_raw("SOCIONICS_POSTERIOR_MODE"))
    value = (raw or DEFAULT_POSTERIOR_MODE).strip().lower()
    if value not in _POSTERIOR_MODES:
        raise ConfigurationError(f"SOCIONICS_POSTERIOR_MODE must be one of {_POSTERIOR_MODES}")
    if value == "primary":
        raise ConfigurationError(
            "SOCIONICS_POSTERIOR_MODE=primary is reserved until a calibration report exists under "
            f"{_CALIBRATION_REPORT_DIR}; use shadow or advisory"
        )
    return value


# --- Tracing (LangSmith) -----------------------------------------------------
# RUN_NAME/EXPERIMENT/ENDPOINT/HIDE_IO are intentionally not exposed here:
# they are script-only CLI options (see scripts/run_frozen_pilot.py), never
# environment variables (C4).


def langsmith_enabled_raw() -> bool | None:
    """``None`` when unset -- the caller decides the default (usually a
    per-invocation ``--langsmith-enable`` flag takes precedence)."""

    raw = _blank_to_none(_raw("SOCIONICS_LANGSMITH_ENABLED"))
    if raw is None:
        return None
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def langsmith_project() -> str | None:
    return _blank_to_none(_raw("SOCIONICS_LANGSMITH_PROJECT"))


def langsmith_api_key() -> str | None:
    return _blank_to_none(_raw("SOCIONICS_LANGSMITH_API_KEY"))


# --- Web service --------------------------------------------------------------


def web_host() -> str:
    return _blank_to_none(_raw("SOCIONICS_WEB_HOST")) or "127.0.0.1"


def web_port() -> int:
    raw = _blank_to_none(_raw("SOCIONICS_WEB_PORT"))
    if raw is None:
        return 8000
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_WEB_PORT must be an integer") from exc
    if not 1 <= value <= 65535:
        raise ConfigurationError("SOCIONICS_WEB_PORT must be between 1 and 65535")
    return value


def web_dir() -> Path:
    """Directory the web service's SQLite store and future uploads live under.

    Created with restrictive permissions at app startup (see
    ``socionics_agent.web.db.ensure_storage_dir``), never committed --
    ``data/web/`` is git-ignored.
    """

    raw = _blank_to_none(_raw("SOCIONICS_WEB_DIR"))
    return Path(raw) if raw else Path("data/web")


# --- Interview runs API (09-26-interview-runs-api) --------------------------


def web_poll_wait_seconds() -> float:
    """Upper bound, in seconds, on how long ``GET /transcript`` may
    long-poll when the caller asks to wait longer (PRD R3); validated 0-25
    so one polling request can never tie up a threadpool worker for long."""

    raw = _blank_to_none(_raw("SOCIONICS_WEB_POLL_WAIT_SECONDS"))
    if raw is None:
        return DEFAULT_WEB_POLL_WAIT_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_WEB_POLL_WAIT_SECONDS must be a number") from exc
    if not 0 <= value <= 25:
        raise ConfigurationError("SOCIONICS_WEB_POLL_WAIT_SECONDS must be between 0 and 25")
    return value


def web_run_idle_seconds() -> float:
    """How long an interview run's coordinator may sit idle in memory
    before the background sweeper closes it (PRD R4); the private
    checkpoint is untouched, so the next request simply resumes it."""

    raw = _blank_to_none(_raw("SOCIONICS_WEB_RUN_IDLE_SECONDS"))
    if raw is None:
        return DEFAULT_WEB_RUN_IDLE_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_WEB_RUN_IDLE_SECONDS must be a number") from exc
    if value < 0:
        raise ConfigurationError("SOCIONICS_WEB_RUN_IDLE_SECONDS must be at least 0")
    return value


def web_turn_workers() -> int:
    """Worker threads processing interview turns concurrently across all
    runs (PRD R4); validated 1-16 -- one process, so this bounds how many
    provider calls can be in flight for this service at once."""

    raw = _blank_to_none(_raw("SOCIONICS_WEB_TURN_WORKERS"))
    if raw is None:
        return DEFAULT_WEB_TURN_WORKERS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_WEB_TURN_WORKERS must be an integer") from exc
    if not 1 <= value <= 16:
        raise ConfigurationError("SOCIONICS_WEB_TURN_WORKERS must be between 1 and 16")
    return value


def thinking_panel_mode() -> str:
    """Visibility of the interview page's "thinking" panel (``09-26-turn-trace`` R6).

    ``full`` (default) includes runtime internals (accepted facts, judge
    top-3, gate/planner decisions, ...) alongside per-stage timings -- note
    the priming risk this carries (the judge's top-3 type codes are visible
    mid-interview). ``timings`` strips ``internals`` and returns only
    per-stage timings. ``off`` refuses the trace endpoint outright (403
    ``thinking_panel_disabled``)."""

    raw = _blank_to_none(_raw("SOCIONICS_WEB_THINKING_PANEL"))
    value = (raw or DEFAULT_WEB_THINKING_PANEL).strip().lower()
    if value not in _THINKING_PANEL_MODES:
        raise ConfigurationError(f"SOCIONICS_WEB_THINKING_PANEL must be one of {_THINKING_PANEL_MODES}")
    return value


# --- Report generation (09-26-report-generation) ---------------------------


def report_enabled() -> bool:
    """Whether a completed run's report is generated at all (PRD R8).

    Off in an offline deployment that never wants a provider call fired from
    the completion hook; validated 0/1 like every other boolean flag here.
    """

    raw = _blank_to_none(_raw("SOCIONICS_REPORT_ENABLED"))
    if raw is None:
        return DEFAULT_REPORT_ENABLED
    if raw.strip() not in {"0", "1"}:
        raise ConfigurationError("SOCIONICS_REPORT_ENABLED must be 0 or 1")
    return raw.strip() == "1"


def report_samples() -> int:
    """Independent document-typer samples per report (PRD R3); validated 1-15."""

    raw = _blank_to_none(_raw("SOCIONICS_REPORT_SAMPLES"))
    if raw is None:
        return DEFAULT_REPORT_SAMPLES
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_REPORT_SAMPLES must be an integer") from exc
    if not 1 <= value <= 15:
        raise ConfigurationError("SOCIONICS_REPORT_SAMPLES must be between 1 and 15")
    return value


def report_min_share() -> float:
    """Minimum top-type vote share for a ``judged`` (vs. ``leaning``) verdict
    (PRD R3); validated to be in ``(0, 1]`` -- ``0`` would make every non-tied
    outcome ``judged`` regardless of how split the votes are, which defeats
    the wording distinction entirely."""

    raw = _blank_to_none(_raw("SOCIONICS_REPORT_MIN_SHARE"))
    if raw is None:
        return DEFAULT_REPORT_MIN_SHARE
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_REPORT_MIN_SHARE must be a number") from exc
    if not 0 < value <= 1:
        raise ConfigurationError("SOCIONICS_REPORT_MIN_SHARE must be between 0 (exclusive) and 1")
    return value


# --- Auth and users (verification codes, sessions, consent) -----------------


def web_secret() -> str | None:
    """The server secret mixed into every verification-code hash (PRD R3
    of ``09-26-auth-and-users``); ``None`` when unset --
    ``socionics_agent.web.security.resolve_server_secret`` then generates a
    per-process replacement and warns, since codes and sessions hashed with
    it will not survive a restart."""

    return _blank_to_none(_raw("SOCIONICS_WEB_SECRET"))


def web_secure_cookies() -> bool:
    """Whether the session cookie gets the ``Secure`` attribute; default
    off because local development runs on plain http."""

    raw = _blank_to_none(_raw("SOCIONICS_WEB_SECURE_COOKIES"))
    if raw is None:
        return False
    if raw.strip() not in {"0", "1"}:
        raise ConfigurationError("SOCIONICS_WEB_SECURE_COOKIES must be 0 or 1")
    return raw.strip() == "1"


def session_days() -> int:
    raw = _blank_to_none(_raw("SOCIONICS_SESSION_DAYS"))
    if raw is None:
        return DEFAULT_SESSION_DAYS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_SESSION_DAYS must be an integer") from exc
    if value < 1:
        raise ConfigurationError("SOCIONICS_SESSION_DAYS must be at least 1")
    return value


def consent_version() -> str:
    """The consent document version a login must accept (unvalidated: any
    non-empty string identifies a document revision, decided outside this
    codebase)."""

    return _blank_to_none(_raw("SOCIONICS_CONSENT_VERSION")) or DEFAULT_CONSENT_VERSION


def code_sender_kind() -> str:
    raw = _blank_to_none(_raw("SOCIONICS_CODE_SENDER"))
    if raw is None:
        return DEFAULT_CODE_SENDER
    value = raw.strip().lower()
    if value not in _CODE_SENDERS:
        raise ConfigurationError(f"SOCIONICS_CODE_SENDER must be one of {_CODE_SENDERS}")
    return value


def smtp_host() -> str | None:
    return _blank_to_none(_raw("SOCIONICS_SMTP_HOST"))


def smtp_port() -> int:
    raw = _blank_to_none(_raw("SOCIONICS_SMTP_PORT"))
    if raw is None:
        return DEFAULT_SMTP_PORT
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_SMTP_PORT must be an integer") from exc
    if not 1 <= value <= 65535:
        raise ConfigurationError("SOCIONICS_SMTP_PORT must be between 1 and 65535")
    return value


def smtp_user() -> str | None:
    return _blank_to_none(_raw("SOCIONICS_SMTP_USER"))


def smtp_password() -> str | None:
    return _blank_to_none(_raw("SOCIONICS_SMTP_PASSWORD"))


def smtp_from() -> str | None:
    return _blank_to_none(_raw("SOCIONICS_SMTP_FROM"))


def smtp_starttls() -> bool:
    raw = _blank_to_none(_raw("SOCIONICS_SMTP_STARTTLS"))
    if raw is None:
        return True
    if raw.strip() not in {"0", "1"}:
        raise ConfigurationError("SOCIONICS_SMTP_STARTTLS must be 0 or 1")
    return raw.strip() == "1"


def auth_ip_day_limit() -> int:
    """Verification-code requests allowed per client IP per 24 h (PRD R3 of
    ``09-26-auth-and-users``). Higher than the per-contact limit on purpose:
    many users share one address behind NAT (campus/office networks), and
    behind a reverse proxy the address is the proxy's unless
    ``SOCIONICS_WEB_FORWARDED_ALLOW_IPS`` is set."""

    raw = _blank_to_none(_raw("SOCIONICS_AUTH_IP_DAY_LIMIT"))
    if raw is None:
        return DEFAULT_AUTH_IP_DAY_LIMIT
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError("SOCIONICS_AUTH_IP_DAY_LIMIT must be an integer") from exc
    if value < 1:
        raise ConfigurationError("SOCIONICS_AUTH_IP_DAY_LIMIT must be at least 1")
    return value


def web_forwarded_allow_ips() -> str | None:
    """Comma-separated proxy addresses whose ``X-Forwarded-*`` headers uvicorn
    may trust (passed as ``forwarded_allow_ips`` with ``proxy_headers=True``
    by the ``serve`` command). ``None`` when unset: no proxy header is ever
    trusted, and ``request.client.host`` is the TCP peer."""

    return _blank_to_none(_raw("SOCIONICS_WEB_FORWARDED_ALLOW_IPS"))


# --- Deprecated variables -----------------------------------------------------

_DEPRECATED_VARIABLES: dict[str, str] = {
    "API_URL": "OPENAI_BASE_URL",
    "SOCIONICS_THEORY_REASONING_EFFORT": "SOCIONICS_OPENAI_REASONING_EFFORT",
    "SOCIONICS_OPENAI_BASELINE_MAX_OUTPUT_TOKENS": "SOCIONICS_OPENAI_MAX_OUTPUT_TOKENS",
    "SOCIONICS_LANGSMITH": "SOCIONICS_LANGSMITH_ENABLED",
    "LANGSMITH_API_KEY": "SOCIONICS_LANGSMITH_API_KEY",
    "LANGCHAIN_API_KEY": "SOCIONICS_LANGSMITH_API_KEY",
    "SOCIONICS_LANGSMITH_RUN_NAME": "the --langsmith-run-name option of scripts/run_frozen_pilot.py",
    "SOCIONICS_LANGSMITH_EXPERIMENT": "the --langsmith-experiment option of scripts/run_frozen_pilot.py",
    "SOCIONICS_LANGSMITH_ENDPOINT": "the --langsmith-endpoint option of scripts/run_frozen_pilot.py",
    "SOCIONICS_LANGSMITH_HIDE_IO": "the --langsmith-hide-io option of scripts/run_frozen_pilot.py",
}


def deprecated_present() -> list[tuple[str, str]]:
    """Removed variable names still set in the environment, with their
    replacement, in a fixed (dict-insertion) order."""

    return [
        (name, replacement)
        for name, replacement in _DEPRECATED_VARIABLES.items()
        if _raw(name) is not None
    ]


# --- describe() for `socionics-agent config` --------------------------------

_SECRET_NAMES = frozenset(
    {
        "OPENAI_API_KEY",
        "SOCIONICS_PANEL_GEMINI_API_KEY",
        "SOCIONICS_PANEL_CLAUDE_API_KEY",
        "SOCIONICS_SILICONFLOW_API_KEY",
        "SOCIONICS_LANGSMITH_API_KEY",
        "SOCIONICS_WEB_SECRET",
        "SOCIONICS_SMTP_PASSWORD",
    }
)


def _format_default_number(value: float) -> str:
    """``describe()`` prints an integral float default (``120.0``) without
    the trailing ``.0``; a non-integral default would still print in full."""

    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


# name -> default display value (``None`` when there is no default, i.e. the
# variable is optional and empty by default).
_VARIABLE_DEFAULTS: dict[str, str | None] = {
    # 连接
    "OPENAI_API_KEY": None,
    "OPENAI_BASE_URL": None,
    "SOCIONICS_PANEL_GEMINI_API_KEY": None,
    "SOCIONICS_PANEL_GEMINI_BASE_URL": None,
    "SOCIONICS_PANEL_CLAUDE_API_KEY": None,
    "SOCIONICS_PANEL_CLAUDE_BASE_URL": None,
    "SOCIONICS_SILICONFLOW_API_KEY": None,
    "SOCIONICS_OPENAI_STRUCTURED_OUTPUT": "json_schema",
    # 模型与推理强度
    "SOCIONICS_OPENAI_MODEL": DEFAULT_OPENAI_MODEL,
    "SOCIONICS_OPENAI_REASONING_EFFORT": DEFAULT_REASONING_EFFORT,
    "SOCIONICS_ROUTE_REASONING_EFFORT": None,
    "SOCIONICS_RESPONSE_REASONING_EFFORT": None,
    "SOCIONICS_EXTRACTION_REASONING_EFFORT": None,
    "SOCIONICS_OBSERVATION_REASONING_EFFORT": None,
    "SOCIONICS_JUDGE_REASONING_EFFORT": None,
    "SOCIONICS_REPORT_REASONING_EFFORT": None,
    "SOCIONICS_OPENAI_MAX_OUTPUT_TOKENS": str(DEFAULT_MAX_OUTPUT_TOKENS),
    "SOCIONICS_OPENAI_TIMEOUT_SECONDS": _format_default_number(DEFAULT_TIMEOUT_SECONDS),
    "SOCIONICS_OPENAI_MAX_RETRIES": str(DEFAULT_MAX_RETRIES),
    # 访谈行为
    "SOCIONICS_INTERVIEW_ADAPTER": DEFAULT_INTERVIEW_ADAPTER,
    "SOCIONICS_INTERVIEW_STYLE": DEFAULT_INTERVIEW_STYLE,
    "SOCIONICS_CHECKPOINT_DIR": DEFAULT_CHECKPOINT_DIR,
    "SOCIONICS_REVEAL_TYPE": "0",
    # 判定与后验
    "SOCIONICS_JUDGE_FINISH_WAIT_SECONDS": _format_default_number(DEFAULT_JUDGE_FINISH_WAIT_SECONDS),
    "SOCIONICS_POSTERIOR_MODE": DEFAULT_POSTERIOR_MODE,
    "SOCIONICS_REFERENCE_TYPE": None,
    "SOCIONICS_CALIBRATION_DIR": DEFAULT_CALIBRATION_DIR,
    "SOCIONICS_CORPUS_CHUNK_ANSWERS": str(DEFAULT_CORPUS_CHUNK_ANSWERS),
    "SOCIONICS_CORPUS_WORKERS": str(DEFAULT_CORPUS_WORKERS),
    "SOCIONICS_SIGNAL_REPEATS": str(DEFAULT_SIGNAL_REPEATS),
    "SOCIONICS_SIGNAL_MODEL": None,
    "SOCIONICS_SIGNAL_REASONING_EFFORT": None,
    "SOCIONICS_SIGNAL_ALT_MODEL": None,
    "SOCIONICS_CONTEXT_BUDGET_CHARS": str(DEFAULT_CONTEXT_BUDGET_CHARS),
    # 追踪（LangSmith）
    "SOCIONICS_LANGSMITH_ENABLED": "0",
    "SOCIONICS_LANGSMITH_API_KEY": None,
    "SOCIONICS_LANGSMITH_PROJECT": None,
    # Web 服务
    "SOCIONICS_WEB_HOST": "127.0.0.1",
    "SOCIONICS_WEB_PORT": "8000",
    "SOCIONICS_WEB_DIR": "data/web",
    "SOCIONICS_WEB_FORWARDED_ALLOW_IPS": None,
    # 访谈运行 API
    "SOCIONICS_WEB_POLL_WAIT_SECONDS": _format_default_number(DEFAULT_WEB_POLL_WAIT_SECONDS),
    "SOCIONICS_WEB_RUN_IDLE_SECONDS": _format_default_number(DEFAULT_WEB_RUN_IDLE_SECONDS),
    "SOCIONICS_WEB_TURN_WORKERS": str(DEFAULT_WEB_TURN_WORKERS),
    "SOCIONICS_WEB_THINKING_PANEL": DEFAULT_WEB_THINKING_PANEL,
    # 账户与登录
    "SOCIONICS_WEB_SECRET": None,
    "SOCIONICS_WEB_SECURE_COOKIES": "0",
    "SOCIONICS_SESSION_DAYS": str(DEFAULT_SESSION_DAYS),
    "SOCIONICS_CONSENT_VERSION": DEFAULT_CONSENT_VERSION,
    "SOCIONICS_CODE_SENDER": DEFAULT_CODE_SENDER,
    "SOCIONICS_SMTP_HOST": None,
    "SOCIONICS_SMTP_PORT": str(DEFAULT_SMTP_PORT),
    "SOCIONICS_SMTP_USER": None,
    "SOCIONICS_SMTP_PASSWORD": None,
    "SOCIONICS_SMTP_FROM": None,
    "SOCIONICS_SMTP_STARTTLS": "1",
    "SOCIONICS_AUTH_IP_DAY_LIMIT": str(DEFAULT_AUTH_IP_DAY_LIMIT),
    # 报告生成
    "SOCIONICS_REPORT_ENABLED": "1",
    "SOCIONICS_REPORT_SAMPLES": str(DEFAULT_REPORT_SAMPLES),
    "SOCIONICS_REPORT_MIN_SHARE": _format_default_number(DEFAULT_REPORT_MIN_SHARE),
}


def _mask(value: str) -> str:
    if len(value) <= 4:
        return "***"
    return f"{value[:2]}***{value[-2:]}"


@dataclass(frozen=True)
class ConfigVariable:
    name: str
    value: str
    source: Literal["env", "dotenv", "default"]


def describe() -> list[ConfigVariable]:
    """Every kept variable's effective value (secrets masked) and source.

    This intentionally does not run the raising validators above (e.g.
    ``posterior_mode()``): the ``config`` subcommand must be able to display
    an invalid value instead of crashing on it. Loads a local ``.env`` first
    (idempotent) so a value set only there is visible here too, and labels
    such a variable's source as ``"dotenv"`` rather than ``"env"`` when the
    effective value matches what the file defines.
    """

    load_local_env()
    file_values = _dotenv_file_values()
    rows: list[ConfigVariable] = []
    for name, default in _VARIABLE_DEFAULTS.items():
        raw = _blank_to_none(_raw(name))
        if raw is not None:
            file_value = file_values.get(name)
            source = "dotenv" if file_value is not None and file_value == raw else "env"
            value = raw
        else:
            value, source = (default or ""), "default"
        if name in _SECRET_NAMES and value:
            value = _mask(value)
        rows.append(ConfigVariable(name=name, value=value, source=source))
    return rows


__all__ = [
    "ConfigVariable",
    "ConfigurationError",
    "DEFAULT_AUTH_IP_DAY_LIMIT",
    "DEFAULT_CALIBRATION_DIR",
    "DEFAULT_CHECKPOINT_DIR",
    "DEFAULT_CODE_SENDER",
    "DEFAULT_CONSENT_VERSION",
    "SILICONFLOW_BASE_URL",
    "NO_THINKING",
    "DEFAULT_CONTEXT_BUDGET_CHARS",
    "DEFAULT_CORPUS_CHUNK_ANSWERS",
    "DEFAULT_CORPUS_WORKERS",
    "DEFAULT_INTERVIEW_ADAPTER",
    "DEFAULT_INTERVIEW_STYLE",
    "DEFAULT_JUDGE_FINISH_WAIT_SECONDS",
    "DEFAULT_MAX_OUTPUT_TOKENS",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_OPENAI_MODEL",
    "DEFAULT_POSTERIOR_MODE",
    "DEFAULT_REASONING_EFFORT",
    "DEFAULT_REPORT_ENABLED",
    "DEFAULT_REPORT_MIN_SHARE",
    "DEFAULT_REPORT_SAMPLES",
    "DEFAULT_SESSION_DAYS",
    "DEFAULT_SIGNAL_REPEATS",
    "DEFAULT_SMTP_PORT",
    "DEFAULT_TIMEOUT_SECONDS",
    "DEFAULT_WEB_POLL_WAIT_SECONDS",
    "DEFAULT_WEB_RUN_IDLE_SECONDS",
    "DEFAULT_WEB_THINKING_PANEL",
    "DEFAULT_WEB_TURN_WORKERS",
    "anthropic_api_key",
    "anthropic_base_url",
    "api_key",
    "siliconflow_api_key",
    "auth_ip_day_limit",
    "base_url",
    "calibration_dir",
    "checkpoint_dir",
    "code_sender_kind",
    "consent_version",
    "context_budget_chars",
    "corpus_chunk_answers",
    "corpus_workers",
    "gemini_api_key",
    "gemini_base_url",
    "deprecated_present",
    "describe",
    "interview_adapter",
    "interview_style",
    "judge_finish_wait_seconds",
    "langsmith_api_key",
    "langsmith_enabled_raw",
    "langsmith_project",
    "legacy_reasoning_effort",
    "load_local_env",
    "max_output_tokens",
    "max_retries",
    "model",
    "posterior_mode",
    "reasoning_effort",
    "reference_type",
    "report_enabled",
    "report_min_share",
    "report_samples",
    "reveal_type",
    "session_days",
    "signal_alt_model",
    "signal_model",
    "signal_repeats",
    "smtp_from",
    "smtp_host",
    "smtp_password",
    "smtp_port",
    "smtp_starttls",
    "smtp_user",
    "thinking_panel_mode",
    "timeout_seconds",
    "web_dir",
    "web_forwarded_allow_ips",
    "web_host",
    "web_poll_wait_seconds",
    "web_port",
    "web_run_idle_seconds",
    "web_secret",
    "web_secure_cookies",
    "web_turn_workers",
]
