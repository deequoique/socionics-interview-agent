"""Panel ablation on the 24Q corpus (task ``11-27-panel-ablation-eval``).

Compares four ways of typing the same rendered documents: one main-model sample (G1),
a five-sample main-model vote (G2), the panel's independent round 0 (G3), and the full
panel with discussion (G4), plus a most-frequent-type baseline. Stability
between two independent runs is the headline metric; agreement with reference
labels is secondary and only reported overall.

Layering:

- ``load_real_corpus`` / ``build_documents``: inputs. Reference labels travel in
  a separate mapping and are only read by ``aggregate``; no request builder
  ever receives them.
- ``run_ablation``: calls injected typer/panelist factories, caching one raw
  result file per (run, group, respondent) so an interrupted run resumes
  without repeating completed calls.
- ``aggregate`` / ``render_markdown``: pure functions from the cache to
  aggregates that contain counts and rates only (no ids, no text).

Cache layout (git-ignored calibration directory, raw outputs incl. quotes)::

    <calibration_dir>/panel-ablation/<run_name>/<group>/<respondent_id>.json
    <calibration_dir>/panel-ablation/<run_name>/failures.jsonl
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from ..context.build_questionnaire import from_normalized_record
from ..context.document import SubjectDocument
from ..context.render import RenderedContext, render_panel
from ..report import document_typer, sampling
from ..report.panel.protocol import Moderator
from ..report.panel.verdict import decide_panel
from .corpus import NormalizedRecord, _ids_for_partition, load_freeze_manifest

__all__ = [
    "AGGREGATE_SCHEMA_VERSION",
    "GROUP_PANEL",
    "GROUP_VOTE",
    "N_SAMPLES",
    "aggregate",
    "build_documents",
    "cache_path",
    "load_real_corpus",
    "render_markdown",
    "run_ablation",
]

AGGREGATE_SCHEMA_VERSION = "panel-ablation.v2"
# Bump when the panel protocol or its client behaviour changes: panel cache
# entries (G3/G4) written under another version are ignored and re-run, while
# the single-model vote (G1/G2) entries stay valid. The v1 panel entries have no
# version field, so they are stale by construction (task 11-30).
PANEL_PROTOCOL_VERSION = "panel-protocol.2026-11-30"
CACHE_SCHEMA_VERSION = "panel-ablation-cache.v1"
GROUP_VOTE = "g2_single_vote"
GROUP_PANEL = "g4_panel"
N_SAMPLES = 5
UNDECIDED = {"kind": "undecided", "type": None, "top3": []}

_REPO_ROOT = Path(__file__).resolve().parents[2]
_NORMALIZED = _REPO_ROOT / "data" / "normalized"
DEFAULT_VISIBLE_PATH = _NORMALIZED / "agent-visible.core_24q.all.jsonl"
DEFAULT_LABELS_PATH = _NORMALIZED / "evaluator-labels.core_24q.all.jsonl"

TyperFactory = Callable[[str, str], Any]  # (run_name, respondent_id) -> object with .infer(request)
PanelistsFactory = Callable[[str, str], Sequence[Any]]
_io_lock = threading.Lock()


# --- inputs ----------------------------------------------------------------


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def load_real_corpus(
    subset: str,
    *,
    visible_path: Path = DEFAULT_VISIBLE_PATH,
    labels_path: Path = DEFAULT_LABELS_PATH,
) -> tuple[list[NormalizedRecord], dict[str, str]]:
    """Agent-visible records (first record per respondent) and the separate
    ``respondent_id -> reference type`` mapping. ``subset`` is ``frozen``
    (the 20 frozen respondents) or ``all``. Records without a reference label
    are dropped so every evaluated document can be scored."""

    if subset not in ("frozen", "all"):
        raise ValueError("subset must be 'frozen' or 'all'")
    labels = {row["respondent_id"]: row["final_type"] for row in _read_jsonl(labels_path) if row.get("final_type")}
    frozen_ids = _ids_for_partition(load_freeze_manifest(), "frozen") if subset == "frozen" else None
    records: list[NormalizedRecord] = []
    seen: set[str] = set()
    for row in _read_jsonl(visible_path):
        rid = row["respondent_id"]
        if rid in seen or rid not in labels or (frozen_ids is not None and rid not in frozen_ids):
            continue
        seen.add(rid)
        records.append(NormalizedRecord.from_dict({"respondent_id": rid, "answers": row["answers"]}))
    return records, {rid: labels[rid] for rid in seen}


def build_documents(
    records: Sequence[NormalizedRecord], *, metadata: Any, bank: Any, budget_chars: int
) -> dict[str, tuple[SubjectDocument, RenderedContext]]:
    """One panel-rendered document per record; every group uses exactly this text."""

    result = {}
    for record in records:
        document = from_normalized_record(record, metadata=metadata, bank=bank)
        result[record.respondent_id] = (document, render_panel(document, budget_chars=budget_chars))
    return result


# --- cache -----------------------------------------------------------------


def cache_path(root: Path, run_name: str, group: str, respondent_id: str) -> Path:
    return Path(root) / run_name / group / f"{respondent_id}.json"


def _load_cached(root: Path, run_name: str, group: str, rid: str, context_digest: str) -> dict[str, Any] | None:
    path = cache_path(root, run_name, group, rid)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    # A changed document (render or corpus change) invalidates the entry.
    if payload.get("schema_version") != CACHE_SCHEMA_VERSION or payload.get("context_digest") != context_digest:
        return None
    if group == GROUP_PANEL and payload.get("panel_protocol_version") != PANEL_PROTOCOL_VERSION:
        return None
    return payload


def _save_cached(root: Path, run_name: str, group: str, rid: str, payload: Mapping[str, Any]) -> None:
    path = cache_path(root, run_name, group, rid)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _append_failure(root: Path, run_name: str, group: str, rid: str, exc: Exception) -> None:
    path = Path(root) / run_name / "failures.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"group": group, "respondent_id": rid, "exception_class": type(exc).__name__,
                       "detail": str(exc)[:600] if isinstance(exc, _NoUsableResult) else None, "at": time.time()})
    with _io_lock, path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


# --- running the groups -----------------------------------------------------


class _NoUsableResult(Exception):
    """Every call failed (an outage, not a result): retried on the next invocation."""


def _verdict_summary(verdict: Any) -> dict[str, Any]:
    return {
        "kind": verdict.verdict.kind,
        "type": verdict.verdict.type_code,
        "top3": [candidate.type_code for candidate in verdict.candidates],
    }


def _run_vote(typer: Any, rendered: RenderedContext) -> dict[str, Any]:
    request = document_typer.build_request(rendered.text)
    samples = []
    for index in range(N_SAMPLES):
        started = time.perf_counter()
        try:
            result = document_typer.parse_document_typing(typer.infer(request))
        except Exception as exc:  # an invalid sample is data, like the report runner
            samples.append({"index": index, "valid": False, "top3": [], "error_code": type(exc).__name__,
                            "elapsed_ms": (time.perf_counter() - started) * 1000})
            continue
        samples.append({"index": index, "valid": True, "top3": [[t, s] for t, s in result.top3], "error_code": None,
                        "elapsed_ms": (time.perf_counter() - started) * 1000})
    if not any(sample["valid"] for sample in samples):
        raise _NoUsableResult("no valid sample")
    model = getattr(typer, "model_version", getattr(typer, "model", "unknown"))
    return {"model": model, "samples": samples}


def _run_panel(
    panelists: Sequence[Any], document: SubjectDocument, rendered: RenderedContext, run_id: str
) -> dict[str, Any]:
    outcome = Moderator(run_id, panelists, document=document, document_text=rendered.text).run()
    if outcome.fallback_reason is not None and not any(t.status == "valid" for t in outcome.rounds[0]):
        details = "; ".join(
            f"{turn.label}:{turn.error_code}:{turn.error_detail or ''}" for turn in outcome.rounds[0]
        )
        raise _NoUsableResult(f"no valid panelist ({details})"[:600])
    final_verdict = round0_verdict = None
    if outcome.fallback_reason is None:
        final_verdict = _verdict_summary(decide_panel(outcome.final, document, rendered.text, rendered.manifest))
        round0 = {turn.label: turn.output for turn in outcome.rounds[0] if turn.status == "valid"}
        round0_verdict = _verdict_summary(decide_panel(round0, document, rendered.text, rendered.manifest))
    return {"outcome": outcome.to_dict(), "final_verdict": final_verdict, "round0_verdict": round0_verdict}


def run_ablation(
    documents: Mapping[str, tuple[SubjectDocument, RenderedContext]],
    *,
    cache_root: Path,
    run_names: Sequence[str],
    typer_factory: TyperFactory,
    panelists_factory: PanelistsFactory,
    workers: int = 2,
    log: Callable[[str], None] = lambda message: None,
) -> dict[str, int]:
    """Fill the cache for every (run, group, document); returns call counts
    ``{"done", "cached", "failed"}``. Existing valid cache files are never
    re-called; failed documents are logged and retried next time."""

    tasks = [(run, group, rid) for run in run_names for group in (GROUP_VOTE, GROUP_PANEL) for rid in documents]
    counts = Counter()
    total = len(tasks)

    def execute(task: tuple[str, str, str]) -> None:
        run, group, rid = task
        document, rendered = documents[rid]
        if _load_cached(cache_root, run, group, rid, rendered.context_digest) is not None:
            counts["cached"] += 1
            return
        try:
            if group == GROUP_VOTE:
                body = _run_vote(typer_factory(run, rid), rendered)
            else:
                body = {
                    "panel_protocol_version": PANEL_PROTOCOL_VERSION,
                    **_run_panel(panelists_factory(run, rid), document, rendered, f"{run}:{rid}"),
                }
        except Exception as exc:
            counts["failed"] += 1
            _append_failure(cache_root, run, group, rid, exc)
            log(f"failed {run}/{group}: {type(exc).__name__}")
            return
        _save_cached(cache_root, run, group, rid,
                     {"schema_version": CACHE_SCHEMA_VERSION, "context_digest": rendered.context_digest, **body})
        counts["done"] += 1
        log(f"progress {sum(counts.values())}/{total} (done {counts['done']}, cached {counts['cached']}, failed {counts['failed']})")

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(execute, tasks))
    return {key: counts[key] for key in ("done", "cached", "failed")}


# --- aggregation -------------------------------------------------------------

GROUPS = ("g1", "g2", "g3", "g4")


def _vote_prediction(payload: Mapping[str, Any], min_share: float) -> tuple[dict, dict]:
    samples = [
        document_typer.Sample(index=s["index"], valid=s["valid"], top3=tuple((t, sc) for t, sc in s["top3"]))
        for s in payload["samples"]
    ]
    verdict, candidates = sampling.decide(samples, min_share)
    g2 = {"kind": verdict.kind, "type": verdict.type_code, "top3": [c.type_code for c in candidates[:3]]}
    first = samples[0]
    g1 = ({"kind": "judged", "type": first.top3[0][0], "top3": [t for t, _ in first.top3]}
          if first.valid else dict(UNDECIDED))
    return g1, g2


def _panel_prediction(payload: Mapping[str, Any]) -> tuple[dict, dict]:
    return (payload["round0_verdict"] or dict(UNDECIDED)), (payload["final_verdict"] or dict(UNDECIDED))


def _predictions(
    cache_root: Path, run_names: Sequence[str], documents: Mapping[str, Any], min_share: float
) -> tuple[dict, dict]:
    """``preds[group][run][rid]`` and ``raw[run][group][rid]`` for completed work."""

    preds: dict[str, dict[str, dict[str, dict]]] = {g: {r: {} for r in run_names} for g in GROUPS}
    raw: dict[str, dict[str, dict[str, dict]]] = {r: {GROUP_VOTE: {}, GROUP_PANEL: {}} for r in run_names}
    for run in run_names:
        for rid, (_, rendered) in documents.items():
            vote = _load_cached(cache_root, run, GROUP_VOTE, rid, rendered.context_digest)
            if vote is not None:
                raw[run][GROUP_VOTE][rid] = vote
                preds["g1"][run][rid], preds["g2"][run][rid] = _vote_prediction(vote, min_share)
            panel = _load_cached(cache_root, run, GROUP_PANEL, rid, rendered.context_digest)
            if panel is not None:
                raw[run][GROUP_PANEL][rid] = panel
                preds["g3"][run][rid], preds["g4"][run][rid] = _panel_prediction(panel)
    return preds, raw


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _stability(by_run: Mapping[str, Mapping[str, dict]], run_names: Sequence[str]) -> dict[str, Any]:
    pairs = [(a, b) for i, a in enumerate(run_names) for b in run_names[i + 1:]]
    docs = type_agree = kind_agree = 0
    for a, b in pairs:
        for rid in by_run[a].keys() & by_run[b].keys():
            pa, pb = by_run[a][rid], by_run[b][rid]
            docs += 1
            # Undecided never agrees with anything, including another undecided.
            type_agree += pa["type"] is not None and pa["type"] == pb["type"]
            kind_agree += pa["kind"] == pb["kind"]
    return {"document_pairs": docs, "verdict_agreement": _rate(type_agree, docs), "kind_agreement": _rate(kind_agree, docs)}


def _reference(by_run: Mapping[str, Mapping[str, dict]], labels: Mapping[str, str]) -> dict[str, Any]:
    per_run, exact_total, top3_total, n_total = [], 0, 0, 0
    for preds in by_run.values():
        exact = sum(1 for rid, p in preds.items() if p["type"] == labels[rid])
        top3 = sum(1 for rid, p in preds.items() if labels[rid] in p["top3"])
        per_run.append({"n": len(preds), "exact": _rate(exact, len(preds)), "top3": _rate(top3, len(preds))})
        exact_total, top3_total, n_total = exact_total + exact, top3_total + top3, n_total + len(preds)
    return {"n_predictions": n_total, "exact": _rate(exact_total, n_total), "top3": _rate(top3_total, n_total), "per_run": per_run}


def _kind_counts(by_run: Mapping[str, Mapping[str, dict]]) -> dict[str, int]:
    return dict(Counter(p["kind"] for preds in by_run.values() for p in preds.values()))


def _baseline(labels: Mapping[str, str]) -> dict[str, Any]:
    frequency = Counter(labels.values())
    ordered = sorted(frequency, key=lambda code: (-frequency[code], code))
    n = len(labels)
    return {"n": n, "exact": _rate(frequency[ordered[0]], n) if n else None,
            "top3": _rate(sum(frequency[c] for c in ordered[:3]), n)}


def _top1s(turns: Sequence[Mapping[str, Any]]) -> list[str]:
    return [t["output"]["top3"][0]["type"] for t in turns if t["status"] == "valid"]


def _dynamics(
    panel_raw: Mapping[str, Mapping[str, dict]], preds: Mapping[str, Mapping[str, Mapping[str, dict]]], labels: Mapping[str, str]
) -> dict[str, Any]:
    out = Counter()
    rounds_hist: Counter[int] = Counter()
    for run, by_doc in panel_raw.items():
        for rid, payload in by_doc.items():
            outcome = payload["outcome"]
            if payload["final_verdict"] is None:
                out["fallback"] += 1
                continue
            out["documents"] += 1
            rounds_hist[len(outcome["rounds"]) - 1] += 1
            if outcome["changes"]:
                out["documents_with_change"] += 1
            for change in outcome["changes"]:
                out["changes"] += 1
                before, after = change["from"] == labels[rid], change["to"] == labels[rid]
                out["wrong_to_right" if after else "right_to_wrong" if before else "wrong_to_wrong"] += 1
            out["round0_unanimous"] += len(set(_top1s(outcome["rounds"][0]))) == 1
            out["final_unanimous"] += len({o["top3"][0]["type"] for o in outcome["final"].values()}) == 1
            before_ok = preds["g3"][run][rid]["type"] == labels[rid]
            after_ok = preds["g4"][run][rid]["type"] == labels[rid]
            out["verdict_improved"] += (not before_ok) and after_ok
            out["verdict_worsened"] += before_ok and not after_ok
    keys = ("documents", "fallback", "documents_with_change", "changes", "wrong_to_right", "right_to_wrong",
            "wrong_to_wrong", "round0_unanimous", "final_unanimous", "verdict_improved", "verdict_worsened")
    result: dict[str, Any] = {key: out[key] for key in keys}
    result["discussion_rounds_histogram"] = {str(k): rounds_hist[k] for k in sorted(rounds_hist)}
    return result


def _abstention(raw: Mapping[str, Mapping[str, Mapping[str, dict]]]) -> dict[str, Any]:
    panel: dict[str, dict[str, dict[str, int]]] = {}
    by_seat: dict[str, dict[str, Any]] = {}
    vote_total = vote_invalid = 0
    for run_raw in raw.values():
        for payload in run_raw[GROUP_PANEL].values():
            outcome = payload["outcome"]
            for round_index, turns in enumerate(outcome["rounds"]):
                for turn in turns:
                    cell = panel.setdefault(outcome["labels"][turn["label"]]["vendor"], {}).setdefault(
                        str(round_index), {"turns": 0, "abstained": 0})
                    cell["turns"] += 1
                    cell["abstained"] += turn["status"] == "abstained"
                    seat = by_seat.setdefault(
                        outcome["labels"][turn["label"]]["vendor"],
                        {"turns": 0, "retries": 0, "turns_normalized": 0, "normalized_tags": {}},
                    )
                    seat["turns"] += 1
                    seat["retries"] += turn.get("retries", 0)
                    tags = turn.get("normalized", [])
                    seat["turns_normalized"] += bool(tags)
                    for tag in tags:
                        seat["normalized_tags"][tag] = seat["normalized_tags"].get(tag, 0) + 1
        for payload in run_raw[GROUP_VOTE].values():
            vote_total += len(payload["samples"])
            vote_invalid += sum(1 for s in payload["samples"] if not s["valid"])
    for cells in panel.values():
        for cell in cells.values():
            cell["rate"] = _rate(cell["abstained"], cell["turns"])
    return {"panel_by_vendor_and_round": panel, "panel_by_vendor": by_seat, "vote_invalid_sample_rate": _rate(vote_invalid, vote_total)}


def _cost(raw: Mapping[str, Mapping[str, Mapping[str, dict]]]) -> dict[str, Any]:
    vote_docs = vote_calls = panel_docs = panel_calls = 0
    vote_ms = panel_ms = 0.0
    for run_raw in raw.values():
        for payload in run_raw[GROUP_VOTE].values():
            vote_docs += 1
            vote_calls += len(payload["samples"])
            vote_ms += sum(s["elapsed_ms"] for s in payload["samples"])
        for payload in run_raw[GROUP_PANEL].values():
            panel_docs += 1
            for turns in payload["outcome"]["rounds"]:
                panel_calls += len(turns)
                # Panelists of one round run in parallel: wall time is the slowest.
                panel_ms += max((t["elapsed_ms"] for t in turns), default=0)
    return {
        "g2": {"calls_per_document": _rate(vote_calls, vote_docs), "mean_latency_ms": round(vote_ms / vote_docs) if vote_docs else None},
        "g4": {"calls_per_document": _rate(panel_calls, panel_docs), "mean_latency_ms": round(panel_ms / panel_docs) if panel_docs else None},
    }


def _models(raw: Mapping[str, Mapping[str, Mapping[str, dict]]]) -> dict[str, Any]:
    typers = {p["model"] for r in raw.values() for p in r[GROUP_VOTE].values()}
    panel = {f"{info['vendor']}:{info['model']}" for r in raw.values() for p in r[GROUP_PANEL].values()
             for info in p["outcome"]["labels"].values()}
    return {"single_model": sorted(typers), "panel": sorted(panel)}


def aggregate(
    documents: Mapping[str, Any],
    labels: Mapping[str, str],
    *,
    cache_root: Path,
    run_names: Sequence[str],
    min_share: float,
    subset: str,
    generated_on: str,
) -> dict[str, Any]:
    """Aggregates only: counts and rates, never ids or text."""

    preds, raw = _predictions(cache_root, run_names, documents, min_share)
    evaluated = {rid: labels[rid] for rid in documents}
    groups = {
        name: {
            "stability": _stability(preds[name], run_names),
            "reference_agreement": _reference(preds[name], labels),
            "verdict_kinds": _kind_counts(preds[name]),
        }
        for name in GROUPS
    }
    return {
        "schema_version": AGGREGATE_SCHEMA_VERSION,
        "generated_on": generated_on,
        "setup": {
            "subset": subset,
            "documents": len(documents),
            "runs": len(run_names),
            "vote_samples": N_SAMPLES,
            "vote_min_share": min_share,
            "models": _models(raw),
            "group_descriptions": {
                "g1": "single model, sample 0 of the five-sample vote",
                "g2": "single model, five samples with a vote",
                "g3": "panel round 0 only, majority vote",
                "g4": "full panel with discussion",
            },
        },
        "decision_notes": [
            "data/calibration/24q_direct was not reused: it used the direct-typer contract on a render_full "
            "document, so both prompt and document differ from the report path.",
            "All groups use the same panel-rendered documents (question text kept, element tags removed, type codes masked).",
            "G1 and G3 are derived from the same runs as G2 and G4; they add no calls.",
            "Undecided verdicts never count as agreement in stability or as a hit in reference agreement.",
            "G1/G2 samples are reused from the v1 run (same documents, model and prompt); the panel arms (G3/G4) "
            "were re-run after the discussion-robustness fix (transient-error retries, lenient auxiliary-field "
            "normalisation, explicit citable reason ids).",
            "Results are overall only; per-type tables are not reported because several types have one respondent.",
        ],
        "groups": groups,
        "baseline": _baseline(evaluated),
        "discussion_dynamics": _dynamics({r: raw[r][GROUP_PANEL] for r in run_names}, preds, labels),
        "abstention": _abstention(raw),
        "cost": _cost(raw),
    }


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def render_markdown(result: Mapping[str, Any]) -> str:
    setup = result["setup"]
    lines = [
        f"# Panel ablation ({result['schema_version']})",
        "",
        f"Generated {result['generated_on']}; subset `{setup['subset']}`, {setup['documents']} documents, "
        f"{setup['runs']} independent runs. Single model: {', '.join(setup['models']['single_model']) or 'n/a'}; "
        f"panel: {', '.join(setup['models']['panel']) or 'n/a'}.",
        "",
        "| Group | Method | Verdict stability | Kind stability | Exact vs reference | Top-3 hit |",
        "|---|---|---|---|---|---|",
    ]
    for name in GROUPS:
        group = result["groups"][name]
        lines.append(
            f"| {name.upper()} | {setup['group_descriptions'][name]} | {_pct(group['stability']['verdict_agreement'])} | "
            f"{_pct(group['stability']['kind_agreement'])} | {_pct(group['reference_agreement']['exact'])} | "
            f"{_pct(group['reference_agreement']['top3'])} |"
        )
    base = result["baseline"]
    lines.append(f"| Baseline | always the most frequent type | n/a | n/a | {_pct(base['exact'])} | {_pct(base['top3'])} |")
    dyn = result["discussion_dynamics"]
    lines += [
        "",
        "## Discussion dynamics (G4)",
        "",
        f"- Documents with discussion data: {dyn['documents']} (panel fallbacks: {dyn['fallback']})",
        f"- Documents with any position change: {dyn['documents_with_change']}; changes: {dyn['changes']} "
        f"(wrong to right {dyn['wrong_to_right']}, right to wrong {dyn['right_to_wrong']}, wrong to wrong {dyn['wrong_to_wrong']})",
        f"- Unanimous at round 0: {dyn['round0_unanimous']}; unanimous at the end: {dyn['final_unanimous']}",
        f"- Verdict improved by discussion: {dyn['verdict_improved']}; worsened: {dyn['verdict_worsened']}",
        "",
        "## Cost",
        "",
    ]
    for name, cost in result["cost"].items():
        lines.append(f"- {name.upper()}: {cost['calls_per_document']} calls per document, mean latency {cost['mean_latency_ms']} ms")
    lines += ["", "## Abstention and robustness by seat (panel turns)", ""]
    for vendor, seat in sorted(result["abstention"].get("panel_by_vendor", {}).items()):
        tags = ", ".join(f"{tag} {count}" for tag, count in sorted(seat["normalized_tags"].items())) or "none"
        lines.append(
            f"- {vendor}: {seat['turns']} turns, {seat['retries']} transient retries, "
            f"{seat['turns_normalized']} turns normalised ({tags})"
        )
    for vendor, cells in sorted(result["abstention"]["panel_by_vendor_and_round"].items()):
        rates = ", ".join(f"round {r}: {_pct(c['rate'])} of {c['turns']}" for r, c in sorted(cells.items()))
        lines.append(f"- {vendor} abstention: {rates}")
    lines += ["", "## Notes", ""] + [f"- {note}" for note in result["decision_notes"]]
    return "\n".join(lines) + "\n"
