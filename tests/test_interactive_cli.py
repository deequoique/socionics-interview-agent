from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from socionics_agent.cli import (
    _CliStreamProgress,
    _cli_runtime_progress,
    _read_interactive_draft,
    build_parser,
    main as cli_main,
)
from socionics_agent.graph import GraphRuntime, open_sqlite_checkpointer
from socionics_agent.graph.live import run_live_assessment
from socionics_agent.schemas import derive_run_id


class InteractiveCliTests(unittest.TestCase):
    def _args(self, checkpoint_dir: Path, *extra: str) -> list[str]:
        return [
            "interactive",
            "--adapter",
            "fake",
            "--checkpoint-dir",
            str(checkpoint_dir),
            "--respondent-id",
            "respondent_interactive_01",
            *extra,
        ]

    def _graph_snapshot(self, checkpoint_dir: Path):
        run_id = derive_run_id(
            "respondent_interactive_01", nonce="interactive-single-turn"
        )
        with open_sqlite_checkpointer(checkpoint_dir / "langgraph.sqlite") as saver:
            runtime = GraphRuntime(run_live_assessment, checkpointer=saver)
            snapshot = runtime.graph.get_state(
                {"configurable": {"thread_id": run_id}}
            )
            history = list(
                runtime.graph.get_state_history(
                    {"configurable": {"thread_id": run_id}}
                )
            )
        return snapshot, history

    def test_each_answer_is_analyzed_before_the_next_question(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoints = Path(directory) / "checkpoints"
            stderr = io.StringIO()
            with patch(
                "builtins.input", side_effect=["first answer", ":submit", ":pause"]
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                    code = cli_main(self._args(checkpoints))
            self.assertEqual(code, 2)
            output = stderr.getvalue()
            self.assertLess(output.index("[1/24]"), output.index("模型正在分析回答"))
            self.assertLess(output.index("模型正在分析回答"), output.index("[2/24]"))
            snapshot, _ = self._graph_snapshot(checkpoints)
            state = snapshot.values["result"]["state"]
            self.assertEqual(state["answered_question_ids"], ["q01"])
            self.assertEqual(state["pending_question_ids"], ["q02"])

    def test_stream_progress_names_tools_and_deduplicates_reasoning_items(self) -> None:
        stderr = io.StringIO()
        progress = _CliStreamProgress()
        with redirect_stderr(stderr):
            progress("response.output_item.added", {"item_type": "reasoning"})
            progress("response.output_item.added", {"item_type": "reasoning"})
            progress(
                "response.output_item.added",
                {"item_type": "function_call", "tool_name": "submit_turn_decision"},
            )
        output = stderr.getvalue()
        self.assertEqual(output.count("正在推理"), 1)
        self.assertIn("正在构造工具调用：submit_turn_decision", output)
        self.assertNotIn("正在构造下一步工具调用", output)

    def test_stream_progress_prints_decision_json_but_redacts_source_quote(self) -> None:
        stderr = io.StringIO()
        progress = _CliStreamProgress()
        with redirect_stderr(stderr):
            progress("response.created", {})
            progress(
                "response.function_call_arguments.delta",
                {"delta": '{"observation":"用户倾向先比较方案","source_'},
            )
            progress(
                "response.function_call_arguments.delta",
                {"delta": 'quote":"private answer text","candidate_order":["IEE"]}'},
            )
            progress("response.function_call_arguments.done", {})
        output = stderr.getvalue()
        self.assertIn("结构化决策（流式）", output)
        self.assertIn("用户倾向先比较方案", output)
        self.assertIn("candidate_order", output)
        self.assertIn("[source_quote 已隐藏]", output)
        self.assertNotIn("private answer text", output)

    def test_runtime_progress_explains_rejected_tool_and_repairs(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            _cli_runtime_progress(
                "tool_result",
                {
                    "tool_name": "submit_turn_decision",
                    "ok": False,
                    "error_code": "conflicting_evidence_use",
                    "error_message": "one observation cannot be support and counterevidence",
                    "remaining_repairs": 1,
                },
            )
        output = stderr.getvalue()
        self.assertIn("submit_turn_decision 被拒绝", output)
        self.assertIn("conflicting_evidence_use", output)
        self.assertIn("剩余修复次数：1", output)

    def test_interactive_defaults_to_low_reasoning_even_when_env_is_max(self) -> None:
        with patch.dict("os.environ", {"SOCIONICS_OPENAI_REASONING_EFFORT": "max"}):
            args = build_parser().parse_args(["interactive"])
        self.assertEqual(args.reasoning_effort, "low")

    def test_complete_json_run_keeps_prompts_off_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoints = Path(directory) / "checkpoints"
            output = Path(directory) / "result.json"
            stdout = io.StringIO()
            stderr = io.StringIO()
            responses = [""]
            for index in range(24):
                responses.extend((f"answer {index}", ":submit"))
            with patch("builtins.input", side_effect=responses):
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = cli_main(
                        self._args(checkpoints, "--json", "--output", str(output))
                    )
            self.assertEqual(code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["status"], "completed")
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), payload)
            self.assertIn("回答不能为空", stderr.getvalue())
            self.assertEqual(len(payload["state"]["answered_question_ids"]), 24)

    def test_pause_and_resume_skip_saved_answers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoints = Path(directory) / "checkpoints"
            with patch(
                "builtins.input",
                side_effect=["first", ":submit", "second", ":submit", ":pause"],
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    code = cli_main(self._args(checkpoints))
            self.assertEqual(code, 2)
            stderr = io.StringIO()
            responses = []
            for index in range(22):
                responses.extend((f"answer {index}", ":submit"))
            with patch("builtins.input", side_effect=responses):
                with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                    code = cli_main(self._args(checkpoints, "--resume"))
            self.assertEqual(code, 0)
            self.assertNotIn("[1/24]", stderr.getvalue())
            self.assertIn("[3/24]", stderr.getvalue())

    def test_resume_rejects_missing_and_corrupt_checkpoints(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoints = Path(directory) / "checkpoints"
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli_main(self._args(checkpoints, "--resume")), 3)
            checkpoints.mkdir(exist_ok=True)
            run_id = derive_run_id(
                "respondent_interactive_01", nonce="interactive-single-turn"
            )
            (checkpoints / f"{run_id}.checkpoint.json").write_text(
                "not json", encoding="utf-8"
            )
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli_main(self._args(checkpoints, "--resume")), 3)

    def test_eof_saves_checkpoint_and_existing_run_requires_resume(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoints = Path(directory) / "checkpoints"
            with patch("builtins.input", side_effect=EOFError):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    code = cli_main(self._args(checkpoints))
            self.assertEqual(code, 2)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli_main(self._args(checkpoints)), 3)

    def test_multiline_draft_does_not_advance_without_submit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoints = Path(directory) / "checkpoints"
            stderr = io.StringIO()
            with patch(
                "builtins.input", side_effect=["first line", "second line", ":pause"]
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                    code = cli_main(self._args(checkpoints))
            self.assertEqual(code, 2)
            self.assertNotIn("模型正在分析回答", stderr.getvalue())
            snapshot, _ = self._graph_snapshot(checkpoints)
            state = snapshot.values["result"]["state"]
            self.assertEqual(state["answered_question_ids"], [])
            self.assertEqual(state["pending_question_ids"], ["q01"])

    def test_clear_replaces_the_current_draft(self) -> None:
        stderr = io.StringIO()
        with patch(
            "builtins.input",
            side_effect=["discard this", ":clear", "keep this", ":submit"],
        ):
            with redirect_stderr(stderr):
                action, value = _read_interactive_draft(allow_back=False)
        self.assertEqual(action, "submit")
        self.assertEqual(value, "keep this")
        self.assertIn("当前草稿已清空", stderr.getvalue())

    def test_back_restores_the_previous_question_for_an_edited_answer(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoints = Path(directory) / "checkpoints"
            stderr = io.StringIO()
            responses = [
                "original answer",
                ":submit",
                ":back",
                "edited answer",
                ":submit",
                ":pause",
            ]
            with patch("builtins.input", side_effect=responses):
                with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                    code = cli_main(self._args(checkpoints))
            self.assertEqual(code, 2)
            output = stderr.getvalue()
            self.assertEqual(output.count("[1/24]"), 2)
            self.assertIn("[回退] 已撤销上一题的回答和模型决策", output)
            snapshot, history = self._graph_snapshot(checkpoints)
            state = snapshot.values["result"]["state"]
            self.assertEqual(state["answered_question_ids"], ["q01"])
            self.assertEqual(state["pending_question_ids"], ["q02"])
            self.assertEqual(len(state["turn_history"]), 1)
            prior_answer_branches = [
                item
                for item in history
                if item.values.get("result", {}).get("state", {}).get(
                    "answered_question_ids"
                )
                == ["q01"]
            ]
            self.assertGreaterEqual(len(prior_answer_branches), 2)
            self.assertFalse((checkpoints / "history").exists())


if __name__ == "__main__":
    unittest.main()
