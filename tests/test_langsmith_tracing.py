from __future__ import annotations

import argparse
from io import StringIO
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langgraph.checkpoint.memory import MemorySaver

from scripts import run_frozen_pilot
from socionics_agent.graph import GraphRuntime, GraphRuntimeError
from socionics_agent.langsmith_tracing import (
    CredentialRedactingLangChainTracer,
    DEFAULT_LANGSMITH_API_URL,
    LangSmithTraceManager,
    LangSmithTracingSettings,
    allowlisted_trace_metadata,
    invoke_baseline_with_config,
    redact_trace_payload,
    redact_trace_value,
    )
from tests.helpers import PRIVATE_COHORT_PRESENT


class _FakeClient:
    calls: list[dict[str, object]] = []

    def __init__(self, **kwargs: object) -> None:
        self.calls.append(dict(kwargs))

    def create_run(self, **kwargs: object) -> None:
        return None

    def update_run(self, *args: object, **kwargs: object) -> None:
        return None


class _FakeTracer:
    calls: list[dict[str, object]] = []

    def __init__(self, **kwargs: object) -> None:
        self.calls.append(dict(kwargs))


class _CaptureHandler(BaseCallbackHandler):
    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []

    def on_chain_start(self, serialized, inputs, **kwargs):
        self.events.append(("start", inputs))

    def on_chain_end(self, outputs, **kwargs):
        self.events.append(("end", outputs))


class LangSmithTracingTests(unittest.TestCase):
    def setUp(self) -> None:
        _FakeClient.calls.clear()
        _FakeTracer.calls.clear()

    @staticmethod
    def _runner_args(*, adapter: str, preflight_only: bool) -> argparse.Namespace:
        return argparse.Namespace(
            adapter=adapter,
            preflight_only=preflight_only,
            langsmith_enable=False,
            langsmith_project=None,
            langsmith_experiment=None,
        )

    def test_default_is_closed_and_does_not_inherit_global_langchain_environment(self) -> None:
        ambient = {
            "LANGCHAIN_TRACING_V2": "true",
            "LANGSMITH_TRACING": "true",
            "LANGCHAIN_PROJECT": "ambient-project",
            "LANGSMITH_PROJECT": "ambient-project",
            "LANGCHAIN_ENDPOINT": "https://ambient.invalid",
            "LANGSMITH_ENDPOINT": "https://ambient.invalid",
        }
        with patch.dict(os.environ, ambient, clear=True):
            settings = LangSmithTracingSettings.from_env()
            with patch("langsmith.Client", side_effect=AssertionError("network client constructed")):
                manager = LangSmithTraceManager(settings)

        self.assertFalse(settings.enabled)
        self.assertEqual(settings.project, "socionics-agent-evaluation")
        self.assertIsNone(settings.api_url)
        self.assertFalse(manager.enabled)

    def test_disabled_context_suppresses_ambient_langchain_autotracing(self) -> None:
        ambient = {
            "LANGCHAIN_TRACING_V2": "true",
            "LANGSMITH_TRACING": "true",
            "LANGSMITH_API_KEY": "ambient-key-must-not-be-used",
        }
        with patch.dict(os.environ, ambient, clear=True):
            manager = LangSmithTraceManager(LangSmithTracingSettings.from_env())
            config = manager.config(
                arm="B0",
                pair_id="pair_0123456789abcdef0123",
                split="all",
                model_identity="model-v1",
            )
            with patch(
                "langsmith.Client", side_effect=AssertionError("ambient client constructed")
            ), manager.context(config):
                result = invoke_baseline_with_config(lambda: "local-result", config)

        self.assertEqual(result, "local-result")

    def test_enabled_manager_exposes_raw_io_after_credential_redaction(self) -> None:
        ambient = {
            "SOCIONICS_LANGSMITH_API_KEY": "test-only-key",
            "LANGCHAIN_ENDPOINT": "https://ambient.invalid",
            "LANGSMITH_ENDPOINT": "https://ambient.invalid",
        }
        with patch.dict(os.environ, ambient, clear=True), patch(
            "langsmith.Client", _FakeClient
        ), patch(
            "socionics_agent.langsmith_tracing.CredentialRedactingLangChainTracer",
            _FakeTracer,
        ):
            manager = LangSmithTraceManager(
                LangSmithTracingSettings(enabled=True, project="isolated-project")
            )

        self.assertTrue(manager.enabled)
        self.assertEqual(len(_FakeClient.calls), 1)
        options = _FakeClient.calls[0]
        self.assertEqual(options["api_url"], DEFAULT_LANGSMITH_API_URL)
        self.assertIs(options["hide_inputs"], redact_trace_payload)
        self.assertIs(options["hide_outputs"], redact_trace_payload)
        self.assertIs(options["hide_metadata"], allowlisted_trace_metadata)
        self.assertIs(options["anonymizer"], redact_trace_value)
        self.assertIs(options["omit_traced_runtime_info"], True)
        self.assertNotIn("https://ambient.invalid", repr(options))
        self.assertEqual(_FakeTracer.calls[0]["project_name"], "isolated-project")

    def test_hide_io_is_a_cli_option_not_an_environment_variable(self) -> None:
        # C4: SOCIONICS_LANGSMITH_HIDE_IO was folded into the script-only
        # --langsmith-hide-io option; the environment variable is no longer
        # read, and must not affect the resolved settings.
        env = {
            "SOCIONICS_LANGSMITH_API_KEY": "test-only-key",
            "SOCIONICS_LANGSMITH_HIDE_IO": "1",
        }
        with patch.dict(os.environ, env, clear=True), patch(
            "langsmith.Client", _FakeClient
        ), patch(
            "socionics_agent.langsmith_tracing.CredentialRedactingLangChainTracer",
            _FakeTracer,
        ):
            settings = LangSmithTracingSettings.from_env(enabled=True)
            self.assertFalse(settings.hide_io)
            LangSmithTraceManager(settings)

        self.assertIs(_FakeClient.calls[0]["hide_inputs"], redact_trace_payload)

        _FakeClient.calls.clear()
        with patch.dict(os.environ, env, clear=True), patch(
            "langsmith.Client", _FakeClient
        ), patch(
            "socionics_agent.langsmith_tracing.CredentialRedactingLangChainTracer",
            _FakeTracer,
        ):
            settings = LangSmithTracingSettings.from_env(enabled=True, hide_io=True)
            LangSmithTraceManager(settings)

        self.assertTrue(settings.hide_io)
        self.assertIs(_FakeClient.calls[0]["hide_inputs"], True)
        self.assertIs(_FakeClient.calls[0]["hide_outputs"], True)

    def test_endpoint_is_a_cli_option_not_an_environment_variable(self) -> None:
        # C4: SOCIONICS_LANGSMITH_ENDPOINT was folded into the script-only
        # --langsmith-endpoint option.
        env = {
            "SOCIONICS_LANGSMITH_API_KEY": "test-only-key",
            "SOCIONICS_LANGSMITH_ENDPOINT": "https://project.example.test/",
            "LANGCHAIN_ENDPOINT": "https://ambient.invalid",
        }
        with patch.dict(os.environ, env, clear=True), patch(
            "langsmith.Client", _FakeClient
        ), patch("langchain_core.tracers.LangChainTracer", _FakeTracer):
            settings = LangSmithTracingSettings.from_env(enabled=True)
            self.assertIsNone(settings.api_url)
            LangSmithTraceManager(settings)

        self.assertEqual(_FakeClient.calls[0]["api_url"], DEFAULT_LANGSMITH_API_URL)

        _FakeClient.calls.clear()
        with patch.dict(os.environ, env, clear=True), patch(
            "langsmith.Client", _FakeClient
        ), patch("langchain_core.tracers.LangChainTracer", _FakeTracer):
            settings = LangSmithTracingSettings.from_env(
                enabled=True, api_url="https://project.example.test/"
            )
            LangSmithTraceManager(settings)

        self.assertEqual(settings.api_url, "https://project.example.test")
        self.assertEqual(
            _FakeClient.calls[0]["api_url"], "https://project.example.test"
        )

    def test_fake_and_preflight_modes_never_construct_langsmith_client(self) -> None:
        with patch.dict(
            os.environ,
            {
                "SOCIONICS_LANGSMITH_ENABLED": "1",
                "LANGSMITH_API_KEY": "test-only-key",
            },
            clear=True,
        ), patch("langsmith.Client", side_effect=AssertionError("client constructed")):
            fake = run_frozen_pilot._trace_manager_for_args(
                self._runner_args(adapter="fake", preflight_only=False)
            )
            preflight = run_frozen_pilot._trace_manager_for_args(
                self._runner_args(adapter="openai", preflight_only=True)
            )

        self.assertFalse(fake.enabled)
        self.assertFalse(preflight.enabled)

    def test_metadata_is_allowlisted_cleaned_and_bounded(self) -> None:
        sentinel = "PRIVATE-ANSWER-SENTINEL"
        metadata = allowlisted_trace_metadata(
            {
                "arm": "A1\nforged",
                "pair_id": "pair_0123456789abcdef0123",
                "attempt": 2,
                "experiment": "x" * 300,
                "label": "EIE",
                "answer": sentinel,
                "source_path": "/private/source",
                "prediction": "LII",
                "nested": {"secret": sentinel},
            }
        )

        self.assertEqual(set(metadata), {"arm", "pair_id", "attempt", "experiment"})
        self.assertEqual(metadata["arm"], "A1 forged")
        self.assertEqual(metadata["attempt"], "2")
        self.assertEqual(len(metadata["experiment"]), 256)
        self.assertNotIn(sentinel, repr(metadata))
        self.assertNotIn("EIE", repr(metadata))

    def test_disabled_config_has_no_callback_and_enabled_config_uses_only_safe_metadata(self) -> None:
        manager = LangSmithTraceManager(LangSmithTracingSettings())
        config = manager.config(
            arm="A1",
            pair_id="pair_0123456789abcdef0123",
            split="development",
            model_identity="model-v1",
            attempt=1,
        )

        self.assertEqual(config["callbacks"], [])
        self.assertEqual(
            set(config["metadata"]),
            {"arm", "pair_id", "split", "model_identity", "run_id", "attempt"},
        )
        self.assertNotIn("trace_input", config)
        self.assertNotIn("trace_output", config)

    def test_baseline_wrapper_exposes_real_input_and_output_to_callbacks(self) -> None:
        private_result = {
            "prediction": "EIE",
            "rationale": "PRIVATE-ANSWER-SENTINEL",
        }
        capture = _CaptureHandler()

        returned = invoke_baseline_with_config(
            lambda: private_result,
            {
                "callbacks": [capture],
                "run_name": "safe-b0",
                "trace_input": {
                    "answers": [{"question_id": "q01", "text": "PRIVATE-ANSWER-SENTINEL"}],
                    "tool_arguments": {"question_id": "q01"},
                },
            },
        )

        self.assertIs(returned, private_result)
        self.assertEqual(capture.events[-1], ("end", private_result))
        self.assertIn("PRIVATE-ANSWER-SENTINEL", repr(capture.events))
        self.assertIn("EIE", repr(capture.events))

    def test_trace_redaction_keeps_raw_evaluation_io_and_removes_credentials(self) -> None:
        payload = {
            "answer": "FULL-ANSWER-SENTINEL",
            "ranking": ["EIE", "LII"],
            "tool_calls": [
                {
                    "name": "record_information_observations",
                    "arguments": {"observation": "MODEL-OUTPUT-SENTINEL"},
                }
            ],
            "headers": {
                "Authorization": "Bearer secret-auth-value",
                "x-api-key": "sk-proj-test-secret",
                "content-type": "application/json",
            },
            "error": "request failed with Bearer another-secret",
        }

        projected = redact_trace_value(payload)

        self.assertEqual(projected["answer"], "FULL-ANSWER-SENTINEL")
        self.assertEqual(projected["ranking"], ["EIE", "LII"])
        self.assertEqual(
            projected["tool_calls"][0]["arguments"]["observation"],
            "MODEL-OUTPUT-SENTINEL",
        )
        self.assertEqual(projected["headers"]["Authorization"], "[REDACTED]")
        self.assertEqual(projected["headers"]["x-api-key"], "[REDACTED]")
        self.assertEqual(projected["headers"]["content-type"], "application/json")
        self.assertNotIn("secret-auth-value", repr(projected))
        self.assertNotIn("another-secret", repr(projected))

    def test_callback_tracer_receives_raw_io_but_not_auth_headers(self) -> None:
        tracer = CredentialRedactingLangChainTracer(
            project_name="test-project", client=_FakeClient()
        )
        run_id = uuid4()
        tracer.on_chain_start(
            {"id": "chain"},
            {
                "answer": "CALLBACK-ANSWER-SENTINEL",
                "headers": {"Authorization": "Bearer callback-secret"},
            },
            run_id=run_id,
            name="chain",
        )
        tracer.on_chain_end(
            {
                "ranking": ["EIE", "LII"],
                "tool_arguments": {"observation": "CALLBACK-OUTPUT-SENTINEL"},
            },
            run_id=run_id,
        )

        latest = tracer.latest_run
        self.assertIsNotNone(latest)
        self.assertEqual(latest.inputs["answer"], "CALLBACK-ANSWER-SENTINEL")
        self.assertEqual(latest.inputs["headers"]["Authorization"], "[REDACTED]")
        self.assertEqual(latest.outputs["ranking"], ["EIE", "LII"])
        self.assertEqual(
            latest.outputs["tool_arguments"]["observation"],
            "CALLBACK-OUTPUT-SENTINEL",
        )
        self.assertNotIn("callback-secret", repr(latest))

    def test_llm_result_redaction_never_returns_original_response_on_validation_failure(self) -> None:
        response = LLMResult(
            generations=[[
                ChatGeneration(
                    message=AIMessage(
                        content="LLM-OUTPUT-SENTINEL",
                        additional_kwargs={"headers": {"Authorization": "Bearer llm-secret"}},
                    )
                )
            ]],
            llm_output={"api_key": "llm-secret"},
        )
        with patch(
            "socionics_agent.langsmith_tracing.LLMResult.model_validate",
            side_effect=ValueError("unsupported provider result"),
        ):
            from socionics_agent.langsmith_tracing import _safe_llm_result

            safe = _safe_llm_result(response)

        self.assertIsNot(safe, response)
        self.assertNotIn("llm-secret", repr(safe))

    def test_graph_runtime_forwards_runnable_config_without_persisting_unknown_keys(self) -> None:
        runtime = GraphRuntime(
            lambda state: {"status": "completed", "state": {"phase": "completed"}},
            checkpointer=MemorySaver(),
        )
        config = {
            "callbacks": [],
            "metadata": {"pair_id": "pair_0123456789abcdef0123"},
            "tags": ["socionics-evaluation", "arm:A1"],
            "run_name": "safe-run-name",
            "untrusted_payload": "PRIVATE-ANSWER-SENTINEL",
        }

        with patch.object(runtime.graph, "invoke", wraps=runtime.graph.invoke) as invoke:
            result = runtime.invoke(
                {"synthetic": True},
                thread_id="trace_runtime_thread",
                config=config,
            )

        passed = invoke.call_args.kwargs["config"]
        self.assertEqual(passed["configurable"]["thread_id"], "trace_runtime_thread")
        self.assertEqual(passed["metadata"], config["metadata"])
        self.assertEqual(passed["tags"], config["tags"])
        self.assertEqual(passed["run_name"], config["run_name"])
        self.assertNotIn("untrusted_payload", passed)
        self.assertEqual(result["status"], "completed")

    def test_graph_runtime_rejects_tracing_config_thread_conflict(self) -> None:
        runtime = GraphRuntime(
            lambda state: {"status": "completed"}, checkpointer=MemorySaver()
        )
        with self.assertRaisesRegex(GraphRuntimeError, "thread identity mismatch"):
            runtime.invoke(
                {},
                thread_id="application-thread",
                config={"configurable": {"thread_id": "tracer-thread"}},
            )

    def test_runner_accepts_explicit_langsmith_flags(self) -> None:
        argv = [
            "run_frozen_pilot.py",
            "--checkpoint-dir",
            str(Path("checkpoint")),
            "--output-prefix",
            str(Path("result")),
            "--langsmith-enable",
            "--langsmith-project",
            "evaluation-project",
            "--langsmith-experiment",
            "candidate-a",
        ]
        with patch.object(sys, "argv", argv):
            args = run_frozen_pilot._parse_args()

        self.assertTrue(args.langsmith_enable)
        self.assertEqual(args.langsmith_project, "evaluation-project")
        self.assertEqual(args.langsmith_experiment, "candidate-a")

    def test_runner_accepts_run_name_endpoint_and_hide_io_as_cli_options(self) -> None:
        # C4: these three moved from environment variables to script-only
        # CLI options.
        argv = [
            "run_frozen_pilot.py",
            "--checkpoint-dir",
            str(Path("checkpoint")),
            "--output-prefix",
            str(Path("result")),
            "--langsmith-run-name",
            "custom-run",
            "--langsmith-endpoint",
            "https://project.example.test/",
            "--langsmith-hide-io",
        ]
        with patch.object(sys, "argv", argv):
            args = run_frozen_pilot._parse_args()

        self.assertEqual(args.langsmith_run_name, "custom-run")
        self.assertEqual(args.langsmith_endpoint, "https://project.example.test/")
        self.assertTrue(args.langsmith_hide_io)

    @unittest.skipUnless(
        PRIVATE_COHORT_PRESENT, "private corpus file not present"
    )
    def test_real_main_preflight_suppresses_ambient_tracing_without_constructing_client(self) -> None:
        """The process entrypoint must protect every offline Runnable probe."""

        client_count = None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            guard_dir = root / "site"
            guard_dir.mkdir()
            marker = root / "langsmith-client-count.txt"
            (guard_dir / "sitecustomize.py").write_text(
                """
from pathlib import Path
import os

marker = Path(os.environ["SOCIONICS_LANGSMITH_CLIENT_MARKER"])
marker.write_text("0", encoding="utf-8")

import langsmith.client as client_module

original_init = client_module.Client.__init__

def guarded_init(self, *args, **kwargs):
    current = int(marker.read_text(encoding="utf-8"))
    marker.write_text(str(current + 1), encoding="utf-8")
    raise AssertionError("LangSmith Client constructed during local-only preflight")

client_module.Client.__init__ = guarded_init
""".strip()
                + "\n",
                encoding="utf-8",
            )
            checkpoint_dir = root / "checkpoints"
            output_prefix = root / "evaluation"
            runner_script = Path(__file__).parents[1] / "scripts/run_frozen_pilot.py"
            runner_args = [
                "--preflight-only",
                "--langsmith-enable",
                "--checkpoint-dir",
                str(checkpoint_dir),
                "--output-prefix",
                str(output_prefix),
                "--request-delay",
                "0",
                "--case-delay",
                "0",
                "--retry-delay",
                "0",
                "--max-availability-attempts",
                "1",
                "--deadline-seconds",
                "120",
            ]
            bootstrap = (
                "import runpy, sitecustomize, sys; "
                f"sys.argv = [{str(runner_script)!r}] + sys.argv[1:]; "
                f"runpy.run_path({str(runner_script)!r}, run_name='__main__')"
            )
            command = [sys.executable, "-c", bootstrap, *runner_args]
            environment = os.environ.copy()
            environment.update(
                {
                    "LANGCHAIN_TRACING_V2": "true",
                    "SOCIONICS_LANGSMITH_ENABLED": "1",
                    "LANGSMITH_API_KEY": "test-only-key",
                    "SOCIONICS_LANGSMITH_CLIENT_MARKER": str(marker),
                    "PYTHONPATH": os.pathsep.join(
                        part
                        for part in (str(guard_dir), environment.get("PYTHONPATH", ""))
                        if part
                    ),
                }
            )
            completed = subprocess.run(
                command,
                cwd=Path(__file__).parents[1],
                env=environment,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            self.assertTrue(
                marker.exists(),
                msg=f"client guard was not loaded\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
            )
            client_count = marker.read_text(encoding="utf-8")

        self.assertEqual(
            completed.returncode,
            0,
            msg=f"runner CLI failed\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
        )
        self.assertEqual(client_count, "0")
        self.assertIn('"event": "preflight_only"', completed.stdout)

    def test_runner_help_documents_all_as_the_default_split(self) -> None:
        with patch.object(sys, "argv", ["run_frozen_pilot.py", "--help"]):
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                with self.assertRaises(SystemExit) as raised:
                    run_frozen_pilot._parse_args()

        self.assertEqual(raised.exception.code, 0)
        self.assertIn("evaluation cohort split (default: all)", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
