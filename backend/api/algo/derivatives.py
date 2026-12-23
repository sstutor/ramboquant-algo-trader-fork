"""
Derivatives helpers — Indian F&O symbol parser + Black-Scholes pricer +
implied-volatility calibrator. Used by the simulator to drive coherent
option/future re-pricing off a single underlying spot move (so a "−3%
NIFTY" tick re-prices every NIFTY call/put/future at once instead of
moving each contract in isolation).

Conventions:
  - Risk-free rate `r` defaults to 7 % (Indian 91-day T-bill, close enough
    for a sim that runs in minutes).
  - Day count: 365.
  - Vega/theta deliberately ignored — sim runs are minutes, not days, so
    the time-value bleed is a rounding error against the spot delta.
  - IV is locked at sim start by inverting BS against each option's current
    LTP. Subsequent ticks re-price with that cached σ. A scripted scenario
    can override per-position via `iv: 0.18` on the position dict; otherwise
    the calibrator runs on whatever LTP comes from the seed.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time
from typing import Optional
from zoneinfo import ZoneInfo

import numpy as np

from backend.shared.exchanges import exchange_priority_rank

from backend.api.algo.derivatives_math import (  # noqa: F401
    DEFAULT_DTE_DAYS,
    DEFAULT_IV,
    DEFAULT_RISK_FREE,
    SECONDS_PER_YEAR,
    _AS_A1,
    _AS_A2,
    _AS_A3,
    _AS_A4,
    _AS_A5,
    _AS_P,
    _INV_SQRT_2,
    _black_76_vec,
    _black_scholes_vec,
    _erf_vec,
    _gbs_d1_d2,
    _gbs_greeks,
    _gbs_implied_vol,
    _gbs_price,
    _norm_cdf,
    _norm_cdf_vec,
    _norm_pdf,
    prob_above,
)
from backend.api.algo.derivatives_symbols import (  # noqa: F401
    _BSE_UNDERLYINGS,
    _FUT_MONTHLY,
    _FUT_MONTH_CODES,
    _INDEX_LTP_KEY,
    _MCX_COMMODITIES,
    _MONTH_BY_CODE_LONG,
    _MONTH_BY_CODE_SHORT,
    _NSE_TUESDAY_EXPIRY_EFFECTIVE,
    _OPT_MONTHLY,
    _OPT_WEEKLY,
    _last_friday,
    _last_thursday,
    _last_tuesday,
    _last_weekday,
    _monthly_expiry,
    _nse_nfo_equity_monthly_expiry,
    futures_symbol_for_expiry,
    is_bse_underlying,
    is_mcx_underlying,
    parse_tradingsymbol,
    underlying_ltp_key,
)
from backend.api.algo.derivatives_payoff import (  # noqa: F401
    _BE_XTOL_REL,
    _BE_ZERO_EPS,
    _accumulate_leg_slice,
    _legs_total_cost,
    _refine_root,
    _scan_roots,
    _tail_root,
    _leg_expiry_array,
    _leg_expiry_is_intrinsic,
    _leg_today_expiry_arrays,
    _slice_fractions,
    _slice_label,
    find_breakevens,
    intermediate_curves,
    multileg_extremes,
    multileg_intermediate_curves,
    multileg_breakevens,
    multileg_expiry_pnl,
    multileg_pop,
    payoff_curve,
    payoff_kink_spots,
    payoff_spot_grid,
    risk_reward_ratio,
)
from backend.api.algo.derivatives_lookups import (  # noqa: F401
    _ist_today_iso,
    _matched_or_roll,
    _next_nse_future,
    _roll_past_month,
    lookup_cds_futures_list,
    lookup_mcx_front_month_future,
    lookup_mcx_future_for_expiry,
    lookup_mcx_futures_list,
)

# F&O contracts are Indian instruments — Kite expiry dates are calendar
# days in IST. Computing DTE against the server's local clock (which is
# UTC on most VPS hosts) drops a day across the IST→UTC offset and gives
# the operator a stale "DTE" the moment the IST day flips. Anchor every
# DTE comparison to Asia/Kolkata so the rollover matches the operator's
# trading day, not the server's.
_IST = ZoneInfo("Asia/Kolkata")


# ── Symbol parser ─────────────────────────────────────────────────────


def days_to_expiry(expiry: date, *, ref: Optional[datetime] = None,
                   default_days: int = DEFAULT_DTE_DAYS,
                   close_time: tuple[int, int] = (15, 30)) -> float:
    """Whole + fractional days from `ref` (default: now in IST) to `expiry`.
    Floors at 0. Both sides are normalised to Asia/Kolkata so the day
    boundary lines up with the Indian trading calendar regardless of the
    host server's clock timezone.

    `close_time` is (hour, minute) IST when the option actually ceases
    trading on the expiry date — defaults to (15, 30) for NSE/NFO/BSE/CDS.
    Pass (23, 30) for MCX commodity options. This matters most when the
    option expires TODAY: at 3 PM on a 3:30 PM-close expiry day T is
    30 min, not zero, so theta is visible on the today-value curve.
    After market close on expiry day the result is still negative → max(0)
    → 0, which is correct (zero time value remaining).
    """
    if not expiry:
        return float(default_days)
    if ref is None:
        ref = datetime.now(tz=_IST)
    elif ref.tzinfo is None:
        ref = ref.replace(tzinfo=_IST)
    if isinstance(expiry, datetime):
        expiry = expiry.date()
    expiry_dt = datetime(expiry.year, expiry.month, expiry.day,
                         close_time[0], close_time[1], tzinfo=_IST)
    delta = expiry_dt - ref
    days  = delta.total_seconds() / 86400.0
    return max(0.0, days)


_US_EASTERN = ZoneInfo("America/New_York")


def mcx_non_agri_close_time(date_: date) -> time:
    """IST close time for MCX non-agri commodities (bullion/energy/base
    metals — CRUDEOIL, NATURALGAS, GOLD, SILVER, COPPER, etc.) on `date_`.

    MCX revises this close twice a year, tracking the US daylight-saving
    calendar (confirmed via Zerodha/Upstox/ICICI Direct MCX trading-hours
    bulletins):
      - US DST active            → 23:30 IST
      - US standard time (winter) → 23:55 IST

    Resolved via the REAL US Eastern-time DST transition for `date_`'s
    year through `zoneinfo` — never a hand-rolled "2nd Sunday of March /
    1st Sunday of November" calculation, and never a hardcoded date
    range, so this stays correct in every future year with zero manual
    maintenance. A fixed noon-ET anchor on `date_` is a deliberate
    simplification: DST itself flips at 02:00 US local time, nowhere
    near noon, so the only residual ambiguity is the up-to-~10.5h IST↔ET
    offset mis-anchoring the literal transition weekend by a day or two
    — immaterial given the transition happens once a year and this is
    used only to pick between a 23:30 and a 23:55 IST close time.

    Example incident this fixes: MCX's real close on 2026-11-17 (winter
    window) was 23:55 IST, not the hardcoded 23:30 — a CRUDEOIL position
    genuinely still tradeable at 23:37 IST was being treated as already
    past its own day's close (T<=0) for DTE/Greeks/payoff purposes.
    """
    anchor = datetime(date_.year, date_.month, date_.day, 12, 0,
                      tzinfo=_US_EASTERN)
    return time(23, 30) if anchor.dst() else time(23, 55)


# ── Black-Scholes ─────────────────────────────────────────────────────


# ── Generalized Black-Scholes-Merton core (cost-of-carry `b`) ──────────
#
# Plain Black-Scholes (cash spot) and Black-76 (options on futures) are
# both special cases of the GBSM model with a cost-of-carry rate `b`:
#   b = r  →  plain Black-Scholes (cash spot — NSE equity/index options,
#             no carry between expiries)
#   b = 0  →  Black-76 (options on futures — MCX commodities, whose
#             "spot" is resolved as the matching futures contract price;
#             see `is_mcx_underlying()` / `_resolve_spot()` in
#             `backend/api/routes/options.py`)
#
# Feeding a futures price into the b=r (plain BS) formulas silently
# overstates delta/rho — confirmed ATM/14-DTE/sigma=16%/r=7% back-test:
# BS-on-futures delta ≈ 0.540 vs. Black-76 (b=0) ≈ 0.505, a ~3.5-point
# systematic bias that grows with rate × time.
#
# `black_scholes()`/`greeks()`/`implied_vol()` and `black_76()`/
# `greeks_76()`/`implied_vol_76()` are thin public wrappers around one
# shared `_gbs_*` core — not independently-derived duplicate formula
# sets — so a future third cost-of-carry case (continuous dividend
# yield, say) only needs a third thin wrapper, not a third copy-pasted
# formula set. The b=r wrappers are verified byte-identical to the
# pre-refactor standalone implementations (see
# `backend/tests/test_derivatives_vec.py`); NSE equity/index behavior
# is unchanged by this refactor.
#
# Delta/gamma/vega have the SAME closed form for both cases (just
# substitute `b`). Theta and rho do NOT — they differ depending on
# whether `b` is itself coupled to `r` (stock: `b ≡ r`, so a rate shift
# also shifts `b`) or independent of `r` (futures: `b ≡ 0` always, a
# rate shift leaves `b` fixed at 0). `db_dr` (`db/dr`) encodes that
# coupling: `db_dr=1` for the stock case, `db_dr=0` for the futures
# case. Both rho and theta formulas below were derived via the chain
# rule on `_gbs_price()`, verified algebraically at both endpoints
# (b=r/db_dr=1 reduces exactly to the original, already-verified plain-
# BS formulas; b=0/db_dr=0 reduces exactly to the independently-
# derived-and-numerically-verified Black-76 formulas — see this
# session's working notes) and via finite-difference cross-check in
# the test suite.


def black_scholes(S: float, K: float, T_years: float, r: float,
                  sigma: float, opt_type: str) -> float:
    """
    Vanilla European option price (no dividend yield — Indian index
    options pay no carry between expiries, so q=0 is fine). T_years
    is time-to-expiry in fractional years. Thin wrapper over
    `_gbs_price()` with `b=r` (cash spot, no cost-of-carry drift).
    """
    return _gbs_price(S, K, T_years, r, r, sigma, opt_type)


def implied_vol(price: float, S: float, K: float, T_years: float,
                r: float, opt_type: str,
                *, max_iter: int = 80, tol: float = 1e-3) -> float:
    """
    Bisection IV solver. Robust to weird-priced contracts (deep ITM,
    near-zero time value, pre-open stale LTPs) — falls back to
    DEFAULT_IV when the bisection can't bracket a solution. Thin
    wrapper over `_gbs_implied_vol()` with `b=r`.
    """
    return _gbs_implied_vol(price, S, K, T_years, r, r, opt_type,
                            max_iter=max_iter, tol=tol)


def black_76(F: float, K: float, T_years: float, r: float,
             sigma: float, opt_type: str) -> float:
    """
    European option on a futures/forward contract (Black-76). `F` is
    the futures/forward price standing in for spot. Thin wrapper over
    `_gbs_price()` with `b=0` (no cost-of-carry — all rate-dependence
    routes through the outer discount factor, not through d1/d2).
    """
    return _gbs_price(F, K, T_years, r, 0.0, sigma, opt_type)


def implied_vol_76(price: float, F: float, K: float, T_years: float,
                   r: float, opt_type: str,
                   *, max_iter: int = 80, tol: float = 1e-3) -> float:
    """
    Bisection IV solver for the Black-76 (futures-underlying) path.
    Thin wrapper over `_gbs_implied_vol()` with `b=0`.
    """
    return _gbs_implied_vol(price, F, K, T_years, r, 0.0, opt_type,
                            max_iter=max_iter, tol=tol)


# Per-cache by-symbol index, keyed by the ID of the `items` list so a
# new cache cycle (24h TTL refresh in instruments.py) drops the old
# index automatically. Walking the ~90k-row items list per call adds
# measurable latency to multi-leg strategy requests; an O(1) Map cuts
# the hot path to a single dict lookup.
#
# 2026-11-28 safety fix: each cache entry stores `(items, index)`, not
# just `index`, and a hit is only honoured when `entry[0] is items` —
# `id()` is unique only for an object's LIFETIME, not forever. A plain
# `id(items) -> index` cache entry whose `items` list has since been
# garbage-collected can be silently reused for a DIFFERENT, unrelated
# `items` list that CPython happens to allocate at the same freed
# address — and critically, a CACHE HIT never runs the bound-2
# `.clear()` eviction below, so a stale entry sitting at a reused id
# can persist indefinitely once revisited. Storing `items` in the
# entry both detects the mismatch (so a stale hit degrades to a clean
# rebuild, not a silently wrong answer) and keeps a live reference to
# `items` for as long as the entry survives, which prevents ITS OWN
# address from being freed and reused while still cached. Confirmed via
# a reproduced test failure (`test_expiry_close_release_part_c.py` run
# together with `test_mcx_bimonthly_option_underlying_spot_key.py`) —
# see `backend/tests/conftest.py`'s `_reset_mcx_instrument_indexes`
# fixture for the test-isolation half of this fix. This resolver now
# sits on the real-money MCX netting path (`_classify_mcx_group` via
# `expiry.py`), so a stale index there risks pairing a leg with the
# wrong futures contract — this is not merely a test-suite concern.
_INSTRUMENT_INDEX_BY_ID: dict[int, tuple] = {}


def _instrument_index(items) -> dict:
    """Lazy-build a `{symbol_upper → Instrument}` dict for the given
    items list. Returns an empty dict when items is falsy.

    2026-12-11 fix (operator: "if you don't pick up exchange for
    commodities, mcx should win... there should be priority if the same
    symbol is listed in multiple exchanges"). A bare `{s: inst for inst in
    items}` dict comprehension is LAST-write-wins over `items`' own
    iteration order — an implementation accident, not a deliberate
    priority. It only ever "looked" correct for the one real collision this
    codebase has hit (MCX vs NCO GOLD-family symbols) because
    `instruments.py:_fetch_instruments()` already drops the colliding NCO
    row before `items` ever reaches here — this function's own logic was
    never actually fixed. Now explicit: for a symbol listed on more than one
    exchange, the LOWER `exchange_priority_rank()` (higher real-world
    liquidity, see that function's own doc) wins, independent of `items`'
    iteration order — so a future NFO/BFO or CDS/BCD collision resolves
    correctly too, not just the one pair that happened to get an upstream
    drop."""
    if not items:
        return {}
    key = id(items)
    entry = _INSTRUMENT_INDEX_BY_ID.get(key)
    if entry is not None and entry[0] is items:
        return entry[1]
    # Bound the cache so a transient cache rebuild doesn't leak
    # ever-growing dicts. Two entries is enough — current + previous.
    if len(_INSTRUMENT_INDEX_BY_ID) >= 2:
        _INSTRUMENT_INDEX_BY_ID.clear()
    index: dict = {}
    for inst in items:
        sym = (inst.s or "").upper()
        existing = index.get(sym)
        if existing is None or exchange_priority_rank(inst.e) < exchange_priority_rank(existing.e):
            index[sym] = inst
    _INSTRUMENT_INDEX_BY_ID[key] = (items, index)
    return index


# Per-root sorted-by-expiry MCX FUT list, keyed by id(items) — same
# bounded-cache convention as `_INSTRUMENT_INDEX_BY_ID` above,
# INCLUDING its identity-check fix (see that cache's own comment). Lets
# `resolve_mcx_option_underlying_future()` answer "earliest future for
# this root with expiry >= X" in O(futures-for-this-root) instead of a
# full scan of the entire (tens-of-thousands-row) cross-exchange
# instruments cache on every call — this REPLACES the old
# `_MCX_VERIFIED_MONTHLY_FUTURES` hardcoded-name skip-list (removed
# 2026-11-28): the per-root index makes every MCX commodity cheap to
# resolve, not just three verified-by-hand names, so there is no longer
# a perf reason to special-case any commodity.
_MCX_FUT_BY_ROOT_INDEX_BY_ID: dict[int, tuple] = {}


def _mcx_futures_by_root_index(items) -> dict:
    """Lazy-build `{root_upper: [Instrument, ...]}` for every MCX FUT
    instrument with a non-empty expiry, each per-root list sorted
    ascending by expiry (ISO date strings sort correctly). Returns an
    empty dict when items is falsy."""
    if not items:
        return {}
    key = id(items)
    entry = _MCX_FUT_BY_ROOT_INDEX_BY_ID.get(key)
    if entry is not None and entry[0] is items:
        return entry[1]
    if len(_MCX_FUT_BY_ROOT_INDEX_BY_ID) >= 2:
        _MCX_FUT_BY_ROOT_INDEX_BY_ID.clear()
    index: dict[str, list] = {}
    for inst in items:
        if inst.e == "MCX" and inst.t == "FUT" and inst.x:
            index.setdefault((inst.u or "").upper(), []).append(inst)
    for lst in index.values():
        lst.sort(key=lambda i: i.x or "")
    _MCX_FUT_BY_ROOT_INDEX_BY_ID[key] = (items, index)
    return index


def resolve_mcx_option_underlying_future(root: str, option_expiry, items) -> "object | None":
    """THE one shared rule for every MCX commodity option: the real
    underlying future it would settle/devolve into at expiry is the
    EARLIEST listed future for the same root whose OWN expiry is ON OR
    AFTER the option's own expiry. Falls back to the farthest-out
    listed future when none qualify (symmetric with the pre-existing
    `lookup_mcx_future_for_expiry()` convention — a caller that needs to
    distinguish "genuine match" from "best-effort guess" should compare
    the returned instrument's own `.x` against `option_expiry` itself).

    Confirmed against a live Kite instruments-cache sweep (2026-11-28,
    17,260 real MCX option contracts across every listed root): this
    rule degrades to "same month" with ZERO exceptions for every
    monthly-cycle commodity (CRUDEOIL, CRUDEOILM, NATURALGAS, NATGASMINI,
    COPPER, ZINC, MCXBULLDEX) — their future's own expiry is always >=
    its same-month option's. It differs ONLY for GOLD/GOLDM/SILVER/
    SILVERM, whose futures trade on a wider-than-monthly cycle (e.g.
    GOLD: Dec/Feb/Apr/Jun/Aug/Oct only). No commodity name is
    special-cased here — the branch a given root takes is a pure
    function of its own real, live instrument data, never a hardcoded
    list. Independently corroborated via real put-call parity on live
    GOLD and SILVER Dec-expiry quotes (implied forward landed on the
    Feb/Mar future's own LTP, not the Dec future's) and via the real
    GOLD November-2026 devolvement this fix was built to match (Nov
    option settled into the December future, exactly as this rule
    predicts). See the 2026-11-28 CLAUDE.md entry for the full writeup.

    `option_expiry` must be the option's OWN REAL expiry — a `date`
    object or an ISO `'YYYY-MM-DD'` string sourced from the
    instruments cache or a position's own broker-confirmed expiry
    field. NEVER feed this function `parse_tradingsymbol()`'s
    approximate "last Friday of the month" guess for a monthly MCX
    option (which has no day-of-month in its own symbol text) — that
    approximation can land AFTER a verified-monthly commodity's own
    real future expiry (confirmed live: CRUDEOIL's Dec 2026 approximate
    expiry is 2026-12-25, but the real Dec future expires 2026-12-18,
    so applying this rule to the approximation alone would wrongly roll
    CRUDEOIL to the January future). Every caller in this codebase
    resolves the option's real expiry first (an exact instrument-cache
    lookup by the option's own tradingsymbol) and only calls this
    function once that lookup succeeds.

    Pure, no I/O: a plain data transform over the already-loaded
    `items` list. Returns None when `items`/`root`/`option_expiry` is
    falsy, or no MCX future is listed for `root` at all.
    """
    if not items or not root or option_expiry is None:
        return None
    if isinstance(option_expiry, str):
        expiry_iso = option_expiry[:10]
    else:
        expiry_iso = option_expiry.isoformat()
    candidates = _mcx_futures_by_root_index(items).get(root.upper())
    if not candidates:
        return None
    for inst in candidates:   # already sorted ascending by expiry
        if (inst.x or "") >= expiry_iso:
            return inst
    return candidates[-1]


async def _load_instruments_items() -> list:
    """Fetch instruments from the TTL cache. Returns an empty list on
    any error so callers can treat a cache-miss as a no-op."""
    from backend.api.cache import get_or_fetch
    from backend.api.routes.instruments import _fetch_instruments, _TTL_SECONDS
    try:
        resp = await get_or_fetch("instruments", _fetch_instruments,
                                  ttl_seconds=_TTL_SECONDS)
        return resp.items if resp else []
    except Exception:
        return []


async def _resolve_monthly_option_future(sym: str, m_monthly) -> str | None:
    """Resolve the matching future for a MONTHLY option symbol.

    MCX commodities (2026-11-28 fix): when the option's own row IS
    found in the instruments cache, route through the shared
    `resolve_mcx_option_underlying_future()` rule — the EARLIEST listed
    future for the same root whose own expiry is on/after the OPTION's
    OWN REAL expiry. The real expiry is read from an exact instrument-
    cache lookup on `sym` itself (the full option symbol, including
    strike + CE/PE) — never approximated from the bare month token, and
    never the naive `{root}{yy}{mon}FUT` same-month guess the old code
    used unconditionally (a GOLD Dec option's naive same-month future,
    GOLD26DECFUT, is real and listed, but WRONG — its real settlement
    partner is the February future; see the 2026-11-28 CLAUDE.md entry).

    When the option's own row is NOT found (purged post-expiry, or a
    cache-warm race), this falls through to the SAME naive same-month
    Pass 1/Pass 2 lookup the NSE/NFO branch below uses, rather than
    returning None outright — degrading to the pre-2026-11-20 behaviour
    for that narrow case. This keeps `option_underlying_quote_key()`
    (whose own `_mcx_nearest_future_symbol()` already has an equivalent
    naive fallback) and `lookup_future_for_option()` agreeing on
    identity whenever a fallback is reached, not just when the real
    rule resolves — the invariant the two resolvers must never silently
    diverge on. This degraded path is SAFE for a verified-monthly
    commodity like CRUDEOIL (same-month is genuinely correct there) and
    for GOLD/GOLDM/SILVER/SILVERM too: by the time such an option's own
    row is purged, it has necessarily reached its own real expiry
    already, so the naive same-month future (if listed and still
    "current" per `_matched_or_roll`'s own continuity check below) has
    ALSO necessarily already passed or is at its own expiry boundary,
    and gets correctly rolled forward by `_matched_or_roll` exactly as
    it always has. It is NEVER reached while the option is still active
    and could be mis-resolved to a genuinely wrong, far-future month.

    NSE/NFO (unchanged): same-month lookup —
    Pass 1: exact symbol match via O(1) index.
    Pass 2: prefix match with FUT suffix (covers MCX day-suffix variants,
            e.g. CRUDEOIL26JUL19FUT where the bare form is CRUDEOIL26JULFUT).
    Every NSE/NFO monthly future's own expiry is already >= its
    same-month option's by construction, so there is nothing to fix on
    this branch.

    Returns None on cache miss (future not listed yet, for any root).
    """
    root, yy, mon, _strike, _opt = m_monthly.groups()
    items = await _load_instruments_items()
    if not items:
        return None
    today = _ist_today_iso()

    if is_mcx_underlying(root):
        exact_opt = _instrument_index(items).get(sym)
        if exact_opt is not None and exact_opt.x:
            real_root = exact_opt.u or root
            target = resolve_mcx_option_underlying_future(real_root, exact_opt.x, items)
            if target is not None:
                return await _matched_or_roll(target, real_root, items, today)
            return None
        # Option's own row not found — fall through to the naive
        # same-month lookup below (safe; see docstring).

    fut_sym = f"{root}{yy}{mon}FUT"
    fut_sym_upper = fut_sym.upper()
    prefix = f"{root}{yy}{mon}".upper()  # e.g. NIFTY25APR
    # Pass 1: exact match — O(1) via instrument index.
    exact = _instrument_index(items).get(fut_sym_upper)
    if exact is not None:
        return await _matched_or_roll(exact, root, items, today)
    # Pass 2: prefix match ending in FUT (day-suffix variants).
    # When multiple matches exist (rare) we take the FIRST in cache order,
    # which is the contract listed closest to the canonical month.
    for inst in items:
        s = (inst.s or "").upper()
        if s.startswith(prefix) and s.endswith("FUT") and s != fut_sym_upper:
            return await _matched_or_roll(inst, root, items, today)
    # Cache miss — future for this month not listed yet.
    return None


async def _resolve_weekly_option_future(sym: str, m_weekly) -> str | None:
    """Resolve the front-month future for a WEEKLY option symbol.

    Weekly options (Kite single-digit month + 2-digit day format) share
    the front-month future of their underlying index. MCX delegates to
    `lookup_mcx_front_month_future`; NSE/NFO scans the instruments cache
    for the nearest non-expired NFO future for the root."""
    root = m_weekly.group(1)
    if is_mcx_underlying(root):
        return await lookup_mcx_front_month_future(root)
    items = await _load_instruments_items()
    if not items:
        return None
    today = _ist_today_iso()
    return _next_nse_future(items, root, today)


async def lookup_future_for_option(option_symbol: str) -> str | None:
    """Return the futures tradingsymbol matching this option's month token,
    e.g. NIFTY26JUN22000CE → NIFTY26JUNFUT, CRUDEOIL25JUN5800CE → CRUDEOIL25JUNFUT.

    For weekly options (no extractable monthly token — the Kite weekly format
    uses a single-digit month code + 2-digit day with no 3-letter MON string),
    falls back to the front-month future via lookup_mcx_front_month_future (MCX)
    or the first listed NFO future (NSE F&O). Weekly options share the same
    front-month future as their underlying index contract.

    Returns None when the option symbol can't be parsed or no matching future
    is in the instruments cache.
    """
    if not option_symbol:
        return None
    sym = option_symbol.upper().strip()
    m_monthly = _OPT_MONTHLY.match(sym)
    if m_monthly:
        return await _resolve_monthly_option_future(sym, m_monthly)
    m_weekly = _OPT_WEEKLY.match(sym)
    if m_weekly:
        return await _resolve_weekly_option_future(sym, m_weekly)
    return None


def _listed_fo_exchange(symbol: str) -> str | None:
    """Exchange an F&O contract is actually listed on, from the instruments
    cache (non-blocking peek). Collisions resolve by EXCHANGE_PRIORITY via
    `_instrument_index`. None on cold cache / unlisted / non-F&O exchange."""
    try:
        from backend.api import cache as _cache
        from backend.shared.exchanges import FO_EXCHANGES
        cached = _cache.peek_stale("instruments")
        if cached is None:
            return None
        inst = _instrument_index(cached.items).get(symbol.upper())
        if inst is not None and inst.e in FO_EXCHANGES:
            return inst.e
    except Exception:
        return None
    return None


def option_quote_key(symbol: str, exchange: str | None = None) -> str | None:
    """Kite quote/ltp key for an F&O contract ITSELF (not its
    underlying). Returns None for unparseable input.

    Exchange resolution order:
      1. the caller-supplied `exchange` (e.g. the chain row's own `e`);
      2. the instruments cache's listing for the symbol (BFO SENSEX,
         CDS USDINR, MCXBULLDEX, NCO, ... resolved by EXCHANGE_PRIORITY);
      3. legacy name heuristic — MCX for known commodity roots, else NFO
         (cold-cache fallback; behaviour unchanged for NFO/MCX).

    Examples:
      NIFTY26APR22000CE   → NFO:NIFTY26APR22000CE
      CRUDEOIL26JUN9500CE → MCX:CRUDEOIL26JUN9500CE
      SENSEX26DEC85000CE  → BFO:SENSEX26DEC85000CE (when listed on BFO)

    Counterpart of `option_underlying_quote_key` — that one quotes
    the underlying SPOT for charting; this one quotes the OPTION
    itself for LTP / depth / strategy-analytics batch fetches.
    """
    if not symbol:
        return None
    if exchange:
        # The caller already knows the instrument's own exchange (chain row).
        return f"{str(exchange).upper().strip()}:{symbol}"
    parsed = parse_tradingsymbol(symbol)
    if not parsed:
        return None
    listed = _listed_fo_exchange(symbol)
    if listed:
        return f"{listed}:{symbol}"
    name = parsed.get("root") or ""
    if is_mcx_underlying(name):
        return f"MCX:{symbol}"
    return f"NFO:{symbol}"


def option_underlying_quote_key(symbol: str) -> str | None:
    """Resolve the Kite quote/ltp key for an option's / future's
    UNDERLYING SPOT.

    One call replaces the parse + branch + futures-lookup dance that
    several call sites (paper.py, sim driver, options.py spot
    resolver) used to duplicate, each with slight variations and
    bug-prone defaults. Centralising here means a single source of
    truth for "what do I quote to chart the underlying line next to
    this option?".

    Returns:
      • NSE:NIFTY 50 (and friends) for index options like NIFTY26APR…
      • NSE:RELIANCE (etc.) for stock options like RELIANCE26APR…
      • MCX:CRUDEOIL26JUNFUT for an MCX commodity option (the
        matching-month future, not the front-month — a June option
        gets the June future, fixing the earlier "May spot under a
        June option chart" bug).
      • None when the symbol is unparseable, or when it parses to an
        MCX commodity but carries no expiry (callers should skip the
        underlying line in that case).
    """
    parsed = parse_tradingsymbol(symbol)
    if not parsed:
        return None
    name = parsed.get("root")
    if not name:
        return None
    if is_mcx_underlying(name):
        expiry = parsed.get("expiry")
        if not expiry:
            return None
        return f"MCX:{_mcx_nearest_future_symbol(name, expiry, option_symbol=symbol)}"
    return underlying_ltp_key(name)


def _mcx_nearest_future_symbol(underlying: str, expiry: date,
                               option_symbol: "str | None" = None) -> str:
    """Resolve the real MCX future tradingsymbol to quote as the spot
    proxy for an option expiring on `expiry`.

    `futures_symbol_for_expiry()` assumes every month has a listed
    future (true for CRUDEOIL/NATURALGAS). GOLD and SILVER trade on a
    wider-than-monthly cycle (e.g. Dec/Feb/Apr/Jun/Aug/Oct) — a
    November GOLD option has no "GOLD26NOVFUT" to quote at all, so the
    naive same-month symbol 404s and the underlying spot silently stays
    0 (confirmed live: `quote(['MCX:GOLD26NOVFUT'])` → `{}`).

    2026-11-28 fix: the ORIGINAL bimonthly fix (2026-11-20) still used
    this function's own `expiry` parameter — `parse_tradingsymbol()`'s
    approximate "last Friday of the month" guess for a monthly MCX
    option — to decide whether to roll past the naive same-month
    symbol, with an early-return the instant the naive symbol was found
    listed at all. That early-return was itself the bug: GOLD's Dec
    future IS listed (real expiry 2026-12-04), but a DECEMBER *option*
    expires 2026-12-31 — AFTER its own same-month future already
    settled — so the naive "GOLD26DECFUT" match was real but WRONG; the
    option's true settlement partner is the February future. Fixed by
    requiring `option_symbol` (the full, un-approximated tradingsymbol)
    so the option's OWN REAL expiry can be read via an exact
    instrument-cache lookup, then delegating to the shared
    `resolve_mcx_option_underlying_future()` rule. The approximate
    `expiry` parameter is used ONLY to build the naive fallback symbol
    when an exact lookup isn't possible (no `option_symbol` given, or
    the option itself isn't — yet, or no longer — listed) — it is
    NEVER fed into the earliest-future-on-or-after rule itself, because
    that approximation can land AFTER a verified-monthly commodity's
    own real future expiry (confirmed live: CRUDEOIL's Dec 2026
    approximate expiry is 2026-12-25, but the real Dec future expires
    2026-12-18 — applying the rule to the approximation alone would
    wrongly roll CRUDEOIL to the January future). See the 2026-11-28
    docs/reference/mcx-expiry.md entry for the full writeup.

    Sync peek of the already-warm instruments cache (no network call).
    Performance: `_instrument_index()` (exact-symbol lookup) and
    `_mcx_futures_by_root_index()` (per-root sorted-futures lookup,
    inside `resolve_mcx_option_underlying_future`) are both O(1)-ish
    bounded caches keyed on `id(items)`, so this never scans the full
    instruments list — correct and cheap for every MCX commodity, not
    only a hand-verified subset (the old `_MCX_VERIFIED_MONTHLY_FUTURES`
    skip-list this replaced).
    """
    naive = futures_symbol_for_expiry(underlying, expiry)
    if not option_symbol:
        return naive
    from backend.api import cache as _cache
    cached = _cache.peek_stale("instruments")
    if cached is None:
        return naive
    items = cached.items
    exact_opt = _instrument_index(items).get(option_symbol.upper())
    if exact_opt is None or not exact_opt.x:
        return naive
    resolved = resolve_mcx_option_underlying_future(underlying, exact_opt.x, items)
    return resolved.s if resolved is not None else naive


def _close_time_for_row(row: dict, expiry: date) -> tuple[int, int]:
    """Return the IST market-close time for a position row, on `expiry`
    (the contract's own expiry date — the day the close boundary
    actually applies to, matching every other caller of
    `mcx_non_agri_close_time()`/`close_time_for_exchange()` in this
    codebase).

    Reads `row['exchange']` which the sim driver populates on every
    position row (driver.py sets it during seed). Live broker rows carry
    the exchange column from Kite's positions response.

    Routes through `close_time_for_exchange()` — the market-calendar SSOT
    — instead of a hardcoded flat (23, 30)/(15, 30) tuple, so MCX gets the
    real DST-aware close (23:30 in-DST, 23:55 in the US-winter window)
    rather than silently calibrating IV ~25 minutes short of the real
    close every winter. Falls back to NSE/NFO (15:30) when the exchange
    is absent, unrecognised, or the SSOT resolver itself fails.
    """
    from backend.shared.helpers.date_time_utils import close_time_for_exchange
    exch = (row.get("exchange") or "").upper()
    close_time = close_time_for_exchange(exch, expiry)
    return close_time if close_time is not None else (15, 30)


def calibrate_iv_for_row(row: dict, spot: float,
                         *, risk_free: float = DEFAULT_RISK_FREE,
                         ref_now: Optional[datetime] = None) -> Optional[float]:
    """
    Given a position row + a known underlying spot, calibrate IV so
    Black-Scholes(spot, strike, T, r, σ) matches the row's current
    last_price. Returns the σ, or None if the row isn't an option.
    """
    sym    = str(row.get("tradingsymbol") or "")
    parsed = parse_tradingsymbol(sym)
    if not parsed or parsed["kind"] != "opt":
        return None
    ltp    = row.get("last_price")
    if ltp is None or float(ltp) <= 0:
        return DEFAULT_IV
    expiry = parsed["expiry"]
    T_yrs  = days_to_expiry(expiry, ref=ref_now,
                             close_time=_close_time_for_row(row, expiry)) / 365.0
    return implied_vol(float(ltp), float(spot), parsed["strike"],
                       T_yrs, risk_free, parsed["opt_type"])


def reprice_row(row: dict, *, spot: float, sigma: Optional[float],
                risk_free: float = DEFAULT_RISK_FREE,
                ref_now: Optional[datetime] = None) -> Optional[float]:
    """
    Re-price a derivative row given a new underlying `spot` and a cached
    σ (only used for options). Returns the new last_price, or None if
    the row isn't a recognised derivative on this underlying.

    Futures track spot 1:1 (cost-of-carry over a few minutes is sub-tick).
    """
    sym    = str(row.get("tradingsymbol") or "")
    parsed = parse_tradingsymbol(sym)
    if not parsed:
        return None
    if parsed["kind"] == "fut":
        return float(spot)
    if parsed["kind"] == "opt":
        expiry = parsed["expiry"]
        T_yrs  = days_to_expiry(expiry, ref=ref_now,
                                close_time=_close_time_for_row(row, expiry)) / 365.0
        sig    = sigma if (sigma and sigma > 0) else DEFAULT_IV
        return black_scholes(float(spot), parsed["strike"],
                             T_yrs, risk_free, sig, parsed["opt_type"])
    return None


# ── Greeks ────────────────────────────────────────────────────────────


def greeks(S: float, K: float, T_years: float, r: float,
           sigma: float, opt_type: str) -> dict:
    """
    Per-share analytical Greeks for a vanilla European option. Thin
    wrapper over `_gbs_greeks()` with `b=r`, `db_dr=1.0` (cash spot —
    see that function's docstring for field definitions and units).
    """
    return _gbs_greeks(S, K, T_years, r, r, sigma, opt_type, db_dr=1.0)


def greeks_76(F: float, K: float, T_years: float, r: float,
             sigma: float, opt_type: str) -> dict:
    """
    Per-share analytical Greeks for a European option on a futures
    contract (Black-76). Thin wrapper over `_gbs_greeks()` with `b=0`,
    `db_dr=0.0` (futures price carries no cost-of-carry, and never
    co-moves with `r` — see that function's docstring).
    """
    return _gbs_greeks(F, K, T_years, r, 0.0, sigma, opt_type, db_dr=0.0)


# ── Probability of profit (POP) ───────────────────────────────────────


# ── Risk metrics + payoff curve ───────────────────────────────────────

def risk_metrics(*, S: float, K: float, T_years: float, r: float,
                 sigma: float, opt_type: str, qty: int,
                 entry_price: float, drift: "float | None" = None) -> dict:
    """
    Position-level max-profit / max-loss / breakeven / POP for a single-
    leg option position. `qty` is signed (positive = long, negative =
    short). `entry_price` is the per-share premium paid (long) or
    received (short) — typically `average_price` on the broker row, or
    the LTP for a hypothetical "what if I bought this now" view.

    `drift` is passed straight through to `prob_above()` — `None`
    (default) uses `r` (cash spot); pass `0.0` for a futures-underlying
    POP (MCX commodities — see `prob_above()`'s docstring).

    Returned fields are in absolute rupees for the whole position
    (i.e. already multiplied by |qty|). `max_profit` / `max_loss` may be
    `float('inf')` for unlimited-payoff legs; the API serializes that as
    null so the UI can render "∞".
    """
    if qty == 0:
        return {"max_profit": 0.0, "max_loss": 0.0, "breakeven": K, "pop": 0.0,
                "long_short": "flat"}

    long  = qty > 0
    n     = abs(int(qty))
    if opt_type == "CE":
        breakeven = K + entry_price
        if long:
            max_profit = float("inf")           # call going to +∞
            max_loss   = entry_price * n        # premium burns
            pop = prob_above(S, breakeven, T_years, r, sigma, drift=drift)
        else:
            max_profit = entry_price * n        # premium kept if expires worthless
            max_loss   = float("inf")
            pop = 1.0 - prob_above(S, breakeven, T_years, r, sigma, drift=drift)
    else:                                       # PE
        breakeven = K - entry_price
        if long:
            max_profit = max(0.0, K - entry_price) * n   # spot → 0 floor
            max_loss   = entry_price * n
            pop = 1.0 - prob_above(S, breakeven, T_years, r, sigma, drift=drift)
        else:
            max_profit = entry_price * n
            max_loss   = max(0.0, K - entry_price) * n
            pop = prob_above(S, breakeven, T_years, r, sigma, drift=drift)

    return {
        "max_profit": max_profit,
        "max_loss":   max_loss,
        "breakeven":  breakeven,
        "pop":        pop,
        "long_short": "long" if long else "short",
    }


# ── Multi-leg helpers ─────────────────────────────────────────────────
#
# A "leg" is a dict with the per-leg state we need:
#   {strike, opt_type, qty (signed), entry_price, T_years, sigma}
#
# All legs in a strategy must share the same underlying and (for v1)
# the same expiry. The route layer enforces that; the math here doesn't
# revalidate.


def multileg_payoff_curve(legs: list[dict], *, S: float,
                          r: float = DEFAULT_RISK_FREE,
                          span_pct: float = 0.10,
                          points: int = 51,
                          eval_T: Optional[float] = None,
                          S_grid: "Optional[np.ndarray]" = None) -> list[dict]:
    """
    Aggregate `(spot, today_value, expiry_value)` curve summed across all
    legs. `today_value` uses each leg's own (T_years, sigma); `expiry_value`
    evaluates at `eval_T` (the near-leg expiry for calendar/diagonal spreads).

    When `eval_T` is None all legs use intrinsic at T=0 (single-expiry
    behaviour, unchanged). When `eval_T` is set and a leg's T_years > eval_T,
    the far leg is re-priced with its remaining time (T_years - eval_T) via
    Black-Scholes rather than intrinsic, which is the correct P&L at the
    near-leg's expiry date for a calendar spread.

    The spot axis is `payoff_spot_grid()` (the even window plus strikes and
    breakevens) unless the caller passes its own `S_grid`.

    Both curves are net of cumulative entry cost, so they read as total
    position P&L.
    """
    if S <= 0 or not legs or points < 2:
        return []
    if S_grid is None:
        S_grid = payoff_spot_grid(legs, S=S, span_pct=span_pct, points=points,
                                  r=r, eval_T=eval_T)
    n = len(S_grid)
    total_cost = _legs_total_cost(legs)

    today_arr  = np.zeros(n, dtype=np.float64)
    expiry_arr = np.zeros(n, dtype=np.float64)
    for l in legs:
        leg_today, leg_expiry = _leg_today_expiry_arrays(l, S_grid, r, eval_T)
        today_arr  += leg_today
        expiry_arr += leg_expiry
    today_arr  -= total_cost
    expiry_arr -= total_cost
    return [
        {"spot":         round(float(S_grid[i]),     4),
         "today_value":  round(float(today_arr[i]),  2),
         "expiry_value": round(float(expiry_arr[i]), 2)}
        for i in range(n)
    ]


# ── Time-slice payoff curves ──────────────────────────────────────────
#
# Operators want to see how the position's value decays between Today
# and Expiry. A single intermediate curve at T-halfway already telegraphs
# theta acceleration; two slices (T-33%, T-67%) give a smoother visual
# without crowding the chart.
#
# Slice fractions are evenly spaced between Today (elapsed=0) and Expiry
# (elapsed=1):
#   1 → [0.5];   2 → [1/3, 2/3];   3 → [0.25, 0.5, 0.75]; …
# Each slice's curve uses the same Black-Scholes machinery the Today
# curve uses — just with `T_years × (1 − elapsed)` instead of full
# `T_years`. Output is parallel to the existing `payoff` array so the
# frontend can map each slice's `values[i]` to `payoff[i].spot` without
# a second spot grid.
#
# Each entry: {label: "T-Nd", elapsed_pct: float, days_left: float,
#              values: list[float]}.  `label` is a compact display
# string the chart legend can render.


def multileg_greeks(legs: list[dict], *, S: float,
                    r: float = DEFAULT_RISK_FREE) -> dict:
    """
    Position-level Greeks summed across all legs (signed qty applied per
    leg). Linear in qty so summation works directly. Returned in trader
    units (theta/day, vega per 1 % IV, rho per 1 % rate).

    Per-leg model dispatch: a leg dict carrying `is_mcx: True` (set by
    `_strategy_build_option_leg()` via `is_mcx_underlying()`) is priced
    with `greeks_76()` (Black-76, options on futures) instead of
    `greeks()` (cash-spot BS). Absent/False `is_mcx` — the default for
    any caller that doesn't set the key — keeps the exact BS path, so
    NSE equity/index aggregate Greeks are byte-identical to before this
    branch existed.
    """
    out = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}
    for l in legs:
        qty = int(l["qty"])
        kind = l.get("kind") or "opt"
        if kind == "fut":
            # Futures contribute pure delta (1 per share, signed by qty).
            # Gamma / Theta / Vega / Rho are zero — futures payoff is
            # linear in spot. Model-independent: true for both cash-spot
            # and futures-underlying futures legs alike.
            out["delta"] += qty
            continue
        K     = float(l["strike"])
        opt   = l["opt_type"]
        T_yrs = float(l.get("T_years") or 0)
        sig   = float(l.get("sigma") or DEFAULT_IV)
        # Apply scale_ratio so Greeks evaluate at the leg's own contract-
        # month spot rather than the chart's near-month reference spot.
        scale = float(l.get("scale_ratio") or 1.0)
        pricer = greeks_76 if l.get("is_mcx") else greeks
        g = pricer(S * scale, K, T_yrs, r, sig, opt)
        for k in out:
            out[k] += g[k] * qty
    return out


# ── Expected value + position metrics ─────────────────────────────────

def expected_value(curve: list[dict], *, S: float, T_years: float,
                   sigma: float, r: float = DEFAULT_RISK_FREE,
                   key: str = "expiry_value",
                   drift: "float | None" = None) -> float:
    """
    E[payoff at expiry] computed by integrating `curve[*][key]` against
    the risk-neutral lognormal pdf of the underlying spot at expiry:

        f(S_T) = (1 / (S_T σ √(2πT))) ·
                 exp(-(ln(S_T/S) − (drift − σ²/2)T)² / (2σ²T))

    `drift` is the risk-neutral drift of the underlying's log-price —
    `None` (default) uses `r` (cash spot, plain BS; byte-identical to
    every existing caller); pass `0.0` for a futures/forward underlying
    (MCX commodities — a futures price is already a risk-neutral
    martingale, no additional drift term). Generic parameter, not an
    `is_mcx` flag — mirrors `prob_above()`'s own convention.

    Trapezoidal rule across the curve's spot grid. The curve typically
    spans ±2.5σ which captures ~99 % of the lognormal mass, so
    truncation error is sub-percent for any reasonable strategy.
    Returns the position-level ₹ expected value (signed-qty payoff
    already baked into the curve via payoff_curve / multileg_payoff_curve).
    """
    if not curve or len(curve) < 2 or T_years <= 0 or sigma <= 0 or S <= 0:
        return 0.0
    mu_drift = r if drift is None else drift
    spots  = np.fromiter((p["spot"] for p in curve), dtype=np.float64, count=len(curve))
    values = np.fromiter((p[key]    for p in curve), dtype=np.float64, count=len(curve))
    # Risk-neutral lognormal PDF vectorized over the spot grid:
    #   f(S_T) = (1 / (S_T σ √(2πT))) · exp(-(ln(S_T/S) − (drift − σ²/2)T)² / (2σ²T))
    sqrt_T = math.sqrt(T_years)
    mu     = math.log(S) + (mu_drift - sigma * sigma / 2.0) * T_years
    inv_2v = 1.0 / (2.0 * sigma * sigma * T_years)
    norm_k = 1.0 / (sigma * sqrt_T * math.sqrt(2.0 * math.pi))
    safe   = spots > 0
    z      = np.log(np.where(safe, spots, 1.0)) - mu
    pdf    = np.where(safe, (norm_k / np.where(safe, spots, 1.0))
                              * np.exp(-z * z * inv_2v), 0.0)
    integrand = values * pdf
    # Trapezoidal rule — NumPy 2.x renames trapz → trapezoid.
    integral = float(np.trapezoid(integrand, spots))
    return round(integral, 2)


