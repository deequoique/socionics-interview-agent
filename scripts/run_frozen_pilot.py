#!/usr/bin/env python3
"""Run the frozen 20-case B0-versus-current-A1 Pilot.

The evaluator label is held only by ``pilot_evaluation``. Provider adapters
receive the visible ``AgentCase`` projection and never receive the label.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Mapping

from langgraph.checkpoint.memory import MemorySaver

from socionics_agent.adapters import AdapterError, BaselineResponse, DeterministicBaselineAdapter
from socionics_agent.baselines import BaselineResult
from socionics_agent.baselines import run_baseline
from socionics_agent.errors import DataValidationError, SchemaError
from socionics_agent.openai_adapter import OpenAIResponsesBaselineAdapter
from socionics_agent.graph import (
    GRAPH_ENGINE_ID,
    GRAPH_RESULT_SCHEMA_VERSION,
    GRAPH_SCHEMA_VERSION,
    GraphRuntime,
    GraphRuntimeError,
    open_sqlite_checkpointer,
)
from socionics_agent.graph.replay import replay_graph_identity, run_replay_assessment
from socionics_agent.pilot_evaluation import (
    EVALUATION_SCHEMA_VERSION,
    EXPECTED_QUESTION_BANK_DIGEST,
    EvaluationIdentity,
    PairedEvaluation,
    adapt_graph_result,
    a1_arm,
    b0_arm,
    failed_arm,
    load_evaluation_cohort,
    pair_id_for,
    validate_question_bank_digest,
    write_paired_evaluation_artifacts,
)
from socionics_agent.evaluation import (
    RunScore,
    aggregate_run_scores,
    aggregate_trajectory_metrics,
)
from socionics_agent.graph.langchain_adapter import (
    LangChainToolCallingAdapter,
    strict_tool_definitions,
)
from socionics_agent.langsmith_tracing import (
    LangSmithTraceManager,
    LangSmithTracingSettings,
    invoke_baseline_with_config,
    suppress_ambient_tracing,
)
from socionics_agent.policy import SingleTurnThresholdStopPolicy
from socionics_agent.schemas import Answer, AgentCase, QuestionBank, derive_answer_id
from socionics_agent.constants import QUESTION_IDS, SOCIONICS_TYPES


DEFAULT_VISIBLE = Path("data/normalized/agent-visible.core_24q.all.jsonl")
DEFAULT_LABELS = Path("data/normalized/evaluator-labels.core_24q.all.jsonl")
DEFAULT_FROZEN_VISIBLE = Path("data/normalized/agent-visible.core_24q.iee-smoke-excluded.frozen.jsonl")
DEFAULT_FROZEN_LABELS = Path("data/normalized/evaluator-labels.core_24q.iee-smoke-excluded.frozen.jsonl")
DEFAULT_MANIFEST = Path("data/normalized/freeze-manifest.core_24q.iee-smoke-excluded.json")
DEFAULT_METADATA = Path("data/normalized/freeze-metadata.core_24q.iee-smoke-excluded.json")
DEFAULT_QUESTION_BANK = Path("data/question-banks/core_24q.v1.json")


def _question_bank(path: Path) -> tuple[QuestionBank, str, dict[str, Any]]:
    """Read/hash the raw bank before constructing any provider adapter."""

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"invalid question bank: {path}") from exc
    digest = validate_question_bank_digest(raw)
    if not isinstance(raw, dict):  # validate_question_bank_digest already checks this
        raise SystemExit("question bank must be an object")
    return QuestionBank.from_dict(raw), digest, raw


def _progress(event: str, details: Mapping[str, Any]) -> None:
    if event != "tool_result":
        return
    print(
        json.dumps(
            {
                "event": event,
                "tool": details.get("tool_name"),
                "ok": details.get("ok"),
                "error_code": details.get("error_code"),
                "remaining_repairs": details.get("remaining_repairs"),
            },
            ensure_ascii=True,
            sort_keys=True,
        ),
        flush=True,
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--visible", type=Path, default=None)
    parser.add_argument("--labels", type=Path, default=None)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--metadata", type=Path, default=DEFAULT_METADATA)
    parser.add_argument("--question-bank", type=Path, default=DEFAULT_QUESTION_BANK)
    parser.add_argument(
        "--split",
        choices=("all", "development", "frozen"),
        default="all",
        help="evaluation cohort split (default: %(default)s)",
    )
    parser.add_argument("--adapter", choices=("openai", "fake"), default="openai")
    parser.add_argument("--scenario", default="steady_convergence")
    parser.add_argument("--model", default=None)
    parser.add_argument("--reasoning-effort", default=None)
    parser.add_argument("--max-availability-attempts", type=int, default=3)
    parser.add_argument(
        "--max-cases",
        type=int,
        default=None,
        help="stop after this many cases without publishing a partial aggregate",
    )
    parser.add_argument("--deadline-seconds", type=float, default=3600.0)
    parser.add_argument("--checkpoint-dir", type=Path, required=True)
    parser.add_argument("--output-prefix", type=Path, required=True)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="resume and validate an existing checkpoint/cache directory",
    )
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="run offline launch gates and exit before constructing a provider",
    )
    parser.add_argument(
        "--langsmith-enable",
        "--enable-langsmith",
        dest="langsmith_enable",
        action="store_true",
        help="opt in to privacy-preserving LangSmith tracing (OpenAI runs only)",
    )
    parser.add_argument(
        "--langsmith-project",
        dest="langsmith_project",
        default=None,
        help="LangSmith project name when tracing is enabled",
    )
    parser.add_argument(
        "--langsmith-experiment",
        dest="langsmith_experiment",
        default=None,
        help="optional experiment label stored in the allowlisted trace metadata",
    )
    parser.add_argument(
        "--langsmith-run-name",
        dest="langsmith_run_name",
        default=None,
        help="run-name prefix for traced runs (default: socionics-evaluation)",
    )
    parser.add_argument(
        "--langsmith-endpoint",
        dest="langsmith_endpoint",
        default=None,
        help="LangSmith API endpoint override (default: the public LangSmith API)",
    )
    parser.add_argument(
        "--langsmith-hide-io",
        dest="langsmith_hide_io",
        action="store_true",
        help="hide raw trace input/output entirely instead of the default redacted visibility",
    )
    parser.add_argument(
        "--request-delay",
        type=float,
        default=5.0,
        help="seconds to wait before each provider request (default: 5)",
    )
    parser.add_argument(
        "--case-delay",
        type=float,
        default=10.0,
        help="seconds to wait between respondent groups (default: 10)",
    )
    parser.add_argument(
        "--retry-delay",
        type=float,
        default=30.0,
        help="seconds to wait after a retryable arm failure (default: 30)",
    )
    return parser.parse_args()


def _resolve_projection_paths(args: argparse.Namespace) -> tuple[Path, Path]:
    if args.visible is not None and args.labels is not None:
        return args.visible, args.labels
    if args.visible is not None or args.labels is not None:
        raise SystemExit("--visible and --labels must be supplied together")
    if args.split == "frozen":
        return DEFAULT_FROZEN_VISIBLE, DEFAULT_FROZEN_LABELS
    return DEFAULT_VISIBLE, DEFAULT_LABELS


def _load_cli_cohort(args: argparse.Namespace) -> Any:
    """Load exactly one cohort selected by the command-line arguments.

    Keep every argument keyworded at this boundary.  The loader gained a
    keyword-only ``split`` selector during the whole-cohort cutover; spelling
    the call explicitly prevents a positional value from being supplied a
    second time by a future CLI refactor.
    """

    visible_path, labels_path = _resolve_projection_paths(args)
    return load_evaluation_cohort(
        visible_path=visible_path,
        labels_path=labels_path,
        manifest_path=args.manifest,
        metadata_path=args.metadata,
        split=args.split,
    )


def _trace_manager_for_args(args: argparse.Namespace) -> LangSmithTraceManager:
    """Resolve the evaluator's explicit, privacy-safe tracing opt-in.

    The runner owns this gate instead of inheriting LangChain's process-wide
    tracing environment.  Fake and preflight modes are always local-only.
    """

    # ``None`` lets the project-scoped SOCIONICS_LANGSMITH_ENABLED variable
    # opt in.  Passing ``False`` here would accidentally make the documented
    # environment-only mode impossible.  Fake and preflight modes remain a
    # hard local-only boundary even when the shell contains tracing settings.
    explicit_enabled = True if args.langsmith_enable else None
    settings = LangSmithTracingSettings.from_env(
        enabled=explicit_enabled if args.adapter == "openai" else False,
        project=args.langsmith_project,
        experiment=args.langsmith_experiment,
        run_name_prefix=getattr(args, "langsmith_run_name", None),
        api_url=getattr(args, "langsmith_endpoint", None),
        hide_io=getattr(args, "langsmith_hide_io", None),
        force_disabled=args.adapter == "fake" or args.preflight_only,
    )
    return LangSmithTraceManager(settings)


def _throttle_adapter(adapter: Any, delay: float) -> None:
    """Serialize provider calls with a small cooldown for the local proxy."""

    if delay <= 0 or not hasattr(adapter, "client"):
        return
    responses = adapter.client.responses
    original = responses.create

    def throttled_create(**kwargs: Any):
        time.sleep(delay)
        return original(**kwargs)

    responses.create = throttled_create


def _write_json_atomic(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, raw_path = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(raw_path)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _save_b0_cache(
    path: Path,
    result: BaselineResult,
    *,
    identity: EvaluationIdentity | None = None,
) -> None:
    payload: dict[str, Any] = {
        "schema_version": "b0-cache.v2",
        "result": result.to_dict(),
    }
    if identity is not None:
        payload["identity"] = identity.to_dict()
    _write_json_atomic(path, payload)


def _load_b0_cache(
    path: Path,
    *,
    identity: EvaluationIdentity | None = None,
    pair_id: str | None = None,
) -> BaselineResult | None:
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise SystemExit(f"invalid B0 cache: {path}")
    if value.get("schema_version") == "b0-cache.v2":
        if identity is not None and value.get("identity") != identity.to_dict():
            raise SystemExit(f"B0 cache identity mismatch: {path.name}")
        value = value.get("result")
    elif identity is not None:
        raise SystemExit(f"legacy B0 cache cannot be resumed: {path.name}")
    if not isinstance(value, Mapping):
        raise SystemExit(f"invalid B0 cache result: {path}")
    if pair_id is not None and value.get("run_id") != pair_id:
        raise SystemExit(f"B0 cache pair mismatch: {path.name}")
    return BaselineResult(
        run_id=str(value["run_id"]),
        baseline_id=str(value["baseline_id"]),
        model_version=str(value["model_version"]),
        response=BaselineResponse.from_dict(value["response"]),
        telemetry=dict(value.get("telemetry", {})),
    )


def _retryable_provider_code(code: str | None) -> bool:
    if code in {
        "provider_request_error",
        "provider_network_error",
        "provider_timeout",
        "provider_unavailable",
        "provider_config_error",
    }:
        return True
    if isinstance(code, str) and code.startswith("provider_http_"):
        try:
            status = int(code.rsplit("_", 1)[1])
        except ValueError:
            return False
        return status in {408, 409, 429} or status >= 500
    return False


def _compiled_graph_error_code(value: Any) -> str | None:
    """Read the authoritative terminal error from a compiled graph result.

    LangGraph's outer envelope owns ``error_code``.  The nested domain result
    may retain the last semantic/action failure (for example a rejected repair
    immediately before ``decision_repair_exhausted``), so it must not override
    the outer terminal code.  The nested ``failure_code``/``error_code`` is a
    compatibility fallback only when the envelope has no code.
    """

    if not isinstance(value, Mapping):
        return None
    if value.get("status") != "failed" and value.get("phase") != "failed":
        return None

    for key in ("error_code", "failure_code"):
        code = value.get(key)
        if isinstance(code, str) and code:
            return code

    nested = value.get("result")
    if isinstance(nested, Mapping):
        for key in ("failure_code", "error_code"):
            code = nested.get(key)
            if isinstance(code, str) and code:
                return code
    return None


def _is_identity_mismatch(code: Any) -> bool:
    """Return whether an error invalidates the run rather than one arm.

    A changed graph/dataset/checkpoint identity means the experiment no
    longer has the declared treatment.  Counting that as an A1 miss would
    silently mix incompatible runs, so callers must abort before producing a
    measured arm failure.
    """

    value = str(code or "").lower()
    return any(
        marker in value
        for marker in (
            "identity mismatch",
            "identity required",
            "identity differs",
            "identity run_id",
            "question-bank identity",
            "question bank identity",
            "provenance identity",
        )
    )


def _graph_request(
    frozen: Any,
    *,
    bank_payload: Mapping[str, Any],
    model: str | None,
    reasoning_effort: str | None,
    adapter: str,
    scenario: str,
) -> dict[str, Any]:
    """Build the one immutable replay request for a pair."""

    request: dict[str, Any] = {
        "operation": "tool_replay",
        "run_id": frozen.pair_id,
        "mode": "threshold-stop",
        "scenario": scenario,
        "adapter": adapter,
        "case": frozen.case.to_public_dict(include_text=True),
        "question_bank": dict(bank_payload),
        "max_model_turns": 128,
        # Availability retry belongs to this evaluator runner, not the graph
        # policy.  A graph attempt therefore has no hidden repair/retry loop.
        "max_retries": 0,
    }
    if model is not None:
        request["model"] = model
    if reasoning_effort is not None:
        request["reasoning_effort"] = reasoning_effort
    return request


def _evaluation_identity(
    cohort_identity: EvaluationIdentity,
    *,
    graph_identity: Any,
    model_version: str,
    reasoning_effort: str | None,
    retry_max_attempts: int,
) -> EvaluationIdentity:
    """Bind dataset and executable graph identity before the first case."""

    return replace(
        cohort_identity,
        model_version=model_version,
        reasoning_effort=reasoning_effort,
        graph_schema_version=GRAPH_SCHEMA_VERSION,
        graph_engine=GRAPH_ENGINE_ID,
        protocol_version=graph_identity.protocol_version,
        policy_name=graph_identity.policy_name,
        policy_version=graph_identity.policy_version,
        tool_schema_digest=graph_identity.tool_schema_digest,
        retry_max_attempts=retry_max_attempts,
        evaluator_schema_version=EVALUATION_SCHEMA_VERSION,
    )


def _load_identity(path: Path) -> EvaluationIdentity | None:
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, Mapping):
            raise ValueError("identity must be an object")
        return EvaluationIdentity.from_metadata(value)
    except (OSError, json.JSONDecodeError, ValueError, DataValidationError) as exc:
        raise SystemExit(f"invalid evaluation identity: {path}") from exc


def _save_pair_transition(
    path: Path,
    *,
    identity: EvaluationIdentity,
    frozen: Any,
    b0: Any | None,
    a1: Any | None,
    attempts: Mapping[str, Any],
    pair: PairedEvaluation | None = None,
) -> None:
    """Atomically retain each arm transition and terminal private pair."""

    payload: dict[str, Any] = {
        "schema_version": "evaluation-pair.v2",
        "identity": identity.to_dict(),
        "pair_id": frozen.pair_id,
        "respondent_id": frozen.case.respondent_id,
        "reference_type": frozen.reference_type,
        "partition": frozen.partition,
        "attempts": json.loads(json.dumps(dict(attempts), ensure_ascii=True)),
        "b0": None if b0 is None else b0.to_dict(include_reference=True),
        "a1": None if a1 is None else a1.to_dict(include_reference=True),
    }
    if pair is not None:
        payload["pair"] = pair.to_dict(include_reference=True)
    _write_json_atomic(path, payload)


def _load_terminal_pair(
    path: Path,
    *,
    identity: EvaluationIdentity,
    expected_pair_id: str | None = None,
    expected_respondent_id: str | None = None,
    expected_reference_type: str | None = None,
    expected_partition: str | None = None,
) -> PairedEvaluation | None:
    """Load one terminal pair only for the exact cohort slot being resumed.

    The filename is part of the resume identity.  Metadata and the optional
    terminal pair are checked independently so a transition file cannot be
    accepted merely because its JSON happens to contain a valid pair.
    """

    if path.suffix != ".json" or not path.stem:
        raise SystemExit(f"invalid pair filename: {path.name}")
    path_pair_id = path.stem
    if expected_pair_id is not None and path_pair_id != expected_pair_id:
        raise SystemExit(f"pair filename mismatch: {path.name}")
    resolved_pair_id = expected_pair_id or path_pair_id
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"invalid pair record: {path.name}") from exc
    if not isinstance(value, Mapping) or value.get("schema_version") != "evaluation-pair.v2":
        raise SystemExit(f"unsupported pair record: {path.name}")
    if value.get("identity") != identity.to_dict():
        raise SystemExit(f"pair identity mismatch: {path.name}")
    expected_fields = {
        "pair_id": resolved_pair_id,
        "respondent_id": expected_respondent_id,
        "reference_type": expected_reference_type,
        "partition": expected_partition,
    }
    for field, expected in expected_fields.items():
        if expected is not None and value.get(field) != expected:
            raise SystemExit(f"pair {field} mismatch: {path.name}")
    raw_pair = value.get("pair")
    if not isinstance(raw_pair, Mapping):
        # A process may have stopped after an arm transition.  Keep the record
        # for resume, but do not treat it as a terminal measured pair.
        return None
    raw_pair_fields = {
        "pair_id": resolved_pair_id,
        "respondent_id": expected_respondent_id,
        "reference_type": expected_reference_type,
        "partition": expected_partition,
    }
    for field, expected in raw_pair_fields.items():
        if expected is not None and raw_pair.get(field) != expected:
            raise SystemExit(f"terminal pair {field} mismatch: {path.name}")
    try:
        pair = PairedEvaluation.from_dict(
            raw_pair,
            reference_type=expected_reference_type,
            partition=expected_partition,
        )
    except DataValidationError as exc:
        raise SystemExit(f"invalid terminal pair record: {path.name}") from exc
    if pair.pair_id != resolved_pair_id:
        raise SystemExit(f"terminal pair filename mismatch: {path.name}")
    if expected_respondent_id is not None and pair.respondent_id != expected_respondent_id:
        raise SystemExit(f"terminal pair respondent mismatch: {path.name}")
    if expected_reference_type is not None and pair.reference_type != expected_reference_type:
        raise SystemExit(f"terminal pair reference mismatch: {path.name}")
    if expected_partition is not None and pair.partition != expected_partition:
        raise SystemExit(f"terminal pair partition mismatch: {path.name}")
    return pair


_REQUIRED_PREFLIGHT_GATES = (
    "cohort_membership",
    "question_bank_digest",
    "compiled_graph_provenance",
    "run_identity",
    "fake_adapter_scenarios",
    "metric_goldens",
    "audit_privacy_raw_sqlite",
    "pair_persistence_resume",
    "terminal_slots",
        "frozen_provider_schema_contract",
    "retry_deadline",
)

# This is the canonical schema sent to the LangChain model boundary.  Keep a
# digest here instead of deriving it at launch: a schema edit must make the
# preflight fail until the evaluation contract is deliberately re-frozen.
_FROZEN_SINGLE_TURN_TOOL_SCHEMA_DIGEST = (
    "226479ea0fb26a0e4eba9fd8c4ca9224b4d1e371778d1b5e419a5770c30c9b28"
)
_PREFLIGHT_SCENARIOS = {
    "steady_convergence": {
        "status": "completed",
        "answered_question_count": 3,
        "stop_reason": "score_threshold_reached",
    },
    "ambiguous_no_convergence": {
        "status": "completed",
        "answered_question_count": 24,
        "stop_reason": "insufficient_information",
        "uncertain": True,
    },
    "reversal_after_convergence": {
        "status": "completed",
        "answered_question_count": 24,
        "stop_reason": "all_24_completed",
        "threshold_stop_latched": False,
    },
    "quadra_conflict": {
        "status": "completed",
        "answered_question_count": 24,
        "stop_reason": "insufficient_information",
        "quadra_status": "conflict",
        "quadra_gate_eligible": False,
    },
    "decision_repair_exhaustion": {
        "status": "failed",
        "failure_code": "decision_repair_exhausted",
    },
    "persistence_failure": {
        "status": "failed",
        "failure_code": "checkpoint_error",
    },
}
_PREFLIGHT_PRIVATE_AUDIT_KEYS = frozenset(
    {
        "answer",
        "answer_text",
        "argument",
        "arguments",
        "argument_digest",
        "arguments_digest",
        "args",
        "raw_arguments",
        "response",
        "source_hash",
        "source_path",
        "source_quote",
        "text",
    }
)


def _preflight_case(respondent_id: str, bank: QuestionBank, *, sentinel: str | None = None) -> AgentCase:
    """Build a local-only case for preflight probes."""

    return AgentCase(
        respondent_id=respondent_id,
        questionnaire_version=bank.version,
        answers=tuple(
            Answer(
                answer_id=derive_answer_id(respondent_id, question_id),
                question_id=question_id,
                text=(
                    f"{sentinel}-{question_id}"
                    if sentinel is not None
                    else f"preflight answer {question_id}"
                ),
            )
            for question_id in QUESTION_IDS
        ),
    )


def _preflight_graph_request(case: AgentCase, bank_payload: Mapping[str, Any], scenario: str) -> tuple[str, dict[str, Any]]:
    pair_id = pair_id_for(case.respondent_id)
    return pair_id, {
        "operation": "tool_replay",
        "run_id": pair_id,
        "mode": "threshold-stop",
        "scenario": scenario,
        "adapter": "fake",
        "case": case.to_public_dict(include_text=True),
        "question_bank": dict(bank_payload),
        "max_model_turns": 128,
        "max_retries": 0,
    }


def _preflight_graph_scenarios(
    bank_payload: Mapping[str, Any],
    *,
    bank_digest: str,
) -> dict[str, Any]:
    bank = QuestionBank.from_dict(bank_payload)
    observations: dict[str, dict[str, Any]] = {}
    all_scenarios_ok = True
    all_provenance_ok = True
    for scenario, expected in _PREFLIGHT_SCENARIOS.items():
        case = _preflight_case(f"preflight_{scenario}", bank)
        pair_id, request = _preflight_graph_request(case, bank_payload, scenario)
        identity = replay_graph_identity(request, run_id=pair_id)
        raw = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver()).invoke(
            request,
            thread_id=pair_id,
            identity=identity,
        )
        arm = a1_arm(
            pair_id,
            raw,
            "IEE",
            expected_identity=identity,
            expected_question_bank_digest=bank_digest,
        )
        provenance = raw.get("graph_provenance", {})
        provenance_ok = (
            isinstance(provenance, Mapping)
            and provenance.get("engine") == GRAPH_ENGINE_ID
            and provenance.get("result_schema_version") == GRAPH_RESULT_SCHEMA_VERSION
            and provenance.get("graph_schema_version") == GRAPH_SCHEMA_VERSION
            and provenance.get("thread_id") == pair_id
            and provenance.get("run_id") == pair_id
            and raw.get("identity_digest") == identity.digest
        )
        observed: dict[str, Any] = {"status": arm.status}
        if arm.status == "failed":
            observed["failure_code"] = arm.failure_code
        else:
            trajectory = arm.trajectory
            observed.update(
                {
                    "answered_question_count": None if trajectory is None else trajectory.answered_question_count,
                    "stop_reason": None if trajectory is None else trajectory.stop_reason,
                    "uncertain": None if trajectory is None else trajectory.uncertain,
                    "threshold_stop_latched": None if trajectory is None else trajectory.threshold_stop_latched,
                    "quadra_status": None if trajectory is None else trajectory.quadra_status,
                    "quadra_gate_eligible": None if trajectory is None else trajectory.quadra_gate_eligible,
                    "ranking_valid": bool(
                        arm.final_answer_checks
                        and arm.final_answer_checks.get("ranking", {}).get("valid")
                    ),
                }
            )
        scenario_ok = all(observed.get(key) == value for key, value in expected.items())
        all_scenarios_ok = all_scenarios_ok and scenario_ok
        all_provenance_ok = all_provenance_ok and provenance_ok
        observed["scenario_ok"] = scenario_ok
        observed["provenance_ok"] = provenance_ok
        observations[scenario] = observed
    return {
        "passed": all_scenarios_ok and all_provenance_ok,
        "scenarios_ok": all_scenarios_ok,
        "provenance_ok": all_provenance_ok,
        "scenarios": observations,
    }


def _preflight_metric_goldens() -> dict[str, Any]:
    def fixture(run_id: str, reference: str, predicted: str) -> RunScore:
        ranking = (predicted,) + tuple(item for item in SOCIONICS_TYPES if item != predicted)
        return RunScore(
            run_id=run_id,
            reference_type=reference,
            top1_hit=predicted == reference,
            top3_hit=reference in ranking[:3],
            top4_hit=reference in ranking[:4],
            predicted_type=predicted,
        )

    report = aggregate_run_scores(
        (
            fixture("preflight-success", "IEE", "IEE"),
            fixture("preflight-partial", "EII", "EIE"),
            fixture("preflight-incorrect", "IEE", "LSE"),
        ),
        cohort_size=4,
    )
    expected = {
        "success": 1,
        "partial": 1,
        "incorrect": 1,
        "failed": 1,
    }
    passed = (
        all(report["outcomes"][name]["numerator"] == count for name, count in expected.items())
        and report["coverage"] == {"numerator": 3, "denominator": 4, "rate": 0.75}
        and report["conditional"]["top1"]["denominator"] == 3
        and report["failure_aware"]["top1_hit"]["denominator"] == 4
    )
    return {
        "passed": passed,
        "outcomes": {name: report["outcomes"][name]["numerator"] for name in expected},
        "coverage": report["coverage"],
        "conditional_top1_denominator": report["conditional"]["top1"]["denominator"],
        "failure_aware_top1_denominator": report["failure_aware"]["top1_hit"]["denominator"],
    }


def _audit_has_private_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(
            str(key).strip().lower() in _PREFLIGHT_PRIVATE_AUDIT_KEYS
            or _audit_has_private_key(child)
            for key, child in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_audit_has_private_key(child) for child in value)
    return False


def _preflight_audit_probe() -> dict[str, Any]:
    def opportunity(opportunity_id: str, stage: str, *, calls: list[dict[str, Any]], progressed: bool, error_code: str | None = None) -> dict[str, Any]:
        return {
            "opportunity_id": opportunity_id,
            "action_stage_id": stage,
            "phase": "analyzing",
            "allowed_tool_names": ["submit_turn_decision"],
            "emitted_count": len(calls),
            "tool_name": calls[0]["tool_name"] if calls else None,
            "selection_legal": len(calls) == 1,
            "arguments_valid": None,
            "outcome": "action_rejected" if error_code else "action_committed",
            "error_code": error_code,
            "state_progressed": progressed,
            "origin": "runtime_replay",
            "calls": calls,
        }

    def call(call_id: str, *, progressed: bool, outcome: str = "committed", error_code: str | None = None) -> dict[str, Any]:
        return {
            "call_id": call_id,
            "tool_name": "submit_turn_decision",
            "selection_legal": True,
            "arguments_valid": True,
            "outcome": outcome,
            "error_code": error_code,
            "state_progressed": progressed,
        }

    audit = [
        opportunity("valid", "stage-valid", calls=[call("call-valid", progressed=True)], progressed=True),
        opportunity(
            "multi",
            "stage-multi",
            calls=[
                call("call-primary", progressed=True),
                call("call-extra", progressed=False, outcome="rejected", error_code="single_turn_call_boundary"),
            ],
            progressed=True,
        ),
        opportunity("loop-1", "stage-loop", calls=[call("call-loop-1", progressed=False, outcome="rejected", error_code="invalid_tool_call")], progressed=False, error_code="invalid_tool_call"),
        opportunity("loop-2", "stage-loop", calls=[call("call-loop-2", progressed=False, outcome="rejected", error_code="invalid_tool_call")], progressed=False, error_code="invalid_tool_call"),
        opportunity("loop-3", "stage-loop", calls=[call("call-loop-3", progressed=False, outcome="rejected", error_code="invalid_tool_call")], progressed=False, error_code="invalid_tool_call"),
    ]
    report = aggregate_trajectory_metrics([audit], cohort_size=1)
    passed = (
        not _audit_has_private_key(audit)
        and report["status"] == "available"
        and report["selection"] == {"correct": 4, "eligible": 5, "accuracy": 0.8}
        and report["parameters"] == {"valid": 6, "eligible": 6, "accuracy": 1.0, "unknown_tools": 0}
        and report["redundancy"] == {"redundant": 1, "calls": 6, "rate": 1 / 6}
        and report["loops"] == {"cases": 1, "episodes": 1, "maximum_length": 3, "rate": 1.0}
    )
    return {
        "passed": passed,
        "private_keys_absent": not _audit_has_private_key(audit),
        "selection": report["selection"],
        "parameters": report["parameters"],
        "redundancy": report["redundancy"],
        "loops": report["loops"],
    }


def _preflight_sqlite_probe(bank_payload: Mapping[str, Any], *, bank_digest: str) -> dict[str, Any]:
    sentinel = "preflight_sqlite_answer_sentinel_v1"
    bank = QuestionBank.from_dict(bank_payload)
    case = _preflight_case("preflight_sqlite_privacy", bank, sentinel=sentinel)
    pair_id, request = _preflight_graph_request(case, bank_payload, "steady_convergence")
    identity = replay_graph_identity(request, run_id=pair_id)
    with tempfile.TemporaryDirectory(prefix="preflight-sqlite-") as directory:
        root = Path(directory)
        sqlite_path = root / "checkpoint.sqlite"
        with open_sqlite_checkpointer(sqlite_path) as saver:
            raw = GraphRuntime(run_replay_assessment, checkpointer=saver).invoke(
                request,
                thread_id=pair_id,
                identity=identity,
            )
        files = [path for path in root.rglob("*") if path.is_file()]
        file_bytes = b"".join(path.read_bytes() for path in files)
        serialized = json.dumps(raw, ensure_ascii=False, sort_keys=True).encode("utf-8")
        leaked = sentinel.encode("utf-8") in file_bytes or sentinel.encode("utf-8") in serialized
        passed = (
            bool(files)
            and not leaked
            and raw.get("status") == "completed"
            and raw.get("identity_digest") == identity.digest
            and identity.question_bank_digest in {bank_digest, "qb_" + bank_digest[:24]}
        )
        return {
            "passed": passed,
            "sqlite_files": len(files),
            "sentinel_found": leaked,
            "result_status": raw.get("status"),
        }


def _preflight_pair_probe(cohort: Any) -> dict[str, Any]:
    cases = tuple(getattr(cohort, "cases", ()))
    if len(cases) < 2:
        return {"passed": False, "reason": "at_least_two_cases_required"}
    with tempfile.TemporaryDirectory(prefix="preflight-pairs-") as directory:
        pair_dir = Path(directory)
        identity = cohort.identity
        first, second = cases[:2]
        b0 = failed_arm("B0", model_version="preflight", failure_code="provider_http_503")
        a1 = failed_arm("A1", model_version="preflight", failure_code="checkpoint_error")
        pair = PairedEvaluation(
            pair_id=first.pair_id,
            respondent_id=first.case.respondent_id,
            reference_type=first.reference_type,
            b0=b0,
            a1=a1,
            partition=first.partition,
        )
        _save_pair_transition(
            pair_dir / f"{first.pair_id}.json",
            identity=identity,
            frozen=first,
            b0=b0,
            a1=a1,
            attempts={"B0": [], "A1": []},
            pair=pair,
        )
        _save_pair_transition(
            pair_dir / f"{second.pair_id}.json",
            identity=identity,
            frozen=second,
            b0=b0,
            a1=None,
            attempts={"B0": [{"status": "completed"}], "A1": []},
        )
        expected_by_pair_id = {
            item.pair_id: item
            for item in (first, second)
        }
        loaded_by_pair_id = {}
        for path in sorted(pair_dir.glob("*.json")):
            expected = expected_by_pair_id.get(path.stem)
            if expected is None:
                raise SystemExit(f"unexpected pair slot: {path.name}")
            loaded_by_pair_id[path.stem] = _load_terminal_pair(
                path,
                identity=identity,
                expected_pair_id=expected.pair_id,
                expected_respondent_id=expected.case.respondent_id,
                expected_reference_type=expected.reference_type,
                expected_partition=expected.partition,
            )
        mismatch_rejected = False
        try:
            _load_terminal_pair(
                pair_dir / f"{first.pair_id}.json",
                identity=replace(identity, retry_max_attempts=identity.retry_max_attempts + 1),
                expected_pair_id=first.pair_id,
                expected_respondent_id=first.case.respondent_id,
                expected_reference_type=first.reference_type,
                expected_partition=first.partition,
            )
        except SystemExit:
            mismatch_rejected = True
        temporary_files = [path for path in pair_dir.iterdir() if path.name.startswith(".")]
        terminal_count = sum(value is not None for value in loaded_by_pair_id.values())
        first_loaded = loaded_by_pair_id.get(first.pair_id)
        passed = (
            terminal_count == 1
            and first_loaded is not None
            and first_loaded.pair_id == first.pair_id
            and mismatch_rejected
            and not temporary_files
        )
        return {
            "passed": passed,
            "terminal_count": terminal_count,
            "expected_terminal_count": 1,
            "transition_count": len(loaded_by_pair_id) - terminal_count,
            "identity_mismatch_rejected": mismatch_rejected,
            "temporary_files": len(temporary_files),
        }


def _preflight_terminal_slots(cohort: Any) -> dict[str, Any]:
    cases = tuple(getattr(cohort, "cases", ()))
    expected = {"all": 76, "development": 56, "frozen": 20}.get(getattr(cohort, "split", None))
    pair_ids = [getattr(item, "pair_id", None) for item in cases]
    shape_ok = all(
        isinstance(item.case, AgentCase)
        and len(item.case.answers) == len(QUESTION_IDS)
        and {answer.question_id for answer in item.case.answers} == set(QUESTION_IDS)
        and item.reference_type in SOCIONICS_TYPES
        for item in cases
    )
    passed = expected is not None and len(cases) == expected and len(pair_ids) == len(set(pair_ids)) and shape_ok
    return {
        "passed": passed,
        "observed_slots": len(cases),
        "expected_slots": expected,
        "unique_slots": len(pair_ids) == len(set(pair_ids)),
        "complete_24q_shape": shape_ok,
    }


def _preflight_identity_probe(cohort: Any, bank_payload: Mapping[str, Any], *, bank_digest: str) -> dict[str, Any]:
    identity = cohort.identity
    required = (
        "dataset_version",
        "manifest_sha256",
        "source_inventory_digest",
        "question_bank_digest",
        "normalizer_version",
        "grouping_policy_version",
        "freeze_policy_version",
    )
    cohort_ok = all(isinstance(getattr(identity, field, None), str) and bool(getattr(identity, field, None)) for field in required)
    first = tuple(getattr(cohort, "cases", ()))[:1]
    if not first:
        return {"passed": False, "cohort_identity_complete": cohort_ok, "graph_identity_complete": False}
    pair_id, request = _preflight_graph_request(_preflight_case("preflight_identity", QuestionBank.from_dict(bank_payload)), bank_payload, "steady_convergence")
    graph_identity = replay_graph_identity(request, run_id=pair_id)
    graph_ok = (
        graph_identity.run_id == pair_id
        and graph_identity.respondent_id == "preflight_identity"
        and graph_identity.question_bank_digest in {bank_digest, "qb_" + bank_digest[:24]}
        and bool(graph_identity.policy_name)
        and bool(graph_identity.policy_version)
        and bool(graph_identity.tool_schema_digest)
    )
    passed = cohort_ok and identity.question_bank_digest == bank_digest and identity.split == cohort.split and graph_ok
    return {
        "passed": passed,
        "cohort_identity_complete": cohort_ok,
        "cohort_split_matches": identity.split == cohort.split,
        "question_bank_bound": identity.question_bank_digest == bank_digest,
        "graph_identity_complete": graph_ok,
    }


def _preflight_schema_probe() -> dict[str, Any]:
    expected = strict_tool_definitions(SingleTurnThresholdStopPolicy().tool_definitions())
    digest = hashlib.sha256(
        json.dumps(expected, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    class _SchemaCapture:
        def __init__(self) -> None:
            self.tools: tuple[Mapping[str, Any], ...] = ()

        def bind_tools(self, tools: list[Mapping[str, Any]], **_kwargs: Any) -> "_SchemaCapture":
            self.tools = tuple(dict(tool) for tool in tools)
            return self

        def invoke(self, _messages: Any) -> Any:
            return None

    capture = _SchemaCapture()
    adapter = LangChainToolCallingAdapter(capture, model_version="preflight")
    adapter._bind(expected)
    exposed = capture.tools
    passed = digest == _FROZEN_SINGLE_TURN_TOOL_SCHEMA_DIGEST and exposed == expected
    return {
        "passed": passed,
        "schema_digest": digest,
        "frozen_digest": _FROZEN_SINGLE_TURN_TOOL_SCHEMA_DIGEST,
        "tool_count": len(exposed),
        "tool_names": [str(item.get("name")) for item in exposed],
        "exposed_matches_frozen": exposed == expected,
    }


def _preflight_gate(name: str, operation: Any) -> dict[str, Any]:
    try:
        result = operation()
        if not isinstance(result, Mapping):
            raise TypeError("preflight probe did not return an object")
        passed = result.get("passed") is True
        detail = {str(key): value for key, value in result.items() if key != "passed"}
        return {"name": name, "status": "PASS" if passed else "FAIL", "implemented": True, "detail": detail}
    except Exception as exc:
        return {
            "name": name,
            "status": "FAIL",
            "implemented": True,
            "detail": {
                "error_type": type(exc).__name__,
                "error_code": getattr(exc, "code", None),
            },
        }


def _preflight_report(
    cohort: Any,
    *,
    bank_digest: str,
    bank_payload: Mapping[str, Any],
    retry_max_attempts: int,
    deadline_seconds: float,
) -> dict[str, Any]:
    """Return machine-readable launch gates before provider construction.

    Every gate is evaluated before provider construction.  Probe failures are
    kept as structured ``FAIL`` entries so a broken preflight can never be
    mistaken for an evaluator miss or an implicit pass.  The runner only
    constructs adapters after this report is all-PASS.
    """

    pair_ids = [item.pair_id for item in cohort.cases]
    expected_size = {"all": 76, "development": 56, "frozen": 20}.get(cohort.split)
    membership_ok = (
        expected_size is not None
        and len(cohort.cases) == expected_size
        and len(pair_ids) == len(set(pair_ids))
        and (cohort.split != "all" or len(cohort.excluded_respondent_ids) == 1)
    )
    retry_ok = retry_max_attempts >= 1 and deadline_seconds > 0

    # The graph scenario probe covers both scenario behavior and the
    # provenance stamp.  Execute it once and project its two independent
    # checks into their respective gates.
    graph_probe_cache: dict[str, Mapping[str, Any]] = {}

    def _graph_probe() -> Mapping[str, Any]:
        cached = graph_probe_cache.get("result")
        if cached is None:
            result = _preflight_graph_scenarios(bank_payload, bank_digest=bank_digest)
            if not isinstance(result, Mapping):
                raise TypeError("graph preflight probe did not return an object")
            graph_probe_cache["result"] = result
            cached = result
        return cached

    def _graph_gate(field: str) -> dict[str, Any]:
        result = _graph_probe()
        return {
            "passed": result.get(field) is True,
            "probe": dict(result),
        }

    def _audit_and_sqlite_probe() -> dict[str, Any]:
        audit = _preflight_audit_probe()
        sqlite = _preflight_sqlite_probe(bank_payload, bank_digest=bank_digest)
        if not isinstance(audit, Mapping) or not isinstance(sqlite, Mapping):
            raise TypeError("privacy preflight probe did not return objects")
        return {
            "passed": audit.get("passed") is True and sqlite.get("passed") is True,
            "audit": dict(audit),
            "sqlite": dict(sqlite),
        }

    gate_operations: dict[str, Any] = {
        "cohort_membership": lambda: {
            "passed": membership_ok,
            "split": cohort.split,
            "observed_cases": len(cohort.cases),
            "expected_cases": expected_size,
            "unique_pair_ids": len(pair_ids) == len(set(pair_ids)),
            "excluded_count": len(cohort.excluded_respondent_ids),
        },
        "question_bank_digest": lambda: {
            "passed": bank_digest == cohort.identity.question_bank_digest,
            "observed": bank_digest,
            "expected": cohort.identity.question_bank_digest,
        },
        "compiled_graph_provenance": lambda: _graph_gate("provenance_ok"),
        "run_identity": lambda: _preflight_identity_probe(
            cohort,
            bank_payload,
            bank_digest=bank_digest,
        ),
        "fake_adapter_scenarios": lambda: _graph_gate("scenarios_ok"),
        "metric_goldens": _preflight_metric_goldens,
        "audit_privacy_raw_sqlite": _audit_and_sqlite_probe,
        "pair_persistence_resume": lambda: _preflight_pair_probe(cohort),
        "terminal_slots": lambda: _preflight_terminal_slots(cohort),
        "frozen_provider_schema_contract": _preflight_schema_probe,
        "retry_deadline": lambda: {
            "passed": retry_ok,
            "max_availability_attempts": retry_max_attempts,
            "deadline_seconds": deadline_seconds,
        },
    }
    gates = [
        _preflight_gate(name, gate_operations[name])
        for name in _REQUIRED_PREFLIGHT_GATES
    ]
    return {
        "schema_version": "whole-agent-preflight.v1",
        "machine_readable": True,
        "status": "PASS" if all(item["status"] == "PASS" for item in gates) else "FAIL",
        "can_start_provider": all(item["status"] == "PASS" for item in gates),
        "gates": gates,
    }


def _preflight(
    cohort: Any,
    *,
    bank_digest: str,
    bank_payload: Mapping[str, Any],
    retry_max_attempts: int,
    deadline_seconds: float,
) -> dict[str, Any]:
    """Fail closed with a machine-readable report before model execution."""

    report = _preflight_report(
        cohort,
        bank_digest=bank_digest,
        bank_payload=bank_payload,
        retry_max_attempts=retry_max_attempts,
        deadline_seconds=deadline_seconds,
    )
    if report["status"] != "PASS":
        raise SystemExit(json.dumps({"event": "preflight_failed", **report}, sort_keys=True))
    return report


def _main_impl() -> int:
    args = _parse_args()
    if args.request_delay < 0 or args.case_delay < 0 or args.retry_delay < 0:
        raise SystemExit("delays must be non-negative")
    if args.max_cases is not None and args.max_cases <= 0:
        raise SystemExit("max-cases must be positive")
    output_paths = (
        args.output_prefix.with_suffix(".private.json"),
        args.output_prefix.with_suffix(".safe.json"),
        args.output_prefix.with_suffix(".safe.md"),
    )
    existing = [str(path) for path in output_paths if path.exists()]
    if existing:
        raise SystemExit(f"refusing to overwrite existing artifacts: {', '.join(existing)}")
    if args.checkpoint_dir.exists() and any(args.checkpoint_dir.iterdir()) and not args.resume:
        raise SystemExit("checkpoint directory must be new or empty")

    cohort = _load_cli_cohort(args)
    # Validate the raw bank and exact cohort before constructing either
    # provider adapter.  This is the no-network preflight boundary.
    bank, bank_digest, bank_payload = _question_bank(args.question_bank)
    preflight = _preflight(
        cohort,
        bank_digest=bank_digest,
        bank_payload=bank_payload,
        retry_max_attempts=args.max_availability_attempts,
        deadline_seconds=args.deadline_seconds,
    )
    print(json.dumps({
        "event": "preflight_passed",
        "status": preflight["status"],
        "split": cohort.split,
        "cases": len(cohort.cases),
        "excluded": list(cohort.excluded_respondent_ids),
        "question_bank_digest": bank_digest,
    }, ensure_ascii=True, sort_keys=True), flush=True)

    if args.preflight_only:
        print(
            json.dumps(
                {
                    "event": "preflight_only",
                    "status": preflight["status"],
                    "split": cohort.split,
                    "cases": len(cohort.cases),
                },
                ensure_ascii=True,
                sort_keys=True,
            ),
            flush=True,
        )
        return 0

    if args.adapter == "fake":
        b0_adapter = DeterministicBaselineAdapter()
    else:
        b0_adapter = OpenAIResponsesBaselineAdapter.from_env(
            model=args.model,
            reasoning_effort=args.reasoning_effort,
        )
    model_version = str(getattr(b0_adapter, "model_version", type(b0_adapter).__name__))
    reasoning_effort = getattr(b0_adapter, "reasoning_effort", args.reasoning_effort)
    if args.request_delay:
        _throttle_adapter(b0_adapter, args.request_delay)

    # Tracing is deliberately constructed only after the offline preflight and
    # only for an explicitly opted-in real-provider run.  In particular, a
    # fake or preflight invocation cannot create a LangSmith client even when
    # ambient LangChain tracing variables are present in the shell.
    trace_manager = _trace_manager_for_args(args)

    first = cohort.cases[0]
    identity_probe_request = _graph_request(
        first,
        bank_payload=bank_payload,
        model=model_version if args.adapter == "openai" else None,
        reasoning_effort=reasoning_effort if args.adapter == "openai" else None,
        adapter=args.adapter,
        scenario=args.scenario,
    )
    graph_identity_probe = replay_graph_identity(identity_probe_request, run_id=first.pair_id)
    evaluation_identity = _evaluation_identity(
        cohort.identity,
        graph_identity=graph_identity_probe,
        model_version=model_version,
        reasoning_effort=reasoning_effort,
        retry_max_attempts=args.max_availability_attempts,
    )
    identity_path = args.checkpoint_dir / "evaluation-identity.json"
    previous_identity = _load_identity(identity_path)
    if previous_identity is not None and previous_identity != evaluation_identity:
        raise SystemExit("evaluation identity mismatch; refusing to resume")
    if previous_identity is None:
        _write_json_atomic(identity_path, evaluation_identity.to_dict())

    pairs: list[PairedEvaluation] = []
    total = len(cohort.cases)
    pair_dir = args.checkpoint_dir / "pairs"
    pair_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = args.checkpoint_dir / "langgraph.sqlite"
    with open_sqlite_checkpointer(sqlite_path) as saver:
        runtime = GraphRuntime(run_replay_assessment, checkpointer=saver)
        print(json.dumps({
            "event": "pilot_started",
            "cases": total,
            "split": cohort.split,
            "manifest_sha256": cohort.identity.manifest_sha256,
            "model": model_version,
            "reasoning_effort": reasoning_effort,
            "langsmith_enabled": trace_manager.enabled,
            "langsmith_project": trace_manager.settings.project if trace_manager.enabled else None,
            "langsmith_experiment": trace_manager.settings.experiment if trace_manager.enabled else None,
        }, ensure_ascii=True, sort_keys=True), flush=True)
        started_run = time.monotonic()
        for index, frozen in enumerate(cohort.cases, 1):
            if time.monotonic() - started_run > args.deadline_seconds:
                raise SystemExit("evaluation deadline exceeded")
            print(json.dumps({"event": "case_started", "index": index, "total": total}), flush=True)
            pair_id = frozen.pair_id
            pair_path = pair_dir / f"{pair_id}.json"
            terminal = (
                _load_terminal_pair(
                    pair_path,
                    identity=evaluation_identity,
                    expected_pair_id=pair_id,
                    expected_respondent_id=frozen.case.respondent_id,
                    expected_reference_type=frozen.reference_type,
                    expected_partition=frozen.partition,
                )
                if args.resume
                else None
            )
            if terminal is not None:
                pairs.append(terminal)
                print(json.dumps({"event": "case_resumed", "index": index, "pair_id": pair_id}, sort_keys=True), flush=True)
                continue

            b0_cache = args.checkpoint_dir / "b0" / f"{pair_id}.json"
            baseline_result = _load_b0_cache(
                b0_cache,
                identity=evaluation_identity,
                pair_id=pair_id,
            ) if args.resume else None
            b0_attempt = 0
            b0_failures: list[dict[str, Any]] = []
            cumulative_b0_latency_ms = 0.0
            while baseline_result is None and b0_attempt < args.max_availability_attempts:
                b0_attempt += 1
                started = time.perf_counter()
                try:
                    trace_config = trace_manager.config(
                        arm="B0",
                        pair_id=pair_id,
                        split=cohort.split,
                        model_identity=model_version,
                        attempt=b0_attempt,
                    )
                    # B0 is deliberately traced as a normal Runnable so the
                    # LangSmith UI shows the same complete questionnaire
                    # request and model response that the baseline adapter
                    # receives.  Labels/source metadata stay at the
                    # evaluator boundary and are not part of this payload.
                    trace_config["trace_input"] = {
                        "run_id": pair_id,
                        "baseline_id": "B0",
                        "question_bank": bank_payload,
                        "case": frozen.case.to_public_dict(include_text=True),
                    }
                    with trace_manager.context(trace_config):
                        candidate = invoke_baseline_with_config(
                            lambda: run_baseline(
                                frozen.case,
                                b0_adapter,
                                bank,
                                baseline_id="B0",
                                include_protocol=False,
                                run_id=pair_id,
                            ),
                            trace_config,
                        )
                except AdapterError as exc:
                    cumulative_b0_latency_ms += (time.perf_counter() - started) * 1000
                    code = getattr(exc, "code", None) or "provider_request_error"
                    b0_failures.append({"attempt": b0_attempt, "failure_code": code})
                    if not _retryable_provider_code(code) or b0_attempt >= args.max_availability_attempts:
                        break
                    if args.retry_delay:
                        time.sleep(args.retry_delay)
                    continue
                except SchemaError:
                    b0_failures.append({"attempt": b0_attempt, "failure_code": "invalid_agent_response"})
                    break
                cumulative_b0_latency_ms += (time.perf_counter() - started) * 1000
                baseline_result = replace(
                    candidate,
                    telemetry={
                        **dict(candidate.telemetry),
                        "http_attempts": b0_attempt,
                        "latency_ms": round(cumulative_b0_latency_ms, 3),
                    },
                )
                _save_b0_cache(b0_cache, baseline_result, identity=evaluation_identity)
                print(json.dumps({"event": "arm_completed", "index": index, "arm": "B0", "attempts": b0_attempt}), flush=True)
            if baseline_result is None:
                left = failed_arm(
                    "B0",
                    model_version=model_version,
                    failure_code=(b0_failures[-1]["failure_code"] if b0_failures else "provider_request_error"),
                )
            else:
                left = b0_arm(pair_id, baseline_result, frozen.reference_type)
            _save_pair_transition(
                pair_path,
                identity=evaluation_identity,
                frozen=frozen,
                b0=left,
                a1=None,
                attempts={"B0": b0_failures + ([{"attempt": b0_attempt, "status": "completed"}] if baseline_result is not None else [])},
            )

            graph_request = _graph_request(
                frozen,
                bank_payload=bank_payload,
                model=model_version if args.adapter == "openai" else None,
                reasoning_effort=reasoning_effort if args.adapter == "openai" else None,
                adapter=args.adapter,
                scenario=args.scenario,
            )
            graph_identity = replay_graph_identity(graph_request, run_id=pair_id)
            a1_attempt = 0
            a1_failures: list[dict[str, Any]] = []
            raw_result: Mapping[str, Any] | None = None
            while a1_attempt < args.max_availability_attempts:
                a1_attempt += 1
                try:
                    trace_config = trace_manager.config(
                        arm="A1",
                        pair_id=pair_id,
                        split=cohort.split,
                        model_identity=graph_identity.model_version,
                        attempt=a1_attempt,
                    )
                    with trace_manager.context(trace_config):
                        has_thread = bool(runtime.graph.get_state({"configurable": {"thread_id": pair_id}}).values)
                        raw_result = runtime.invoke(
                            # Re-submit the full replay source on every attempt.
                            # The checkpoint only retains an opaque case token;
                            # that process-local capability is intentionally not
                            # recoverable after a terminal failure or restart.
                            # Supplying the source here lets the runtime mint a
                            # fresh token while preserving the pair identity.
                            graph_request,
                            thread_id=pair_id,
                            identity=graph_identity,
                            resume=has_thread,
                            config=trace_config,
                        )
                        while raw_result.get("status") == "paused":
                            domain = raw_result.get("result", {}).get("state", {})
                            pending = domain.get("pending_question_ids", []) if isinstance(domain, Mapping) else []
                            if not pending:
                                break
                            raw_result = runtime.resume(
                                frozen.case.answer_for(str(pending[0])).text,
                                thread_id=pair_id,
                                identity=graph_identity,
                                config=trace_config,
                            )
                    code = _compiled_graph_error_code(raw_result)
                    if raw_result.get("status") == "failed" and _retryable_provider_code(code) and a1_attempt < args.max_availability_attempts:
                        a1_failures.append({"attempt": a1_attempt, "failure_code": code})
                        if args.retry_delay:
                            time.sleep(args.retry_delay)
                        continue
                    break
                except GraphRuntimeError as exc:
                    code = getattr(exc, "code", None) or str(exc) or "graph_invocation_failed"
                    if _is_identity_mismatch(code):
                        raise SystemExit(
                            f"evaluation identity mismatch during A1 attempt: {code}"
                        ) from exc
                    a1_failures.append({"attempt": a1_attempt, "failure_code": code})
                    if not _retryable_provider_code(code) or a1_attempt >= args.max_availability_attempts:
                        raw_result = None
                        break
                    if args.retry_delay:
                        time.sleep(args.retry_delay)
                except Exception as exc:
                    code = getattr(exc, "code", None) or str(exc) or "graph_invocation_failed"
                    if _is_identity_mismatch(code):
                        raise SystemExit(
                            f"evaluation identity mismatch during A1 attempt: {code}"
                        ) from exc
                    a1_failures.append({"attempt": a1_attempt, "failure_code": code})
                    if not _retryable_provider_code(code) or a1_attempt >= args.max_availability_attempts:
                        raw_result = None
                        break
                    if args.retry_delay:
                        time.sleep(args.retry_delay)
            if raw_result is None:
                right = failed_arm(
                    "A1",
                    model_version=graph_identity.model_version,
                    failure_code=(a1_failures[-1]["failure_code"] if a1_failures else "graph_invocation_failed"),
                )
            else:
                try:
                    right = a1_arm(
                        pair_id,
                        raw_result,
                        frozen.reference_type,
                        expected_identity=graph_identity,
                        expected_question_bank_digest=bank_digest,
                    )
                except DataValidationError as exc:
                    if _is_identity_mismatch(exc):
                        raise SystemExit(
                            f"evaluation identity mismatch in A1 result: {exc}"
                        ) from exc
                    # A malformed graph envelope is a terminal measured arm
                    # failure, not a reason to discard the remaining cohort.
                    right = failed_arm(
                        "A1",
                        model_version=graph_identity.model_version,
                        failure_code="graph_result_invalid",
                    )
            pair = PairedEvaluation(
                pair_id=pair_id,
                respondent_id=frozen.case.respondent_id,
                reference_type=frozen.reference_type,
                b0=left,
                a1=right,
                partition=frozen.partition,
            )
            pairs.append(pair)
            _save_pair_transition(
                pair_path,
                identity=evaluation_identity,
                frozen=frozen,
                b0=left,
                a1=right,
                attempts={"B0": b0_failures, "A1": a1_failures + ([{"attempt": a1_attempt, "status": right.status}] if a1_attempt else [])},
                pair=pair,
            )
            print(json.dumps({
                "event": "case_finished",
                "index": index,
                "total": total,
                "b0_status": pair.b0.status,
                "a1_status": pair.a1.status,
                "a1_questions": None if pair.a1.trajectory is None else pair.a1.trajectory.answered_question_count,
            }, ensure_ascii=True, sort_keys=True), flush=True)
            if args.max_cases is not None and index >= args.max_cases:
                # This is an intentional bounded probe, not a partial cohort
                # evaluation.  Keep the pair/checkpoint and LangSmith traces,
                # but do not publish an aggregate whose denominator would be
                # smaller than the preflight cohort.
                trace_manager.flush()
                print(json.dumps({
                    "event": "pilot_stopped_after_max_cases",
                    "cases_completed": index,
                    "max_cases": args.max_cases,
                }, ensure_ascii=True, sort_keys=True), flush=True)
                return 0
            if index < total and args.case_delay:
                time.sleep(args.case_delay)

    trace_manager.flush()
    written = write_paired_evaluation_artifacts(
        pairs,
        identity=evaluation_identity,
        private_json_path=output_paths[0],
        safe_json_path=output_paths[1],
        safe_markdown_path=output_paths[2],
    )
    print(
        json.dumps(
            {
                "event": "pilot_finished",
                "artifacts": [str(path) for path in written],
            },
            ensure_ascii=True,
            sort_keys=True,
        ),
        flush=True,
    )
    return 0


def main() -> int:
    """Run the evaluator with ambient LangChain tracing disabled by default.

    The formal OpenAI arms re-enable tracing only inside their
    ``LangSmithTraceManager.context`` blocks.  Keeping this boundary around
    the entire implementation also covers graph/Runnable work performed by
    offline preflight probes and guarantees fake/preflight-only runs cannot
    inherit a process-wide ``LANGCHAIN_TRACING_V2`` setting.
    """

    with suppress_ambient_tracing():
        return _main_impl()


if __name__ == "__main__":
    sys.exit(main())
