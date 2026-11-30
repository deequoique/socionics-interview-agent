"""Deterministic, privacy-preserving projections of scoring runs.

The JSON result/checkpoint remains the audit source of truth.  This renderer
does not recalculate scores or maintain another event stream; it only joins
the persisted batch/turn, tool-call, score-application, convergence and
provider-attempt records into a Markdown view that is easier to review and
diff.

There are two deliberately separate projections in this module:

* legacy scoring runs remain batch-oriented;
* the single-turn protocol is rendered one question/answer/decision at a
  time, using the durable ``turn_history`` and ``current_turn`` fields.

The latter is kept here rather than in the runtime so rendering cannot affect
checkpoint semantics.  Safe output contains IDs and spans, never answer text
or evaluator labels.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from .constants import SINGLE_TURN_TOOL_PROTOCOL_VERSION
from .loop import ToolLoopResult
from .schemas import RunState


# These labels belong to the human-readable projection only.  The values in
# RunState and the JSON audit artifact remain the stable English codes.
_EFFECT_LABELS = {
    "supports": "支持",
    "contradicts": "反对",
    "ambiguous": "模糊",
}
_BLOCKER_LABELS = {
    "leader_not_unique": "领先候选不唯一",
    "leader_excluded": "领先候选已排除",
    "leader_not_active": "领先候选不是活跃状态",
    "leader_score_below_threshold": "领先分数低于阈值",
    "margin_below_threshold": "领先差距低于阈值",
    "stable_batches_below_threshold": "稳定批次数不足",
    "ranking_top1_mismatch": "排序第一名与分数领先者不一致",
}
_STOP_REASON_LABELS = {
    "all_24_completed": "24题已全部完成",
    "insufficient_information": "信息不足",
    "score_threshold_reached": "已达到评分阈值",
    "data_error": "数据错误",
}
_BATCH_STATUS_LABELS = {
    "pending_answers": "等待回答",
    "pending_analysis": "等待分析",
    "analyzed": "已分析",
}
_TURN_STATUS_LABELS = {
    "awaiting_answer": "等待回答",
    "pending_decision": "等待判定",
    "decided": "已判定",
}
_PHASE_LABELS = {
    "selecting_seed": "初始选题",
    "awaiting_answers": "等待回答",
    "analyzing": "分析回答",
    "selecting_followup": "选择后续题",
    "finalizing": "最终输出",
    "completed": "已完成",
    "failed": "失败",
}


def _localized_code(value: Any, labels: Mapping[str, str], *, empty: str = "无") -> str:
    """Return a human label while retaining the machine code.

    Unknown values intentionally fall back to the raw value.  A trace should
    remain renderable when a newer runtime adds a code this version does not
    know yet; silently replacing it with a guessed translation would make the
    audit trail less useful.
    """

    if value is None:
        return empty
    code = str(value)
    label = labels.get(code)
    return f"{label}（{code}）" if label is not None else code


def format_effect(value: Any) -> str:
    """Format an evidence effect for the Chinese human-readable trace."""

    return _localized_code(value, _EFFECT_LABELS, empty="未提供（null）")


def format_blocker(value: Any) -> str:
    """Format a convergence blocker, preserving unknown codes verbatim."""

    return _localized_code(value, _BLOCKER_LABELS)


def format_stop_reason(value: Any) -> str:
    """Format a stop reason, preserving unknown codes verbatim."""

    return _localized_code(value, _STOP_REASON_LABELS, empty="进行中")


def _format_bool(value: Any) -> str:
    if value is True:
        return "是（true）"
    if value is False:
        return "否（false）"
    return "未提供（null）"


def _format_synthetic(value: Any) -> str:
    if value is True:
        return "合成数据（synthetic=true）"
    if value is False:
        return "真实数据（synthetic=false）"
    return "未提供（synthetic=null）"


def _format_batch_status(value: Any) -> str:
    return _localized_code(value, _BATCH_STATUS_LABELS, empty="未提供（null）")


def _format_turn_status(value: Any) -> str:
    return _localized_code(value, _TURN_STATUS_LABELS, empty="未提供（null）")


def _format_phase(value: Any) -> str:
    return _localized_code(value, _PHASE_LABELS, empty="未提供（null）")


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    return str(value)


def _ids(values: Sequence[Any]) -> str:
    return ", ".join(f"`{value}`" for value in values) if values else "—"


def _score(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _score_or_dash(value: Any) -> str:
    return "—" if value is None else _score(value)


def _batch_records(state: RunState) -> list[Any]:
    records = [batch.clone() for batch in state.batch_history]
    if state.current_batch is not None and state.current_batch.is_analyzed:
        records.append(state.current_batch.clone())
    return records


def _tool_records_for_batch(state: RunState, batch: Any) -> list[Any]:
    records: list[Any] = []
    for record in state.tool_call_log:
        result = record.result or {}
        if result.get("batch_id") == batch.batch_id:
            records.append(record)
            continue
        question_ids = result.get("question_ids", ())
        if record.tool_name == "ask_questions" and tuple(question_ids) == tuple(batch.question_ids):
            records.append(record)
            continue
        if record.tool_name == "record_observations":
            observations = record.arguments.get("observations", record.arguments.get("items", ()))
            observed_ids = {
                item.get("answer_id")
                for item in observations
                if isinstance(item, Mapping)
            }
            if observed_ids & set(batch.answer_ids):
                records.append(record)
    return records


def _observation_rows(state: RunState, batch: Any) -> list[str]:
    rows: list[str] = []
    seen: set[str] = set()
    for record in _tool_records_for_batch(state, batch):
        if record.tool_name != "record_observations":
            continue
        observations = record.arguments.get("observations", record.arguments.get("items", ()))
        if not isinstance(observations, Sequence) or isinstance(observations, (str, bytes)):
            continue
        for item in observations:
            if not isinstance(item, Mapping):
                continue
            answer_id = item.get("answer_id")
            if answer_id not in batch.answer_ids or answer_id in seen:
                continue
            seen.add(answer_id)
            evidence_ids = [
                evidence_id
                for evidence_id, evidence in state.evidence_ledger.items()
                if evidence.answer_id == answer_id
            ]
            scope = item.get("candidate_scope", item.get("candidates", ()))
            rows.append(
                f"- 回答 `{answer_id}`：作用 `{format_effect(item.get('effect', 'ambiguous'))}`，"
                f"候选范围 `{', '.join(str(value) for value in scope) or '—'}`，"
                f"证据 {_ids(sorted(evidence_ids))}，"
                f"工具调用 `{record.call_id}`"
            )
    for answer_id in batch.answer_ids:
        if answer_id not in seen:
            rows.append(f"- 回答 `{answer_id}`：缺少观察（工作流应拒绝该批次）")
    return rows


def _score_rows(state: RunState, batch: Any) -> list[str]:
    rows: list[str] = []
    applications = [
        application
        for application in state.score_application_history
        if application.get("batch_id") == batch.batch_id
    ]
    applications.sort(key=lambda item: (item.get("committed_sequence", 0), item.get("application_id", "")))
    for application in applications:
        rows.append(
            f"- 评分应用 `{application.get('application_id')}`："
            f"候选 `{application.get('candidate_type')}`，"
            f"变化 `{_score(application.get('score_delta'))}` "
            f"（`{_score(application.get('score_before'))}` → "
            f"`{_score(application.get('score_after'))}`）；"
            f"回答 {_ids(sorted(application.get('answer_ids', ())))}；"
            f"证据 {_ids(sorted(application.get('evidence_ids', ())))}；"
            f"原因：{application.get('reason', '—')}；"
            f"工具调用 `{application.get('tool_call_id')}`；"
            f"提交序号 `{application.get('committed_sequence')}`"
        )
    if not rows:
        rows.append("- 本批没有非零评分应用。")
    return rows


def _convergence_for_batch(state: RunState, batch_id: str) -> Mapping[str, Any] | None:
    return next(
        (snapshot for snapshot in state.convergence_history if snapshot.get("batch_id") == batch_id),
        None,
    )


def _is_single_turn_state(state: RunState) -> bool:
    """Return whether ``state`` belongs to the new one-question protocol."""

    return (
        state.protocol_version == SINGLE_TURN_TOOL_PROTOCOL_VERSION
        or state.current_turn is not None
        or bool(state.turn_history)
        or (state.runtime_policy_name or "").startswith("single_turn_")
    )


def _record_result(record: Any) -> Mapping[str, Any]:
    value = getattr(record, "result", None)
    return value if isinstance(value, Mapping) else {}


def _single_turn_tool_record(state: RunState, turn: Any) -> Any | None:
    """Find the durable decision record for ``turn`` without using final state."""

    decision_call_id = getattr(turn, "decision_call_id", None)
    if decision_call_id:
        for record in state.tool_call_log:
            if record.call_id == decision_call_id:
                return record
    # A rejected decision has no turn history entry.  For a durable decided
    # turn the call ID is always present; this fallback is useful for old
    # hand-built fixtures that only persisted the result's turn ID.
    turn_id = getattr(turn, "turn_id", None)
    for record in state.tool_call_log:
        result = _record_result(record)
        if result.get("turn_id") == turn_id:
            return record
    return None


def _single_turn_records(state: RunState) -> list[Any]:
    """Return historical turns followed by the not-yet-decided current turn."""

    records = [turn.clone() for turn in state.turn_history]
    if state.current_turn is not None:
        records.append(state.current_turn.clone())
    return records


def _single_turn_convergence(state: RunState, turn_id: str) -> Mapping[str, Any] | None:
    for snapshot in state.convergence_history:
        snapshot_id = getattr(snapshot, "batch_id", None)
        if snapshot_id is None and isinstance(snapshot, Mapping):
            snapshot_id = snapshot.get("batch_id", snapshot.get("turn_id"))
        if snapshot_id == turn_id:
            if hasattr(snapshot, "to_dict"):
                value = snapshot.to_dict()
            else:
                value = dict(snapshot)
            # The shared scoring value object retains the legacy batch enum in
            # checkpoints.  The single-turn trace is a versioned projection,
            # so expose turn vocabulary here without rewriting legacy state.
            blockers = value.get("blockers")
            if isinstance(blockers, Sequence) and not isinstance(blockers, (str, bytes)):
                value["blockers"] = [
                    "stable_turns_below_threshold"
                    if blocker == "stable_batches_below_threshold"
                    else blocker
                    for blocker in blockers
                ]
            return value
    return None


def _single_turn_evidence(state: RunState, turn: Any, *, include_reasoning: bool) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    evidence_ledger = state.evidence_ledger
    for evidence_id in getattr(turn, "evidence_ids", ()):
        evidence = evidence_ledger.get(evidence_id)
        if evidence is None:
            # Keep the durable reference visible even if a malformed external
            # fixture omitted its ledger item.  Do not guess its contents.
            rows.append({"evidence_id": evidence_id})
            continue
        value = evidence.to_dict(include_reasoning=include_reasoning)
        # ``EvidenceItem`` intentionally has no source quote.  It only stores
        # an integer span, which is safe to expose without copying the answer.
        rows.append(value)
    return rows


def _single_turn_score_applications(state: RunState, turn_id: str, *, include_reasoning: bool) -> list[dict[str, Any]]:
    applications = []
    for application in state.score_application_history:
        application_turn_id = getattr(application, "batch_id", None)
        if application_turn_id is None and isinstance(application, Mapping):
            application_turn_id = application.get("batch_id", application.get("turn_id"))
        if application_turn_id != turn_id:
            continue
        if hasattr(application, "to_dict"):
            value = application.to_dict(include_reasoning=include_reasoning)
        else:
            value = dict(application)
        applications.append(value)
    applications.sort(key=lambda item: (item.get("committed_sequence", 0), item.get("application_id", "")))
    return applications


def _single_turn_next_action(state: RunState, turn: Any) -> dict[str, Any]:
    """Project the action the workflow will really take next.

    ``next_question_id`` is a model proposal.  ThresholdStop deliberately
    retains that proposal in the historical turn for auditability, but the
    actual next action is finalization after the durable latch.
    """

    turn_id = getattr(turn, "turn_id", None)
    question_id = getattr(turn, "question_id", None)
    status = getattr(turn, "status", None)
    if status == "awaiting_answer":
        return {"action": "await_answer", "question_id": question_id}
    if status == "pending_decision":
        return {"action": "submit_turn_decision", "turn_id": turn_id}
    final_convergence_id = getattr(state, "final_convergence_turn_id", None)
    if final_convergence_id is None and state.first_convergence is not None:
        final_convergence_id = getattr(state.first_convergence, "batch_id", None)
        if final_convergence_id is None and isinstance(state.first_convergence, Mapping):
            final_convergence_id = state.first_convergence.get(
                "batch_id", state.first_convergence.get("turn_id")
            )
    # New checkpoints record the verifier-approved final convergence turn.
    # Legacy checkpoints fall back to their first score convergence because
    # they predate the layered gate.
    threshold_for_this_turn = state.threshold_stop_latched and turn_id == final_convergence_id
    if threshold_for_this_turn or (
        state.phase == "finalizing" and not getattr(turn, "next_question_id", None)
    ):
        return {
            "action": "finalize_assessment",
            "stop_reason": state.stop_reason or "score_threshold_reached"
            if threshold_for_this_turn
            else state.stop_reason,
        }
    next_question_id = getattr(turn, "next_question_id", None)
    if next_question_id is not None:
        return {"action": "ask_question", "question_id": next_question_id}
    return {"action": "finalize_assessment", "stop_reason": state.stop_reason}


def _single_turn_projection(
    result: ToolLoopResult | RunState,
    *,
    include_reasoning: bool = False,
) -> dict[str, Any]:
    """Build the safe machine projection for one-question runs.

    This projection is additive to ``ToolLoopResult.to_dict``.  Its IDs are
    derived only from durable turn/evidence/score/convergence records; no
    final candidate state is copied into an earlier turn.
    """

    state = result.state if isinstance(result, ToolLoopResult) else result
    status = result.status if isinstance(result, ToolLoopResult) else (
        "completed" if state.phase == "completed" else "running"
    )
    turns: list[dict[str, Any]] = []
    turn_records = _single_turn_records(state)
    for index, turn in enumerate(turn_records, start=1):
        decision_record = _single_turn_tool_record(state, turn)
        decision_result = _record_result(decision_record) if decision_record is not None else {}
        ranking = decision_result.get("candidate_order", decision_result.get("ranking", ()))
        if not isinstance(ranking, Sequence) or isinstance(ranking, (str, bytes)):
            ranking = []
        open_discriminations = decision_result.get("open_discriminations", ())
        if not isinstance(open_discriminations, Sequence) or isinstance(open_discriminations, (str, bytes)):
            open_discriminations = []
        convergence = _single_turn_convergence(state, turn.turn_id)
        evidence = _single_turn_evidence(
            state,
            turn,
            include_reasoning=include_reasoning,
        )
        score_applications = _single_turn_score_applications(
            state,
            turn.turn_id,
            include_reasoning=include_reasoning,
        )
        turn_value: dict[str, Any] = {
            "turn_index": index,
            "turn_id": turn.turn_id,
            "question_id": turn.question_id,
            "question": {"question_id": turn.question_id},
            # Answer IDs are opaque references only.  The answer body is
            # intentionally unavailable in this projection.
            "answer_id": turn.answer_id,
            "answer": None if turn.answer_id is None else {"answer_id": turn.answer_id},
            "status": turn.status,
            "created_sequence": turn.created_sequence,
            "decided_sequence": turn.decided_sequence,
            "decision_attempts": turn.decision_attempts,
            "decision_call_id": turn.decision_call_id,
            "observations": evidence,
            # Additive, compact aliases make the projection convenient for
            # audit consumers that separate observation and evidence terms or
            # call the score ledger simply ``score``.
            "evidence": evidence,
            "score_applications": score_applications,
            "score": score_applications,
            "candidate_ranking": list(ranking),
            "open_discriminations": list(open_discriminations),
            "convergence": convergence,
            "next_question": (
                None
                if turn.next_question_id is None
                else {"question_id": turn.next_question_id}
            ),
            "next_action": _single_turn_next_action(state, turn),
        }
        if include_reasoning and decision_result.get("ranking_rationale") is not None:
            turn_value["ranking_rationale"] = decision_result["ranking_rationale"]
        turns.append(turn_value)

    performance = _provider_performance_projection(state, turns)
    trace: dict[str, Any] = {
        "schema_version": "single-turn-trace.v1",
        "protocol_version": state.protocol_version,
        "run_id": state.run_id,
        "status": status,
        "phase": state.phase,
        "policy": state.runtime_policy_name,
        "policy_version": state.runtime_policy_version,
        "synthetic": state.synthetic,
        "question_budget": state.question_budget,
        "answered_turn_count": len(state.answered_question_ids),
        "turn_count": len(turns),
        "stop_reason": state.stop_reason,
        "threshold_stop_latched": state.threshold_stop_latched,
        "turns": turns,
        "current_turn": turns[-1] if state.current_turn is not None and turns else None,
        "provider_performance": performance,
        # Compact aliases are useful to CLI consumers that only need counts;
        # the nested section remains the canonical performance projection.
        "business_turn_count": performance["business_turn_count"],
        "model_turn_count": performance["model_turn_count"],
        "http_attempt_count": performance["http_attempt_count"],
        "retry_count": performance["retry_count"],
    }
    return trace


def _provider_performance_projection(state: RunState, turns: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Group safe provider telemetry into business turns/model turns/attempts.

    Runtime telemetry deliberately records HTTP attempts, not business
    semantics.  This projection adds the business-turn identity without
    pretending that a retry is another assessment turn.
    """

    telemetry = list(state.provider_telemetry)
    # A model turn may have several HTTP attempts.  Preserve first-seen order
    # while making each list stable when a caller supplies a mapping fixture.
    model_indexes: list[int] = []
    for item in telemetry:
        value = item.get("model_turn_index") if isinstance(item, Mapping) else None
        if isinstance(value, int) and value not in model_indexes:
            model_indexes.append(value)

    # Map analyzing requests to accepted turn IDs.  Rejected decision repairs
    # are kept with the same business turn; this is derived from the durable
    # decision call records and therefore does not require provider state.
    decision_records = [
        record
        for record in state.tool_call_log
        if record.tool_name == "submit_turn_decision"
    ]
    decision_turn_ids: list[str | None] = []
    for index, record in enumerate(decision_records):
        result = _record_result(record)
        turn_id = result.get("turn_id") if record.status == "committed" else None
        if not isinstance(turn_id, str):
            # A rejected repair has no result.  Look forward to the accepted
            # retry for the same pending turn; if none exists, retain the
            # latest accepted ID as a safe best effort for an incomplete run.
            for later in decision_records[index + 1 :]:
                later_result = _record_result(later)
                candidate = later_result.get("turn_id")
                if later.status == "committed" and isinstance(candidate, str):
                    turn_id = candidate
                    break
            if turn_id is None:
                for earlier in reversed(decision_records[:index]):
                    earlier_result = _record_result(earlier)
                    candidate = earlier_result.get("turn_id")
                    if earlier.status == "committed" and isinstance(candidate, str):
                        turn_id = candidate
                        break
        decision_turn_ids.append(turn_id)
    if not decision_turn_ids:
        decision_turn_ids = [
            str(turn.get("turn_id"))
            for turn in turns
            if turn.get("status") == "decided"
        ]
    analyzing_indexes = [
        index
        for index in model_indexes
        if any(
            isinstance(item, Mapping)
            and item.get("model_turn_index") == index
            and item.get("phase") == "analyzing"
            for item in telemetry
        )
    ]
    model_to_business: dict[int, tuple[int, str]] = {}
    for index, model_index in enumerate(analyzing_indexes):
        if decision_turn_ids:
            # A deterministic normal run has one model index per turn.  If a
            # repair exists, keep extra model turns attached to the latest
            # known turn until the next accepted decision appears.
            turn_id = decision_turn_ids[min(index, len(decision_turn_ids) - 1)]
            if turn_id is not None:
                turn_index = next(
                    (
                        turn_number
                        for turn_number, turn in enumerate(turns, start=1)
                        if turn.get("turn_id") == turn_id
                    ),
                    min(index + 1, len(turns)),
                )
                model_to_business[model_index] = (turn_index, turn_id)
        elif turns:
            turn_index = min(index, len(turns) - 1)
            model_to_business[model_index] = (turn_index + 1, str(turns[turn_index].get("turn_id")))

    def business_for_model(model_index: int, phase: Any) -> tuple[int, str]:
        if phase == "selecting_seed":
            return (0, "selection")
        if phase == "finalizing":
            return (len(turns) + 1, "finalization")
        return model_to_business.get(model_index, (len(turns) + 1, "unattributed"))

    attempts: list[dict[str, Any]] = []
    model_turns: list[dict[str, Any]] = []
    grouped: dict[int, list[Mapping[str, Any]]] = {}
    for item in telemetry:
        if not isinstance(item, Mapping):
            continue
        model_index = item.get("model_turn_index")
        if not isinstance(model_index, int):
            continue
        grouped.setdefault(model_index, []).append(item)
        business_index, business_id = business_for_model(model_index, item.get("phase"))
        attempt = dict(item)
        attempt["business_turn_index"] = business_index
        attempt["business_turn_id"] = business_id
        # ``http_attempt_index`` is the run-global, one-based request number.
        # Keep the model-local zero-based retry ordinal under a distinct name.
        attempt["http_attempt_index"] = item.get("http_attempt_index")
        attempt["retry_attempt_index"] = item.get("attempt_index", item.get("retry_count", 0))
        attempts.append(attempt)
    for model_index in model_indexes:
        entries = grouped.get(model_index, ())
        phase = entries[0].get("phase") if entries else None
        business_index, business_id = business_for_model(model_index, phase)
        model_turns.append(
            {
                "model_turn_index": model_index,
                "business_turn_index": business_index,
                "business_turn_id": business_id,
                "phase": phase,
                "http_attempt_count": len(entries),
            }
        )
    business_turns: list[dict[str, Any]] = []
    # A business/assessment turn is one answered question.  Seed selection and
    # finalization remain visible model phases, but are not additional turns.
    for business_index, business_id in [
        (index, str(turn.get("turn_id")))
        for index, turn in enumerate(turns, start=1)
    ]:
        associated = [item for item in model_turns if item["business_turn_index"] == business_index]
        business_turns.append(
            {
                "business_turn_index": business_index,
                "business_turn_id": business_id,
                "model_turn_indexes": [item["model_turn_index"] for item in associated],
                "http_attempt_count": sum(item["http_attempt_count"] for item in associated),
            }
        )
    return {
        "business_turns": business_turns,
        "model_turns": model_turns,
        "http_attempts": attempts,
        "business_turn_count": len(business_turns),
        "model_turn_count": len(model_turns),
        "http_attempt_count": len(attempts),
        "retry_count": sum(1 for item in attempts if item.get("retry_attempt_index", 0) > 0),
    }


def build_single_turn_trace(
    result: ToolLoopResult | RunState,
    *,
    include_reasoning: bool = False,
) -> dict[str, Any]:
    """Public alias for the safe JSON projection of a single-turn run."""

    state = result.state if isinstance(result, ToolLoopResult) else result
    if not _is_single_turn_state(state):
        raise ValueError("single-turn trace requires a single-turn RunState")
    return _single_turn_projection(result, include_reasoning=include_reasoning)


# ``project_single_turn_trace`` is intentionally an additive spelling for
# callers that use ``project_*`` terminology.  Keeping one implementation
# makes the JSON/Markdown projections impossible to diverge accidentally.
project_single_turn_trace = build_single_turn_trace
# JSON callers often look for a renderer rather than a projection builder;
# keep this spelling additive and point it at the same pure implementation.
render_single_turn_json = build_single_turn_trace


def _single_turn_label(value: Any) -> str:
    """Format a scalar in Markdown without interpolating answer content."""

    return f"`{value}`" if value is not None else "—"


def _single_turn_top4(state: RunState, result: ToolLoopResult | RunState) -> str:
    report = result.report if isinstance(result, ToolLoopResult) else None
    ranking = tuple(report.candidate_ranking) if report is not None else tuple(state.candidate_ranking)
    values: list[str] = []
    for candidate in ranking[:4]:
        current = state.candidate_ledger.get(candidate)
        score = current.score if current is not None else None
        values.append(f"`{candidate}` ({_score_or_dash(score)})")
    return ", ".join(values) if values else "暂无显式排序"


def _single_turn_convergence_lines(convergence: Mapping[str, Any] | None) -> list[str]:
    if convergence is None:
        return ["- 没有记录收敛快照。"]
    lines = [f"- 收敛事件：`{convergence.get('convergence_id', '—')}`"]
    tied_leaders = convergence.get("tied_leaders", ())
    if tied_leaders:
        lines.append(
            f"- 并列领先：{_ids(sorted(tied_leaders))}，分数 `"
            f"{_score(convergence.get('leader_score'))}`；并列分数 `"
            f"{_score(convergence.get('runner_up_score'))}`；领先差距 `0`"
        )
    else:
        lines.append(
            f"- 领先候选：{_single_turn_label(convergence.get('leader_type'))}，分数 `"
            f"{_score(convergence.get('leader_score'))}`；第二名分数 `"
            f"{_score_or_dash(convergence.get('runner_up_score'))}`；领先差距 `"
            f"{_score_or_dash(convergence.get('margin'))}`"
        )
    stable = convergence.get("stable_leader_turns", convergence.get("stable_leader_batches"))
    lines.append(f"- 稳定领先回合：`{_fmt(stable)}`")
    lines.append(f"- 排名是否对齐：`{_format_bool(convergence.get('ranking_aligned'))}`")
    lines.append(f"- 是否达到阈值：`{_format_bool(convergence.get('threshold_reached'))}`")
    blockers = convergence.get("blockers", ())
    # The persisted enum is retained for compatibility with the scoring
    # value object, but human single-turn traces use the correct vocabulary.
    blocker_labels = dict(_BLOCKER_LABELS)
    blocker_labels["stable_turns_below_threshold"] = "稳定回合数不足"
    lines.append(
        "- 阻塞原因："
        + (
            ", ".join(f"`{_localized_code(blocker, blocker_labels)}`" for blocker in blockers)
            if blockers
            else "无"
        )
    )
    return lines


def _single_turn_performance_markdown(performance: Mapping[str, Any]) -> list[str]:
    lines = [
        "## Provider 性能",
        "",
        f"- 业务回合：`{performance.get('business_turn_count', 0)}`",
        f"- 模型回合：`{performance.get('model_turn_count', 0)}`",
        f"- HTTP 尝试：`{performance.get('http_attempt_count', 0)}`",
        f"- HTTP 重试：`{performance.get('retry_count', 0)}`",
        "",
        "### 模型回合明细",
        "",
    ]
    model_turns = performance.get("model_turns", ())
    if not model_turns:
        lines.append("- 没有模型回合记录。")
    else:
        for item in model_turns:
            lines.append(
                f"- 归属 `{item.get('business_turn_id', '—')}`（回合/阶段序号 `"
                f"{item.get('business_turn_index', '—')}`）；模型回合 `"
                f"{item.get('model_turn_index', '—')}`；阶段 `"
                f"{_format_phase(item.get('phase'))}`；HTTP 尝试 `"
                f"{item.get('http_attempt_count', 0)}`"
            )
    lines.extend(["", "### HTTP 尝试明细", ""])
    attempts = performance.get("http_attempts", ())
    if not attempts:
        lines.append("- 没有 HTTP 尝试记录。")
    else:
        for item in attempts:
            status = item.get("provider_status", "—")
            latency = item.get("latency_ms", "—")
            tokens = item.get("total_tokens", "—")
            lines.append(
                f"- 归属 `{item.get('business_turn_id', '—')}`；模型回合 `"
                f"{item.get('model_turn_index', '—')}`；HTTP 尝试 `"
                f"{item.get('http_attempt_index', 0)}`；状态 `"
                f"{status}`；耗时 `{latency} ms`；总 token `{tokens}`；"
                f"工具动作 {_ids(item.get('returned_tool_names', ())) or '—'}"
            )
    return lines


def render_single_turn_markdown(
    result: ToolLoopResult | RunState,
    *,
    include_reasoning: bool = False,
) -> str:
    """Render a safe Chinese Markdown trace with one section per turn.

    The renderer uses durable per-turn records.  In particular, it obtains a
    historical ranking from the committed decision result rather than the
    final candidate ledger, so a later reversal cannot rewrite an earlier
    turn.  ``include_reasoning`` permits model-authored observation/reason
    text, but answer text and source quotes are never rendered here.
    """

    state = result.state if isinstance(result, ToolLoopResult) else result
    trace = build_single_turn_trace(result, include_reasoning=include_reasoning)
    report = result.report if isinstance(result, ToolLoopResult) else None
    first = state.first_convergence
    lines = [
        "# 单题评分运行摘要",
        "",
        f"- 运行：`{state.run_id}`",
        f"- 策略：`{state.runtime_policy_name or 'unknown_policy'}` / 版本 `{state.runtime_policy_version or '—'}`",
        f"- 协议：`{state.protocol_version}`",
        f"- 数据性质：{_format_synthetic(state.synthetic)}",
        f"- 已回答回合：`{len(state.answered_question_ids)}/{state.question_budget}`",
        f"- 已记录回合：`{len(trace['turns'])}`",
        f"- 模型回合：`{trace['provider_performance'].get('model_turn_count', 0)}`",
        f"- HTTP 尝试：`{trace['provider_performance'].get('http_attempt_count', 0)}`",
        f"- 停止原因：`{format_stop_reason(state.stop_reason)}`",
        "- 评分说明：分数表示未校准的相对支持强度，不是概率。",
        "",
        "## 最终结果",
        "",
        f"- 前四候选（Top-4）：{_single_turn_top4(state, result)}",
    ]
    if report is not None:
        lines.append(f"- 报告停止原因：`{format_stop_reason(report.stop_reason)}`")
    if first is None:
        lines.append("- 首次收敛：无")
    else:
        first_value = first.to_dict() if hasattr(first, "to_dict") else dict(first)
        lines.append(
            f"- 首次收敛：回合 `{first_value.get('batch_id', first_value.get('turn_id'))}`，"
            f"题目数 `{first_value.get('answered_question_count')}`，领先候选 `"
            f"{first_value.get('leader_type')}`"
        )
    leaders = [
        snapshot.get("leader_type") if isinstance(snapshot, Mapping) else snapshot.leader_type
        for snapshot in state.convergence_history
    ]
    leaders = [leader for leader in leaders if leader]
    reversals = sum(1 for before, after in zip(leaders, leaders[1:]) if before != after)
    lines.extend([f"- 领先候选反转次数：`{reversals}`", ""])

    turns = trace["turns"]
    if not turns:
        lines.extend(["## 回合记录", "", "- 尚无回合记录。", ""])
    for turn in turns:
        lines.extend(
            [
                f"## 第 {turn['turn_index']} 回合 · {turn['turn_id']}",
                "",
                f"- 问题：`{turn.get('question_id')}`",
                f"- 回答引用：{_single_turn_label(turn.get('answer_id'))}",
                f"- 状态：{_format_turn_status(turn.get('status'))}；"
                f"决策调用 `{turn.get('decision_call_id') or '—'}`；"
                f"纠错尝试 `{turn.get('decision_attempts', 0)}`",
                "",
                "### 观察与证据",
                "",
            ]
        )
        observations = turn.get("observations", ())
        if not observations:
            lines.append("- 本回合没有记录证据。")
        else:
            for observation in observations:
                evidence_id = observation.get("evidence_id", "—")
                effect = format_effect(observation.get("effect"))
                scope = ", ".join(str(value) for value in observation.get("candidate_scope", ())) or "—"
                span = observation.get("source_span")
                span_text = f"；原文位置 `{span}`" if span is not None else ""
                line = (
                    f"- 证据 `{evidence_id}`：作用 `{effect}`；候选范围 `{scope}`；"
                    f"强度 `{observation.get('strength', '—')}`{span_text}"
                )
                if include_reasoning and observation.get("observation") is not None:
                    line += f"；观察：{observation['observation']}"
                lines.append(line)
        lines.extend(["", "### 评分变化", ""])
        applications = turn.get("score_applications", ())
        if not applications:
            lines.append("- 本回合没有非零评分应用。")
        else:
            for application in applications:
                reason = f"；原因：{application['reason']}" if include_reasoning and application.get("reason") else ""
                lines.append(
                    f"- 评分应用 `{application.get('application_id')}`：候选 `"
                    f"{application.get('candidate_type')}`，变化 `"
                    f"{_score(application.get('score_delta'))}`（`"
                    f"{_score(application.get('score_before'))}` → `"
                    f"{_score(application.get('score_after'))}`）；回答 "
                    f"{_ids(sorted(application.get('answer_ids', ())))}；证据 "
                    f"{_ids(sorted(application.get('evidence_ids', ())))}；"
                    f"工具调用 `{application.get('tool_call_id')}`{reason}"
                )
        lines.extend(["", "### 当前排序", ""])
        ranking = turn.get("candidate_ranking", ())
        lines.append("- 排序：" + (", ".join(f"`{value}`" for value in ranking) if ranking else "暂无显式排序"))
        open_items = turn.get("open_discriminations", ())
        lines.append("- 待区分点：" + ("；".join(str(value) for value in open_items) if open_items else "无"))
        lines.extend(["", "### 收敛判断", "", *_single_turn_convergence_lines(turn.get("convergence")), "", "### 下一步", ""])
        next_action = turn.get("next_action", {})
        action = next_action.get("action") if isinstance(next_action, Mapping) else None
        if action == "ask_question":
            lines.append(f"- 下一题：`{next_action.get('question_id')}`")
        elif action == "await_answer":
            lines.append(f"- 等待回答：`{next_action.get('question_id')}`")
        elif action == "submit_turn_decision":
            lines.append(f"- 等待判定：回合 `{next_action.get('turn_id')}`")
        else:
            reason = next_action.get("stop_reason") if isinstance(next_action, Mapping) else None
            lines.append(f"- 下一动作：最终输出（{format_stop_reason(reason)}）")
        lines.append("")

    lines.extend(_single_turn_performance_markdown(trace["provider_performance"]))
    lines.extend(["", "## 隐私说明", "", "- 此摘要仅保留问题/回答/证据稳定 ID 和原文位置，不复制回答原文或隐藏标签。", ""])
    if include_reasoning:
        lines.extend(["- 已包含模型生成的观察和评分理由；这些内容仍不包含回答原文。", ""])
    return "\n".join(lines).rstrip() + "\n"


def render_scoring_markdown(
    result: ToolLoopResult | RunState,
    *,
    include_reasoning: bool = False,
) -> str:
    """Render a stable safe Markdown summary from one run result/state."""

    state = result.state if isinstance(result, ToolLoopResult) else result
    if _is_single_turn_state(state):
        return render_single_turn_markdown(result, include_reasoning=include_reasoning)
    report = result.report if isinstance(result, ToolLoopResult) else None
    policy = state.runtime_policy_name or "unknown_policy"
    protocol = state.protocol_version
    lines = [
        "# 评分运行摘要",
        "",
        f"- 运行：`{state.run_id}`",
        f"- 策略：`{policy}` / 版本 `{state.runtime_policy_version or '—'}`",
        f"- 协议：`{protocol}`",
        f"- 数据性质：{_format_synthetic(state.synthetic)}",
        f"- 已回答问题：`{len(state.answered_question_ids)}/{state.question_budget}`",
        f"- 已分析批次：`{len(state.batch_history) + (1 if state.current_batch and state.current_batch.is_analyzed else 0)}`",
        f"- 评分应用次数：`{len(state.score_application_history)}`",
        f"- 停止原因：`{format_stop_reason(state.stop_reason)}`",
        "- 评分说明：分数表示未校准的相对支持强度，不是概率。",
        "",
        "## 最终结果",
        "",
    ]
    if report is not None:
        ranking = tuple(report.candidate_ranking)
        lines.append(
            "- 前四候选（Top-4）："
            + ", ".join(
                f"`{candidate}` ({_score(state.candidate_ledger[candidate].score)})"
                for candidate in ranking[:4]
            )
        )
        lines.append(f"- 报告停止原因：`{format_stop_reason(report.stop_reason)}`")
    elif state.candidate_ranking:
        lines.append(
            "- 当前前四候选（Top-4）："
            + ", ".join(
                f"`{candidate}` ({_score(state.candidate_ledger[candidate].score)})"
                for candidate in state.candidate_ranking[:4]
            )
        )
    else:
        lines.append("- 前四候选（Top-4）：暂无显式排序")
    first = state.first_convergence
    if first is None:
        lines.append("- 首次收敛：无")
    else:
        lines.append(
            f"- 首次收敛：批次 `{first.get('batch_id')}`，"
            f"题目数 `{first.get('answered_question_count')}`，"
            f"领先候选 `{first.get('leader_type')}`"
        )
    leaders = [snapshot.get("leader_type") for snapshot in state.convergence_history]
    leaders = [leader for leader in leaders if leader]
    reversals = sum(1 for before, after in zip(leaders, leaders[1:]) if before != after)
    lines.append(f"- 领先候选反转次数：`{reversals}`")
    lines.append("")

    for index, batch in enumerate(_batch_records(state), start=1):
        snapshot = _convergence_for_batch(state, batch.batch_id)
        lines.extend(
            [
                f"## 第 {index} 批 · {batch.batch_id}",
                "",
                f"- 本批问题：{_ids(batch.question_ids)}",
                f"- 回答引用：{_ids(batch.answer_ids)}",
                f"- 分析状态：`{_format_batch_status(batch.status)}`；"
                f"创建序号 `{batch.created_sequence}`；分析序号 `{batch.analyzed_sequence}`",
                "",
                "### 观察",
                "",
                *_observation_rows(state, batch),
                "",
                "### 评分变化",
                "",
                *_score_rows(state, batch),
                "",
                "### 收敛判断",
                "",
            ]
        )
        if snapshot is None:
            lines.append("- 没有记录收敛快照。")
        else:
            lines.append(f"- 收敛事件：`{snapshot.get('convergence_id', snapshot.get('batch_id'))}`")
            tied_leaders = snapshot.get("tied_leaders", ())
            if tied_leaders:
                lines.append(
                    f"- 并列领先：{_ids(sorted(tied_leaders))}，分数 `"
                    f"{_score(snapshot.get('leader_score'))}`；"
                    f"并列分数 `{_score(snapshot.get('runner_up_score'))}`；领先差距 `0`"
                )
            else:
                lines.append(
                    f"- 领先候选：`{_fmt(snapshot.get('leader_type'))}`，分数 `"
                    f"{_score(snapshot.get('leader_score'))}`；"
                    f"第二名分数 `{_score_or_dash(snapshot.get('runner_up_score'))}`；"
                    f"领先差距 `{_score_or_dash(snapshot.get('margin'))}`"
                )
            lines.append(f"- 稳定领先批次：`{snapshot.get('stable_leader_batches')}`")
            lines.append(f"- 排名是否对齐：`{_format_bool(snapshot.get('ranking_aligned'))}`")
            lines.append(f"- 是否达到阈值：`{_format_bool(snapshot.get('threshold_reached'))}`")
            blockers = snapshot.get("blockers", ())
            lines.append(
                f"- 阻塞原因：{', '.join(f'`{format_blocker(blocker)}`' for blocker in blockers) if blockers else '无'}"
            )
        lines.extend(
            [
                "",
                "### 下一步",
                "",
                "- 继续下一批冻结问题。" if index < len(_batch_records(state)) else "- 完成显式排序，或报告信息不足。",
                "",
            ]
        )

    if state.agent_would_stop:
        lines.extend(
            [
                "## Agent 提议",
                "",
                f"- 已在题目数 `{state.first_would_stop_question_count}` 记录 `propose_stop`。",
                "- 该主观提议与工作流计算的阈值收敛分别记录。",
                "",
            ]
        )
    if include_reasoning:
        lines.extend(
            [
                "## 已授权本地详情",
                "",
                "- 此摘要不会复制回答原文；如需查看受控来源，请使用回答 ID。",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def write_run_artifacts(
    result: ToolLoopResult,
    json_path: str | Path,
    markdown_path: str | Path | None = None,
    *,
    include_reasoning: bool | None = None,
) -> tuple[Path, Path]:
    """Atomically write JSON and its deterministic Markdown projection."""

    import json
    import os
    import tempfile

    resolved_json = Path(json_path)
    resolved_markdown = (
        Path(markdown_path)
        if markdown_path is not None
        else resolved_json.with_name(resolved_json.stem + ".summary.md")
    )
    resolved_json.parent.mkdir(parents=True, exist_ok=True)
    resolved_markdown.parent.mkdir(parents=True, exist_ok=True)
    # Preserve the legacy API's detailed JSON default while making the new
    # single-turn artifact safe by default.  Callers can still explicitly opt
    # into model-authored reasoning for either protocol.
    if include_reasoning is None:
        include_reasoning = not _is_single_turn_state(result.state)
    json_value = result.to_dict(include_reasoning=include_reasoning)
    # Keep the established result/checkpoint shape intact and add a
    # deterministic, explicitly named single-turn projection.  Consumers
    # that only understand the legacy shape can ignore this additive field.
    if _is_single_turn_state(result.state):
        json_value["single_turn_trace"] = build_single_turn_trace(
            result,
            include_reasoning=include_reasoning,
        )
    json_payload = json.dumps(json_value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    markdown_payload = render_scoring_markdown(result, include_reasoning=include_reasoning)
    targets = ((resolved_json, json_payload), (resolved_markdown, markdown_payload))
    temporary_paths: list[Path] = []
    originals: dict[Path, bytes | None] = {
        destination: destination.read_bytes() if destination.exists() else None
        for destination, _payload in targets
    }

    def _write_temporary(destination: Path, payload: str) -> Path:
        fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", dir=str(destination.parent))
        temporary_path = Path(temporary)
        temporary_paths.append(temporary_path)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            # fdopen owns the descriptor after entering the context; if the
            # open/write path fails before that, close it explicitly.
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        return temporary_path

    def _restore(destination: Path, original: bytes | None) -> None:
        if original is None:
            # This target did not exist before this pair.  Only remove it when
            # it currently contains the just-written replacement.
            try:
                if destination.exists():
                    destination.unlink()
            except OSError:
                pass
            return
        rollback_fd, rollback_name = tempfile.mkstemp(
            prefix=f".{destination.name}.rollback.", dir=str(destination.parent)
        )
        os.close(rollback_fd)
        rollback = Path(rollback_name)
        try:
            with rollback.open("wb") as handle:
                handle.write(original)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.replace(str(rollback), str(destination))
            except OSError:
                # Fault-injection and unusual filesystems may also reject the
                # recovery replace.  Restore the exact old bytes as a final
                # best effort so the pair is not left with a new JSON file.
                with destination.open("wb") as handle:
                    handle.write(original)
                    handle.flush()
                    os.fsync(handle.fileno())
        finally:
            if rollback.exists():
                rollback.unlink()

    replaced: list[Path] = []
    try:
        for destination, payload in targets:
            _write_temporary(destination, payload)
        for (destination, _payload), temporary in zip(targets, temporary_paths):
            os.replace(str(temporary), str(destination))
            replaced.append(destination)
    except Exception:
        # If the second replacement fails, restore the first target before
        # exposing the error.  Thus callers never observe a new JSON paired
        # with an old Markdown (or vice versa).
        for destination in reversed(replaced):
            try:
                _restore(destination, originals[destination])
            except OSError:
                # Preserve the original exception; the best-effort rollback
                # still leaves the failed write visible to the caller.
                pass
        raise
    finally:
        for temporary in temporary_paths:
            try:
                if temporary.exists():
                    temporary.unlink()
            except OSError:
                pass
    return resolved_json, resolved_markdown


__all__ = [
    "build_single_turn_trace",
    "format_blocker",
    "format_effect",
    "format_stop_reason",
    "project_single_turn_trace",
    "render_scoring_markdown",
    "render_single_turn_json",
    "render_single_turn_markdown",
    "write_run_artifacts",
]
