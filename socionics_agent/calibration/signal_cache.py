"""Cache, manifest, and failure-log I/O for the element-signal labeler
(``10-06-element-signal-labeler`` PRD R5-R7, AC4, design.md "Cache layout").

Pure filesystem plumbing, shared by ``scripts/label_element_signals.py`` (this
dispatch) and the later report script: no provider call, no corpus/rubric
parsing. Every write is atomic (temp file + ``os.replace``) so a worker-pool
run never leaves a half-written file visible to a concurrent reader.

Layout, all under ``<calibration_dir>/element-signal/`` (git-ignored, see
``data/calibration/`` in ``.gitignore``):

- ``rubric-<version>/<variant>/<respondent_id>/<question_id>.r<n>.json`` --
  one labeling-run payload per (rubric version, cache variant, respondent,
  question, repeat).
- ``paraphrase/<respondent_id>/<question_id>.json`` -- one cached V3
  paraphrase per answer, shared across rubric versions (PRD R7: paraphrases
  do not depend on the rubric).
- ``_selection-pilot.json`` / ``_selection-perturb.json`` -- seeded unit
  manifests, written once and reused as-is on every later invocation.
- ``_failures.jsonl`` -- one line per failed call: ids, variant, repeat,
  code, exception class, elapsed seconds -- never answer or paraphrase text.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import json
import os
from pathlib import Path
import threading
from typing import Any

from ..errors import SchemaError

__all__ = [
    "FAILURE_LOG_FIELDS",
    "PROMPT_VARIANT_FOR",
    "VARIANTS",
    "append_failure",
    "check_run_matches_labeler",
    "element_signal_dir",
    "failures_path",
    "load_manifest",
    "load_paraphrase",
    "load_run",
    "manifest_path",
    "paraphrase_path",
    "run_exists",
    "run_path",
    "save_manifest",
    "save_paraphrase",
    "save_run",
]

# The five cache variants (PRD R7's V1-V4 perturbations plus the base run).
VARIANTS = ("base", "alt_wording", "reordered", "paraphrased", "alt_model")

# Which rendered system-prompt variant (``signal_rubric.render_system_prompt``)
# each cache variant labels against. "paraphrased" and "alt_model" perturb the
# answer text or the model, not the rubric wording, so both render against
# "base"; only "alt_wording"/"reordered" render their own prompt.
PROMPT_VARIANT_FOR: Mapping[str, str] = {
    "base": "base",
    "alt_wording": "alt_wording",
    "reordered": "reordered",
    "paraphrased": "base",
    "alt_model": "base",
}

# The only keys a failure-log entry may carry (never respondent/answer text).
FAILURE_LOG_FIELDS = frozenset(
    {"respondent_id", "question_id", "variant", "repeat", "code", "exception_class", "elapsed_seconds"}
)

_write_lock = threading.Lock()


def element_signal_dir(calibration_dir: str | Path) -> Path:
    return Path(calibration_dir) / "element-signal"


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Unique per process and thread so two concurrent writers (worker pool)
    # never collide on the same temp name, even when writing the same
    # destination path back to back.
    tmp_path = path.with_suffix(f"{path.suffix}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8",
    )
    os.replace(tmp_path, path)


def _require_variant(variant: str) -> None:
    if variant not in VARIANTS:
        raise ValueError(f"unknown element-signal cache variant: {variant!r}; expected one of {VARIANTS}")


# --- labeling runs ----------------------------------------------------------


def run_path(
    calibration_dir: str | Path,
    rubric_version: str,
    variant: str,
    respondent_id: str,
    question_id: str,
    repeat: int,
) -> Path:
    _require_variant(variant)
    return (
        element_signal_dir(calibration_dir)
        / f"rubric-{rubric_version}"
        / variant
        / respondent_id
        / f"{question_id}.r{repeat}.json"
    )


def run_exists(
    calibration_dir: str | Path,
    rubric_version: str,
    variant: str,
    respondent_id: str,
    question_id: str,
    repeat: int,
) -> bool:
    return run_path(calibration_dir, rubric_version, variant, respondent_id, question_id, repeat).exists()


def load_run(path: str | Path, *, rubric_digest: str) -> Mapping[str, Any]:
    """Load one cached run, failing closed on a rubric-digest mismatch.

    AC4: a cached run whose stored ``rubric_digest`` differs from the
    currently loaded rubric of the same version is an error, never a silent
    reuse -- the rubric content must have changed underneath an unchanged
    version string.
    """

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    stored = payload.get("rubric_digest")
    if stored != rubric_digest:
        raise SchemaError(
            f"cached element-signal run at {path} has rubric_digest {stored!r}, expected {rubric_digest!r}"
        )
    return payload


def check_run_matches_labeler(
    payload: Mapping[str, Any],
    *,
    variant: str,
    expected_model: str,
    expected_fake: bool,
    expected_reasoning_effort: str,
) -> None:
    """Guard against mixing models, reasoning efforts, or fake/real runs
    within one cache.

    Owner decision (2026-10-06): the pilot runs under a dedicated
    ``SOCIONICS_SIGNAL_MODEL`` while the rest of the product keeps
    ``SOCIONICS_OPENAI_MODEL``. A cached run's stored
    ``model``/``fake``/``reasoning_effort`` must match what the labeler
    entry for ``variant`` would produce under the *current* configuration;
    a mismatch means the cache holds runs from a different model, a
    different reasoning effort, or a previous ``--fake`` invocation, and
    must never be silently reused -- fail closed, like the rubric-digest
    check, before any new call is made.
    """

    cached_model = payload.get("model")
    cached_fake = payload.get("fake")
    cached_effort = payload.get("reasoning_effort")
    if (
        cached_model == expected_model
        and cached_fake == expected_fake
        and cached_effort == expected_reasoning_effort
    ):
        return
    raise SchemaError(
        f"cached element-signal run for variant {variant!r} used model={cached_model!r} "
        f"fake={cached_fake!r} reasoning_effort={cached_effort!r}, but the current configuration "
        f"would use model={expected_model!r} fake={expected_fake!r} "
        f"reasoning_effort={expected_reasoning_effort!r}; point SOCIONICS_CALIBRATION_DIR "
        "at a fresh directory or remove the stale runs"
    )


def save_run(
    calibration_dir: str | Path,
    rubric_version: str,
    variant: str,
    respondent_id: str,
    question_id: str,
    repeat: int,
    payload: Mapping[str, Any],
) -> Path:
    path = run_path(calibration_dir, rubric_version, variant, respondent_id, question_id, repeat)
    _atomic_write_json(path, payload)
    return path


def iter_runs(calibration_dir: str | Path, rubric_version: str, variant: str) -> Iterator[Mapping[str, Any]]:
    """Yield every cached run payload for ``(rubric_version, variant)``, in a
    stable (sorted respondent, sorted file name) order."""

    _require_variant(variant)
    base = element_signal_dir(calibration_dir) / f"rubric-{rubric_version}" / variant
    if not base.exists():
        return
    for respondent_dir in sorted(base.iterdir()):
        if not respondent_dir.is_dir():
            continue
        for run_file in sorted(respondent_dir.glob("*.json")):
            yield json.loads(run_file.read_text(encoding="utf-8"))


# --- paraphrases (V3, shared across rubric versions) ------------------------


def paraphrase_path(calibration_dir: str | Path, respondent_id: str, question_id: str) -> Path:
    return element_signal_dir(calibration_dir) / "paraphrase" / respondent_id / f"{question_id}.json"


def load_paraphrase(calibration_dir: str | Path, respondent_id: str, question_id: str) -> Mapping[str, Any] | None:
    path = paraphrase_path(calibration_dir, respondent_id, question_id)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_paraphrase(
    calibration_dir: str | Path, respondent_id: str, question_id: str, payload: Mapping[str, Any]
) -> Path:
    path = paraphrase_path(calibration_dir, respondent_id, question_id)
    _atomic_write_json(path, payload)
    return path


# --- selection manifests -----------------------------------------------------


def manifest_path(calibration_dir: str | Path, name: str) -> Path:
    return element_signal_dir(calibration_dir) / f"_selection-{name}.json"


def load_manifest(calibration_dir: str | Path, name: str) -> Mapping[str, Any] | None:
    path = manifest_path(calibration_dir, name)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_manifest(calibration_dir: str | Path, name: str, payload: Mapping[str, Any]) -> Path:
    path = manifest_path(calibration_dir, name)
    _atomic_write_json(path, payload)
    return path


# --- failure log --------------------------------------------------------------


def failures_path(calibration_dir: str | Path) -> Path:
    return element_signal_dir(calibration_dir) / "_failures.jsonl"


def append_failure(calibration_dir: str | Path, entry: Mapping[str, Any]) -> Path:
    """Append one failure-log line, thread-safe.

    ``entry`` may only carry keys from :data:`FAILURE_LOG_FIELDS` (ids,
    variant, repeat, code, exception class, elapsed seconds) -- never
    answer, paraphrase, or any other respondent text; an unexpected key
    raises rather than silently writing it.
    """

    unexpected = set(entry) - FAILURE_LOG_FIELDS
    if unexpected:
        raise ValueError(f"failure-log entry carries unexpected keys: {sorted(unexpected)}")
    path = failures_path(calibration_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(dict(entry), ensure_ascii=False, sort_keys=True) + "\n"
    with _write_lock:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
    return path
