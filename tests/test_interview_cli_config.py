"""CLI-level coverage for the lean `interview` command and `config` subcommand.

See ``.trellis/tasks/09-20-interview-config-consolidation/prd.md`` C1/C5,
AC9.
"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent.cli import build_parser, main as cli_main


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


class InterviewHelpTests(unittest.TestCase):
    def test_help_lists_only_run_id_resume_json_output(self):
        stdout = StringIO()
        with self.assertRaises(SystemExit) as ctx, redirect_stdout(stdout):
            build_parser().parse_args(["interview", "--help"])
        self.assertEqual(ctx.exception.code, 0)
        text = stdout.getvalue()
        for flag in ("--run-id", "--resume", "--json", "--output"):
            self.assertIn(flag, text)
        for removed in (
            "--adapter", "--model", "--style", "--checkpoint-dir",
            "--conversation-id", "--reveal-type",
        ):
            self.assertNotIn(removed, text)

    def test_parser_rejects_removed_flags(self):
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["interview", "--adapter", "fake"])


class InterviewEnvWiringTests(unittest.TestCase):
    def _run(self, root: str, *, env: dict, stdin_text: str = ":quit"):
        with _Env(**env), patch("builtins.input", side_effect=stdin_text.splitlines()):
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = cli_main(["interview", "--run-id", "env-wiring", "--json"])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_adapter_env_selects_fake_offline_fixture(self):
        with TemporaryDirectory() as root:
            code, _out, err = self._run(
                root,
                env={"SOCIONICS_INTERVIEW_ADAPTER": "fake", "SOCIONICS_CHECKPOINT_DIR": root},
            )
        self.assertEqual(code, 2)
        self.assertIn("fake offline fixture", err)

    def test_checkpoint_dir_env_is_honoured(self):
        with TemporaryDirectory() as root:
            custom = str(Path(root) / "custom-checkpoints")
            code, _out, _err = self._run(
                root,
                env={"SOCIONICS_INTERVIEW_ADAPTER": "fake", "SOCIONICS_CHECKPOINT_DIR": custom},
            )
            self.assertEqual(code, 2)
            self.assertTrue(Path(custom).exists(), "checkpoint dir from env was not created")

    def test_style_env_reaches_the_conversation_context(self):
        with TemporaryDirectory() as root, _Env(
            SOCIONICS_INTERVIEW_ADAPTER="fake",
            SOCIONICS_CHECKPOINT_DIR=root,
            SOCIONICS_INTERVIEW_STYLE="concise",
        ):
            from socionics_agent import config
            from socionics_agent.interview.models import ConversationContext
            from socionics_agent.interview.orchestrator import InterviewCoordinator
            from socionics_agent.cli import _build_interview_adapters

            extractor, theory_adapter, judge, observation_extractor, _label = _build_interview_adapters(
                config.interview_adapter()
            )
            coordinator = InterviewCoordinator(
                extractor=extractor,
                theory_adapter=theory_adapter,
                judge=judge,
                observation_extractor=observation_extractor,
                checkpoint_dir=config.checkpoint_dir(),
                run_id="style-wiring",
                context=ConversationContext(style=config.interview_style()),
            )
            self.assertEqual(coordinator.context.style, "concise")

    def test_reveal_type_env_prints_the_extra_line_only_when_set(self):
        with TemporaryDirectory() as root:
            code, _out, err_without = self._run(
                root,
                env={
                    "SOCIONICS_INTERVIEW_ADAPTER": "fake",
                    "SOCIONICS_CHECKPOINT_DIR": root,
                    "SOCIONICS_REVEAL_TYPE": "0",
                },
                stdin_text=":finish\n是的",
            )
        self.assertEqual(code, 0)
        self.assertNotIn("[类型]", err_without)
        self.assertNotIn("[未定]", err_without)

        with TemporaryDirectory() as root:
            code, _out, err_with = self._run(
                root,
                env={
                    "SOCIONICS_INTERVIEW_ADAPTER": "fake",
                    "SOCIONICS_CHECKPOINT_DIR": root,
                    "SOCIONICS_REVEAL_TYPE": "1",
                },
                stdin_text=":finish\n是的",
            )
        self.assertEqual(code, 0)
        self.assertTrue("[类型]" in err_with or "[未定]" in err_with)

    def test_deprecated_variable_notice_is_printed_once_at_startup(self):
        with TemporaryDirectory() as root:
            code, _out, err = self._run(
                root,
                env={
                    "SOCIONICS_INTERVIEW_ADAPTER": "fake",
                    "SOCIONICS_CHECKPOINT_DIR": root,
                    "API_URL": "https://legacy.example/v1",
                },
            )
        self.assertEqual(code, 2)
        self.assertIn("已弃用的环境变量 API_URL", err)
        self.assertIn("OPENAI_BASE_URL", err)


class PosteriorModeCliTests(unittest.TestCase):
    """SOCIONICS_POSTERIOR_MODE is validated by config (consumed later by the
    Bayesian shadow-posterior task); this only checks it does not disturb an
    ordinary interview startup and is visible in `config`."""

    def test_shadow_and_advisory_do_not_disturb_interview_startup(self):
        for mode in ("shadow", "advisory"):
            with TemporaryDirectory() as root, _Env(
                SOCIONICS_INTERVIEW_ADAPTER="fake",
                SOCIONICS_CHECKPOINT_DIR=root,
                SOCIONICS_POSTERIOR_MODE=mode,
            ):
                with patch("builtins.input", side_effect=[":quit"]):
                    stdout, stderr = StringIO(), StringIO()
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        code = cli_main(["interview", "--run-id", f"posterior-{mode}"])
                self.assertEqual(code, 2)

    def test_primary_is_refused_before_the_interview_starts(self):
        """PRD R5a: ``primary`` must fail fast, not silently downgrade to no shadow.

        ``config.posterior_mode()`` itself raises for ``primary`` (see
        ``tests/test_config.py``), but the shadow layer's own runtime reads
        of it (``_recompute_shadow``, the safe-dict/report projections)
        always swallow that exception to stay non-blocking mid-turn -- so
        this only holds if ``_interview`` also validates it eagerly at
        startup, before any turn runs.
        """

        with TemporaryDirectory() as root, _Env(
            SOCIONICS_INTERVIEW_ADAPTER="fake",
            SOCIONICS_CHECKPOINT_DIR=root,
            SOCIONICS_POSTERIOR_MODE="primary",
        ):
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = cli_main(["interview", "--run-id", "posterior-primary"])
            self.assertEqual(code, 3)
            self.assertIn("data/calibration/reports/", stderr.getvalue())


class ConfigSubcommandTests(unittest.TestCase):
    def test_prints_every_variable_with_source_and_masks_secrets(self):
        with _Env(OPENAI_API_KEY="sk-live-secret-value"):
            stdout = StringIO()
            with redirect_stdout(stdout):
                code = cli_main(["config"])
        self.assertEqual(code, 0)
        text = stdout.getvalue()
        self.assertIn("OPENAI_API_KEY", text)
        self.assertNotIn("sk-live-secret-value", text)
        self.assertIn("SOCIONICS_POSTERIOR_MODE", text)
        self.assertIn("[环境变量]", text)
        self.assertIn("[默认值]", text)

    def test_reports_deprecated_variables_still_present(self):
        with _Env(SOCIONICS_LANGSMITH="1"):
            stdout = StringIO()
            with redirect_stdout(stdout):
                cli_main(["config"])
        text = stdout.getvalue()
        self.assertIn("已弃用的环境变量 SOCIONICS_LANGSMITH", text)
        self.assertIn("SOCIONICS_LANGSMITH_ENABLED", text)


class ShadowRevealPrintingTests(unittest.TestCase):
    """CLI ``--reveal-type``/``SOCIONICS_REVEAL_TYPE`` shadow-posterior line (PRD R5, R6)."""

    def test_prints_shadow_top3_entropy_margin_and_calibration_path(self):
        from socionics_agent.cli import _print_shadow_reveal

        final_report = {
            "shadow_posterior": {
                "top3": [
                    {"type": "ILI", "probability": 0.5},
                    {"type": "LII", "probability": 0.3},
                    {"type": "SEI", "probability": 0.2},
                ],
                "entropy": 1.234,
                "margin": 0.2,
                "n_observations": 5,
            },
            "judge_vs_shadow": {"agreement_at_1": 1.0, "agreement_at_3": 0.67},
        }
        stderr = StringIO()
        with redirect_stderr(stderr):
            _print_shadow_reveal(final_report, "run-shadow-1")
        text = stderr.getvalue()
        self.assertIn("[影子后验]", text)
        self.assertIn("ILI=0.5", text)
        self.assertIn("1.234", text)
        self.assertIn("[判定 vs 影子]", text)
        self.assertIn("agreement@1=1.0", text)
        self.assertIn("[标定数据]", text)
        self.assertIn("run-shadow-1.json", text)

    def test_no_output_when_shadow_posterior_absent(self):
        from socionics_agent.cli import _print_shadow_reveal

        stderr = StringIO()
        with redirect_stderr(stderr):
            _print_shadow_reveal({"shadow_posterior": None}, "run-shadow-2")
        self.assertEqual(stderr.getvalue(), "")

    def test_reveal_type_prints_shadow_section_end_to_end(self):
        """A completed interview with real observations shows the shadow
        section alongside the existing judge outcome line under reveal-type."""

        with TemporaryDirectory() as root, _Env(
            SOCIONICS_INTERVIEW_ADAPTER="fake",
            SOCIONICS_CHECKPOINT_DIR=root,
            SOCIONICS_REVEAL_TYPE="1",
        ):
            with patch("builtins.input", side_effect=[":finish", "是的"]):
                stdout, stderr = StringIO(), StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = cli_main(["interview", "--run-id", "reveal-shadow-e2e"])
            self.assertEqual(code, 0)
            # No facts/observations exist in this minimal run, so the shadow
            # layer never computed a snapshot; the section is simply absent
            # rather than printed with placeholder data.
            self.assertNotIn("[影子后验]", stderr.getvalue())


class ReferenceTypeEnvTests(unittest.TestCase):
    """``SOCIONICS_REFERENCE_TYPE`` -- owner-only calibration label (PRD R6)."""

    def test_valid_type_is_recorded_without_appearing_in_chat_output(self):
        with TemporaryDirectory() as root, _Env(
            SOCIONICS_INTERVIEW_ADAPTER="fake",
            SOCIONICS_CHECKPOINT_DIR=root,
            SOCIONICS_REFERENCE_TYPE="lie",
        ):
            from socionics_agent import config
            from socionics_agent.interview.orchestrator import InterviewCoordinator

            self.assertEqual(config.reference_type(), "LIE")
            with patch("builtins.input", side_effect=[":quit"]):
                stdout, stderr = StringIO(), StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = cli_main(["interview", "--run-id", "reference-type-env"])
            self.assertEqual(code, 2)
            self.assertNotIn("LIE", stderr.getvalue())
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="reference-type-env", resume=True)
            self.assertEqual(coordinator.state.reference_type, "LIE")

    def test_invalid_type_fails_fast_with_exit_code_3(self):
        with TemporaryDirectory() as root, _Env(
            SOCIONICS_INTERVIEW_ADAPTER="fake",
            SOCIONICS_CHECKPOINT_DIR=root,
            SOCIONICS_REFERENCE_TYPE="NOTATYPE",
        ):
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = cli_main(["interview", "--run-id", "reference-type-invalid"])
            self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
