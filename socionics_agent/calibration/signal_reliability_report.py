"""Pure aggregation for the element-signal labeler's reliability report
(``10-06-element-signal-labeler`` PRD R8, AC9; design.md "Statistics";
parent ``10-06-element-signal-probe/prd.md`` "Pre-registered decision table").

No I/O: every function here takes already-loaded run-payload mappings (the
shape ``scripts/label_element_signals.py`` writes via ``signal_cache.save_run``)
and manifest data, and returns a JSON-ready ``dict``. ``scripts/element_signal_reliability.py``
owns reading the cache/manifests/failure log from disk and writing the report.

Field coding (one "unit" = one (respondent, question) answer; its values are
the runs -- repeated labeling calls -- of that answer in the variant being
measured):

- ``strength``/``value``: the run's label value (``strong``/``weak``/``unclear``
  or ``valued``/``unvalued``/``unclear``); a non-verbatim-evidence ``"missing"``
  becomes ``None`` ("that run produced no judgement"). ``unclear`` stays its
  own category -- it is a real judgement, just not a strength/value choice.
- ``EX``/``NR``/``ST``/``TM``: ``"present"``/``"absent"``, ``"missing"`` -> ``None``.
- ``dimension_raw``/``dimension_strict``: recomputed from the run's
  ``label.parameters`` with :func:`~socionics_agent.calibration.signal_labeling.derive_dimension`
  (never read from the run's own stored ``dimension_raw``/``dimension_strict``,
  whose "no parameter present" case is deliberately also ``None`` there --
  the product runtime intentionally cannot tell "undimensioned" apart from
  "no evidence either way"). Here the two cases are told apart: any of the
  four parameters is ``"missing"`` (an evidence-verification failure) makes
  the run ``None`` for this field -- checked first, so a corrupted input is
  never silently read as dimension 0; otherwise ``derive_dimension`` returning
  ``None`` ("no parameter present") is coded as ``0`` -- a valid, informative
  reading, not an abstention. Values are therefore ``0``-``4`` or ``None``,
  treated as ordinal.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from .reliability import agreement_rates, icc_2, krippendorff_alpha, spearman_brown_repeats
from .signal_cache import VARIANTS as _CACHE_VARIANTS
from .signal_labeling import derive_dimension

__all__ = [
    "RELIABILITY_THRESHOLD_TEXT",
    "RubricDigestMismatch",
    "build_report",
    "render_markdown",
]

# The six fields the parent decision table's reliability threshold actually
# names (PRD R8/AC9); dimension_raw/dimension_strict are reported but never
# drive ``status``/``reliability_verdict`` -- the decision table has no
# dimension threshold.
_KEY_FIELDS: tuple[str, ...] = ("strength", "value", "EX", "NR", "ST", "TM")
_DIMENSION_FIELDS: tuple[str, ...] = ("dimension_raw", "dimension_strict")
_ALL_FIELDS: tuple[str, ...] = _KEY_FIELDS + _DIMENSION_FIELDS

# field -> (positive choice, negative choice, unclear choice or None). Used
# for vote-share coding (1 = positive) and to tell "unclear" apart from
# "missing"/"judged" where that distinction exists (strength/value only).
_CHOICE_FIELD_SPECS: dict[str, tuple[str, str, str | None]] = {
    "strength": ("strong", "weak", "unclear"),
    "value": ("valued", "unvalued", "unclear"),
    "EX": ("present", "absent", None),
    "NR": ("present", "absent", None),
    "ST": ("present", "absent", None),
    "TM": ("present", "absent", None),
}

PERTURB_VARIANT_NAMES: tuple[str, ...] = tuple(variant for variant in _CACHE_VARIANTS if variant != "base")

RELIABILITY_THRESHOLD_TEXT = (
    "Reliable: for the key fields (strength, value, and each of EX/NR/ST/TM) single-run nominal "
    "Krippendorff alpha >= .80, or the k-run vote share reaches reliability >= .80 (ICC(2,k) on 0/1 "
    "votes) with k <= 5."
)

_UnitKey = tuple[str, str]


class RubricDigestMismatch(ValueError):
    """A cached run's stored ``rubric_digest`` differs from the currently
    loaded rubric (AC4/AC9) -- never silently reused."""


# --- grouping and extraction -------------------------------------------------


def _validate_digests(runs: Sequence[Mapping[str, Any]], *, rubric_digest: str, variant: str) -> None:
    for run in runs:
        if run.get("rubric_digest") != rubric_digest:
            raise RubricDigestMismatch(
                f"cached element-signal run rubric_digest mismatch: variant={variant!r} "
                f"question={run.get('question_id')!r} repeat={run.get('repeat')!r}"
            )


def _group_by_unit(runs: Sequence[Mapping[str, Any]]) -> dict[_UnitKey, list[Mapping[str, Any]]]:
    groups: dict[_UnitKey, list[Mapping[str, Any]]] = {}
    for run in runs:
        key = (run["respondent_id"], run["question_id"])
        groups.setdefault(key, []).append(run)
    for key, runs_for_key in groups.items():
        groups[key] = sorted(runs_for_key, key=lambda run: run["repeat"])
    return groups


def _modal_length(groups: Mapping[_UnitKey, Sequence[Any]]) -> int:
    if not groups:
        return 0
    counts = Counter(len(runs) for runs in groups.values())
    # Ties broken toward the larger run count: the configured repeat count is
    # the upper bound every unit tries to reach, so when two lengths tie for
    # "most common", the larger one is the more plausible "intended k".
    return max(counts.items(), key=lambda item: (item[1], item[0]))[0]


def _extract_choice(run: Mapping[str, Any], field: str) -> str:
    label = run["label"]
    if field in ("strength", "value"):
        return label[field]
    return label["parameters"][field]


def _dimension_value(parameters: Mapping[str, str], *, ignore: Sequence[str] = ()) -> int | None:
    if any(value == "missing" for value in parameters.values()):
        return None
    derived = derive_dimension(parameters, ignore=ignore)
    return 0 if derived is None else derived


def _extract_dimension(run: Mapping[str, Any], *, strict: bool) -> int | None:
    parameters = run["label"]["parameters"]
    ignore = run.get("explicit_demands", ()) if strict else ()
    return _dimension_value(parameters, ignore=ignore)


def _coded_choice(run: Mapping[str, Any], field: str) -> str | None:
    raw = _extract_choice(run, field)
    return None if raw == "missing" else raw


# --- per-field statistics -----------------------------------------------------


def _status(alpha: float | None, icc_k: float | None, modal_k: int) -> str:
    """Status for one key field (PRD R8/AC9).

    ``icc_k`` only ever counts toward "reliable" when ``modal_k <= 5`` (the
    parent decision table's own condition); the same gate is applied
    consistently to "tentative" rather than introducing a second rule, a
    judgement call the design leaves to this report.
    """

    candidates = [value for value in (alpha, icc_k if modal_k <= 5 else None) if value is not None]
    if not candidates:
        return "n/a"
    best = max(candidates)
    if best >= 0.80:
        return "reliable"
    if best >= 0.667:
        return "tentative"
    return "unreliable"


def _rate_or_none(rates: Mapping[str, float | int], key: str) -> float | None:
    return rates[key] if rates["n_units"] else None  # type: ignore[return-value]


def _choice_field_stats(
    groups: Mapping[_UnitKey, list[Mapping[str, Any]]],
    field: str,
    *,
    positive: str,
    negative: str,
    unclear: str | None,
    modal_k: int,
) -> dict[str, Any]:
    raw_by_key: dict[_UnitKey, list[str]] = {
        key: [_extract_choice(run, field) for run in runs] for key, runs in groups.items()
    }
    coded_by_key: dict[_UnitKey, list[str | None]] = {
        key: [None if raw == "missing" else raw for raw in raws] for key, raws in raw_by_key.items()
    }
    coded_units = list(coded_by_key.values())

    alpha = krippendorff_alpha(coded_units, level="nominal")

    alpha_judged_only = None
    if unclear is not None:
        judged_only_units = [
            [None if value in (None, unclear) else value for value in unit] for unit in coded_units
        ]
        alpha_judged_only = krippendorff_alpha(judged_only_units, level="nominal")

    rates = agreement_rates(coded_units)

    total_runs = sum(len(raws) for raws in raw_by_key.values())
    missing_rate = (
        sum(raws.count("missing") for raws in raw_by_key.values()) / total_runs if total_runs else None
    )

    unclear_rate = None
    unclear_inconsistent = None
    if unclear is not None:
        unclear_rate = (
            sum(raws.count(unclear) for raws in raw_by_key.values()) / total_runs if total_runs else None
        )
        answered = [raws for raws in raw_by_key.values() if raws]
        if answered:
            inconsistent = sum(
                1
                for raws in answered
                if any(value == unclear for value in raws) and any(value in (positive, negative) for value in raws)
            )
            unclear_inconsistent = inconsistent / len(answered)
        else:
            unclear_inconsistent = 0.0

    distribution: dict[str, float] = {}
    if total_runs:
        counter: Counter[str] = Counter()
        for raws in raw_by_key.values():
            counter.update(raws)
        distribution = {value: count / total_runs for value, count in counter.items()}

    n_units_total = len(groups)
    full_judged_rows: list[list[int]] = []
    for raws in raw_by_key.values():
        if len(raws) != modal_k:
            continue
        if any(value not in (positive, negative) for value in raws):
            continue
        full_judged_rows.append([1 if value == positive else 0 for value in raws])

    n_units_used = len(full_judged_rows)
    share_units_used = (n_units_used / n_units_total) if n_units_total else None
    icc_single = icc_k = repeats_to_080 = None
    if full_judged_rows:
        icc_result = icc_2(full_judged_rows)
        if icc_result is not None:
            icc_single, icc_k = icc_result
            repeats_to_080 = spearman_brown_repeats(icc_single)

    return {
        "alpha": alpha,
        "alpha_judged_only": alpha_judged_only,
        "all_agree": _rate_or_none(rates, "all_agree"),
        "at_least_k_minus_1": _rate_or_none(rates, "at_least_k_minus_1"),
        "abstention_inconsistent": _rate_or_none(rates, "abstention_inconsistent"),
        "unclear_rate": unclear_rate,
        "unclear_inconsistent": unclear_inconsistent,
        "missing_rate": missing_rate,
        "distribution": distribution,
        "icc_single": icc_single,
        "icc_k": icc_k,
        "repeats_to_080": repeats_to_080,
        "n_units_used": n_units_used,
        "n_units_total": n_units_total,
        "share_units_used": share_units_used,
        "status": _status(alpha, icc_k, modal_k),
    }


def _dimension_field_stats(
    groups: Mapping[_UnitKey, list[Mapping[str, Any]]], *, strict: bool, modal_k: int,
) -> dict[str, Any]:
    coded_by_key: dict[_UnitKey, list[int | None]] = {
        key: [_extract_dimension(run, strict=strict) for run in runs] for key, runs in groups.items()
    }
    coded_units = list(coded_by_key.values())

    alpha = krippendorff_alpha(coded_units, level="ordinal")
    rates = agreement_rates(coded_units)

    total_runs = sum(len(values) for values in coded_by_key.values())
    missing_rate = (
        sum(1 for values in coded_by_key.values() for value in values if value is None) / total_runs
        if total_runs
        else None
    )

    distribution: dict[str, float] = {}
    if total_runs:
        counter: Counter[str] = Counter()
        for values in coded_by_key.values():
            for value in values:
                counter["missing" if value is None else str(value)] += 1
        distribution = {key: count / total_runs for key, count in counter.items()}

    return {
        "alpha": alpha,
        "alpha_judged_only": None,
        "all_agree": _rate_or_none(rates, "all_agree"),
        "at_least_k_minus_1": _rate_or_none(rates, "at_least_k_minus_1"),
        "abstention_inconsistent": _rate_or_none(rates, "abstention_inconsistent"),
        "unclear_rate": None,
        "unclear_inconsistent": None,
        "missing_rate": missing_rate,
        "distribution": distribution,
        "icc_single": None,
        "icc_k": None,
        "repeats_to_080": None,
        "n_units_used": 0,
        "n_units_total": len(groups),
        "share_units_used": None,
        "status": _status(alpha, None, modal_k),
    }


def _build_per_question(
    groups: Mapping[_UnitKey, list[Mapping[str, Any]]],
) -> dict[str, dict[str, Any]]:
    by_question: dict[str, dict[_UnitKey, list[Mapping[str, Any]]]] = {}
    for key, runs in groups.items():
        by_question.setdefault(key[1], {})[key] = runs

    result: dict[str, dict[str, Any]] = {}
    for question_id, question_groups in sorted(by_question.items()):
        fields: dict[str, Any] = {}
        for field_name in _KEY_FIELDS:
            units = [[_coded_choice(run, field_name) for run in runs] for runs in question_groups.values()]
            alpha = krippendorff_alpha(units, level="nominal")
            rates = agreement_rates(units)
            fields[field_name] = {
                "n_units": len(units),
                "alpha": alpha,
                "all_agree": _rate_or_none(rates, "all_agree"),
            }
        for field_name, strict in (("dimension_raw", False), ("dimension_strict", True)):
            units = [
                [_extract_dimension(run, strict=strict) for run in runs] for runs in question_groups.values()
            ]
            alpha = krippendorff_alpha(units, level="ordinal")
            rates = agreement_rates(units)
            fields[field_name] = {
                "n_units": len(units),
                "alpha": alpha,
                "all_agree": _rate_or_none(rates, "all_agree"),
            }
        result[question_id] = fields
    return result


# --- perturbation --------------------------------------------------------------


def _majority(coded: Sequence[str | None]) -> str | None:
    judged = [value for value in coded if value is not None]
    if not judged:
        return None
    ranked = Counter(judged).most_common()
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]


def _vote_share(raw: Sequence[str], *, positive: str, negative: str) -> float | None:
    positives = raw.count(positive)
    negatives = raw.count(negative)
    denom = positives + negatives
    return positives / denom if denom else None


def _build_perturbation(
    *,
    base_groups: Mapping[_UnitKey, list[Mapping[str, Any]]],
    perturb_runs: Mapping[str, Sequence[Mapping[str, Any]]] | None,
    perturb_manifest_keys: Sequence[_UnitKey] | None,
) -> dict[str, Any]:
    if not perturb_manifest_keys or not perturb_runs:
        return {"included": False}
    if not any(perturb_runs.get(variant) for variant in PERTURB_VARIANT_NAMES):
        return {"included": False}

    manifest_keys = list(perturb_manifest_keys)
    variants_out: dict[str, Any] = {}

    for variant_name in PERTURB_VARIANT_NAMES:
        runs = perturb_runs.get(variant_name) or []
        if not runs:
            variants_out[variant_name] = {"status": "skipped_no_runs"}
            continue

        variant_groups = _group_by_unit(runs)
        eligible_keys: list[_UnitKey] = []
        skipped_missing_base = 0
        skipped_missing_variant_runs = 0
        for key in manifest_keys:
            if not base_groups.get(key):
                skipped_missing_base += 1
                continue
            if not variant_groups.get(key):
                skipped_missing_variant_runs += 1
                continue
            eligible_keys.append(key)

        fields_out: dict[str, Any] = {}
        n_units = len(eligible_keys)
        for field_name in _KEY_FIELDS:
            positive, negative, _unclear = _CHOICE_FIELD_SPECS[field_name]
            base_majorities: list[str | None] = []
            variant_majorities: list[str | None] = []
            base_vote_shares: list[float | None] = []
            variant_vote_shares: list[float | None] = []
            for key in eligible_keys:
                base_raw = [_extract_choice(run, field_name) for run in base_groups[key]]
                variant_raw = [_extract_choice(run, field_name) for run in variant_groups[key]]
                base_majorities.append(_majority([None if v == "missing" else v for v in base_raw]))
                variant_majorities.append(_majority([None if v == "missing" else v for v in variant_raw]))
                base_vote_shares.append(_vote_share(base_raw, positive=positive, negative=negative))
                variant_vote_shares.append(_vote_share(variant_raw, positive=positive, negative=negative))

            both_defined = [
                (base, variant)
                for base, variant in zip(base_majorities, variant_majorities)
                if base is not None and variant is not None
            ]
            majority_agreement = (
                sum(1 for base, variant in both_defined if base == variant) / len(both_defined)
                if both_defined
                else None
            )
            alpha_two_raters = krippendorff_alpha(
                list(zip(base_majorities, variant_majorities)), level="nominal",
            )
            diffs = [
                abs(base - variant)
                for base, variant in zip(base_vote_shares, variant_vote_shares)
                if base is not None and variant is not None
            ]
            mean_abs_vote_share_diff = sum(diffs) / len(diffs) if diffs else None

            fields_out[field_name] = {
                "majority_agreement": majority_agreement,
                "alpha_two_raters": alpha_two_raters,
                "mean_abs_vote_share_diff": mean_abs_vote_share_diff,
                "n_units": n_units,
            }

        variants_out[variant_name] = {
            "n_units": n_units,
            "skipped_missing_base": skipped_missing_base,
            "skipped_missing_variant_runs": skipped_missing_variant_runs,
            "fields": fields_out,
        }

    return {"included": True, "variants": variants_out}


# --- cost/usage and failures ---------------------------------------------------

_USAGE_KEYS: tuple[str, ...] = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens")


def _usage_stats(runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    sums = dict.fromkeys(_USAGE_KEYS, 0)
    counts = dict.fromkeys(_USAGE_KEYS, 0)
    elapsed_total = 0.0
    elapsed_count = 0
    models: set[str] = set()
    efforts: set[str] = set()

    for run in runs:
        usage = run.get("usage") or {}
        for key in _USAGE_KEYS:
            value = usage.get(key)
            if isinstance(value, (int, float)):
                sums[key] += value
                counts[key] += 1
        elapsed = run.get("elapsed_seconds")
        if isinstance(elapsed, (int, float)):
            elapsed_total += elapsed
            elapsed_count += 1
        model = run.get("model")
        if model:
            models.add(model)
        effort = run.get("reasoning_effort")
        if effort:
            efforts.add(effort)

    means = {key: (sums[key] / counts[key] if counts[key] else None) for key in _USAGE_KEYS}
    return {
        "n_runs": len(runs),
        "sum": sums,
        "mean": means,
        "mean_elapsed_seconds": (elapsed_total / elapsed_count) if elapsed_count else None,
        "models": sorted(models),
        "reasoning_efforts": sorted(efforts),
    }


def _count_fake_runs(runs: Sequence[Mapping[str, Any]]) -> int:
    """Count runs stamped ``"fake": true`` (``--fake`` deterministic-stub
    calls, never a real provider) -- surfaced in the header so a report built
    from a smoke run is never mistaken for real provider data."""

    return sum(1 for run in runs if run.get("fake") is True)


def _failure_stats(failures: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_variant: dict[str, Counter[str]] = {}
    for entry in failures:
        variant = str(entry.get("variant", "unknown"))
        code = str(entry.get("code", "unknown"))
        by_variant.setdefault(variant, Counter())[code] += 1
    return {
        "total": sum(sum(counter.values()) for counter in by_variant.values()),
        "by_variant": {variant: dict(counter) for variant, counter in sorted(by_variant.items())},
    }


# --- top-level report ----------------------------------------------------------


def build_report(
    *,
    contract_version: str,
    rubric_version: str,
    rubric_digest: str,
    scope: str,
    base_runs: Sequence[Mapping[str, Any]],
    scope_respondent_ids: Sequence[str] | None = None,
    perturb_runs: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    perturb_manifest_keys: Sequence[_UnitKey] | None = None,
    failures: Sequence[Mapping[str, Any]] = (),
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Build the JSON-ready reliability report (PRD R8, AC9).

    ``base_runs``/``perturb_runs`` are every cached run payload for the
    loaded rubric version's ``base``/perturbation variants
    (``signal_cache.iter_runs`` output) -- every one is checked against
    ``rubric_digest`` first (:class:`RubricDigestMismatch`, AC4/AC9).
    ``scope="pilot"`` restricts the overview/per-question sections to
    ``scope_respondent_ids`` (the pilot manifest); ``scope="full"`` uses every
    base run. The perturbation section always compares against the *full*
    (unrestricted) base runs for the perturb-manifest units, independent of
    ``scope`` -- the perturb sample is seeded separately from the pilot/full
    split (design.md "Unit selection and stages").
    """

    if scope not in ("pilot", "full"):
        raise ValueError(f"unknown scope: {scope!r}; expected 'pilot' or 'full'")
    if scope == "pilot" and scope_respondent_ids is None:
        raise ValueError("scope='pilot' requires scope_respondent_ids")

    _validate_digests(base_runs, rubric_digest=rubric_digest, variant="base")
    for variant_name, runs in (perturb_runs or {}).items():
        _validate_digests(runs, rubric_digest=rubric_digest, variant=variant_name)

    if scope == "pilot":
        allowed = set(scope_respondent_ids or ())
        scoped_runs = [run for run in base_runs if run["respondent_id"] in allowed]
    else:
        scoped_runs = list(base_runs)

    groups = _group_by_unit(scoped_runs)
    full_base_groups = _group_by_unit(base_runs)
    modal_k = _modal_length(groups)

    overview: dict[str, Any] = {}
    for field_name in _KEY_FIELDS:
        positive, negative, unclear = _CHOICE_FIELD_SPECS[field_name]
        overview[field_name] = _choice_field_stats(
            groups, field_name, positive=positive, negative=negative, unclear=unclear, modal_k=modal_k,
        )
    overview["dimension_raw"] = _dimension_field_stats(groups, strict=False, modal_k=modal_k)
    overview["dimension_strict"] = _dimension_field_stats(groups, strict=True, modal_k=modal_k)

    per_question = _build_per_question(groups)

    key_statuses = {field: overview[field]["status"] for field in _KEY_FIELDS}
    if all(status == "reliable" for status in key_statuses.values()):
        reliability_verdict = "reliable"
    else:
        reliability_verdict = "not reliable: " + ", ".join(
            f"{field}={key_statuses[field]}" for field in _KEY_FIELDS
        )

    perturbation = _build_perturbation(
        base_groups=full_base_groups, perturb_runs=perturb_runs, perturb_manifest_keys=perturb_manifest_keys,
    )

    usage: dict[str, Any] = {"base": _usage_stats(scoped_runs)}
    for variant_name, runs in (perturb_runs or {}).items():
        usage[variant_name] = _usage_stats(list(runs))

    models: set[str] = set()
    efforts: set[str] = set()
    for stats in usage.values():
        models.update(stats["models"])
        efforts.update(stats["reasoning_efforts"])

    fake_runs = _count_fake_runs(scoped_runs) + sum(
        _count_fake_runs(runs) for runs in (perturb_runs or {}).values()
    )

    return {
        "header": {
            "contract_version": contract_version,
            "rubric_version": rubric_version,
            "rubric_digest": rubric_digest,
            "scope": scope,
            "k": modal_k,
            "n_units": len(groups),
            "n_runs": len(scoped_runs),
            "models": sorted(models),
            "reasoning_efforts": sorted(efforts),
            "generated_at": generated_at,
            # Count of runs (across this report's scoped base runs and every
            # perturbation variant) stamped ``"fake": true`` -- a --fake smoke
            # run must never be mistaken for real provider data (known defect).
            "fake_runs": fake_runs,
        },
        "overview": overview,
        "per_question": per_question,
        "reliability_verdict": reliability_verdict,
        "reliability_threshold": RELIABILITY_THRESHOLD_TEXT,
        "perturbation": perturbation,
        "usage": usage,
        "failures": _failure_stats(failures),
    }


# --- markdown rendering ---------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def render_markdown(report: Mapping[str, Any]) -> str:
    """Short markdown summary (PRD R8): header, overview, per-question,
    perturbation, cost, and failures tables. Never includes anything from
    ``report`` beyond what :func:`build_report` itself already restricts to
    ids/counts/statistics -- no evidence spans, raw responses, answer or
    paraphrase text, or respondent ids reach this renderer either.
    """

    header = report["header"]
    fake_runs = header.get("fake_runs", 0)
    lines = [
        "# Element-signal labeler reliability report",
        "",
        f"- contract: {header['contract_version']}",
        f"- rubric: {header['rubric_version']} ({header['rubric_digest']})",
        f"- scope: {header['scope']}",
        f"- k (modal repeats): {header['k']}",
        f"- units: {header['n_units']}, runs: {header['n_runs']}",
        f"- models: {', '.join(header['models']) or 'n/a'}",
        f"- reasoning efforts: {', '.join(header['reasoning_efforts']) or 'n/a'}",
        f"- generated at: {header.get('generated_at') or 'n/a'}",
        f"- fake runs: {fake_runs}",
    ]
    if fake_runs:
        lines.extend(
            [
                "",
                f"**WARNING: this report includes {fake_runs} run(s) produced by `--fake` "
                "(deterministic stub) calls, not a real provider -- do not use for reliability conclusions.**",
            ]
        )
    lines.extend(
        [
            "",
            f"**Verdict: {report['reliability_verdict']}**",
            "",
            f"Threshold: {report['reliability_threshold']}",
            "",
            "## Overview",
            "",
            "| field | alpha | alpha_judged_only | all_agree | at_least_k_minus_1 | icc_single | icc_k | "
            "icc_units_share | repeats_to_080 | unclear_rate | unclear_inconsistent | missing_rate | status |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for field_name in _ALL_FIELDS:
        stats = report["overview"][field_name]
        lines.append(
            "| {field} | {alpha} | {ajo} | {agree} | {k1} | {icc1} | {icck} | {units_share} | {rep} | {unc} | {unci} | {miss} | {status} |".format(
                field=field_name,
                alpha=_fmt(stats["alpha"]),
                ajo=_fmt(stats["alpha_judged_only"]),
                agree=_fmt(stats["all_agree"]),
                k1=_fmt(stats["at_least_k_minus_1"]),
                icc1=_fmt(stats["icc_single"]),
                icck=_fmt(stats["icc_k"]),
                units_share=_fmt(stats["share_units_used"]),
                rep=_fmt(stats["repeats_to_080"]),
                unc=_fmt(stats["unclear_rate"]),
                unci=_fmt(stats["unclear_inconsistent"]),
                miss=_fmt(stats["missing_rate"]),
                status=stats["status"],
            )
        )

    lines.extend(["", "## Per-question alpha (key fields)", "", "| question | " + " | ".join(_KEY_FIELDS) + " |",
                  "| --- | " + " | ".join("---" for _ in _KEY_FIELDS) + " |"])
    for question_id, fields in sorted(report["per_question"].items()):
        row = " | ".join(_fmt(fields[field_name]["alpha"]) for field_name in _KEY_FIELDS)
        lines.append(f"| {question_id} | {row} |")

    lines.extend(["", "## Perturbation", ""])
    perturbation = report["perturbation"]
    if not perturbation.get("included"):
        lines.append("(no perturbation runs yet)")
    else:
        lines.extend(
            [
                "| variant | field | majority_agreement | alpha_two_raters | mean_abs_vote_share_diff | n_units |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for variant_name, variant_report in perturbation["variants"].items():
            if variant_report.get("status") == "skipped_no_runs":
                lines.append(f"| {variant_name} | (skipped: no runs) | | | | |")
                continue
            for field_name in _KEY_FIELDS:
                field_stats = variant_report["fields"][field_name]
                lines.append(
                    f"| {variant_name} | {field_name} | {_fmt(field_stats['majority_agreement'])} | "
                    f"{_fmt(field_stats['alpha_two_raters'])} | {_fmt(field_stats['mean_abs_vote_share_diff'])} | "
                    f"{field_stats['n_units']} |"
                )

    lines.extend(
        [
            "",
            "## Cost",
            "",
            "| variant | n_runs | mean input | mean cached | mean output | mean reasoning | mean elapsed_s |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for variant_name, stats in report["usage"].items():
        mean = stats["mean"]
        lines.append(
            f"| {variant_name} | {stats['n_runs']} | {_fmt(mean['input_tokens'])} | "
            f"{_fmt(mean['cached_input_tokens'])} | {_fmt(mean['output_tokens'])} | "
            f"{_fmt(mean['reasoning_tokens'])} | {_fmt(stats['mean_elapsed_seconds'])} |"
        )

    failures = report["failures"]
    lines.extend(["", "## Failures", "", f"- total: {failures['total']}", ""])
    if failures["by_variant"]:
        lines.extend(["| variant | code | count |", "| --- | --- | --- |"])
        for variant_name, codes in failures["by_variant"].items():
            for code, count in sorted(codes.items()):
                lines.append(f"| {variant_name} | {code} | {count} |")

    return "\n".join(lines) + "\n"
