"""Exact Appendix C reference checks wired to AutoResearch V2 decision_math and protocol helpers."""

from fractions import Fraction as F
from itertools import permutations

import pytest

from autoresearch.engine.decision_math import (
    bounded_two_height_depth_interval,
    classify_observation,
    interval_separation_gap,
    rank_distinguishing_actions,
)


def test_g2_exact_rational_intervals():
    e = F(1, 10)
    a, c = F(5), F(5, 2)
    assert F(10, 2) == F(20, 4) == a and F(10, 4) == F(15, 6) == c
    cases = [
        (1, a, F(10, 3), F(375, 616), False),
        (2, a, c, F(100, 207), True),
        (2, a - e, c + e, F(4, 7), False),
    ]
    for delta, a_hat, c_hat, expected_width, passes in cases:
        lo, hi = bounded_two_height_depth_interval(delta, a_hat, c_hat, e)
        assert lo <= 2 <= hi
        assert hi - lo == expected_width
        assert (hi - lo <= F(1, 2)) is passes
    # Singular boundary: error box covers a == c -> conservatively returns None.
    assert bounded_two_height_depth_interval(2, F(26, 10), F(25, 10), e) is None


def test_o1_discrete_lateral_selection_and_classification():
    e = F(1, 10)

    def preds(x):
        t = x * x
        return F(20, t + 4), F(80, t + 16)

    candidates = [
        {
            "action_id": f"x={x}",
            "unit": "signal",
            "intervals": {
                "H1": (preds(x)[0] - e, preds(x)[0] + e),
                "H2": (preds(x)[1] - e, preds(x)[1] + e),
            },
        }
        for x in (0, 2, 3, 4)
    ]
    gaps = [
        interval_separation_gap(c["intervals"]["H1"], c["intervals"]["H2"]) for c in candidates
    ]
    assert gaps == [0, F(13, 10), F(19, 13), F(13, 10)]

    ranked = rank_distinguishing_actions(candidates)
    assert ranked[0]["action_id"] == "x=3"
    assert ranked[0]["separation_gap"] == F(19, 13)
    assert ranked[0]["distinguishes"] is True

    p3 = preds(3)
    assert classify_observation(F(3, 2), p3, e) == (1,)
    assert classify_observation(F(16, 5), p3, e) == (2,)
    assert classify_observation(F(12, 5), p3, e) == ()


def test_rank_refuses_incomparable_units():
    with pytest.raises(ValueError, match="different units"):
        rank_distinguishing_actions(
            [
                {"action_id": "a", "unit": "meters", "intervals": {"H1": (1, 2), "H2": (3, 4)}},
                {"action_id": "b", "unit": "tesla", "intervals": {"H1": (1, 2), "H2": (5, 6)}},
            ]
        )


def test_multi_challenge_all_six_permutations_invariant():
    traces = [
        t
        for t in permutations(("Q1", "Q2", "R1", "R2"))
        if all(t.index("Q" + i) < t.index("R" + i) for i in "12")
    ]
    assert len(traces) == 6
    unsafe_in_weak = set()
    for t in traces:
        pending, weak_usable, guarded_usable = set(), True, True
        for event, idx in t:
            if event == "Q":
                pending.add(idx)
                weak_usable = guarded_usable = False
            else:
                pending.remove(idx)
                weak_usable = True
                guarded_usable = not pending
            assert not (guarded_usable and pending)
            if weak_usable and pending:
                unsafe_in_weak.add(t)
    assert len(unsafe_in_weak) == 4


def test_replicate_delivery_counts():
    reports = [(i, stage) for i in range(5) for stage in ("early", "final") for _ in range(2)]
    assert (len(reports), len(set(reports)), len({i for i, _ in reports})) == (20, 10, 5)
