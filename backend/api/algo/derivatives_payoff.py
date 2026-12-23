"""Payoff-curve, intermediate-curve, breakeven, probability-of-profit and extremes helpers.

Extracted verbatim from backend/api/algo/derivatives.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

from typing import Optional

import numpy as np
from backend.api.algo.derivatives_math import DEFAULT_IV, DEFAULT_RISK_FREE, _black_76_vec, _black_scholes_vec, prob_above


def payoff_curve(*, S: float, K: float, T_years: float, r: float,
                 sigma: float, opt_type: str, qty: int,
                 entry_price: float, span_pct: float = 0.10,
                 points: int = 51, is_mcx: bool = False) -> list[dict]:
    """
    Build a list of {spot, today_value, expiry_value} entries spanning
    ±span_pct around the current spot. `today_value` uses Black-Scholes
    (current DTE + IV); `expiry_value` is the intrinsic payoff. Both are
    P&L for the WHOLE position (already multiplied by qty), net of
    `entry_price * qty`, so they read as "money you'd make/lose" rather
    than "what the option's worth".

    `is_mcx` (MCX commodity underlying — `S` is a futures contract
    price, not cash spot) selects `_black_76_vec()` instead of
    `_black_scholes_vec()` for `today_value`. Defaults to False so
    non-MCX callers are byte-identical to before this parameter existed.

    Used by the /admin/options payoff chart — the operator sees today's
    curve (with time value) sitting above the expiry curve (intrinsic),
    converging as DTE → 0.
    """
    if S <= 0 or qty == 0 or points < 2:
        return []
    S_grid = np.linspace(S * (1.0 - span_pct), S * (1.0 + span_pct), points)
    cost   = entry_price * qty   # signed
    vec_fn = _black_76_vec if is_mcx else _black_scholes_vec
    today_vals  = vec_fn(S_grid, K, T_years, r, sigma, opt_type) * qty - cost
    if opt_type == "CE":
        intrinsic = np.maximum(0.0, S_grid - K)
    else:
        intrinsic = np.maximum(0.0, K - S_grid)
    expiry_vals = intrinsic * qty - cost
    return [
        {"spot":         round(float(S_grid[i]),       4),
         "today_value":  round(float(today_vals[i]),   2),
         "expiry_value": round(float(expiry_vals[i]),  2)}
        for i in range(points)
    ]

def _leg_expiry_is_intrinsic(leg: dict, eval_T: "float | None") -> bool:
    """True when an option leg's expiry value is plain intrinsic (it expires
    at or before the evaluation horizon), False when it is re-priced with
    its remaining time (the far leg of a calendar/diagonal)."""
    T_yrs = float(leg.get("T_years") or 0)
    return not (eval_T is not None and T_yrs > eval_T)


def _leg_expiry_array(
    leg: dict,
    S_grid: "np.ndarray",
    r: float,
    eval_T: "float | None",
) -> "np.ndarray":
    """Expiry-horizon value of one leg on *S_grid*, multiplied by *qty*
    (entry cost NOT subtracted). See `_leg_today_expiry_arrays()`."""
    kind  = leg.get("kind") or "opt"
    qty   = int(leg["qty"])
    scale = float(leg.get("scale_ratio") or 1.0)
    s_leg = S_grid * scale
    if kind == "fut":
        return s_leg * qty
    K   = float(leg["strike"])
    opt = leg["opt_type"]
    if not _leg_expiry_is_intrinsic(leg, eval_T):
        T_remaining = float(leg.get("T_years") or 0) - eval_T
        sig    = float(leg.get("sigma") or DEFAULT_IV)
        vec_fn = _black_76_vec if leg.get("is_mcx") else _black_scholes_vec
        return vec_fn(s_leg, K, T_remaining, r, sig, opt) * qty
    if opt == "CE":
        intrinsic = np.maximum(0.0, s_leg - K)
    else:
        intrinsic = np.maximum(0.0, K - s_leg)
    return intrinsic * qty


def _leg_today_expiry_arrays(
    leg: dict,
    S_grid: "np.ndarray",
    r: float,
    eval_T: "float | None",
) -> "tuple[np.ndarray, np.ndarray]":
    """Return *(today_values, expiry_values)* for a single leg, both already
    multiplied by *qty*.

    *S_grid* is the spot axis for the chart. *r* is the risk-free rate.
    *eval_T* is the near-leg expiry horizon for calendar/diagonal spreads
    (None → intrinsic at T=0 for all legs).

    A leg carrying `is_mcx: True` (set by `_strategy_build_option_leg()`
    via `is_mcx_underlying()`) is priced with `_black_76_vec()` instead
    of `_black_scholes_vec()` — the leg's resolved spot is a futures
    contract price, not cash spot. Absent/False `is_mcx` keeps the
    exact BS path.
    """
    kind  = leg.get("kind") or "opt"
    qty   = int(leg["qty"])
    scale = float(leg.get("scale_ratio") or 1.0)
    s_leg = S_grid * scale
    expiry_arr = _leg_expiry_array(leg, S_grid, r, eval_T)

    if kind == "fut":
        return s_leg * qty, expiry_arr

    K       = float(leg["strike"])
    opt     = leg["opt_type"]
    T_yrs   = float(leg.get("T_years") or 0)
    sig     = float(leg.get("sigma") or DEFAULT_IV)
    vec_fn  = _black_76_vec if leg.get("is_mcx") else _black_scholes_vec

    today_arr = vec_fn(s_leg, K, T_yrs, r, sig, opt) * qty
    return today_arr, expiry_arr

def _slice_fractions(time_slices: int) -> list[float]:
    if time_slices <= 0:
        return []
    return [(i + 1) / (time_slices + 1) for i in range(time_slices)]

def _slice_label(days_left: float) -> str:
    """Compact label for a time-slice. Rounds to whole days when the
    remaining DTE is ≥ 1 day, falls back to hours below that so a 3-h
    slice on an expiry-day position doesn't display as `T-0d`."""
    if days_left >= 1:
        return f"T-{days_left:.0f}d"
    return f"T-{max(0.0, days_left * 24):.0f}h"

def intermediate_curves(*, S: float, K: float, T_years: float, r: float,
                        sigma: float, opt_type: str, qty: int,
                        entry_price: float, span_pct: float = 0.10,
                        points: int = 51, time_slices: int = 0,
                        is_mcx: bool = False) -> list[dict]:
    """
    Single-leg companion to `payoff_curve`. Produces N intermediate-DTE
    Black-Scholes curves between Today (full T_years) and Expiry (T=0).
    Empty list when `time_slices <= 0` or `T_years <= 0` (no decay to
    visualise on a same-day position).

    `is_mcx` selects `_black_76_vec()` instead of `_black_scholes_vec()`
    — see `payoff_curve()`'s docstring for the same convention. Defaults
    to False so non-MCX callers are byte-identical to before this
    parameter existed.
    """
    fractions = _slice_fractions(time_slices)
    if S <= 0 or qty == 0 or points < 2 or not fractions or T_years <= 0:
        return []
    S_grid = np.linspace(S * (1.0 - span_pct), S * (1.0 + span_pct), points)
    cost = entry_price * qty
    vec_fn = _black_76_vec if is_mcx else _black_scholes_vec
    out: list[dict] = []
    for p in fractions:
        T_p = T_years * (1.0 - p)
        days_left = max(0.0, T_p * 365.0)
        bs_arr = vec_fn(S_grid, K, T_p, r, sigma, opt_type)
        values = [round(float(bs_arr[i]) * qty - cost, 2) for i in range(points)]
        out.append({
            "label":       _slice_label(days_left),
            "elapsed_pct": round(p, 3),
            "days_left":   round(days_left, 2),
            "values":      values,
        })
    return out

def _accumulate_leg_slice(legs: list[dict], S_grid, elapsed: float, r: float) -> "np.ndarray":
    """Compute the combined P&L array for all legs at a given time-elapsed fraction.

    Each option leg's T_years is scaled by (1 - elapsed). Futures contribute
    spot-linear payoff (theta-flat). Returns a numpy array of length len(S_grid).

    A leg carrying `is_mcx: True` is priced with `_black_76_vec()`
    instead of `_black_scholes_vec()` — see `_leg_today_expiry_arrays()`'s
    docstring for the same convention used by the Today/Expiry curves.
    """
    import numpy as np
    slice_arr = np.zeros(len(S_grid), dtype=np.float64)
    for l in legs:
        kind  = l.get("kind") or "opt"
        qty   = int(l["qty"])
        scale = float(l.get("scale_ratio") or 1.0)
        s_leg = S_grid * scale
        if kind == "fut":
            slice_arr += s_leg * qty
            continue
        K      = float(l["strike"])
        opt    = l["opt_type"]
        T_yrs  = float(l.get("T_years") or 0) * (1.0 - elapsed)
        sig    = float(l.get("sigma") or DEFAULT_IV)
        vec_fn = _black_76_vec if l.get("is_mcx") else _black_scholes_vec
        slice_arr += vec_fn(s_leg, K, T_yrs, r, sig, opt) * qty
    return slice_arr

# Root-finder tolerance on spot, relative to the reference spot.
_BE_XTOL_REL = 1e-10
# P&L (₹) at or below which a sampled point counts as exactly zero.
_BE_ZERO_EPS = 1e-6


def _legs_total_cost(legs: list[dict]) -> float:
    return sum(float(l.get("entry_price") or 0) * int(l.get("qty") or 0)
               for l in legs)


def multileg_expiry_pnl(legs: list[dict], S_values, *,
                        r: float = DEFAULT_RISK_FREE,
                        eval_T: Optional[float] = None) -> "np.ndarray":
    """Expiry-horizon P&L (net of entry cost) of the whole basket at each
    chart spot in *S_values*. This is the exact function the expiry curve
    samples, and the one `multileg_breakevens()` finds the zeros of."""
    S_arr = np.atleast_1d(np.asarray(S_values, dtype=np.float64))
    out = np.zeros(S_arr.shape, dtype=np.float64)
    for l in legs:
        out += _leg_expiry_array(l, S_arr, r, eval_T)
    return out - _legs_total_cost(legs)


def payoff_kink_spots(legs: list[dict], *,
                      eval_T: Optional[float] = None) -> list[float]:
    """Chart-spot positions of every expiry-curve kink: each option leg's
    strike, mapped back to the chart's reference spot through the leg's
    `scale_ratio` (MCX cross-month legs). Legs re-priced with remaining time
    (calendar far legs) have no kink and are skipped."""
    out: set[float] = set()
    for l in legs:
        if (l.get("kind") or "opt") == "fut":
            continue
        if not _leg_expiry_is_intrinsic(l, eval_T):
            continue
        K = float(l.get("strike") or 0)
        scale = float(l.get("scale_ratio") or 1.0)
        if K > 0 and scale > 0:
            out.add(K / scale)
    return sorted(out)


def _refine_root(f, a: float, b: float, fa: float, fb: float,
                 xtol: float, max_iter: int = 200) -> float:
    """Illinois (modified regula falsi) root of *f* on the bracket [a, b]
    where fa, fb have opposite signs. On a linear segment — every segment
    of a single-expiry basket's expiry payoff once the strikes are knots —
    the first step lands on the exact root. Otherwise converges
    superlinearly and never leaves the bracket."""
    side = 0
    c = a
    for _ in range(max_iter):
        c = (a * fb - b * fa) / (fb - fa)
        fc = float(f(c))
        if abs(fc) <= _BE_ZERO_EPS or abs(b - a) <= xtol:
            return c
        if (fc < 0) == (fb < 0):
            b, fb = c, fc
            if side == -1:
                fa *= 0.5
            side = -1
        else:
            a, fa = c, fc
            if side == 1:
                fb *= 0.5
            side = 1
    return c


def _tail_root(f, edge: float, f_edge: float, step: float,
               xtol: float, floor: float) -> "float | None":
    """Breakeven beyond the outermost sampled spot *edge*, found from the
    payoff's net slope there. Past the outermost strike a single-expiry
    payoff is a straight line, so the slope gives the root exactly; for a
    calendar basket the estimate is bracketed and refined on the true
    function. *step* is signed (+ for the right tail, − for the left)."""
    f_step = float(f(edge + step))
    slope = (f_step - f_edge) / step
    if slope == 0 or abs(f_edge) <= _BE_ZERO_EPS:
        return None
    cand = edge - f_edge / slope
    if (cand - edge) * step <= 0:
        return None          # slope points the payoff away from zero
    far = edge + 2.0 * (cand - edge)
    if far <= floor:
        far = floor
    f_far = float(f(far))
    if (f_far < 0) == (f_edge < 0) and abs(f_far) > _BE_ZERO_EPS:
        return None
    if abs(f_far) <= _BE_ZERO_EPS:
        return far
    lo, hi, flo, fhi = (edge, far, f_edge, f_far) if far > edge else (far, edge, f_far, f_edge)
    return _refine_root(f, lo, hi, flo, fhi, xtol)


def _scan_roots(f, xs: "np.ndarray", ys: "np.ndarray", xtol: float) -> list[float]:
    """Every zero of *f* inside the sampled range: sign changes between
    neighbouring samples are refined with `_refine_root()`; samples that
    are exactly zero count when they border a non-zero sample (so a flat
    zero stretch reports its two ends, not every point)."""
    roots: list[float] = []
    zero = np.abs(ys) <= _BE_ZERO_EPS
    n = len(xs)
    for i in range(n):
        if zero[i]:
            prev_nz = i > 0 and not zero[i - 1]
            next_nz = i < n - 1 and not zero[i + 1]
            if prev_nz or next_nz or n == 1:
                roots.append(float(xs[i]))
            continue
        if i < n - 1 and not zero[i + 1] and (ys[i] < 0) != (ys[i + 1] < 0):
            roots.append(_refine_root(f, float(xs[i]), float(xs[i + 1]),
                                      float(ys[i]), float(ys[i + 1]), xtol))
    return roots


def multileg_breakevens(legs: list[dict], *, S: float,
                        span_pct: float = 0.10,
                        points: int = 51,
                        r: float = DEFAULT_RISK_FREE,
                        eval_T: Optional[float] = None) -> list[float]:
    """Exact expiry breakevens of a basket, computed from the legs rather
    than read off the sampled chart curve.

    1. Sample the true expiry P&L on the chart window, every strike (the
       payoff's kinks, wherever they sit) and a wider sweep covering them.
    2. Refine each sign change with a root-finder on the real function.
       A single-expiry payoff is piecewise linear with kinks only at the
       strikes, so this is exact (one long call: strike + premium); for a
       calendar/diagonal it is the true, IV-dependent zero.
    3. Beyond the outermost sample, solve the tails from the payoff's net
       slope, so a breakeven outside the ±3σ chart window is not lost.

    Unlike `find_breakevens()` on the 51-point curve, the result does not
    move as live spot re-centres the grid; it only moves when a leg's
    inputs (or, for calendars, IV/time) change. Rounded to 2 dp.
    """
    if S <= 0 or not legs:
        return []
    xtol = max(abs(S) * _BE_XTOL_REL, 1e-9)

    def f(x: float) -> float:
        return float(multileg_expiry_pnl(legs, [x], r=r, eval_T=eval_T)[0])

    lo_w = S * (1.0 - span_pct)
    hi_w = S * (1.0 + span_pct)
    kinks = payoff_kink_spots(legs, eval_T=eval_T)
    x_min = min([lo_w] + kinks)
    x_max = max([hi_w] + kinks)
    sweep = np.concatenate([
        np.linspace(lo_w, hi_w, max(points, 2)),
        np.linspace(x_min, x_max, 101),
        np.asarray(kinks, dtype=np.float64),
    ])
    xs = np.unique(sweep[sweep > 0])
    ys = multileg_expiry_pnl(legs, xs, r=r, eval_T=eval_T)

    roots = _scan_roots(f, xs, ys, xtol)
    step = max(abs(S) * 0.01, 1e-6)
    right = _tail_root(f, float(xs[-1]), float(ys[-1]), step, xtol, floor=0.0)
    if right is not None:
        roots.append(right)
    floor = max(float(xs[0]) * 1e-6, 1e-9)
    left_step = -min(step, float(xs[0]) * 0.5)
    left = _tail_root(f, float(xs[0]), float(ys[0]), left_step, xtol, floor=floor)
    if left is not None and left > 0:
        roots.append(left)
    return sorted(set(round(x, 2) for x in roots if x > 0))


def payoff_spot_grid(legs: list[dict], *, S: float,
                     span_pct: float = 0.10,
                     points: int = 51,
                     r: float = DEFAULT_RISK_FREE,
                     eval_T: Optional[float] = None,
                     breakevens: "Optional[list[float]]" = None) -> "np.ndarray":
    """The chart's spot axis: `points` evenly spaced spots across
    S·(1 ± span_pct) (the IV-derived window, unchanged), plus every strike
    and every breakeven that falls inside the window. With the kinks on the
    grid the drawn curve passes exactly through them, and linear
    interpolation between grid points (frontend breakevens, the Exp P&L
    dart) is exact for a single-expiry basket.

    Shared by the expiry/today curve, the time slices and the as-of-days
    reprice, so every array stays index-aligned with `payoff[*].spot`."""
    lo_w = S * (1.0 - span_pct)
    hi_w = S * (1.0 + span_pct)
    base = np.linspace(lo_w, hi_w, points)
    if breakevens is None:
        breakevens = multileg_breakevens(legs, S=S, span_pct=span_pct,
                                         points=points, r=r, eval_T=eval_T)
    extra = [x for x in (payoff_kink_spots(legs, eval_T=eval_T) + list(breakevens))
             if lo_w < x < hi_w]
    if not extra:
        return base
    grid = np.concatenate([base, np.asarray(extra, dtype=np.float64)])
    # Dedupe at the 4 dp the curve serialises spots with, so no two
    # payoff points ever share a spot.
    _, idx = np.unique(np.round(grid, 4), return_index=True)
    return grid[idx]      # np.unique sorts, so this is ascending


def multileg_intermediate_curves(legs: list[dict], *, S: float,
                                 r: float = DEFAULT_RISK_FREE,
                                 span_pct: float = 0.10,
                                 points: int = 51,
                                 time_slices: int = 0,
                                 eval_T: Optional[float] = None,
                                 S_grid: "Optional[np.ndarray]" = None) -> list[dict]:
    """
    Multi-leg companion to `multileg_payoff_curve`. Each option leg's
    own `T_years` is scaled by `(1 − elapsed)`; futures stay linear in
    spot (theta-flat over the slice horizon). Label uses the longest-
    DTE option leg as the reference clock so a calendar/diagonal would
    label correctly — but v1 strategy enforces same-expiry across legs
    so all option legs share T_years anyway.

    `eval_T` only selects the spot axis (it decides which strikes are
    expiry kinks); pass the same value the payoff curve used.
    """
    fractions = _slice_fractions(time_slices)
    if S <= 0 or not legs or points < 2 or not fractions:
        return []
    if S_grid is None:
        # Same axis as `multileg_payoff_curve()` so `values[i]` lines up
        # with `payoff[i].spot`.
        S_grid = payoff_spot_grid(legs, S=S, span_pct=span_pct, points=points,
                                  r=r, eval_T=eval_T)
    total_cost = _legs_total_cost(legs)
    base_T_years = max(
        (float(l.get("T_years") or 0) for l in legs
         if (l.get("kind") or "opt") == "opt"),
        default=0.0,
    )
    if base_T_years <= 0:
        return []
    out: list[dict] = []
    for p in fractions:
        T_label   = base_T_years * (1.0 - p)
        days_left = max(0.0, T_label * 365.0)
        slice_arr = _accumulate_leg_slice(legs, S_grid, p, r) - total_cost
        values = [round(float(slice_arr[i]), 2) for i in range(len(S_grid))]
        out.append({
            "label":       _slice_label(days_left),
            "elapsed_pct": round(p, 3),
            "days_left":   round(days_left, 2),
            "values":      values,
        })
    return out

def find_breakevens(curve: list[dict], *, key: str = "expiry_value"
                    ) -> list[float]:
    """
    Linear-interpolated zero-crossings on `curve[*][key]`. Iron-condor-
    shaped strategies have 2 breakevens; verticals usually have 1; a
    fully ITM/OTM strategy has 0.
    """
    if len(curve) < 2:
        return []
    out: list[float] = []
    for i in range(len(curve) - 1):
        a, b = curve[i], curve[i + 1]
        ya, yb = a[key], b[key]
        if ya == 0.0:
            out.append(float(a["spot"]))
            continue
        if (ya < 0) != (yb < 0):
            xa, xb = a["spot"], b["spot"]
            t = ya / (ya - yb)   # linear interp
            out.append(round(xa + t * (xb - xa), 2))
    # Don't double-report the endpoint when ya was exactly zero AND the
    # next segment crosses immediately.
    return sorted(set(round(x, 2) for x in out))

def multileg_pop(curve: list[dict], *, S: float, T_years: float,
                 sigma: float, r: float = DEFAULT_RISK_FREE,
                 key: str = "expiry_value",
                 drift: "float | None" = None) -> float:
    """
    Probability that the strategy ends profitable AT EXPIRY under the
    risk-neutral log-normal assumption. Walks the expiry curve, finds
    every contiguous segment where value > 0, and sums
    `prob_above(low) - prob_above(high)` for each. Open-ended segments
    (extending to ∞ or 0) use the analytical limits.

    `drift` is passed straight through to `prob_above()` — see that
    function's docstring (`None` → `r`; pass `0.0` for a futures-
    underlying strategy, e.g. MCX commodities).
    """
    if not curve or T_years <= 0 or sigma <= 0:
        return 0.0
    # Build segments by sign. A single sweep — O(N).
    segs: list[tuple[float, float, bool]] = []   # (lo, hi, is_profit)
    cur_lo  = curve[0]["spot"]
    cur_pos = curve[0][key] > 0
    for i in range(1, len(curve)):
        a, b = curve[i - 1], curve[i]
        if (a[key] > 0) != (b[key] > 0):
            # Sign change — interpolate the crossing point.
            xa, xb = a["spot"], b["spot"]
            t = a[key] / (a[key] - b[key])
            cross = xa + t * (xb - xa)
            segs.append((cur_lo, cross, cur_pos))
            cur_lo, cur_pos = cross, b[key] > 0
    segs.append((cur_lo, curve[-1]["spot"], cur_pos))

    pop = 0.0
    first_spot = curve[0]["spot"]
    last_spot  = curve[-1]["spot"]
    for lo_s, hi_s, is_profit in segs:
        if not is_profit:
            continue
        # Treat the leftmost / rightmost segment as open-ended so the
        # operator's payoff curve doesn't artificially clip POP.
        lo_open = (abs(lo_s - first_spot) < 1e-6)
        hi_open = (abs(hi_s - last_spot)  < 1e-6)
        p_low  = prob_above(S, max(0.01, lo_s), T_years, r, sigma, drift=drift) if not lo_open else 1.0
        p_high = prob_above(S, max(0.01, hi_s), T_years, r, sigma, drift=drift) if not hi_open else 0.0
        pop += max(0.0, p_low - p_high)
    return min(1.0, max(0.0, pop))

def multileg_extremes(curve: list[dict], *, key: str = "expiry_value"
                      ) -> tuple[float, float]:
    """
    Numerical max profit / max loss off the expiry curve. NOTE: only as
    accurate as the curve's spot range — strategies with unbounded
    payoff (long call, short put) need the operator to widen the span
    or the route layer to flag those legs explicitly.
    """
    if not curve:
        return (0.0, 0.0)
    vals = [p[key] for p in curve]
    return (round(max(vals), 2), round(min(vals), 2))

def risk_reward_ratio(max_profit: float | None,
                      max_loss: float | None) -> float | None:
    """
    Risk-to-reward = max_profit / |max_loss|. Returns None for legs
    where the ratio isn't meaningful (one side is unbounded, or
    max_loss == 0). The route layer surfaces None as JSON null and the
    UI renders "∞" or "—".
    """
    if max_profit is None or max_loss is None:
        return None
    if max_loss == 0:
        return None
    return round(max_profit / abs(max_loss), 3)
