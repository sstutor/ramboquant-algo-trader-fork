"""Exact, spot-stable payoff breakevens (2026-12).

Before: the expiry curve was 51 evenly spaced spots re-centred on live spot,
and breakevens were linear interpolations between grid points, so they
shifted on every tick whenever a strike kink sat between two grid points.

Now: `multileg_breakevens()` root-finds the real expiry P&L function (with
every strike as a knot, plus slope-based tails), and `payoff_spot_grid()`
puts strikes and breakevens on the chart's spot axis.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.api.algo.derivatives import (
    find_breakevens,
    multileg_breakevens,
    multileg_expiry_pnl,
    multileg_intermediate_curves,
    multileg_payoff_curve,
    payoff_kink_spots,
    payoff_spot_grid,
)
from backend.api.routes.options import _strategy_compute_curves


def _opt(K, opt, qty, price, T=0.05, sigma=0.2, **kw):
    return {"kind": "opt", "strike": K, "opt_type": opt, "qty": qty,
            "entry_price": price, "T_years": T, "sigma": sigma, **kw}


BULL_CALL = [_opt(120000, "CE", 1, 2000), _opt(125000, "CE", -1, 800)]
BOTH_LONG = [_opt(120000, "CE", 1, 2000), _opt(125000, "CE", 1, 800)]
SPOTS = [118000.0, 120500.0, 121337.7, 122500.0, 123950.25, 126000.0]


class TestWorkedExamples:
    @pytest.mark.parametrize("S", SPOTS)
    def test_bull_call_spread_breakeven_is_121200_at_any_spot(self, S):
        assert multileg_breakevens(BULL_CALL, S=S, span_pct=0.06) == [121200.0]

    @pytest.mark.parametrize("S", SPOTS)
    def test_both_long_breakeven_is_122800_at_any_spot(self, S):
        assert multileg_breakevens(BOTH_LONG, S=S, span_pct=0.06) == [122800.0]

    def test_single_long_call_is_strike_plus_premium(self):
        assert multileg_breakevens([_opt(24500, "CE", 50, 120)], S=24400) == [24620.0]

    def test_single_long_put_is_strike_minus_premium(self):
        assert multileg_breakevens([_opt(24500, "PE", 50, 120)], S=24600) == [24380.0]

    def test_iron_condor_two_breakevens(self):
        ic = [_opt(24000, "PE", 1, 50), _opt(24200, "PE", -1, 100),
              _opt(24800, "CE", -1, 90), _opt(25000, "CE", 1, 40)]
        # net credit 100 → 24200-100, 24800+100
        assert multileg_breakevens(ic, S=24500) == [24100.0, 24900.0]

    def test_futures_breakeven_is_entry(self):
        fut = [{"kind": "fut", "qty": 2, "entry_price": 6500.0}]
        assert multileg_breakevens(fut, S=6600) == [6500.0]

    def test_no_breakeven_when_always_profitable_or_losing(self):
        # Long call bought for 0: never below zero → touching zero along the
        # flat stretch reports its edge only, never a forest of points.
        assert len(multileg_breakevens([_opt(100, "CE", 1, 0)], S=100)) <= 1
        # Deep debit that can never pay back inside sane range: long call
        # with zero slope region and loss — still exactly one BE (K+prem).
        assert multileg_breakevens([_opt(100, "CE", 1, 5)], S=100) == [105.0]


class TestSpotStability:
    def test_old_grid_interpolation_wobbled_new_does_not(self):
        """Linear interpolation on a re-centred 51-point grid moves when a
        kink sits between grid points; the root-finder does not."""
        # Cheap long call: BE (24530) sits within one grid step (~98) of
        # the strike kink, the case where grid interpolation goes wrong.
        ic = [_opt(24500, "CE", 1, 30)]
        legacy, exact = set(), set()
        for S in np.linspace(24400, 24600, 23):
            grid = np.linspace(S * 0.9, S * 1.1, 51)
            vals = multileg_expiry_pnl(ic, grid)
            curve = [{"spot": float(x), "expiry_value": float(v)} for x, v in zip(grid, vals)]
            legacy.add(tuple(find_breakevens(curve)))
            exact.add(tuple(multileg_breakevens(ic, S=float(S))))
        assert len(legacy) > 1, "fixture should reproduce the old wobble"
        assert exact == {(24530.0,)}

    def test_calendar_breakevens_do_not_move_with_spot(self):
        cal = [_opt(24500, "CE", -1, 200, T=0.02), _opt(24500, "CE", 1, 350, T=0.1)]
        got = {tuple(multileg_breakevens(cal, S=S, span_pct=0.06, eval_T=0.02))
               for S in (24300.0, 24500.0, 24700.0)}
        assert len(got) == 1
        (bes,) = got
        assert len(bes) == 2
        # Each is a true zero of the IV-dependent expiry P&L.
        for be in bes:
            assert abs(float(multileg_expiry_pnl(cal, [be], eval_T=0.02)[0])) < 0.05


class TestTails:
    def test_breakeven_right_of_window_found(self):
        # Long 30000 CE, spot 24500, ±5% window → BE 30500 is far outside.
        assert multileg_breakevens([_opt(30000, "CE", 1, 500)], S=24500, span_pct=0.05) == [30500.0]

    def test_breakeven_left_of_window_found(self):
        assert multileg_breakevens([_opt(20000, "PE", -1, 500)], S=24500, span_pct=0.05) == [19500.0]

    def test_slope_away_from_zero_gives_no_tail_root(self):
        # Short call, credit 100, spot far below: right tail goes more
        # negative, left side is flat +100 → single BE at K+credit.
        assert multileg_breakevens([_opt(25000, "CE", -1, 100)], S=24000) == [25100.0]


class TestMcxScaleRatio:
    def test_scale_ratio_maps_strike_into_chart_spot(self):
        """Cross-month MCX leg: leg spot = chart spot × scale_ratio, so the
        kink and BE in chart terms are divided by the ratio."""
        leg = _opt(126000, "CE", 1, 2000, scale_ratio=1.02, is_mcx=True)
        assert payoff_kink_spots([leg]) == [pytest.approx(126000 / 1.02)]
        assert multileg_breakevens([leg], S=122000, span_pct=0.05) == [round(128000 / 1.02, 2)]


class TestSpotGrid:
    def test_grid_contains_strikes_and_breakevens_inside_window(self):
        g = payoff_spot_grid(BULL_CALL, S=121337.7, span_pct=0.05, points=51)
        assert np.all(np.diff(g) > 0)
        for x in (120000.0, 125000.0, 121200.0):
            assert np.any(np.isclose(g, x))
        assert g[0] == pytest.approx(121337.7 * 0.95)
        assert g[-1] == pytest.approx(121337.7 * 1.05)

    def test_window_unchanged_when_no_strike_inside(self):
        g = payoff_spot_grid([_opt(30000, "CE", 1, 500)], S=24500, span_pct=0.05, points=51)
        assert len(g) == 51

    def test_curve_hits_zero_exactly_at_breakeven(self):
        curve = multileg_payoff_curve(BULL_CALL, S=121337.7, span_pct=0.05)
        at_be = [p for p in curve if p["spot"] == 121200.0]
        assert at_be and at_be[0]["expiry_value"] == 0.0
        # Curve-based interpolation now agrees with the exact answer.
        assert find_breakevens(curve) == [121200.0]

    def test_slices_share_the_payoff_axis(self):
        curve = multileg_payoff_curve(BULL_CALL, S=121337.7, span_pct=0.05)
        slices = multileg_intermediate_curves(BULL_CALL, S=121337.7, span_pct=0.05,
                                              time_slices=2)
        assert all(len(sl["values"]) == len(curve) for sl in slices)

    def test_compute_curves_returns_aligned_arrays(self):
        curve, slices, *_ = _strategy_compute_curves(
            BULL_CALL, 121337.7, 0.05, 51, 2, 0.05, 3.0)
        assert all(len(sl["values"]) == len(curve) for sl in slices)
        curve2, slices2, *_ = _strategy_compute_curves(
            BULL_CALL, 121337.7, 0.05, 51, 2, 0.05, 3.0, as_of_days=5.0, current_dte_days=18.0)
        assert len(curve2) == len(curve)
        assert all(len(sl["values"]) == len(curve2) for sl in slices2)
