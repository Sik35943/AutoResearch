"""Exact rational decision and interval-separation helpers (§16.1, §24, §27, Appendix C)."""

from fractions import Fraction
from itertools import product


def _as_fraction(value: Fraction | int | str) -> Fraction:
    return value if isinstance(value, Fraction) else Fraction(value)


def interval_separation_gap(
    i1: tuple[Fraction | int | str, Fraction | int | str],
    i2: tuple[Fraction | int | str, Fraction | int | str],
) -> Fraction:
    """Return max(0, l1 - u2, l2 - u1) for two closed intervals [l1, u1] and [l2, u2]."""
    l1, u1 = _as_fraction(i1[0]), _as_fraction(i1[1])
    l2, u2 = _as_fraction(i2[0]), _as_fraction(i2[1])
    if l1 > u1 or l2 > u2:
        raise ValueError("Invalid interval: lower bound exceeds upper bound")
    return max(Fraction(0), l1 - u2, l2 - u1)


def rank_distinguishing_actions(candidates: list[dict]) -> list[dict]:
    """Rank feasible actions with matching unit, cost rule, and error rule by separation gap.

    Refuses to fabricate a fake cross-unit scalar score when units/rules differ (§16.1).
    Each candidate dict has keys: action_id, intervals (dict[hyp_id, (lo, hi)]), unit,
    optional cost_key, error_rule, feasible (bool, default True).
    """
    if not candidates:
        return []
    units = {c.get("unit", "") for c in candidates}
    cost_rules = {c.get("cost_key", "equal") for c in candidates}
    error_rules = {c.get("error_rule", "bounded_abs") for c in candidates}
    if len(units) > 1 or len(cost_rules) > 1 or len(error_rules) > 1:
        raise ValueError(
            "Cannot directly compare actions with different units, cost rules, or error rules"
        )
    ranked = []
    for item in candidates:
        if not item.get("feasible", True):
            continue
        intervals = item.get("intervals") or {}
        keys = list(intervals.keys())
        if len(keys) < 2:
            gap = Fraction(0)
        else:
            # Minimum separation across the target hypothesis pair(s).
            pair_gaps = [
                interval_separation_gap(intervals[keys[i]], intervals[keys[j]])
                for i in range(len(keys))
                for j in range(i + 1, len(keys))
            ]
            gap = min(pair_gaps)
        ranked.append({**item, "separation_gap": gap, "distinguishes": gap > 0})
    ranked.sort(key=lambda entry: entry["separation_gap"], reverse=True)
    return ranked


def bounded_two_height_depth_interval(
    delta: Fraction | int | str,
    a_hat: Fraction | int | str,
    c_hat: Fraction | int | str,
    err_bound: Fraction | int | str,
) -> tuple[Fraction, Fraction] | None:
    """Exact feasible depth interval for h = delta * c / (a - c) under |error| <= err_bound.

    Conservatively returns None when the error box permits a <= c or c <= 0 (§24.2, Appendix C).
    """
    d = _as_fraction(delta)
    a = _as_fraction(a_hat)
    c = _as_fraction(c_hat)
    e = _as_fraction(err_bound)
    if d <= 0 or e < 0:
        raise ValueError("delta must be positive and err_bound non-negative")
    if a - c <= 2 * e or c <= e:
        return None
    corners = [
        d * (c + t) / (a + s - c - t) for s, t in product((-e, e), repeat=2)
    ]
    lo = d * (c - e) / (a - c + 2 * e)
    hi = d * (c + e) / (a - c - 2 * e)
    if (lo, hi) != (min(corners), max(corners)):
        raise ValueError("Monotonicity check failed against error-box corners")
    return lo, hi


def classify_observation(
    y_obs: Fraction | int | str,
    predicted_means: list[Fraction | int | str] | tuple[Fraction | int | str, ...],
    err_bound: Fraction | int | str,
) -> tuple[int, ...]:
    """Return 1-based indices of hypotheses compatible with y_obs within ±err_bound.

    Returns () when no hypothesis is compatible — never forces the closest candidate (§27.3).
    """
    y = _as_fraction(y_obs)
    e = _as_fraction(err_bound)
    if e < 0:
        raise ValueError("err_bound must be non-negative")
    return tuple(
        i
        for i, mu in enumerate(predicted_means, 1)
        if abs(_as_fraction(mu) - y) <= e
    )
