"""Coverage for the shared interview-adapter factory.

See ``.trellis/tasks/09-26-web-foundation/prd.md`` R5, AC5: the factory
moved out of ``cli.py`` so the CLI and the future web service construct the
runtime identically, and never prints itself.
"""

from __future__ import annotations

from contextlib import redirect_stderr
from io import StringIO
import os
import unittest
from unittest.mock import patch

from socionics_agent.adapters import AdapterError
from socionics_agent.interview.factory import InterviewAdapters, build_interview_adapters
from socionics_agent.interview.extractor import DeterministicFactExtractor, ProviderFactExtractor
from socionics_agent.interview.judge import DeterministicJudge
from socionics_agent.interview.observation_extractor import DeterministicObservationExtractor
from socionics_agent.interview.theory import DeterministicTheoryAdapter


_MISSING = object()


class _Env:
    """Temporarily set (or, with ``None``, unset) environment variables."""

    def __init__(self, **changes):
        self._changes = changes
        self._saved: dict[str, object] = {}

    def __enter__(self):
        self._saved = {key: os.environ.get(key, _MISSING) for key in self._changes}
        for key, value in self._changes.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *exc_info):
        for key, value in self._saved.items():
            if value is _MISSING:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class BuildInterviewAdaptersTests(unittest.TestCase):
    def test_fake_returns_deterministic_adapters(self):
        adapters = build_interview_adapters("fake")
        self.assertIsInstance(adapters, InterviewAdapters)
        self.assertIsInstance(adapters.extractor, DeterministicFactExtractor)
        self.assertIsInstance(adapters.theory_adapter, DeterministicTheoryAdapter)
        self.assertIsInstance(adapters.judge, DeterministicJudge)
        self.assertIsInstance(adapters.observation_extractor, DeterministicObservationExtractor)
        self.assertEqual(adapters.label, "fake offline fixture")

    def test_openai_without_credentials_raises_naming_the_variable(self):
        with _Env(OPENAI_API_KEY=None, OPENAI_BASE_URL=None, SOCIONICS_SILICONFLOW_API_KEY=None):
            with self.assertRaises(AdapterError) as ctx:
                build_interview_adapters("openai")
        self.assertEqual(ctx.exception.code, "provider_credentials_missing")
        self.assertIn("SOCIONICS_SILICONFLOW_API_KEY", str(ctx.exception))
        self.assertIn("OPENAI_API_KEY", str(ctx.exception))

    def test_openai_with_key_builds_provider_adapters(self):
        from socionics_agent.interview.extractor import ProviderFactExtractor as Provider

        with _Env(OPENAI_API_KEY="sk-dummy", OPENAI_BASE_URL=None, SOCIONICS_SILICONFLOW_API_KEY=None):
            adapters = build_interview_adapters("openai")
        self.assertIsInstance(adapters.extractor, Provider)
        self.assertIn("openai provider", adapters.label)

    def test_other_adapter_configuration_failures_are_not_swallowed(self):
        with _Env(OPENAI_API_KEY="sk-test"), patch.object(
            ProviderFactExtractor,
            "from_env",
            side_effect=AdapterError("boom", code="some_other_failure"),
        ):
            with self.assertRaises(AdapterError) as ctx:
                build_interview_adapters("openai")
        self.assertEqual(ctx.exception.code, "some_other_failure")


class CliWrapperTests(unittest.TestCase):
    """``cli._build_interview_adapters`` stays a thin, printing wrapper so
    ``tests.test_interview_cli_config`` keeps importing/unpacking it."""

    def test_wrapper_unpacks_to_the_five_tuple_shape(self):
        from socionics_agent.cli import _build_interview_adapters

        extractor, theory_adapter, judge, observation_extractor, label = _build_interview_adapters("fake")
        self.assertIsInstance(extractor, DeterministicFactExtractor)
        self.assertIsInstance(theory_adapter, DeterministicTheoryAdapter)
        self.assertIsInstance(judge, DeterministicJudge)
        self.assertIsInstance(observation_extractor, DeterministicObservationExtractor)
        self.assertEqual(label, "fake offline fixture")

    def test_wrapper_raises_without_credentials(self):
        from socionics_agent.cli import _build_interview_adapters

        with _Env(OPENAI_API_KEY=None, OPENAI_BASE_URL=None, SOCIONICS_SILICONFLOW_API_KEY=None):
            with self.assertRaises(AdapterError):
                _build_interview_adapters("openai")


class ServeStartupTests(unittest.TestCase):
    def _serve(self, **env):
        from socionics_agent.cli import main as cli_main

        captured = StringIO()
        with _Env(**env), patch("socionics_agent.config.load_local_env"), patch(
            "uvicorn.run"
        ) as run, redirect_stderr(captured):
            code = cli_main(["serve"])
        return code, run, captured.getvalue()

    def test_serve_without_key_exits_nonzero_before_binding(self):
        code, run, err = self._serve(
            SOCIONICS_INTERVIEW_ADAPTER="openai",
            OPENAI_API_KEY=None,
            OPENAI_BASE_URL=None,
            SOCIONICS_SILICONFLOW_API_KEY=None,
        )
        self.assertNotEqual(code, 0)
        run.assert_not_called()
        self.assertIn("SOCIONICS_SILICONFLOW_API_KEY", err)
        self.assertNotIn("Traceback", err)

    def test_serve_with_key_starts(self):
        import tempfile

        with tempfile.TemporaryDirectory() as root:
            code, run, _err = self._serve(
                SOCIONICS_INTERVIEW_ADAPTER="openai",
                OPENAI_API_KEY="sk-dummy",
                OPENAI_BASE_URL=None,
                SOCIONICS_WEB_DIR=root,
            )
        self.assertEqual(code, 0)
        run.assert_called_once()

    def test_serve_with_explicit_fake_starts_without_key(self):
        import tempfile

        with tempfile.TemporaryDirectory() as root:
            code, run, _err = self._serve(
                SOCIONICS_INTERVIEW_ADAPTER="fake",
                OPENAI_API_KEY=None,
                OPENAI_BASE_URL=None,
                SOCIONICS_SILICONFLOW_API_KEY=None,
                SOCIONICS_WEB_DIR=root,
            )
        self.assertEqual(code, 0)
        run.assert_called_once()
