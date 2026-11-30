"""Reliability statistics for the element-signal labeler (PRD R8, R9; AC5).

See ``.trellis/tasks/10-06-element-signal-labeler/{prd,design}.md`` ("Statistics").
Pure functions only -- stdlib only, no I/O, no new dependency -- so the labeler
runner and report scripts can both import this without pulling in any provider
or filesystem plumbing. Every function treats "raters" as repeated provider
runs (or, for ``icc_2``, repeated judges in the classic sense) rating the same
fixed set of units (answers or vote shares); ``None`` always means "that run
produced no judgement for this unit", never a value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import ceil
from typing import Any

__all__ = [
    "agreement_rates",
    "icc_2",
    "krippendorff_alpha",
    "spearman_brown",
    "spearman_brown_repeats",
]

_LEVELS = ("nominal", "ordinal", "interval")


def _delta_function(level: str, marginal: Mapping[Any, float]):
    """Return ``delta(c, k)``, the per-level squared-difference metric.

    ``marginal`` is the (pairable-weighted) total occurrence of each category,
    already computed from the coincidence matrix; the ordinal metric needs it
    to weigh the "distance" between categories by how much data separates
    them, not just their rank.
    """

    if level == "nominal":
        return lambda c, k: 0.0 if c == k else 1.0
    if level == "interval":
        return lambda c, k: (c - k) ** 2

    # Ordinal: distance between categories c and k is the squared count of
    # pairable values lying strictly between them (plus half of c's and k's
    # own counts), per Krippendorff's ordinal difference function.
    sorted_categories = sorted(marginal)
    index = {category: position for position, category in enumerate(sorted_categories)}
    prefix: list[float] = []
    running = 0.0
    for category in sorted_categories:
        running += marginal[category]
        prefix.append(running)

    def ordinal_delta(c: Any, k: Any) -> float:
        if c == k:
            return 0.0
        i, j = index[c], index[k]
        if i > j:
            i, j = j, i
        below = prefix[i - 1] if i > 0 else 0.0
        range_sum = prefix[j] - below
        return (range_sum - (marginal[c] + marginal[k]) / 2.0) ** 2

    return ordinal_delta


def krippendorff_alpha(units: Sequence[Sequence[Any]], level: str = "nominal") -> float | None:
    """Krippendorff's alpha for repeated runs (raters) judging the same units.

    ``units`` holds one sequence per unit; within it, one value per run, with
    ``None`` meaning that run produced no judgement for this unit. Units may
    carry different numbers of runs (a cache can resume at different ``k``).

    ``level`` selects the difference function used by the coincidence-matrix
    formulation: ``"nominal"`` (0/1, values may be any hashable, e.g. the
    strength/value choice strings), ``"ordinal"`` (rank-based on observed
    marginal frequencies; values must be mutually orderable, e.g. dimension
    1-4), or ``"interval"`` (squared difference; values must be numbers).
    Raises ``ValueError`` for any other level.

    Returns ``None`` when no unit has at least two non-missing values
    (nothing pairable to compare), or when the expected disagreement is zero
    (every pairable value across the data is identical). Alpha is
    mathematically undefined in that case, not "perfect agreement" -- callers
    should report this as "n/a", never as 1.0.
    """

    if level not in _LEVELS:
        raise ValueError(f"unknown level: {level!r}; expected one of {_LEVELS}")

    pairable_units = [[value for value in unit if value is not None] for unit in units]
    pairable_units = [values for values in pairable_units if len(values) >= 2]
    if not pairable_units:
        return None

    # Coincidence matrix: every ordered pair of distinct run-positions within a
    # unit contributes 1/(m-1) to the (value_i, value_j) cell, including the
    # diagonal when a unit has repeated values.
    coincidence: dict[tuple[Any, Any], float] = {}
    for values in pairable_units:
        m = len(values)
        weight = 1.0 / (m - 1)
        for i in range(m):
            for j in range(m):
                if i == j:
                    continue
                key = (values[i], values[j])
                coincidence[key] = coincidence.get(key, 0.0) + weight

    marginal: dict[Any, float] = {}
    for (category, _other), value in coincidence.items():
        marginal[category] = marginal.get(category, 0.0) + value

    n = sum(marginal.values())
    if n < 2:
        return None

    delta = _delta_function(level, marginal)

    observed_disagreement = sum(value * delta(c, k) for (c, k), value in coincidence.items())
    categories = list(marginal)
    expected_disagreement = sum(
        marginal[c] * marginal[k] * delta(c, k) for c in categories for k in categories
    )

    do = observed_disagreement / n
    de = expected_disagreement / (n * (n - 1))
    if de == 0:
        return None
    return 1.0 - do / de


def icc_2(matrix: Sequence[Sequence[float]]) -> tuple[float, float] | None:
    """Two-way random-effects, absolute-agreement ICC (Shrout & Fleiss 1979).

    ``matrix`` is n targets x k raters, complete (no missing values). Returns
    ``(ICC(2,1), ICC(2,k))`` -- the single-rater and the k-rater-average
    reliability -- or ``None`` when there are fewer than two targets or raters,
    or when a denominator is zero (e.g. no variance across raters or targets).

    Raises ``ValueError`` for ragged rows or any ``None`` entry: this function
    never silently drops missing data, unlike ``krippendorff_alpha``.
    """

    rows = [list(row) for row in matrix]
    n = len(rows)
    if n == 0:
        return None
    k = len(rows[0])
    for row in rows:
        if len(row) != k:
            raise ValueError("matrix rows must all have the same length")
        for value in row:
            if value is None:
                raise ValueError("matrix must not contain missing values")

    if n < 2 or k < 2:
        return None

    grand_mean = sum(sum(row) for row in rows) / (n * k)
    row_means = [sum(row) / k for row in rows]
    col_means = [sum(rows[i][j] for i in range(n)) / n for j in range(k)]

    ss_total = sum((rows[i][j] - grand_mean) ** 2 for i in range(n) for j in range(k))
    ss_rows = k * sum((mean - grand_mean) ** 2 for mean in row_means)
    ss_cols = n * sum((mean - grand_mean) ** 2 for mean in col_means)
    ss_error = ss_total - ss_rows - ss_cols

    ms_rows = ss_rows / (n - 1)
    ms_cols = ss_cols / (k - 1)
    ms_error = ss_error / ((n - 1) * (k - 1))

    denom_1 = ms_rows + (k - 1) * ms_error + k * (ms_cols - ms_error) / n
    denom_k = ms_rows + (ms_cols - ms_error) / n
    if denom_1 == 0 or denom_k == 0:
        return None

    icc_1 = (ms_rows - ms_error) / denom_1
    icc_k = (ms_rows - ms_error) / denom_k
    return icc_1, icc_k


def spearman_brown(single_reliability: float, k: int) -> float:
    """Spearman-Brown prophecy: predicted reliability of a ``k``-repeat
    average given the single-repeat reliability ``single_reliability``."""

    r1 = single_reliability
    return (k * r1) / (1.0 + (k - 1) * r1)


def spearman_brown_repeats(single_reliability: float, target: float = 0.80) -> int | None:
    """Repeats needed (via Spearman-Brown) to raise ``single_reliability`` to
    ``target`` by averaging, rounded up to a whole number of repeats.

    Returns ``None`` when ``single_reliability`` <= 0: averaging more copies of
    a non-positive single-repeat reliability can never reach a positive
    target. Returns 1 when ``single_reliability`` already meets or exceeds
    ``target`` (no further averaging needed).
    """

    r1 = single_reliability
    if r1 <= 0:
        return None
    if r1 >= target:
        return 1
    repeats = target * (1 - r1) / (r1 * (1 - target))
    # Snap to the nearest integer first: float arithmetic can land a hair
    # above a whole number of repeats (e.g. 4.000000000000001), which would
    # otherwise round up to one extra repeat than the formula actually implies.
    rounded = round(repeats)
    if abs(repeats - rounded) < 1e-9:
        repeats = rounded
    return max(1, ceil(repeats))


def agreement_rates(units: Sequence[Sequence[Any]]) -> dict[str, float | int]:
    """Simple per-unit agreement rates across repeated runs.

    ``units`` holds one sequence per unit; within it, one value per run, with
    ``None`` meaning that run produced no judgement. A unit with no non-missing
    value at all (every run abstained) carries no signal and is excluded from
    every rate below, not just counted as zero agreement -- this is a
    judgement call: such a unit says nothing about whether the runs that *did*
    judge agree with each other.

    Returns a dict:
    - ``n_units``: count of units with at least one non-missing value --
      the denominator for every rate below.
    - ``all_agree``: share of those units whose runs are *all* non-missing and
      identical.
    - ``at_least_k_minus_1``: share of those units where the most common value
      -- counting ``None`` as its own value, unlike ``all_agree`` -- occurs in
      at least ``k - 1`` of the unit's ``k`` runs.
    - ``abstention_inconsistent``: share of those units where some but not all
      runs are ``None`` (partial abstention, as opposed to a unanimous
      judgement or a unanimous abstention).
    """

    answered_units = [unit for unit in units if any(value is not None for value in unit)]
    n_units = len(answered_units)
    if n_units == 0:
        return {
            "n_units": 0,
            "all_agree": 0.0,
            "at_least_k_minus_1": 0.0,
            "abstention_inconsistent": 0.0,
        }

    all_agree_count = 0
    majority_count = 0
    inconsistent_count = 0
    for unit in answered_units:
        non_missing = [value for value in unit if value is not None]
        has_missing = len(non_missing) < len(unit)
        if has_missing:
            inconsistent_count += 1
        elif len(set(non_missing)) == 1:
            all_agree_count += 1

        counts: dict[Any, int] = {}
        for value in unit:
            counts[value] = counts.get(value, 0) + 1
        if max(counts.values()) >= len(unit) - 1:
            majority_count += 1

    return {
        "n_units": n_units,
        "all_agree": all_agree_count / n_units,
        "at_least_k_minus_1": majority_count / n_units,
        "abstention_inconsistent": inconsistent_count / n_units,
    }
