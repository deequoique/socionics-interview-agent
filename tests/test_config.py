"""Regression tests for the centralized environment-variable configuration.

See ``.trellis/tasks/09-20-interview-config-consolidation/prd.md`` (C1-C5,
AC9) for the consolidation rules this module implements.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from socionics_agent import config


ROOT = Path(__file__).resolve().parents[1]
_VAR_TOKEN_RE = re.compile(r"\b(?:SOCIONICS|OPENAI)_[A-Z0-9_]+\b")
# Actual environment-variable references are always quoted string literals
# (os.getenv("NAME"), a dict key, an argparse dest comment, ...); a bare
# identifier like SOCIONICS_TYPES (a Python constant, not an env var) would
# otherwise be a false positive.
_QUOTED_VAR_TOKEN_RE = re.compile(r"[\"'`]((?:SOCIONICS|OPENAI)_[A-Z0-9_]+)[\"'`]")

# Removed/deprecated names (C4): must never be read as an operational
# setting anywhere in the source tree (config.py's own deprecation-notice
# machinery only checks *presence*, via a dict of literal strings, never a
# literal ``os.getenv("<removed name>")``/``os.environ.get(...)`` call).
# Internal channels read by code but deliberately not user configuration
# (language is per request; see socionics_agent/locale.py).
_INTERNAL_NAMES = ("SOCIONICS_LANGUAGE",)

_REMOVED_NAMES = (
    "API_URL",
    "SOCIONICS_THEORY_REASONING_EFFORT",
    "SOCIONICS_OPENAI_BASELINE_MAX_OUTPUT_TOKENS",
    "SOCIONICS_LANGSMITH",
    "LANGSMITH_API_KEY",
    "LANGCHAIN_API_KEY",
    "SOCIONICS_LANGSMITH_RUN_NAME",
    "SOCIONICS_LANGSMITH_EXPERIMENT",
    "SOCIONICS_LANGSMITH_ENDPOINT",
    "SOCIONICS_LANGSMITH_HIDE_IO",
)

# Files allowed to call os.getenv/os.environ.get directly with a
# SOCIONICS_*/OPENAI_* literal instead of going through config.py:
# - interview/extractor.py belongs to the concurrent 09-20-pipeline-bug-sweep
#   task (this task may only touch one line of it: _bounded_retry_count's
#   default source, still a literal read of the same kept variable).
# - the two probe-drafting scripts are one-off, LLM-assisted, never-run-in-CI
#   tooling explicitly out of scope for runtime configuration consolidation.
_STRAY_GETENV_ALLOWLIST = frozenset(
    {
        ROOT / "socionics_agent" / "interview" / "extractor.py",
        ROOT / "scripts" / "translate_augusta_probes.py",
        ROOT / "scripts" / "draft_contrast_probes.py",
    }
)

_RAW_ENV_CALL_RE = re.compile(r'os\.(?:getenv|environ\.get)\(\s*["\'](\w+)["\']')

# Quoted identifiers that happen to match the SOCIONICS_/OPENAI_ shape but
# are Python constants (e.g. a type-code enum), never environment variables.
_NON_ENV_QUOTED_IDENTIFIERS = frozenset({"SOCIONICS_TYPES"})


@contextmanager
def _env(**changes):
    import os

    _MISSING = object()
    saved = {key: os.environ.get(key, _MISSING) for key in changes}
    try:
        for key, value in changes.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in saved.items():
            if value is _MISSING:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _env_example_vars() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    names: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name = stripped.split("=", 1)[0].strip()
        if _VAR_TOKEN_RE.fullmatch(name):
            names.add(name)
    return names


def _source_files() -> list[Path]:
    return sorted((ROOT / "socionics_agent").rglob("*.py")) + sorted((ROOT / "scripts").rglob("*.py"))


def _code_referenced_vars() -> set[str]:
    """Every SOCIONICS_*/OPENAI_* token appearing in non-comment source code."""

    names: set[str] = set()
    for path in _source_files():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("#"):
                continue
            names.update(_QUOTED_VAR_TOKEN_RE.findall(line))
    return names - _NON_ENV_QUOTED_IDENTIFIERS


class DescribeAndDeprecatedTests(unittest.TestCase):
    def test_describe_masks_secret_values(self):
        with _env(OPENAI_API_KEY="sk-super-secret-value", SOCIONICS_LANGSMITH_API_KEY=None):
            rows = {row.name: row for row in config.describe()}
        self.assertEqual(rows["OPENAI_API_KEY"].source, "env")
        self.assertNotIn("sk-super-secret-value", rows["OPENAI_API_KEY"].value)
        self.assertNotEqual(rows["OPENAI_API_KEY"].value, "")

    def test_describe_reports_default_source_when_unset(self):
        with _env(SOCIONICS_OPENAI_MODEL=None):
            rows = {row.name: row for row in config.describe()}
        self.assertEqual(rows["SOCIONICS_OPENAI_MODEL"].source, "default")
        self.assertEqual(rows["SOCIONICS_OPENAI_MODEL"].value, config.DEFAULT_OPENAI_MODEL)

    def test_deprecated_present_lists_only_variables_actually_set(self):
        with _env(API_URL=None, SOCIONICS_THEORY_REASONING_EFFORT="high"):
            present = dict(config.deprecated_present())
        self.assertNotIn("API_URL", present)
        self.assertEqual(present["SOCIONICS_THEORY_REASONING_EFFORT"], "SOCIONICS_OPENAI_REASONING_EFFORT")

    def test_deprecated_present_empty_when_nothing_set(self):
        with _env(**{name: None for name in _REMOVED_NAMES}):
            self.assertEqual(config.deprecated_present(), [])

    def test_integral_float_defaults_print_without_a_trailing_zero(self):
        with _env(SOCIONICS_OPENAI_TIMEOUT_SECONDS=None, SOCIONICS_JUDGE_FINISH_WAIT_SECONDS=None):
            rows = {row.name: row for row in config.describe()}
        self.assertEqual(rows["SOCIONICS_OPENAI_TIMEOUT_SECONDS"].value, "120")
        self.assertEqual(rows["SOCIONICS_JUDGE_FINISH_WAIT_SECONDS"].value, "25")


class LoadLocalEnvTests(unittest.TestCase):
    """C-follow-up: ``.env``-only values must reach ``describe()``, labeled
    distinctly from a shell-exported variable."""

    def setUp(self):
        # ``load_local_env`` is idempotent per process; force each test to
        # go through its dotenv-loading branch again.
        self._saved_loaded = config._ENV_FILE_LOADED
        config._ENV_FILE_LOADED = False
        self.addCleanup(setattr, config, "_ENV_FILE_LOADED", self._saved_loaded)

    def test_dotenv_only_value_is_loaded_and_labeled_dotenv(self):
        with _env(SOCIONICS_INTERVIEW_STYLE=None), patch(
            "dotenv.dotenv_values", return_value={"SOCIONICS_INTERVIEW_STYLE": "concise"}
        ), patch(
            "dotenv.load_dotenv",
            side_effect=lambda override=False: bool(
                os.environ.setdefault("SOCIONICS_INTERVIEW_STYLE", "concise")
            ),
        ):
            rows = {row.name: row for row in config.describe()}
        self.assertEqual(rows["SOCIONICS_INTERVIEW_STYLE"].value, "concise")
        self.assertEqual(rows["SOCIONICS_INTERVIEW_STYLE"].source, "dotenv")

    def test_shell_value_is_labeled_env_even_when_dotenv_defines_a_different_value(self):
        with _env(SOCIONICS_INTERVIEW_STYLE="warm"), patch(
            "dotenv.dotenv_values", return_value={"SOCIONICS_INTERVIEW_STYLE": "concise"}
        ), patch("dotenv.load_dotenv"):
            rows = {row.name: row for row in config.describe()}
        self.assertEqual(rows["SOCIONICS_INTERVIEW_STYLE"].value, "warm")
        self.assertEqual(rows["SOCIONICS_INTERVIEW_STYLE"].source, "env")

    def test_missing_dotenv_package_falls_back_silently(self):
        original_import = __import__

        def _no_dotenv(name, *args, **kwargs):
            if name == "dotenv":
                raise ImportError("no dotenv for this test")
            return original_import(name, *args, **kwargs)

        with _env(SOCIONICS_INTERVIEW_STYLE=None), patch("builtins.__import__", side_effect=_no_dotenv):
            rows = {row.name: row for row in config.describe()}
        self.assertEqual(rows["SOCIONICS_INTERVIEW_STYLE"].source, "default")


class TypedAccessorTests(unittest.TestCase):
    def test_api_key_and_base_url(self):
        with _env(OPENAI_API_KEY=None, OPENAI_BASE_URL=None):
            self.assertIsNone(config.api_key())
            self.assertIsNone(config.base_url())
        with _env(OPENAI_API_KEY="sk-test", OPENAI_BASE_URL="https://proxy.example/v1/"):
            self.assertEqual(config.api_key(), "sk-test")
            self.assertEqual(config.base_url(), "https://proxy.example/v1")

    def test_model_default_and_override(self):
        with _env(SOCIONICS_OPENAI_MODEL=None):
            self.assertEqual(config.model(), config.DEFAULT_OPENAI_MODEL)
        with _env(SOCIONICS_OPENAI_MODEL="custom-model"):
            self.assertEqual(config.model(), "custom-model")
            self.assertEqual(config.model("explicit-override"), "explicit-override")

    def test_max_output_tokens_validates_minimum(self):
        with _env(SOCIONICS_OPENAI_MAX_OUTPUT_TOKENS=None):
            self.assertEqual(config.max_output_tokens(), config.DEFAULT_MAX_OUTPUT_TOKENS)
        with _env(SOCIONICS_OPENAI_MAX_OUTPUT_TOKENS="10"):
            with self.assertRaises(config.ConfigurationError):
                config.max_output_tokens()

    def test_timeout_seconds_validates_range(self):
        with _env(SOCIONICS_OPENAI_TIMEOUT_SECONDS="400"):
            with self.assertRaises(config.ConfigurationError):
                config.timeout_seconds()
        with _env(SOCIONICS_OPENAI_TIMEOUT_SECONDS="60"):
            self.assertEqual(config.timeout_seconds(), 60.0)

    def test_max_retries_honours_full_zero_to_five_range(self):
        with _env(SOCIONICS_OPENAI_MAX_RETRIES="5"):
            self.assertEqual(config.max_retries(), 5)
        with _env(SOCIONICS_OPENAI_MAX_RETRIES="6"):
            with self.assertRaises(config.ConfigurationError):
                config.max_retries()

    def test_interview_adapter_default_and_validation(self):
        with _env(SOCIONICS_INTERVIEW_ADAPTER=None):
            self.assertEqual(config.interview_adapter(), "openai")
        with _env(SOCIONICS_INTERVIEW_ADAPTER="fake"):
            self.assertEqual(config.interview_adapter(), "fake")
        with _env(SOCIONICS_INTERVIEW_ADAPTER="bogus"):
            with self.assertRaises(config.ConfigurationError):
                config.interview_adapter()

    def test_interview_style_default_and_validation(self):
        with _env(SOCIONICS_INTERVIEW_STYLE=None):
            self.assertEqual(config.interview_style(), "warm")
        with _env(SOCIONICS_INTERVIEW_STYLE="concise"):
            self.assertEqual(config.interview_style(), "concise")
        with _env(SOCIONICS_INTERVIEW_STYLE="rude"):
            with self.assertRaises(config.ConfigurationError):
                config.interview_style()

    def test_checkpoint_dir_default_and_override(self):
        with _env(SOCIONICS_CHECKPOINT_DIR=None):
            self.assertEqual(config.checkpoint_dir(), Path(config.DEFAULT_CHECKPOINT_DIR))
        with _env(SOCIONICS_CHECKPOINT_DIR="/tmp/custom-checkpoints"):
            self.assertEqual(config.checkpoint_dir(), Path("/tmp/custom-checkpoints"))

    def test_calibration_dir_default_and_override(self):
        with _env(SOCIONICS_CALIBRATION_DIR=None):
            self.assertEqual(config.calibration_dir(), Path(config.DEFAULT_CALIBRATION_DIR))
        with _env(SOCIONICS_CALIBRATION_DIR="/tmp/custom-calibration"):
            self.assertEqual(config.calibration_dir(), Path("/tmp/custom-calibration"))

    def test_reveal_type_default_and_validation(self):
        with _env(SOCIONICS_REVEAL_TYPE=None):
            self.assertFalse(config.reveal_type())
        with _env(SOCIONICS_REVEAL_TYPE="1"):
            self.assertTrue(config.reveal_type())
        with _env(SOCIONICS_REVEAL_TYPE="yes"):
            with self.assertRaises(config.ConfigurationError):
                config.reveal_type()

    def test_judge_finish_wait_seconds_falls_back_on_invalid_value(self):
        with _env(SOCIONICS_JUDGE_FINISH_WAIT_SECONDS="not-a-number"):
            self.assertEqual(config.judge_finish_wait_seconds(), config.DEFAULT_JUDGE_FINISH_WAIT_SECONDS)
        with _env(SOCIONICS_JUDGE_FINISH_WAIT_SECONDS="5"):
            self.assertEqual(config.judge_finish_wait_seconds(), 5.0)

    def test_corpus_chunk_answers_default_and_validation(self):
        with _env(SOCIONICS_CORPUS_CHUNK_ANSWERS=None):
            self.assertEqual(config.corpus_chunk_answers(), config.DEFAULT_CORPUS_CHUNK_ANSWERS)
        with _env(SOCIONICS_CORPUS_CHUNK_ANSWERS="4"):
            self.assertEqual(config.corpus_chunk_answers(), 4)
        with _env(SOCIONICS_CORPUS_CHUNK_ANSWERS="0"):
            with self.assertRaises(config.ConfigurationError):
                config.corpus_chunk_answers()
        with _env(SOCIONICS_CORPUS_CHUNK_ANSWERS="25"):
            with self.assertRaises(config.ConfigurationError):
                config.corpus_chunk_answers()
        with _env(SOCIONICS_CORPUS_CHUNK_ANSWERS="not-a-number"):
            with self.assertRaises(config.ConfigurationError):
                config.corpus_chunk_answers()

    def test_corpus_workers_default_and_validation(self):
        with _env(SOCIONICS_CORPUS_WORKERS=None):
            self.assertEqual(config.corpus_workers(), config.DEFAULT_CORPUS_WORKERS)
        with _env(SOCIONICS_CORPUS_WORKERS="4"):
            self.assertEqual(config.corpus_workers(), 4)
        with _env(SOCIONICS_CORPUS_WORKERS="0"):
            with self.assertRaises(config.ConfigurationError):
                config.corpus_workers()
        with _env(SOCIONICS_CORPUS_WORKERS="9"):
            with self.assertRaises(config.ConfigurationError):
                config.corpus_workers()
        with _env(SOCIONICS_CORPUS_WORKERS="not-a-number"):
            with self.assertRaises(config.ConfigurationError):
                config.corpus_workers()


class SignalLabelerConfigTests(unittest.TestCase):
    """``10-06-element-signal-labeler`` PRD R10: repeat count, the ``signal``
    reasoning-effort stage, and the optional V4 alternate model."""

    def test_signal_repeats_default_and_validation(self):
        with _env(SOCIONICS_SIGNAL_REPEATS=None):
            self.assertEqual(config.signal_repeats(), config.DEFAULT_SIGNAL_REPEATS)
            self.assertEqual(config.signal_repeats(), 5)
        with _env(SOCIONICS_SIGNAL_REPEATS="1"):
            self.assertEqual(config.signal_repeats(), 1)
        with _env(SOCIONICS_SIGNAL_REPEATS="10"):
            self.assertEqual(config.signal_repeats(), 10)
        with _env(SOCIONICS_SIGNAL_REPEATS="0"):
            with self.assertRaises(config.ConfigurationError):
                config.signal_repeats()
        with _env(SOCIONICS_SIGNAL_REPEATS="11"):
            with self.assertRaises(config.ConfigurationError):
                config.signal_repeats()
        with _env(SOCIONICS_SIGNAL_REPEATS="not-a-number"):
            with self.assertRaises(config.ConfigurationError):
                config.signal_repeats()

    def test_signal_alt_model_default_and_override(self):
        with _env(SOCIONICS_SIGNAL_ALT_MODEL=None):
            self.assertIsNone(config.signal_alt_model())
        with _env(SOCIONICS_SIGNAL_ALT_MODEL="   "):
            self.assertIsNone(config.signal_alt_model())
        with _env(SOCIONICS_SIGNAL_ALT_MODEL="gpt-alt"):
            self.assertEqual(config.signal_alt_model(), "gpt-alt")

    def test_signal_model_inherits_the_product_model_when_unset(self):
        with _env(SOCIONICS_SIGNAL_MODEL=None, SOCIONICS_OPENAI_MODEL=None):
            self.assertEqual(config.signal_model(), config.DEFAULT_OPENAI_MODEL)
        with _env(SOCIONICS_SIGNAL_MODEL=None, SOCIONICS_OPENAI_MODEL="product-model"):
            self.assertEqual(config.signal_model(), "product-model")
        with _env(SOCIONICS_SIGNAL_MODEL="   ", SOCIONICS_OPENAI_MODEL="product-model"):
            self.assertEqual(config.signal_model(), "product-model")

    def test_signal_model_overrides_the_product_model_when_set(self):
        with _env(SOCIONICS_SIGNAL_MODEL="gpt-6-luna", SOCIONICS_OPENAI_MODEL="product-model"):
            self.assertEqual(config.signal_model(), "gpt-6-luna")

    def test_signal_reasoning_effort_stage_inherits_the_default(self):
        with _env(SOCIONICS_OPENAI_REASONING_EFFORT="medium", SOCIONICS_SIGNAL_REASONING_EFFORT=None):
            self.assertEqual(config.reasoning_effort("signal"), "medium")
        with _env(SOCIONICS_SIGNAL_REASONING_EFFORT="high"):
            self.assertEqual(config.reasoning_effort("signal"), "high")
        with _env(SOCIONICS_SIGNAL_REASONING_EFFORT="loud"):
            with self.assertRaises(config.ConfigurationError):
                config.reasoning_effort("signal")

    def test_signal_variables_are_described(self):
        names = {row.name for row in config.describe()}
        self.assertIn("SOCIONICS_SIGNAL_REPEATS", names)
        self.assertIn("SOCIONICS_SIGNAL_MODEL", names)
        self.assertIn("SOCIONICS_SIGNAL_REASONING_EFFORT", names)
        self.assertIn("SOCIONICS_SIGNAL_ALT_MODEL", names)


class AuthConfigAccessorTests(unittest.TestCase):
    """``09-26-auth-and-users`` PRD R3-R4, AC8: new accessors, defaults,
    validation, and secret-masking in ``describe()``."""

    def test_web_secret_default_and_override(self):
        with _env(SOCIONICS_WEB_SECRET=None):
            self.assertIsNone(config.web_secret())
        with _env(SOCIONICS_WEB_SECRET="a-long-random-value"):
            self.assertEqual(config.web_secret(), "a-long-random-value")

    def test_web_secure_cookies_default_and_validation(self):
        with _env(SOCIONICS_WEB_SECURE_COOKIES=None):
            self.assertFalse(config.web_secure_cookies())
        with _env(SOCIONICS_WEB_SECURE_COOKIES="1"):
            self.assertTrue(config.web_secure_cookies())
        with _env(SOCIONICS_WEB_SECURE_COOKIES="yes"):
            with self.assertRaises(config.ConfigurationError):
                config.web_secure_cookies()

    def test_session_days_default_and_validation(self):
        with _env(SOCIONICS_SESSION_DAYS=None):
            self.assertEqual(config.session_days(), config.DEFAULT_SESSION_DAYS)
        with _env(SOCIONICS_SESSION_DAYS="7"):
            self.assertEqual(config.session_days(), 7)
        with _env(SOCIONICS_SESSION_DAYS="0"):
            with self.assertRaises(config.ConfigurationError):
                config.session_days()
        with _env(SOCIONICS_SESSION_DAYS="not-a-number"):
            with self.assertRaises(config.ConfigurationError):
                config.session_days()

    def test_consent_version_default_and_override(self):
        with _env(SOCIONICS_CONSENT_VERSION=None):
            self.assertEqual(config.consent_version(), config.DEFAULT_CONSENT_VERSION)
        with _env(SOCIONICS_CONSENT_VERSION="v4"):
            self.assertEqual(config.consent_version(), "v4")

    def test_code_sender_kind_default_and_validation(self):
        with _env(SOCIONICS_CODE_SENDER=None):
            self.assertEqual(config.code_sender_kind(), "log")
        with _env(SOCIONICS_CODE_SENDER="smtp"):
            self.assertEqual(config.code_sender_kind(), "smtp")
        with _env(SOCIONICS_CODE_SENDER="carrier-pigeon"):
            with self.assertRaises(config.ConfigurationError):
                config.code_sender_kind()

    def test_smtp_port_default_and_validation(self):
        with _env(SOCIONICS_SMTP_PORT=None):
            self.assertEqual(config.smtp_port(), config.DEFAULT_SMTP_PORT)
        with _env(SOCIONICS_SMTP_PORT="465"):
            self.assertEqual(config.smtp_port(), 465)
        with _env(SOCIONICS_SMTP_PORT="70000"):
            with self.assertRaises(config.ConfigurationError):
                config.smtp_port()

    def test_smtp_starttls_default_and_validation(self):
        with _env(SOCIONICS_SMTP_STARTTLS=None):
            self.assertTrue(config.smtp_starttls())
        with _env(SOCIONICS_SMTP_STARTTLS="0"):
            self.assertFalse(config.smtp_starttls())
        with _env(SOCIONICS_SMTP_STARTTLS="maybe"):
            with self.assertRaises(config.ConfigurationError):
                config.smtp_starttls()

    def test_smtp_host_user_password_from_default_to_none(self):
        with _env(
            SOCIONICS_SMTP_HOST=None,
            SOCIONICS_SMTP_USER=None,
            SOCIONICS_SMTP_PASSWORD=None,
            SOCIONICS_SMTP_FROM=None,
        ):
            self.assertIsNone(config.smtp_host())
            self.assertIsNone(config.smtp_user())
            self.assertIsNone(config.smtp_password())
            self.assertIsNone(config.smtp_from())

    def test_describe_masks_the_web_secret_and_smtp_password(self):
        with _env(
            SOCIONICS_WEB_SECRET="super-secret-server-value",
            SOCIONICS_SMTP_PASSWORD="super-secret-smtp-value",
        ):
            rows = {row.name: row for row in config.describe()}
        self.assertNotIn("super-secret-server-value", rows["SOCIONICS_WEB_SECRET"].value)
        self.assertNotIn("super-secret-smtp-value", rows["SOCIONICS_SMTP_PASSWORD"].value)

    def test_describe_lists_every_new_variable_with_its_default(self):
        with _env(
            SOCIONICS_WEB_SECRET=None,
            SOCIONICS_WEB_SECURE_COOKIES=None,
            SOCIONICS_SESSION_DAYS=None,
            SOCIONICS_CONSENT_VERSION=None,
            SOCIONICS_CODE_SENDER=None,
            SOCIONICS_SMTP_HOST=None,
            SOCIONICS_SMTP_PORT=None,
            SOCIONICS_SMTP_USER=None,
            SOCIONICS_SMTP_PASSWORD=None,
            SOCIONICS_SMTP_FROM=None,
            SOCIONICS_SMTP_STARTTLS=None,
        ):
            rows = {row.name: row for row in config.describe()}
        self.assertEqual(rows["SOCIONICS_WEB_SECURE_COOKIES"].value, "0")
        self.assertEqual(rows["SOCIONICS_SESSION_DAYS"].value, "30")
        self.assertEqual(rows["SOCIONICS_CONSENT_VERSION"].value, "v4")
        self.assertEqual(rows["SOCIONICS_CODE_SENDER"].value, "log")
        self.assertEqual(rows["SOCIONICS_SMTP_PORT"].value, "587")
        self.assertEqual(rows["SOCIONICS_SMTP_STARTTLS"].value, "1")
        for name in ("SOCIONICS_WEB_SECRET", "SOCIONICS_SMTP_HOST", "SOCIONICS_SMTP_USER",
                     "SOCIONICS_SMTP_PASSWORD", "SOCIONICS_SMTP_FROM"):
            self.assertEqual(rows[name].source, "default")
            self.assertEqual(rows[name].value, "")


class PosteriorModeTests(unittest.TestCase):
    def test_default_is_shadow(self):
        with _env(SOCIONICS_POSTERIOR_MODE=None):
            self.assertEqual(config.posterior_mode(), "shadow")

    def test_advisory_is_accepted(self):
        with _env(SOCIONICS_POSTERIOR_MODE="advisory"):
            self.assertEqual(config.posterior_mode(), "advisory")

    def test_primary_fails_fast_naming_the_calibration_report_path(self):
        with _env(SOCIONICS_POSTERIOR_MODE="primary"):
            with self.assertRaises(config.ConfigurationError) as ctx:
                config.posterior_mode()
        self.assertIn("data/calibration/reports/", str(ctx.exception))

    def test_invalid_value_raises(self):
        with _env(SOCIONICS_POSTERIOR_MODE="bogus"):
            with self.assertRaises(config.ConfigurationError):
                config.posterior_mode()


class EnvExampleParityTests(unittest.TestCase):
    """AC9: .env.example documents exactly what the code reads."""

    def test_env_example_matches_code_referenced_variables(self):
        documented = _env_example_vars()
        referenced = _code_referenced_vars() - set(_REMOVED_NAMES) - set(_INTERNAL_NAMES)
        missing_from_example = referenced - documented
        extra_in_example = documented - referenced
        self.assertEqual(missing_from_example, set(), "variables read but not documented")
        self.assertEqual(extra_in_example, set(), "variables documented but never read")

    def test_no_removed_name_is_ever_read_via_raw_os_env_calls(self):
        offenders = []
        for path in _source_files():
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                for match in _RAW_ENV_CALL_RE.finditer(line):
                    if match.group(1) in _REMOVED_NAMES:
                        offenders.append(f"{path}:{lineno}: {line.strip()}")
        self.assertEqual(offenders, [])

    def test_no_stray_getenv_outside_config_and_the_allowlist(self):
        offenders = []
        for path in _source_files():
            if path.name == "config.py" or path in _STRAY_GETENV_ALLOWLIST:
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                for match in _RAW_ENV_CALL_RE.finditer(line):
                    if match.group(1).startswith(("SOCIONICS_", "OPENAI_")):
                        offenders.append(f"{path}:{lineno}: {line.strip()}")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()


class AuthLimitAndProxyConfigTests(unittest.TestCase):
    """``09-26-auth-and-users`` R3 follow-up: the per-IP daily limit and the
    reverse-proxy trust list are environment variables."""

    def test_auth_ip_day_limit_default_and_validation(self):
        with _env(SOCIONICS_AUTH_IP_DAY_LIMIT=None):
            self.assertEqual(config.auth_ip_day_limit(), config.DEFAULT_AUTH_IP_DAY_LIMIT)
        with _env(SOCIONICS_AUTH_IP_DAY_LIMIT="5"):
            self.assertEqual(config.auth_ip_day_limit(), 5)
        with _env(SOCIONICS_AUTH_IP_DAY_LIMIT="0"):
            with self.assertRaises(config.ConfigurationError):
                config.auth_ip_day_limit()
        with _env(SOCIONICS_AUTH_IP_DAY_LIMIT="many"):
            with self.assertRaises(config.ConfigurationError):
                config.auth_ip_day_limit()

    def test_web_forwarded_allow_ips_default_and_override(self):
        with _env(SOCIONICS_WEB_FORWARDED_ALLOW_IPS=None):
            self.assertIsNone(config.web_forwarded_allow_ips())
        with _env(SOCIONICS_WEB_FORWARDED_ALLOW_IPS="127.0.0.1,10.0.0.1"):
            self.assertEqual(config.web_forwarded_allow_ips(), "127.0.0.1,10.0.0.1")

    def test_both_variables_are_described(self):
        names = {row.name for row in config.describe()}
        self.assertIn("SOCIONICS_AUTH_IP_DAY_LIMIT", names)
        self.assertIn("SOCIONICS_WEB_FORWARDED_ALLOW_IPS", names)


class InterviewRunsApiConfigTests(unittest.TestCase):
    """``09-26-interview-runs-api`` R3/R4: poll-wait bound, idle sweep
    threshold, and turn-worker pool size are environment variables."""

    def test_web_poll_wait_seconds_default_and_validation(self):
        with _env(SOCIONICS_WEB_POLL_WAIT_SECONDS=None):
            self.assertEqual(config.web_poll_wait_seconds(), config.DEFAULT_WEB_POLL_WAIT_SECONDS)
        with _env(SOCIONICS_WEB_POLL_WAIT_SECONDS="5"):
            self.assertEqual(config.web_poll_wait_seconds(), 5.0)
        with _env(SOCIONICS_WEB_POLL_WAIT_SECONDS="0"):
            self.assertEqual(config.web_poll_wait_seconds(), 0.0)
        with _env(SOCIONICS_WEB_POLL_WAIT_SECONDS="25"):
            self.assertEqual(config.web_poll_wait_seconds(), 25.0)
        with _env(SOCIONICS_WEB_POLL_WAIT_SECONDS="26"):
            with self.assertRaises(config.ConfigurationError):
                config.web_poll_wait_seconds()
        with _env(SOCIONICS_WEB_POLL_WAIT_SECONDS="-1"):
            with self.assertRaises(config.ConfigurationError):
                config.web_poll_wait_seconds()
        with _env(SOCIONICS_WEB_POLL_WAIT_SECONDS="soon"):
            with self.assertRaises(config.ConfigurationError):
                config.web_poll_wait_seconds()

    def test_web_run_idle_seconds_default_and_validation(self):
        with _env(SOCIONICS_WEB_RUN_IDLE_SECONDS=None):
            self.assertEqual(config.web_run_idle_seconds(), config.DEFAULT_WEB_RUN_IDLE_SECONDS)
        with _env(SOCIONICS_WEB_RUN_IDLE_SECONDS="0"):
            self.assertEqual(config.web_run_idle_seconds(), 0.0)
        with _env(SOCIONICS_WEB_RUN_IDLE_SECONDS="120"):
            self.assertEqual(config.web_run_idle_seconds(), 120.0)
        with _env(SOCIONICS_WEB_RUN_IDLE_SECONDS="-1"):
            with self.assertRaises(config.ConfigurationError):
                config.web_run_idle_seconds()
        with _env(SOCIONICS_WEB_RUN_IDLE_SECONDS="never"):
            with self.assertRaises(config.ConfigurationError):
                config.web_run_idle_seconds()

    def test_web_turn_workers_default_and_validation(self):
        with _env(SOCIONICS_WEB_TURN_WORKERS=None):
            self.assertEqual(config.web_turn_workers(), config.DEFAULT_WEB_TURN_WORKERS)
        with _env(SOCIONICS_WEB_TURN_WORKERS="1"):
            self.assertEqual(config.web_turn_workers(), 1)
        with _env(SOCIONICS_WEB_TURN_WORKERS="16"):
            self.assertEqual(config.web_turn_workers(), 16)
        with _env(SOCIONICS_WEB_TURN_WORKERS="0"):
            with self.assertRaises(config.ConfigurationError):
                config.web_turn_workers()
        with _env(SOCIONICS_WEB_TURN_WORKERS="17"):
            with self.assertRaises(config.ConfigurationError):
                config.web_turn_workers()
        with _env(SOCIONICS_WEB_TURN_WORKERS="many"):
            with self.assertRaises(config.ConfigurationError):
                config.web_turn_workers()

    def test_all_three_variables_are_described(self):
        names = {row.name for row in config.describe()}
        self.assertIn("SOCIONICS_WEB_POLL_WAIT_SECONDS", names)
        self.assertIn("SOCIONICS_WEB_RUN_IDLE_SECONDS", names)
        self.assertIn("SOCIONICS_WEB_TURN_WORKERS", names)


class ThinkingPanelModeTests(unittest.TestCase):
    """``09-26-turn-trace`` R6: thinking-panel visibility is an environment variable."""

    def test_default_is_full(self):
        with _env(SOCIONICS_WEB_THINKING_PANEL=None):
            self.assertEqual(config.thinking_panel_mode(), config.DEFAULT_WEB_THINKING_PANEL)
            self.assertEqual(config.thinking_panel_mode(), "full")

    def test_timings_and_off_are_accepted(self):
        with _env(SOCIONICS_WEB_THINKING_PANEL="timings"):
            self.assertEqual(config.thinking_panel_mode(), "timings")
        with _env(SOCIONICS_WEB_THINKING_PANEL="off"):
            self.assertEqual(config.thinking_panel_mode(), "off")

    def test_is_case_insensitive(self):
        with _env(SOCIONICS_WEB_THINKING_PANEL="FULL"):
            self.assertEqual(config.thinking_panel_mode(), "full")

    def test_invalid_value_raises(self):
        with _env(SOCIONICS_WEB_THINKING_PANEL="bogus"):
            with self.assertRaises(config.ConfigurationError):
                config.thinking_panel_mode()

    def test_is_described(self):
        names = {row.name for row in config.describe()}
        self.assertIn("SOCIONICS_WEB_THINKING_PANEL", names)


class ReportGenerationConfigTests(unittest.TestCase):
    """``09-26-report-generation`` R8: sampling/threshold/enable flag and the
    ``report`` reasoning-effort stage are environment variables."""

    def test_report_enabled_default_and_validation(self):
        with _env(SOCIONICS_REPORT_ENABLED=None):
            self.assertTrue(config.report_enabled())
        with _env(SOCIONICS_REPORT_ENABLED="0"):
            self.assertFalse(config.report_enabled())
        with _env(SOCIONICS_REPORT_ENABLED="1"):
            self.assertTrue(config.report_enabled())
        with _env(SOCIONICS_REPORT_ENABLED="yes"):
            with self.assertRaises(config.ConfigurationError):
                config.report_enabled()

    def test_report_samples_default_and_validation(self):
        with _env(SOCIONICS_REPORT_SAMPLES=None):
            self.assertEqual(config.report_samples(), config.DEFAULT_REPORT_SAMPLES)
            self.assertEqual(config.report_samples(), 5)
        with _env(SOCIONICS_REPORT_SAMPLES="1"):
            self.assertEqual(config.report_samples(), 1)
        with _env(SOCIONICS_REPORT_SAMPLES="15"):
            self.assertEqual(config.report_samples(), 15)
        with _env(SOCIONICS_REPORT_SAMPLES="0"):
            with self.assertRaises(config.ConfigurationError):
                config.report_samples()
        with _env(SOCIONICS_REPORT_SAMPLES="16"):
            with self.assertRaises(config.ConfigurationError):
                config.report_samples()
        with _env(SOCIONICS_REPORT_SAMPLES="many"):
            with self.assertRaises(config.ConfigurationError):
                config.report_samples()

    def test_report_min_share_default_and_validation(self):
        with _env(SOCIONICS_REPORT_MIN_SHARE=None):
            self.assertEqual(config.report_min_share(), config.DEFAULT_REPORT_MIN_SHARE)
            self.assertEqual(config.report_min_share(), 0.6)
        with _env(SOCIONICS_REPORT_MIN_SHARE="1"):
            self.assertEqual(config.report_min_share(), 1.0)
        with _env(SOCIONICS_REPORT_MIN_SHARE="0"):
            with self.assertRaises(config.ConfigurationError):
                config.report_min_share()
        with _env(SOCIONICS_REPORT_MIN_SHARE="1.1"):
            with self.assertRaises(config.ConfigurationError):
                config.report_min_share()
        with _env(SOCIONICS_REPORT_MIN_SHARE="high"):
            with self.assertRaises(config.ConfigurationError):
                config.report_min_share()

    def test_report_reasoning_effort_stage_inherits_the_default(self):
        with _env(SOCIONICS_OPENAI_REASONING_EFFORT="medium", SOCIONICS_REPORT_REASONING_EFFORT=None):
            self.assertEqual(config.reasoning_effort("report"), "medium")
        with _env(SOCIONICS_REPORT_REASONING_EFFORT="high"):
            self.assertEqual(config.reasoning_effort("report"), "high")
        with _env(SOCIONICS_REPORT_REASONING_EFFORT="loud"):
            with self.assertRaises(config.ConfigurationError):
                config.reasoning_effort("report")

    def test_all_report_variables_are_described(self):
        names = {row.name for row in config.describe()}
        self.assertIn("SOCIONICS_REPORT_ENABLED", names)
        self.assertIn("SOCIONICS_REPORT_SAMPLES", names)
        self.assertIn("SOCIONICS_REPORT_MIN_SHARE", names)
        self.assertIn("SOCIONICS_REPORT_REASONING_EFFORT", names)
