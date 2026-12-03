"""Command-line entry points for local, no-credential pilot runs."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .adapters import AdapterError, DeterministicFakeAdapter
from .constants import PROTOCOL_VERSION, QUESTION_IDS
from .controller import Adaptive24QController
from .data import CoreDataset, load_dataset_records, load_visible_cases, write_manifest
from .loop import (
    DeterministicScoringToolCallingAdapter,
    DeterministicSingleTurnToolCallingAdapter,
    DeterministicToolCallingAdapter,
    ToolLoop,
    ToolLoopResult,
)
from .policy import (
    BaseFullReplayPolicy,
    ScoredFullReplayPolicy,
    SingleTurnScoredFullReplayPolicy,
    SingleTurnThresholdStopPolicy,
    ThresholdStopPolicy,
)
from .scoring import EvidenceScoringConfig, EvidenceScoringRules
from .state_store import AtomicCheckpointStore, InMemoryCheckpointStore
from .protocol import frozen_protocol
from .trace import format_stop_reason, write_run_artifacts
from .schemas import (
    AdapterRequest,
    AgentCase,
    Answer,
    QuestionBank,
    RunState,
    derive_answer_id,
    derive_run_id,
)
from .tools import LiveAnswerSource, ReplayAnswerSource, ToolCall, ToolExecutor


def _enable_line_editing() -> None:
    """Enable readline line editing so multi-byte (CJK) backspace and arrow keys work."""
    if not sys.stdin.isatty():
        return
    try:
        import readline  # noqa: F401
    except ImportError:  # pragma: no cover - platform without readline
        return


_DIAGNOSTICS_LOGGER_NAME = "socionics_agent.interview.diagnostics"


class _DiagnosticsFormatter(logging.Formatter):
    """Render interview diagnostics records as compact, human-readable Chinese lines.

    ``diagnostics.observe`` attaches ``stage``/``reason``/``attempts``/``elapsed_ms``
    as named ``extra`` fields on the log record (see ``interview/diagnostics.py``).
    Reading them by name here is more robust than unpacking ``record.args``
    positionally: it keeps working even if ``observe`` ever gains, drops, or
    reorders its positional log arguments, since it depends only on the named
    attributes ``observe`` explicitly sets. If those attributes are ever missing
    (e.g. a future caller logs through this logger without going through
    ``observe``), this falls back to the raw formatted message so logging can
    never raise or crash the interview.
    """

    def format(self, record: logging.LogRecord) -> str:
        try:
            stage = getattr(record, "stage")
            reason = getattr(record, "reason")
            elapsed_ms = getattr(record, "elapsed_ms")
        except AttributeError:
            return record.getMessage()
        try:
            if elapsed_ms and elapsed_ms > 0:
                return f"[耗时] {stage} {reason} {elapsed_ms:.0f}ms"
            return f"[诊断] {stage} {reason}"
        except Exception:
            return record.getMessage()


def _enable_diagnostics_logging() -> None:
    """Surface interview per-stage timings on stderr.

    ``socionics_agent.interview.diagnostics`` measures how long each interview
    stage (routing/response/extraction/...) takes via ``observe``/``measured``,
    but nothing in the CLI ever configures logging, so those measurements are
    silently dropped -- even though each turn can take ~20s with no way to tell
    which stage is slow. This attaches a ``StreamHandler`` to the diagnostics
    logger ONLY (never ``logging.basicConfig`` or the root logger, which would
    also start emitting noisy provider/httpx debug output) and disables
    propagation so nothing leaks upward. Idempotent: calling this more than once
    (e.g. across repeated ``_interview`` invocations in tests) will not attach a
    second handler. Wrapped in try/except so a logging setup failure can never
    break the interview itself.
    """
    try:
        diagnostics_logger = logging.getLogger(_DIAGNOSTICS_LOGGER_NAME)
        if getattr(diagnostics_logger, "_socionics_stderr_handler", None) is not None:
            return
        handler = logging.StreamHandler(sys.stderr)
        handler.setLevel(logging.INFO)
        handler.setFormatter(_DiagnosticsFormatter())
        diagnostics_logger.addHandler(handler)
        diagnostics_logger.setLevel(logging.INFO)
        diagnostics_logger.propagate = False
        diagnostics_logger._socionics_stderr_handler = handler
    except Exception:
        pass


def _read_line(prompt: str) -> str:
    """Read one line of interactive input, keeping the prompt attached to ``input()``.

    ``readline`` only redraws a prompt correctly when it owns the prompt text, so
    this passes ``prompt`` straight to ``input()`` whenever stdout is a tty. Some
    commands (e.g. ``--json``) write machine-readable JSON to stdout, so when
    stdout is not a tty this falls back to the prior pattern of printing the
    prompt to stderr and calling ``input()`` with no argument, keeping stdout
    clean.
    """
    if sys.stdout.isatty():
        return input(prompt)
    print(prompt, end="", file=sys.stderr, flush=True)
    return input()


def _question_bank(path: str | None) -> QuestionBank:
    if path is None:
        return QuestionBank.default()
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    return QuestionBank.from_dict(value)


def _demo_case() -> AgentCase:
    respondent_id = "r_0123456789abcdef0123"
    return AgentCase(
        respondent_id=respondent_id,
        questionnaire_version="core_24q.v1",
        answers=tuple(
            Answer(
                answer_id=derive_answer_id(respondent_id, question_id),
                question_id=question_id,
                text=f"Synthetic response for {question_id}; not a real participant answer.",
            )
            for question_id in QUESTION_IDS
        ),
    )


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2))


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _save_interactive_rollback_point(
    store: AtomicCheckpointStore,
    run_id: str,
) -> None:
    checkpoint = store.load(run_id)
    if checkpoint is None:
        return
    history_dir = store.directory / "history" / run_id
    path = history_dir / f"{checkpoint.sequence:06d}.checkpoint.json"
    _write_json_atomic(path, checkpoint.to_dict(include_reasoning=True))


def _rollback_interactive_checkpoint(
    store: AtomicCheckpointStore,
    run_id: str,
) -> bool:
    history_dir = store.directory / "history" / run_id
    candidates = sorted(history_dir.glob("*.checkpoint.json"))
    if not candidates:
        return False
    target = candidates[-1]
    target_payload = json.loads(target.read_text(encoding="utf-8"))
    current = store.load(run_id)
    if current is not None:
        discarded = history_dir / (
            f"discarded-{current.sequence:06d}-{time.time_ns()}.json"
        )
        _write_json_atomic(discarded, current.to_dict(include_reasoning=True))
    _write_json_atomic(store.path_for(run_id), target_payload)
    target.replace(target.with_name(f"restored-{target.stem}-{time.time_ns()}.json"))
    return True


def _read_interactive_draft(*, allow_back: bool) -> tuple[str, str | None]:
    lines: list[str] = []
    print(
        "多行输入；:submit 提交，:clear 清空，:pause 暂停，:quit 退出"
        + ("，:back 修改上一题" if allow_back else ""),
        file=sys.stderr,
    )
    while True:
        prompt = "> " if not lines else "… "
        try:
            line = _read_line(prompt)
        except (EOFError, KeyboardInterrupt):
            return "pause", None
        command = line.strip()
        if command == ":submit":
            value = "\n".join(lines).strip()
            if not value:
                print("当前草稿为空，无法提交。", file=sys.stderr)
                continue
            return "submit", value
        if command == ":clear":
            lines.clear()
            print("当前草稿已清空。", file=sys.stderr)
            continue
        if command in {":pause", ":quit"}:
            return "pause", None
        if command == ":back":
            if not allow_back:
                print("当前没有可修改的上一题。", file=sys.stderr)
                continue
            if lines:
                print("请先使用 :clear 清空当前草稿，再执行 :back。", file=sys.stderr)
                continue
            return "back", None
        if command.startswith(":"):
            print("未知命令。", file=sys.stderr)
            continue
        if not line.strip() and not lines:
            print("回答不能为空。", file=sys.stderr)
            continue
        lines.append(line)


class _CliJsonStreamRedactor:
    """Stream JSON tokens while replacing answer-bearing source quotes."""

    def __init__(self) -> None:
        self._string: list[str] | None = None
        self._escaped = False
        self._hide_string = False
        self._sensitive_key_pending = False
        self._hide_next_value = False

    def feed(self, delta: str) -> str:
        rendered: list[str] = []
        for character in delta:
            if self._string is not None:
                self._string.append(character)
                if self._escaped:
                    self._escaped = False
                    continue
                if character == "\\":
                    self._escaped = True
                    continue
                if character != '"':
                    continue
                token = "".join(self._string)
                rendered.append('"[source_quote 已隐藏]"' if self._hide_string else token)
                if not self._hide_string and token == '"source_quote"':
                    self._sensitive_key_pending = True
                self._string = None
                self._hide_string = False
                continue

            if self._hide_next_value:
                if character.isspace():
                    rendered.append(character)
                    continue
                self._hide_next_value = False
                if character == '"':
                    self._string = [character]
                    self._hide_string = True
                    continue

            if character == '"':
                self._string = [character]
                continue
            rendered.append(character)
            if self._sensitive_key_pending:
                if character == ":":
                    self._hide_next_value = True
                    self._sensitive_key_pending = False
                elif not character.isspace():
                    self._sensitive_key_pending = False
        return "".join(rendered)

    def finish(self) -> str:
        if self._string is None:
            return ""
        rendered = (
            '"[source_quote 已隐藏]"'
            if self._hide_string
            else "".join(self._string)
        )
        self._string = None
        self._hide_string = False
        return rendered


class _CliStreamProgress:
    """Render safe Responses lifecycle events without exposing model reasoning."""

    def __init__(self) -> None:
        self._argument_events = 0
        self._line_open = False
        self._reasoning_announced = False
        self._announced_tools: set[str] = set()
        self._json_stream = _CliJsonStreamRedactor()

    def __call__(self, event_type: str, details: Any) -> None:
        if event_type == "response.created":
            self._json_stream = _CliJsonStreamRedactor()
            print("[模型] 请求已建立，开始推理", file=sys.stderr)
        elif event_type == "response.in_progress":
            print("[模型] 推理进行中", file=sys.stderr)
        elif event_type == "response.output_item.added":
            item_type = details.get("item_type") if isinstance(details, dict) else None
            tool_name = details.get("tool_name") if isinstance(details, dict) else None
            if item_type == "function_call" and tool_name:
                self._announced_tools.add(tool_name)
                print(f"[模型] 正在构造工具调用：{tool_name}", file=sys.stderr)
            elif item_type == "reasoning" and not self._reasoning_announced:
                self._reasoning_announced = True
                print("[模型] 正在推理", file=sys.stderr)
        elif event_type == "response.output_item.done":
            item_type = details.get("item_type") if isinstance(details, dict) else None
            tool_name = details.get("tool_name") if isinstance(details, dict) else None
            if (
                item_type == "function_call"
                and tool_name
                and tool_name not in self._announced_tools
            ):
                self._announced_tools.add(tool_name)
                print(f"[模型] 工具调用已生成：{tool_name}", file=sys.stderr)
        elif event_type == "response.function_call_arguments.delta":
            self._argument_events += 1
            if not self._line_open:
                print("[模型] 结构化决策（流式）：", file=sys.stderr)
                self._line_open = True
            delta = details.get("delta") if isinstance(details, dict) else None
            if isinstance(delta, str):
                print(
                    self._json_stream.feed(delta),
                    end="",
                    file=sys.stderr,
                    flush=True,
                )
        elif event_type in {
            "response.function_call_arguments.done",
            "response.completed",
            "response.failed",
            "error",
        }:
            if self._line_open:
                print(self._json_stream.finish(), file=sys.stderr)
                self._line_open = False
            labels = {
                "response.function_call_arguments.done": "[模型] 结构化决策生成完毕",
                "response.completed": "[模型] 响应完成",
                "response.failed": "[模型] 响应失败",
                "error": "[模型] 流式连接错误",
            }
            print(labels[event_type], file=sys.stderr)


def _interactive_failure(result: Any) -> str:
    telemetry = result.state.provider_telemetry
    latest = telemetry[-1] if telemetry else {}
    code = result.failure_code or latest.get("safe_error_code") or "runtime_failure"
    latency = latest.get("latency_ms")
    latency_text = f"，本次等待 {latency / 1000:.1f} 秒" if isinstance(latency, (int, float)) else ""
    return f"{code}{latency_text}；可使用 --resume 重试当前环节"


def _cli_runtime_progress(event_type: str, details: Any) -> None:
    if event_type != "tool_result" or not isinstance(details, dict):
        return
    tool_name = details.get("tool_name", "unknown")
    if details.get("ok"):
        print(f"[工具] {tool_name} 已通过校验并提交", file=sys.stderr)
        return
    error_code = details.get("error_code") or "tool_rejected"
    error_message = details.get("error_message") or "工具调用未通过校验"
    remaining = details.get("remaining_repairs", 0)
    print(
        f"[工具] {tool_name} 被拒绝：{error_code}（{error_message}）；"
        f"剩余修复次数：{remaining}",
        file=sys.stderr,
    )


def _print_interactive_state(result: Any) -> None:
    state = result.state
    if state.turn_history:
        turn = state.turn_history[-1]
        print(
            f"[工作流] 已完成 {turn.question_id} 的分析；"
            f"累计 {len(state.answered_question_ids)} 题",
            file=sys.stderr,
        )
    if state.candidate_ranking:
        leaders = ", ".join(
            f"{candidate}({state.candidate_ledger[candidate].score:g})"
            for candidate in state.candidate_ranking[:4]
        )
        print(f"[状态] 当前 Top-4：{leaders}", file=sys.stderr)
    if state.pending_question_ids:
        print(
            f"[工作流] 下一问已选择：{state.pending_question_ids[0]}",
            file=sys.stderr,
        )


def _interactive(args: argparse.Namespace) -> int:
    _enable_line_editing()
    bank = _question_bank(args.question_bank)
    respondent_id = args.respondent_id
    run_id = derive_run_id(respondent_id, nonce="interactive-single-turn")
    store = AtomicCheckpointStore(args.checkpoint_dir)
    existing = store.load(run_id)
    if args.resume and existing is None:
        raise ValueError(f"找不到可恢复的运行：{run_id}")
    if not args.resume and existing is not None:
        raise ValueError(f"运行已存在；请使用 --resume 或更换 respondent ID：{run_id}")

    if args.adapter == "openai":
        from .openai_tools_adapter import OpenAIResponsesToolCallingAdapter

        adapter = OpenAIResponsesToolCallingAdapter.from_env(
            model=args.model,
            reasoning_effort=args.reasoning_effort,
        )
        adapter.progress_callback = _CliStreamProgress()
    else:
        adapter = DeterministicSingleTurnToolCallingAdapter(scenario=args.scenario)
    policy = (
        SingleTurnScoredFullReplayPolicy(shadow_observation_mode=True)
        if args.mode == "full-replay"
        else SingleTurnThresholdStopPolicy(shadow_observation_mode=True)
    )

    def make_live_loop() -> tuple[LiveAnswerSource, ToolLoop]:
        live_source = LiveAnswerSource()
        live_loop = ToolLoop(
            bank,
            adapter,
            answer_source=live_source,
            checkpoint_store=store,
            policy=policy,
            max_model_turns=args.max_model_turns,
            max_retries=args.max_retries,
            progress_callback=_cli_runtime_progress,
        )
        return live_source, live_loop

    source, loop = make_live_loop()

    if (
        args.resume
        and existing is not None
        and existing.state.phase == "failed"
        and existing.state.current_turn is not None
        and existing.state.current_turn.status == "pending_decision"
    ):
        question_id = existing.state.current_turn.question_id
        question = bank.get(question_id)
        print("[恢复] 上次模型分析失败，需要重新输入当前回答以恢复可见性。", file=sys.stderr)
        print(f"[恢复问题] {question.text}", file=sys.stderr)
        action, value = _read_interactive_draft(allow_back=False)
        if action == "pause":
            return 2
        if action != "submit" or value is None:
            raise RuntimeError("恢复回答时出现未知输入状态")
        rehydrated = loop.submit_answers(
            [
                Answer(
                    answer_id=derive_answer_id(respondent_id, question_id),
                    question_id=question_id,
                    text=value,
                )
            ],
            run_id=run_id,
            respondent_id=respondent_id,
        )
        if not rehydrated.ok:
            raise RuntimeError(rehydrated.error_code or "answer_rehydration_failed")
        print("[恢复] 当前回答已恢复，仅用于继续未完成的模型分析", file=sys.stderr)

    print(
        f"模式：{args.mode}；模型：{adapter.model_version}；运行 ID：{run_id}",
        file=sys.stderr,
    )
    print(f"[输出] checkpoint：{store.path_for(run_id)}", file=sys.stderr)
    if args.output is not None:
        print(f"[输出] 安全结果：{args.output}", file=sys.stderr)
    print("模型正在选择问题…", file=sys.stderr)
    repair_exhausted = bool(
        existing is not None
        and existing.state.current_turn is not None
        and existing.state.current_turn.decision_attempts
        >= getattr(policy, "max_decision_repairs", 4) + 1
    )
    result = loop.run(
        respondent_id=respondent_id,
        run_id=run_id,
        resume=args.resume,
        allow_repair_reset=repair_exhausted,
    )
    if result.status == "failed":
        if args.output is not None:
            _write_json_atomic(args.output, result.to_dict())
        raise RuntimeError(_interactive_failure(result))
    while result.status == "paused":
        if not result.state.pending_question_ids:
            raise RuntimeError("运行已暂停，但没有待回答问题")
        question_id = result.state.pending_question_ids[0]
        question = bank.get(question_id)
        answered = len(result.state.answered_question_ids)
        print(f"[{answered + 1}/{len(bank.questions)}] {question.text}", file=sys.stderr)
        action, value = _read_interactive_draft(allow_back=answered > 0)
        if action == "pause":
            print(f"运行已保存在 checkpoint：{run_id}", file=sys.stderr)
            return 2
        if action == "back":
            if not _rollback_interactive_checkpoint(store, run_id):
                print("没有可修改的上一题。", file=sys.stderr)
                continue
            source, loop = make_live_loop()
            result = loop.run(
                respondent_id=respondent_id,
                run_id=run_id,
                resume=True,
            )
            if result.status == "failed":
                raise RuntimeError(_interactive_failure(result))
            print("[回退] 已撤销上一题的回答和模型决策，请重新作答。", file=sys.stderr)
            continue
        if action != "submit" or value is None:
            raise RuntimeError("回答草稿出现未知输入状态")
        _save_interactive_rollback_point(store, run_id)
        answer = Answer(
            answer_id=derive_answer_id(respondent_id, question_id),
            question_id=question_id,
            text=value,
        )
        submitted = loop.submit_answers(
            [answer], run_id=run_id, respondent_id=respondent_id
        )
        if not submitted.ok:
            raise RuntimeError(submitted.error_code or "answer_submission_failed")
        print("[状态] 回答已提交并写入 checkpoint", file=sys.stderr)
        print("[状态] 模型正在分析回答并选择下一问…", file=sys.stderr)
        result = loop.run(
            respondent_id=respondent_id,
            run_id=run_id,
            resume=True,
        )
        if result.status == "failed":
            if args.output is not None:
                _write_json_atomic(args.output, result.to_dict())
            raise RuntimeError(_interactive_failure(result))
        print("[状态] 模型决策已提交，checkpoint 已更新", file=sys.stderr)
        _print_interactive_state(result)

    rendered = result.to_dict()
    if args.output is not None:
        _write_json_atomic(args.output, rendered)
    if args.json:
        _print(rendered)
    else:
        print(f"运行状态：{result.status}")
        print(f"运行 ID：{result.run_id}")
        print(
            f"已回答问题：{len(result.state.answered_question_ids)}/"
            f"{len(bank.questions)}"
        )
        print(f"停止原因：{format_stop_reason(result.state.stop_reason)}")
        if result.report is not None:
            print(f"候选排序：{', '.join(result.report.candidate_ranking[:4])}")
        print(f"Checkpoint 目录：{args.checkpoint_dir}")
        if args.output is not None:
            print(f"结果文件：{args.output}")
    return 0 if result.status == "completed" else 4


def _read_fact_narrative() -> tuple[str, str | None]:
    """Read one narrative draft for the fact-gated interview."""

    lines: list[str] = []
    print(
        "输入具体事件；:submit 提交，:clear 清空，:pause/:quit 退出",
        file=sys.stderr,
    )
    while True:
        prompt = "> " if not lines else "… "
        try:
            line = _read_line(prompt)
        except (EOFError, KeyboardInterrupt):
            return "pause", None
        command = line.strip().lower()
        if command == ":submit":
            narrative = "\n".join(lines).strip()
            if narrative:
                return "submit", narrative
            print("当前草稿为空，无法提交。", file=sys.stderr)
            continue
        if command == ":clear":
            lines.clear()
            print("当前草稿已清空。", file=sys.stderr)
            continue
        if command in {":pause", ":quit"}:
            return "pause", None
        if line.startswith(":"):
            print("未知命令。", file=sys.stderr)
            continue
        if not line.strip() and not lines:
            print("叙事不能为空。", file=sys.stderr)
            continue
        lines.append(line)


def _build_interview_adapters(adapter: str) -> tuple[Any, Any, Any, Any, str]:
    """Thin CLI wrapper around ``interview.factory.build_interview_adapters``.

    The factory itself never prints (it is shared with the future web
    service) and unpacks to the 5-tuple shape existing callers (this module, ``tests.
    test_interview_cli_config``) expect.
    """

    from .interview.factory import build_interview_adapters

    adapters = build_interview_adapters(adapter)
    return (
        adapters.extractor,
        adapters.theory_adapter,
        adapters.judge,
        adapters.observation_extractor,
        adapters.label,
    )


def _print_shadow_reveal(final_report: dict[str, Any], run_id: str) -> None:
    """``--reveal-type`` shadow-posterior line, printed next to the judge outcome (PRD R5, R6).

    Compact, Chinese-labelled, mode-aware: only prints when a shadow snapshot
    exists (mode ``shadow``/``advisory``; ``primary`` is refused earlier by
    ``config.posterior_mode``). Never appears in the chat reply itself --
    this is the same CLI-only, post-``:finish`` block that already prints
    ``[类型]``/``[未定]``.
    """

    shadow = final_report.get("shadow_posterior")
    if shadow is None:
        return
    top3 = ", ".join(f"{entry['type']}={entry['probability']}" for entry in shadow.get("top3", ()))
    print(
        f"[影子后验] top3: {top3}；熵={shadow.get('entropy')}；margin={shadow.get('margin')}"
        f"；观测数={shadow.get('n_observations')}",
        file=sys.stderr,
    )
    judge_vs_shadow = final_report.get("judge_vs_shadow")
    if judge_vs_shadow is not None:
        print(
            f"[判定 vs 影子] agreement@1={judge_vs_shadow.get('agreement_at_1')}"
            f"；agreement@3={judge_vs_shadow.get('agreement_at_3')}",
            file=sys.stderr,
        )
    from . import config

    calibration_path = config.calibration_dir() / f"{run_id}.json"
    print(f"[标定数据] {calibration_path}", file=sys.stderr)


def _interview(args: argparse.Namespace) -> int:
    """Run the free-conversation interview (interviewer plus background typing analyst) in a terminal."""

    _enable_line_editing()
    _enable_diagnostics_logging()

    from . import config
    from .interview.models import ConversationContext
    from .interview.free_coordinator import FreeInterviewCoordinator

    config.load_local_env()
    for name, replacement in config.deprecated_present():
        print(f"已弃用的环境变量 {name}，请改用 {replacement}", file=sys.stderr)

    extractor, theory_adapter, judge, observation_extractor, adapter_label = _build_interview_adapters(
        config.interview_adapter()
    )
    # Eagerly validate the posterior mode so ``primary`` is refused *before*
    # the interview starts (PRD R5a): the shadow layer's own read of this
    # value (``_recompute_shadow`` et al.) always swallows a bad/unset mode
    # to stay non-blocking mid-turn, so without this call ``primary`` would
    # otherwise be silently downgraded to "no shadow" instead of refused.
    config.posterior_mode()

    coordinator = FreeInterviewCoordinator(
        extractor=extractor,
        theory_adapter=theory_adapter,
        judge=judge,
        observation_extractor=observation_extractor,
        checkpoint_dir=config.checkpoint_dir(),
        run_id=args.run_id,
        conversation_id=None,
        context=ConversationContext(style=config.interview_style()),
        resume=args.resume,
    )
    reference_type = config.reference_type()
    if reference_type is not None:
        coordinator.set_reference_type(reference_type)
    result = coordinator.start()

    def finish(exit_code: int) -> int:
        if args.output is not None:
            _write_json_atomic(args.output, result.to_dict(safe=True))
        if args.json:
            _print(result.to_dict(safe=True))
        return exit_code

    print("架构：free-conversation interview（访谈者 + 后台判型分析员）", file=sys.stderr)
    print(
        "兼容边界：interactive / graph-interactive 仍是旧 24Q 路径；本命令不迁移旧数据，也不自动确认候选。",
        file=sys.stderr,
    )
    print(f"适配器：{adapter_label}；运行 ID：{coordinator.run_id}", file=sys.stderr)
    print(f"私有 checkpoint：{coordinator.store.checkpoint_path}", file=sys.stderr)

    reveal_type = config.reveal_type()
    while True:
        if result.response is not None:
            print(result.response.text, file=sys.stderr)
        if result.response is not None and result.response.kind == "error" and result.error_code:
            print(f"[状态] 操作未完成：{result.error_code}", file=sys.stderr)
        if result.status == "awaiting_final_review":
            print("[复核] 直接输入文字表示纠正；:review_remove <序号> 删掉一条；:review_confirm 确认并结束。",
                  file=sys.stderr)
        if result.status == "completed":
            if reveal_type:
                final_report = result.state.to_safe_dict().get("final_report")
                if final_report is not None:
                    if final_report.get("outcome") == "concluded":
                        print(f"[类型] {final_report.get('type_code')}", file=sys.stderr)
                    else:
                        print(f"[未定] {final_report.get('undecided_between')}", file=sys.stderr)
                    uncovered = final_report.get("uncovered_contrasts")
                    if uncovered:
                        print(f"[未覆盖对比] {uncovered}", file=sys.stderr)
                    _print_shadow_reveal(final_report, coordinator.run_id)
            return finish(0)

        try:
            line = _read_line("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return finish(2)
        if line.lower() in {":pause", ":quit", "pause", "quit"}:
            return finish(2)
        result = coordinator.handle_user_input(line)


def _serve(args: argparse.Namespace) -> int:
    """Run the FastAPI web service with uvicorn, one worker, no CLI options.

    Host/port/data-directory come only from environment variables (R3/R4);
    ``socionics_agent.web`` needs the optional ``web`` dependency group, so a
    missing import is turned into the same clear, install-command-bearing
    ``AdapterError`` the rest of this module already raises for missing
    provider credentials -- never a bare traceback.
    """

    from . import config

    config.load_local_env()
    for name, replacement in config.deprecated_present():
        print(f"已弃用的环境变量 {name}，请改用 {replacement}", file=sys.stderr)

    try:
        import uvicorn

        from .web import create_app
    except ImportError as exc:
        raise AdapterError(
            "缺少 web 服务的可选依赖；请先运行 pip install -e '.[web]' 再启动。",
            code="web_dependencies_missing",
        ) from exc

    app = create_app()
    host, port = config.web_host(), config.web_port()
    # Fail before binding (after the cheaper config checks above): a server
    # without a model key would only fail on the first interview. create_app
    # stays key-free so tests can inject adapters.
    if config.interview_adapter() == "openai":
        from .interview.factory import require_model_key

        require_model_key()
    print(f"[web] 单进程单 worker，监听 {host}:{port}", file=sys.stderr)
    print(f"[web] 数据目录：{config.web_dir()}", file=sys.stderr)
    run_kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "workers": 1,
        "log_level": "warning",
        "access_log": False,
    }
    forwarded_allow_ips = config.web_forwarded_allow_ips()
    if forwarded_allow_ips:
        # Behind a reverse proxy the TCP peer is always the proxy; trusting
        # its X-Forwarded-* headers is what makes per-IP rate limits and
        # request logs see the real client. Only enabled when configured.
        run_kwargs["proxy_headers"] = True
        run_kwargs["forwarded_allow_ips"] = forwarded_allow_ips
    uvicorn.run(app, **run_kwargs)
    return 0


def _graph_interactive(args: argparse.Namespace) -> int:
    """Run the terminal questionnaire over LangGraph interrupt/resume."""

    _enable_line_editing()

    from .graph import GraphRuntime, open_sqlite_checkpointer
    from .graph.live import live_graph_identity, run_live_assessment

    bank = _question_bank(args.question_bank)
    respondent_id = args.respondent_id
    run_id = derive_run_id(respondent_id, nonce="interactive-single-turn")
    args.checkpoint_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = args.checkpoint_dir / "langgraph.sqlite"
    legacy_path = args.checkpoint_dir / f"{run_id}.checkpoint.json"
    request = {
        "operation": "live_assessment",
        "respondent_id": respondent_id,
        "adapter": args.adapter,
        "model": args.model,
        "reasoning_effort": args.reasoning_effort,
        "scenario": args.scenario,
        "mode": args.mode,
        "max_model_turns": args.max_model_turns,
        "max_retries": args.max_retries,
        "question_bank": bank.to_dict(),
    }
    identity = live_graph_identity(request, run_id=run_id)
    with open_sqlite_checkpointer(sqlite_path) as saver:
        runtime = GraphRuntime(run_live_assessment, checkpointer=saver)
        snapshot = runtime.graph.get_state({"configurable": {"thread_id": run_id}})
        existing = dict(snapshot.values) if snapshot and snapshot.values else None
        if args.resume:
            if existing is None:
                if legacy_path.exists():
                    raise ValueError("旧版 JSON checkpoint 已作废，不能恢复；请使用新的 respondent ID")
                raise ValueError(f"找不到可恢复的 LangGraph 运行：{run_id}")
            result = runtime.state(thread_id=run_id, identity=identity)
        else:
            if existing is not None:
                raise ValueError(f"LangGraph 运行已存在；请使用 --resume 或更换 respondent ID：{run_id}")
            if legacy_path.exists():
                raise ValueError("检测到已作废的旧版 JSON checkpoint；请清理或更换 respondent ID")
            result = runtime.invoke(request, thread_id=run_id, identity=identity)

        print(f"模式：{args.mode}；运行 ID：{run_id}", file=sys.stderr)
        print(f"[输出] LangGraph checkpoint：{sqlite_path}", file=sys.stderr)
        while result.get("status") == "paused":
            rendered = result.get("result", {})
            state = rendered.get("state", {}) if isinstance(rendered, dict) else {}
            pending = state.get("pending_question_ids", []) if isinstance(state, dict) else []
            if not pending:
                raise RuntimeError("LangGraph 已暂停，但没有待回答问题")
            question_id = pending[0]
            answered = len(state.get("answered_question_ids", []))
            print(f"[{answered + 1}/{len(bank.questions)}] {bank.get(question_id).text}", file=sys.stderr)
            action, value = _read_interactive_draft(allow_back=answered > 0)
            if action == "pause":
                print(f"运行已保存在 LangGraph thread：{run_id}", file=sys.stderr)
                return 2
            if action == "back":
                result = runtime.rewind_previous_answer(
                    thread_id=run_id, identity=identity
                )
                print("[回退] 已撤销上一题的回答和模型决策，请重新作答。", file=sys.stderr)
                continue
            if action != "submit" or value is None:
                raise RuntimeError("回答草稿出现未知输入状态")
            print("模型正在分析回答…", file=sys.stderr)
            result = runtime.resume(value, thread_id=run_id, identity=identity)

        rendered = result.get("result", {})
        if args.output is not None:
            _write_json_atomic(args.output, rendered)
        if args.json:
            _print(rendered)
        else:
            state = rendered.get("state", {}) if isinstance(rendered, dict) else {}
            print(f"运行状态：{result.get('status')}")
            print(f"运行 ID：{run_id}")
            print(f"已回答问题：{len(state.get('answered_question_ids', []))}/{len(bank.questions)}")
            print(f"Checkpoint：{sqlite_path}")
        return 0 if result.get("status") == "completed" else 4


def _run_deterministic_graph(*, request: dict[str, Any], run_id: str) -> ToolLoopResult:
    """Run a deterministic single-turn fixture through the compiled graph."""

    from langgraph.checkpoint.memory import MemorySaver

    from .graph import GraphRuntime
    from .graph.replay import run_replay_assessment

    graph_request = dict(request)
    graph_request.setdefault("run_id", run_id)
    graph_request.setdefault("case", _demo_case().to_public_dict(include_text=True))
    graph_request.setdefault("question_bank", QuestionBank.default().to_dict())
    graph_request.setdefault("adapter", "fake")
    graph_state = GraphRuntime(
        run_replay_assessment,
        checkpointer=MemorySaver(),
    ).invoke(
        graph_request, thread_id=run_id
    )
    rendered = graph_state.get("result")
    if not isinstance(rendered, dict) or not isinstance(rendered.get("state"), dict):
        raise RuntimeError("deterministic graph result mismatch")
    checkpoint = graph_state.get("domain_checkpoint")
    checkpoint_state = (
        checkpoint.get("state")
        if isinstance(checkpoint, dict) and isinstance(checkpoint.get("state"), dict)
        else rendered["state"]
    )
    return ToolLoopResult(
        run_id=str(rendered.get("run_id", run_id)),
        status=str(rendered.get("status", graph_state.get("status", "failed"))),
        state=RunState.from_dict(checkpoint_state),
        failure_code=rendered.get("failure_code"),
    )


def _run_legacy_tool_check(args: argparse.Namespace, bank: QuestionBank) -> ToolLoopResult:
    """Run the isolated pre-LangGraph batch diagnostic."""

    return ToolLoop(
        bank,
        DeterministicToolCallingAdapter(batch_size=args.max_batch_size),
        checkpoint_store=InMemoryCheckpointStore(),
        initial_batch_size=args.initial_batch_size,
        max_batch_size=args.max_batch_size,
    ).run(_demo_case(), run_id="run_tool_check")


def _run_legacy_scoring_check(args: argparse.Namespace) -> ToolLoopResult:
    """Run the isolated pre-LangGraph batch scoring diagnostic."""

    config = EvidenceScoringConfig(
        min_leader_score=args.min_leader_score,
        min_margin=args.min_margin,
        min_stable_batches=args.min_stable_batches,
    )
    policy_type = ScoredFullReplayPolicy if args.mode == "full-replay" else ThresholdStopPolicy
    policy = policy_type(
        initial_batch_size=args.initial_batch_size,
        max_batch_size=args.max_batch_size,
        scoring_config=config,
    )
    adapter = DeterministicScoringToolCallingAdapter(
        batch_size=args.max_batch_size,
        scenario=args.scenario,
    )
    run_id = f"run_scoring_{args.mode.replace('-', '_')}_{args.scenario}"
    return ToolLoop(
        _question_bank(None),
        adapter,
        checkpoint_store=InMemoryCheckpointStore(),
        initial_batch_size=args.initial_batch_size,
        max_batch_size=args.max_batch_size,
        policy=policy,
    ).run(_demo_case(), run_id=run_id)


def _print_scoring_summary(
    *,
    result: Any,
    mode: str,
    scenario: str,
    json_path: Path,
    markdown_path: Path,
) -> None:
    """Print a compact Chinese summary while keeping JSON machine-readable."""

    state = result.state
    status_labels = {
        "completed": "已完成",
        "failed": "失败",
        "paused": "已暂停",
    }
    status_code = result.status
    status = f"{status_labels.get(status_code, status_code)}（{status_code}）"
    ranking = tuple(state.candidate_ranking)
    top4 = ", ".join(
        f"{candidate}（{state.candidate_ledger[candidate].score:g}）"
        for candidate in ranking[:4]
    ) or "暂无显式排序"
    first = state.first_convergence
    if first is None:
        first_convergence = "无"
    else:
        first_convergence = (
            f"批次 {first.get('batch_id')}，题目数 "
            f"{first.get('answered_question_count')}，领先候选 "
            f"{first.get('leader_type')}"
        )
    reversals = EvidenceScoringRules().leader_reversal_count(state)
    print(f"运行状态：{status}")
    print(f"运行 ID：{result.run_id}")
    mode_labels = {
        "full-replay": "完整回放",
        "threshold-stop": "阈值停止",
    }
    print(f"运行模式：{mode_labels.get(mode, mode)}（{mode}）")
    scenario_labels = {
        "steady_convergence": "稳定收敛",
        "reversal_after_convergence": "收敛后反转",
        "ambiguous_no_convergence": "模糊且未收敛",
    }
    print(f"场景：{scenario_labels.get(scenario, scenario)}（{scenario}）")
    print(f"已回答问题：{len(state.answered_question_ids)}/{state.question_budget}")
    print(f"已分析批次：{len(state.convergence_history)}")
    print(f"评分应用次数：{len(state.score_application_history)}")
    print(f"Top-4：{top4}")
    print(f"首次收敛：{first_convergence}")
    print(f"领先候选反转次数：{reversals}")
    print(f"停止原因：{format_stop_reason(state.stop_reason)}")
    if result.failure_code:
        print(f"失败代码：{result.failure_code}")
    print(f"JSON 日志：{json_path}")
    print(f"Markdown 日志：{markdown_path}")


def _print_single_turn_summary(
    *,
    result: Any,
    mode: str,
    scenario: str,
    json_path: Path,
    markdown_path: Path,
) -> None:
    """Print the compact Chinese summary for the single-turn synthetic CLI."""

    state = result.state
    status_labels = {
        "completed": "已完成",
        "failed": "失败",
        "paused": "已暂停",
    }
    status_code = result.status
    status = f"{status_labels.get(status_code, status_code)}（{status_code}）"
    ranking = tuple(state.candidate_ranking)
    top4 = ", ".join(
        f"{candidate}（{state.candidate_ledger[candidate].score:g}）"
        for candidate in ranking[:4]
    ) or "暂无显式排序"
    first = state.first_convergence
    if first is None:
        first_convergence = "无"
    else:
        first_convergence = (
            f"回合 {first.get('batch_id', first.get('turn_id'))}，题目数 "
            f"{first.get('answered_question_count')}，领先候选 {first.get('leader_type')}"
        )
    telemetry = state.provider_telemetry
    model_turns = {
        item.get("model_turn_index")
        for item in telemetry
        if isinstance(item, dict) and isinstance(item.get("model_turn_index"), int)
    }
    retry_count = sum(
        1
        for item in telemetry
        if isinstance(item, dict)
        and isinstance(item.get("attempt_index", item.get("retry_count", 0)), int)
        and item.get("attempt_index", item.get("retry_count", 0)) > 0
    )
    reversals = sum(
        1
        for before, after in zip(state.convergence_history, state.convergence_history[1:])
        if before.leader_type and after.leader_type and before.leader_type != after.leader_type
    )
    mode_labels = {
        "full-replay": "完整回放",
        "threshold-stop": "阈值停止",
    }
    scenario_labels = {
        "steady_convergence": "稳定收敛",
        "reversal_after_convergence": "收敛后反转",
        "ambiguous_no_convergence": "模糊且未收敛",
    }
    print(f"运行状态：{status}")
    print(f"运行 ID：{result.run_id}")
    print(f"运行模式：{mode_labels.get(mode, mode)}（{mode}）")
    print(f"场景：{scenario_labels.get(scenario, scenario)}（{scenario}）")
    print(f"已回答回合：{len(state.answered_question_ids)}/{state.question_budget}")
    print(f"已分析回合：{len(state.turn_history)}")
    print(f"已记录回合：{len(state.turn_history) + (1 if state.current_turn is not None else 0)}")
    print(f"模型回合：{len(model_turns)}")
    print(f"HTTP 尝试：{len(telemetry)}（重试 {retry_count} 次）")
    latency_values = [
        item.get("latency_ms")
        for item in telemetry
        if isinstance(item, dict) and isinstance(item.get("latency_ms"), (int, float))
    ]
    token_values = {
        key: sum(
            item.get(key, 0)
            for item in telemetry
            if isinstance(item, dict) and isinstance(item.get(key), int)
        )
        for key in ("input_tokens", "output_tokens", "total_tokens")
    }
    print(f"总耗时：{sum(latency_values):g} ms")
    print(
        f"Token：输入 {token_values['input_tokens']}、输出 "
        f"{token_values['output_tokens']}、总计 {token_values['total_tokens']}"
    )
    print(f"Top-4：{top4}")
    print(f"首次收敛：{first_convergence}")
    print(f"领先候选反转次数：{reversals}")
    print(f"停止原因：{format_stop_reason(state.stop_reason)}")
    if result.failure_code:
        print(f"失败代码：{result.failure_code}")
    print(f"JSON 日志：{json_path}")
    print(f"Markdown 日志：{markdown_path}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Socionics interview agent: the free-conversation interview and the web service, "
            "plus historical 24Q and fact-gated tools kept for reference"
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("demo", help="run a no-network synthetic adaptive replay")

    interview = subparsers.add_parser(
        "interview",
        help="run the free-conversation interview in the terminal (the graded path; not the legacy 24Q path)",
        description=(
            "Free-conversation interview: the interviewer answers each message while a typing analyst "
            "works in the background; before the report you review what was noted; old 24Q checkpoints "
            "are not migrated. "
            "Every operational setting (adapter, model, style, checkpoint dir, reveal type, reasoning effort, "
            "posterior mode, tracing) lives in an environment variable -- see `socionics-agent config` and "
            "`.env.example`, not a flag here."
        ),
    )
    interview.add_argument("--run-id", default="interview_local")
    interview.add_argument("--resume", action="store_true")
    interview.add_argument("--json", action="store_true", help="emit only the safe result summary as JSON")
    interview.add_argument("--output", type=Path, help="write the safe result summary JSON")

    subparsers.add_parser(
        "serve",
        help="run the web service (FastAPI + uvicorn, single worker; requires the web extra)",
        description=(
            "Start the web service: API plus the static frontend, served from one process. "
            "Host, port, and the data directory are environment variables (see `socionics-agent "
            "config` and .env.example), not flags -- this command takes no options. Requires the "
            "web optional dependency group (pip install -e '.[web]')."
        ),
    )

    subparsers.add_parser(
        "config",
        help="print the effective environment-variable configuration (secrets masked)",
        description=(
            "Print every operational environment variable this project reads, its effective value "
            "(secrets masked), and whether it came from the environment or a default. Also flags any "
            "removed/deprecated variable still present in the environment."
        ),
    )

    interactive = subparsers.add_parser(
        "interactive", help="legacy 24Q compatibility questionnaire (not the fact-gated interview)"
    )
    interactive.add_argument(
        "--mode",
        choices=("full-replay", "threshold-stop"),
        default="full-replay",
    )
    interactive.add_argument(
        "--adapter", choices=("openai", "fake"), default="openai"
    )
    interactive.add_argument("--model")
    interactive.add_argument(
        "--reasoning-effort",
        choices=("low", "medium", "high", "xhigh", "max"),
        default="low",
        help="reasoning effort for interactive turns (default: low)",
    )
    interactive.add_argument(
        "--scenario",
        choices=DeterministicSingleTurnToolCallingAdapter.SCENARIOS,
        default="steady_convergence",
    )
    interactive.add_argument(
        "--question-bank",
        type=Path,
        default=Path("data/question-banks/core_24q.v1.json"),
    )
    interactive.add_argument(
        "--checkpoint-dir",
        type=Path,
        default=Path("data/checkpoints-interactive"),
    )
    interactive.add_argument("--respondent-id", default="interactive_local")
    interactive.add_argument("--resume", action="store_true")
    interactive.add_argument("--max-model-turns", type=int, default=8)
    interactive.add_argument("--max-retries", type=int, default=1)
    interactive.add_argument("--json", action="store_true", help="emit result JSON to stdout")
    interactive.add_argument("--output", type=Path, help="write the safe result JSON")

    graph_interactive = subparsers.add_parser(
        "graph-interactive", help="legacy 24Q compatibility path with LangGraph interrupt/resume"
    )
    for action in interactive._actions[1:]:
        if not action.option_strings:
            continue
        kwargs: dict[str, Any] = {"default": action.default, "dest": action.dest}
        if action.choices is not None:
            kwargs["choices"] = action.choices
        if action.type is not None:
            kwargs["type"] = action.type
        if isinstance(action, argparse._StoreTrueAction):
            kwargs["action"] = "store_true"
            kwargs.pop("default", None)
        graph_interactive.add_argument(*action.option_strings, **kwargs)

    legacy_interactive = subparsers.add_parser(
        "legacy-interactive", help="legacy 24Q rollback and parity path"
    )
    for action in interactive._actions[1:]:
        if not action.option_strings:
            continue
        kwargs = {"default": action.default, "dest": action.dest}
        if action.choices is not None:
            kwargs["choices"] = action.choices
        if action.type is not None:
            kwargs["type"] = action.type
        if isinstance(action, argparse._StoreTrueAction):
            kwargs["action"] = "store_true"
            kwargs.pop("default", None)
        legacy_interactive.add_argument(*action.option_strings, **kwargs)

    validate = subparsers.add_parser("validate", help="validate normalized internal JSONL")
    validate.add_argument("input", type=Path)

    freeze = subparsers.add_parser("freeze", help="create a stratified freeze manifest and exports")
    freeze.add_argument("input", type=Path)
    freeze.add_argument("--manifest", type=Path, required=True)
    freeze.add_argument("--visible", type=Path, required=True)
    freeze.add_argument("--labels", type=Path, required=True)

    replay = subparsers.add_parser(
        "replay",
        help="legacy whole-response replay (non-A1; use tool-replay for A1)",
    )
    replay.add_argument("input", type=Path)
    replay.add_argument("--index", type=int, default=0)
    replay.add_argument("--question-bank", type=Path)
    replay.add_argument("--adapter", choices=("fake", "openai"), default="fake")
    replay.add_argument("--model")
    replay.add_argument("--include-reasoning", action="store_true")
    replay.add_argument("--output", type=Path)

    check = subparsers.add_parser("openai-check", help="make one synthetic OpenAI adapter call")
    check.add_argument("--question-bank", type=Path)
    check.add_argument("--model")

    tool_check = subparsers.add_parser(
        "tool-check",
        aliases=("tools-check",),
        help="run the legacy batch tools/checkpoint smoke test",
    )
    tool_check.add_argument("--question-bank", type=Path)
    tool_check.add_argument("--initial-batch-size", type=int, default=3)
    tool_check.add_argument("--max-batch-size", type=int, default=3)
    tool_check.add_argument("--output", type=Path)

    scoring_check = subparsers.add_parser(
        "scoring-check",
        help="run a legacy batch evidence-scoring smoke scenario",
    )
    scoring_check.add_argument(
        "--mode",
        choices=("full-replay", "threshold-stop"),
        default="full-replay",
    )
    scoring_check.add_argument(
        "--scenario",
        choices=DeterministicScoringToolCallingAdapter.SCENARIOS,
        default="steady_convergence",
    )
    scoring_check.add_argument("--initial-batch-size", type=int, default=3)
    scoring_check.add_argument("--max-batch-size", type=int, default=3)
    scoring_check.add_argument("--min-leader-score", type=int, default=3)
    scoring_check.add_argument("--min-margin", type=int, default=2)
    scoring_check.add_argument("--min-stable-batches", type=int, default=2)
    scoring_check.add_argument("--output", type=Path)
    scoring_check.add_argument("--summary-output", type=Path)

    single_turn_check = subparsers.add_parser(
        "single-turn-check",
        aliases=("single-turn-replay", "turn-check"),
        help="run the graph-native deterministic one-question/one-answer smoke scenario",
    )
    single_turn_check.add_argument(
        "--mode",
        choices=("full-replay", "threshold-stop"),
        default="full-replay",
    )

    shadow_check = subparsers.add_parser(
        "shadow-check",
        help="run a deterministic shadow information-observation smoke test",
    )
    shadow_check.add_argument(
        "--input",
        type=Path,
        help="optional normalized JSONL case file; defaults to a synthetic case",
    )
    shadow_check.add_argument("--index", type=int, default=0)
    shadow_check.add_argument("--question-id", default="q01")
    shadow_check.add_argument("--output", type=Path)
    single_turn_check.add_argument(
        "--scenario",
        choices=DeterministicSingleTurnToolCallingAdapter.SCENARIOS,
        default="steady_convergence",
    )
    single_turn_check.add_argument("--min-leader-score", type=int, default=3)
    single_turn_check.add_argument("--min-margin", type=int, default=2)
    single_turn_check.add_argument("--min-stable-turns", "--min-stable-batches", dest="min_stable_turns", type=int, default=2)
    single_turn_check.add_argument("--max-model-turns", type=int, default=128)
    single_turn_check.add_argument("--max-retries", type=int, default=0)
    single_turn_check.add_argument("--output", type=Path)
    single_turn_check.add_argument("--summary-output", type=Path)
    single_turn_check.add_argument(
        "--include-reasoning",
        action="store_true",
        help="include model-authored observation/reason text in local artifacts",
    )

    tool_replay = subparsers.add_parser(
        "tool-replay",
        aliases=("replay-tools",),
        help="run the A1 tool loop against one visible case",
    )
    tool_replay.add_argument("input", type=Path)
    tool_replay.add_argument("--index", type=int, default=0)
    tool_replay.add_argument("--question-bank", type=Path)
    tool_replay.add_argument("--adapter", choices=("fake", "openai"), default="fake")
    tool_replay.add_argument("--model")
    tool_replay.add_argument("--initial-batch-size", type=int, default=3)
    tool_replay.add_argument("--max-batch-size", type=int, default=3)
    tool_replay.add_argument("--max-model-turns", type=int, default=128)
    tool_replay.add_argument("--checkpoint-dir", type=Path, default=Path("data/checkpoints"))
    tool_replay.add_argument("--resume", action="store_true")
    tool_replay.add_argument("--include-reasoning", action="store_true")
    tool_replay.add_argument("--output", type=Path)
    return parser


def _config_command(args: argparse.Namespace) -> int:
    """Print every kept environment variable's effective value and source."""

    from . import config

    rows = config.describe()
    name_width = max(len(row.name) for row in rows)
    source_labels = {"env": "环境变量", "dotenv": ".env", "default": "默认值"}
    for row in rows:
        display_value = row.value if row.value else "(未设置)"
        source_label = source_labels.get(row.source, row.source)
        print(f"{row.name.ljust(name_width)}  {display_value}  [{source_label}]")
    deprecated = config.deprecated_present()
    if deprecated:
        print()
        for name, replacement in deprecated:
            print(f"已弃用的环境变量 {name}，请改用 {replacement}")
    return 0


def main(argv: list[str] | None = None) -> int:
    from . import config

    # Every subcommand (interview, config, and the legacy ones that already
    # load it a second time via an adapter's own from_env()) sees a local
    # .env's values before anything reads the environment (best-effort; a
    # shell-exported variable always wins).
    config.load_local_env()
    args = build_parser().parse_args(argv)
    if args.command == "config":
        return _config_command(args)
    if args.command == "interview":
        try:
            return _interview(args)
        except ValueError as exc:
            print(f"事实闸门访谈参数或 checkpoint 无效：{exc}", file=sys.stderr)
            return 3
        except (OSError, AdapterError, RuntimeError) as exc:
            print(f"事实闸门访谈运行失败：{exc}", file=sys.stderr)
            return 4
    if args.command == "serve":
        try:
            return _serve(args)
        except ValueError as exc:
            print(f"Web 服务配置无效：{exc}", file=sys.stderr)
            return 3
        except (OSError, AdapterError, RuntimeError) as exc:
            print(f"Web 服务启动失败：{exc}", file=sys.stderr)
            return 4
    if args.command in {"interactive", "graph-interactive"}:
        try:
            return _graph_interactive(args)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 3
        except (OSError, AdapterError, RuntimeError) as exc:
            print(f"LangGraph 交互运行失败：{exc}", file=sys.stderr)
            return 4
    if args.command == "legacy-interactive":
        try:
            return _interactive(args)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 3
        except OSError as exc:
            print(f"会话持久化失败：{exc}", file=sys.stderr)
            return 4
        except (AdapterError, RuntimeError) as exc:
            print(f"交互运行失败：{exc}", file=sys.stderr)
            return 4
    if args.command == "demo":
        result = Adaptive24QController.default().run(_demo_case(), DeterministicFakeAdapter())
        _print(result.to_dict())
        return 0 if result.status == "completed" else 1

    if args.command == "validate":
        records = load_dataset_records(args.input)
        dataset = CoreDataset.from_records(records)
        counts = [record.question_count for record in dataset.records]
        _print(
            {
                "records_accepted": len(dataset.records),
                "records_rejected": len(dataset.issues),
                "question_count_min": min(counts) if counts else 0,
                "question_count_max": max(counts) if counts else 0,
            }
        )
        return 0

    if args.command in {"tool-check", "tools-check"}:
        bank = _question_bank(args.question_bank)
        print("[legacy] tool-check 是旧版批处理诊断，不是受支持的 A1 LangGraph 运行。", file=sys.stderr)
        result = _run_legacy_tool_check(args, bank)
        summary = {
            "status": result.status,
            "run_id": result.run_id,
            "phase": result.state.phase,
            "answered_questions": len(result.state.answered_question_ids),
            "tool_calls": len(result.state.tool_call_log),
            "checkpoints": len(result.state.checkpoint_history),
            "strict_tools": all(
                tool.get("strict") is True
                and tool.get("parameters", {}).get("additionalProperties") is False
                for tool in BaseFullReplayPolicy(
                    initial_batch_size=args.initial_batch_size,
                    max_batch_size=args.max_batch_size,
                ).tool_definitions()
            ),
        }
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
            summary["output"] = str(args.output)
        _print(summary)
        return 0 if result.status == "completed" else 1

    if args.command == "shadow-check":
        if args.input is None:
            case = _demo_case()
        else:
            cases = load_visible_cases(args.input)
            if args.index < 0 or args.index >= len(cases):
                raise SystemExit("index outside visible case file")
            case = cases[args.index]
        question_id = args.question_id
        state = RunState.new(
            run_id="run_shadow_check",
            protocol_version="a1-tools.single-turn-system-scoring.v5",
            model_version="shadow-check",
            mode="adaptive_24q_tools",
            synthetic=True,
        )
        executor = ToolExecutor(
            question_bank=_question_bank(None),
            state=state,
            answer_source=ReplayAnswerSource(case),
            checkpoint_store=InMemoryCheckpointStore(),
            policy=SingleTurnScoredFullReplayPolicy(shadow_observation_mode=True),
        )
        selected = executor.execute(ToolCall(
            "shadow-select",
            "select_question",
            {
                "question_id": question_id,
                "discrimination_intent": {"target": "shadow smoke", "reason": "verify isolation"},
            },
        ))
        answer = case.answer_for(question_id)
        shadow_element = executor.theory_metadata.question(question_id).primary_elements[0]
        observed = executor.execute(ToolCall(
            "shadow-observe",
            "record_information_observations",
            {
                "observations": [{
                    "kind": "element_content",
                    "status": "clear",
                    "element": shadow_element,
                    "parameter": None,
                    "source_quote": answer.text,
                    "alternative_explanations": [],
                    "importance_level": None,
                    "notes": "synthetic shadow-check observation",
                }],
            },
        ))
        payload = {
            "selected_ok": selected.ok,
            "observed_ok": observed.ok,
            "observation_result": observed.result if observed.ok else observed.to_dict(),
            "information_observation_count": len(state.information_observation_ledger),
            "evidence_count": len(state.evidence_ledger),
            "score_application_count": len(state.score_application_history),
            "candidate_scores_unchanged": all(candidate.score == 0 for candidate in state.candidate_ledger.values()),
            "phase_unchanged_after_observation": state.phase == "analyzing",
            "checkpoint_round_trip": executor.last_checkpoint is not None and len(executor.last_checkpoint.state.information_observation_ledger) == 1,
            "state": state.to_dict(include_reasoning=True),
        }
        if args.output is not None:
            _write_json_atomic(args.output, payload)
            payload["output"] = str(args.output)
        _print(payload)
        return 0 if selected.ok and observed.ok else 1

    if args.command == "scoring-check":
        run_id = f"run_scoring_{args.mode.replace('-', '_')}_{args.scenario}"
        print("[legacy] scoring-check 是旧版批处理诊断，不是受支持的 A1 LangGraph 运行。", file=sys.stderr)
        result = _run_legacy_scoring_check(args)
        output = args.output or Path(
            f"data/runs/scoring-{args.mode}-{args.scenario}.json"
        )
        json_path, markdown_path = write_run_artifacts(
            result,
            output,
            args.summary_output,
            include_reasoning=True,
        )
        _print_scoring_summary(
            result=result,
            mode=args.mode,
            scenario=args.scenario,
            json_path=json_path,
            markdown_path=markdown_path,
        )
        return 0 if result.status == "completed" else 1

    if args.command in {"single-turn-check", "single-turn-replay", "turn-check"}:
        run_id = f"run_single_turn_{args.mode.replace('-', '_')}_{args.scenario}"
        result = _run_deterministic_graph(
            request={
                "operation": "tool_replay",
                "mode": args.mode,
                "scenario": args.scenario,
                "min_leader_score": args.min_leader_score,
                "min_margin": args.min_margin,
                "min_stable_turns": args.min_stable_turns,
                "max_model_turns": args.max_model_turns,
                "max_retries": args.max_retries,
            },
            run_id=run_id,
        )
        output = args.output or Path(
            f"data/runs/single-turn-{args.mode}-{args.scenario}.json"
        )
        json_path, markdown_path = write_run_artifacts(
            result,
            output,
            args.summary_output,
            include_reasoning=args.include_reasoning,
        )
        _print_single_turn_summary(
            result=result,
            mode=args.mode,
            scenario=args.scenario,
            json_path=json_path,
            markdown_path=markdown_path,
        )
        return 0 if result.status == "completed" else 1

    if args.command == "freeze":
        output_paths = [args.manifest.resolve(), args.visible.resolve(), args.labels.resolve()]
        if len(set(output_paths)) != len(output_paths) or args.input.resolve() in output_paths:
            raise SystemExit("input, manifest, visible, and labels paths must all be distinct")
        records = load_dataset_records(args.input)
        dataset = CoreDataset.from_records(records)
        split = dataset.freeze()
        write_manifest(args.manifest, split.manifest)
        dataset.export_visible(args.visible, partition="frozen")
        dataset.export_labels(args.labels, partition="frozen")
        _print(
            {
                "records_accepted": len(dataset.records),
                "frozen_records": len(split.frozen),
                "development_records": len(split.development),
                "manifest_sha256": split.manifest.manifest_sha256,
            }
        )
        return 0

    if args.command == "replay":
        cases = load_visible_cases(args.input)
        if args.index < 0 or args.index >= len(cases):
            raise SystemExit("index outside visible case file")
        if args.adapter == "openai":
            from .openai_adapter import OpenAIResponsesAdapter

            adapter = OpenAIResponsesAdapter.from_env(model=args.model)
        else:
            adapter = DeterministicFakeAdapter()
        result = Adaptive24QController(_question_bank(args.question_bank)).run(
            cases[args.index],
            adapter,
        )
        rendered = result.to_dict(include_reasoning=args.include_reasoning)
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(rendered, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
            _print(
                {
                    "status": result.status,
                    "run_id": result.run_id,
                    "turns": len(result.turns),
                    "answered_questions": len(result.state.answered_question_ids),
                    "output": str(args.output),
                }
            )
        else:
            _print(rendered)
        return 0 if result.status == "completed" else 1

    if args.command in {"tool-replay", "replay-tools"}:
        from .graph import GraphRuntime, GraphRuntimeError, open_sqlite_checkpointer
        from .graph.replay import replay_graph_identity, run_replay_assessment

        cases = load_visible_cases(args.input)
        if args.index < 0 or args.index >= len(cases):
            raise SystemExit("index outside visible case file")
        bank = _question_bank(args.question_bank)
        case = cases[args.index]
        run_id = derive_run_id(case.respondent_id, nonce="tools:")
        request = {
            "operation": "tool_replay",
            "run_id": run_id,
            "case": case.to_public_dict(include_text=True),
            "question_bank": bank.to_dict(),
            "adapter": args.adapter,
            "model": args.model,
            "initial_batch_size": args.initial_batch_size,
            "max_batch_size": args.max_batch_size,
            "max_model_turns": args.max_model_turns,
            "include_reasoning": args.include_reasoning,
        }
        identity = replay_graph_identity(request, run_id=run_id)
        args.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        sqlite_path = args.checkpoint_dir / "langgraph.sqlite"
        legacy_path = args.checkpoint_dir / f"{run_id}.checkpoint.json"
        with open_sqlite_checkpointer(sqlite_path) as saver:
            runtime = GraphRuntime(run_replay_assessment, checkpointer=saver)
            snapshot = runtime.graph.get_state(
                {"configurable": {"thread_id": run_id}}
            )
            existing = bool(snapshot and snapshot.values)
            if args.resume and not existing:
                if legacy_path.exists():
                    print("旧版 JSON checkpoint 已作废，不能恢复", file=sys.stderr)
                else:
                    print(f"找不到可恢复的 LangGraph 运行：{run_id}", file=sys.stderr)
                return 3
            if not args.resume and existing:
                print("LangGraph 运行已存在；请使用 --resume", file=sys.stderr)
                return 3
            try:
                graph_state = runtime.invoke(
                    request,
                    thread_id=run_id,
                    identity=identity,
                    resume=args.resume,
                )
            except GraphRuntimeError as exc:
                print(f"LangGraph replay 失败：{exc}", file=sys.stderr)
                return 4
        rendered = graph_state.get("result", {})
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(rendered, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
        _print(
            {
                "status": rendered.get("status"),
                "run_id": rendered.get("run_id", run_id),
                "phase": rendered.get("state", {}).get("phase"),
                "answered_questions": len(rendered.get("state", {}).get("answered_question_ids", [])),
                "tool_calls": len(rendered.get("state", {}).get("tool_call_log", [])),
                "checkpoints": len(rendered.get("state", {}).get("checkpoint_history", [])),
                "failure_code": rendered.get("failure_code"),
                "checkpoint": str(sqlite_path),
                **({"output": str(args.output)} if args.output is not None else {}),
            }
        )
        return 0 if rendered.get("status") == "completed" else 1

    if args.command == "openai-check":
        from .openai_adapter import OpenAIResponsesAdapter

        bank = _question_bank(args.question_bank)
        case = _demo_case()
        run_id = derive_run_id(case.respondent_id, nonce="openai-check")
        state = RunState.new(
            run_id=run_id,
            protocol_version=PROTOCOL_VERSION,
            model_version=args.model or "openai-env",
        )
        request = AdapterRequest(
            run_id=run_id,
            respondent_id=case.respondent_id,
            protocol_version=state.protocol_version,
            protocol_text=frozen_protocol(),
            question_bank=bank,
            available_questions=bank.questions,
            known_answers=(),
            candidate_ledger=tuple(state.candidate_ledger.values()),
            candidate_ranking=(),
            evidence_ledger=(),
            open_discriminations=(),
            last_answer=None,
            finalization=False,
        )
        try:
            adapter = OpenAIResponsesAdapter.from_env(model=args.model)
            response = adapter.step(request)
        except AdapterError as exc:
            raise SystemExit(str(exc)) from exc
        _print(
            {
                "status": "ok",
                "model": adapter.model_version,
                "selected_question_id": response.selected_question_id,
                "candidate_ranking_length": len(response.candidate_ranking),
            }
        )
        return 0

    raise AssertionError("unreachable command")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
