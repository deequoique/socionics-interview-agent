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
    def test_fake_returns_deterministic_adapters_with_no_fallback_notice(self):
        adapters = build_interview_adapters("fake")
        self.assertIsInstance(adapters, InterviewAdapters)
        self.assertIsInstance(adapters.extractor, DeterministicFactExtractor)
        self.assertIsInstance(adapters.theory_adapter, DeterministicTheoryAdapter)
        self.assertIsInstance(adapters.judge, DeterministicJudge)
        self.assertIsInstance(adapters.observation_extractor, DeterministicObservationExtractor)
        self.assertEqual(adapters.label, "fake offline fixture")
        self.assertIsNone(adapters.fallback_notice)

    def test_openai_without_credentials_falls_back_with_notice(self):
        with _Env(OPENAI_API_KEY=None, OPENAI_BASE_URL=None, SOCIONICS_SILICONFLOW_API_KEY=None):
            adapters = build_interview_adapters("openai")
        self.assertIsInstance(adapters.extractor, DeterministicFactExtractor)
        self.assertEqual(adapters.label, "fake offline fixture")
        self.assertIsNotNone(adapters.fallback_notice)
        self.assertIn("OPENAI_API_KEY", adapters.fallback_notice)
        self.assertIn("fake", adapters.fallback_notice)

    def test_factory_itself_never_prints(self):
        with _Env(OPENAI_API_KEY=None, OPENAI_BASE_URL=None, SOCIONICS_SILICONFLOW_API_KEY=None):
            captured = StringIO()
            with redirect_stderr(captured):
                build_interview_adapters("openai")
        self.assertEqual(captured.getvalue(), "")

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

    def test_wrapper_prints_the_fallback_notice_the_factory_itself_withholds(self):
        from socionics_agent.cli import _build_interview_adapters

        with _Env(OPENAI_API_KEY=None, OPENAI_BASE_URL=None, SOCIONICS_SILICONFLOW_API_KEY=None):
            captured = StringIO()
            with redirect_stderr(captured):
                _build_interview_adapters("openai")
        self.assertIn("OPENAI_API_KEY", captured.getvalue())
        self.assertIn("fake", captured.getvalue())

    def test_wrapper_prints_nothing_when_there_is_no_fallback(self):
        from socionics_agent.cli import _build_interview_adapters

        captured = StringIO()
        with redirect_stderr(captured):
            _build_interview_adapters("fake")
        self.assertEqual(captured.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
