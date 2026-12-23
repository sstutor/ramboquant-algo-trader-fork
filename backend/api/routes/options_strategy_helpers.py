"""Pure strategy-analytics helpers (cache keys, leg parsing, as-of override, quote fetch) extracted from options.py.

No behaviour change: bodies are moved verbatim; `backend.api.routes.options`
re-exports every name so existing imports and patch targets keep working.
"""
from __future__ import annotations
from backend.api.helpers.quote_gateway import gateway_quote
from backend.api.algo.derivatives import DEFAULT_RISK_FREE, _accumulate_leg_slice, days_to_expiry, option_quote_key, parse_tradingsymbol
from litestar.exceptions import HTTPException
from backend.api.routes.options_schemas import LegDetail, OptionGreeks
from typing import Optional
import asyncio
from datetime import date
import hashlib
import json
import math
import numpy as np
from backend.api.routes.options_quote_helpers import _leg_expiry_iso, _ltp_from_quote

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.options")

def _leg_curve_cache_key(
    resolved_legs: list[dict],
    span_pct: float,
    span_sigmas: float,
    points: int,
    time_slices: int,
) -> str:
    """Compute a blake2b-16 hex key over the leg-geometry + shape params.

    Uses the same blake2b primitive as _strategy_cache_key — one hash
    implementation for both caches (SSOT).  The payload encodes the resolved
    leg geometry (strike, opt_type, qty, entry_price, T_years, sigma,
    scale_ratio, kind) rather than the raw StrategyRequest fields, because
    the impl has already resolved LTP → sigma by the time this is called.
    span_pct here is the *resolved* span (after σ×√T auto-derivation) so
    the key is stable across re-polls where span_sigmas is identical.
    """
    # Normalise leg geometry — sort by (kind, strike, qty) for stable key
    # regardless of leg submission order.
    canonical_legs = sorted(
        [
            {
                "kind":        l.get("kind") or "opt",
                "strike":      round(float(l.get("strike") or 0), 4),
                "opt_type":    l.get("opt_type") or "",
                "qty":         int(l.get("qty") or 0),
                "entry_price": round(float(l.get("entry_price") or 0), 6),
                "T_years":     round(float(l.get("T_years") or 0), 8),
                "sigma":       round(float(l.get("sigma") or 0), 8),
                "scale_ratio": round(float(l.get("scale_ratio") or 1.0), 8),
            }
            for l in resolved_legs
        ],
        key=lambda d: (d["kind"], d["strike"], d["qty"]),
    )
    payload = json.dumps(
        {
            "legs":        canonical_legs,
            "span_pct":    round(float(span_pct), 8),
            "span_sigmas": round(float(span_sigmas), 6),
            "points":      int(points),
            "time_slices": int(time_slices),
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    return hashlib.blake2b(payload, digest_size=16).hexdigest()

def _strategy_cache_key(data: "StrategyRequest") -> str:
    """Compute a blake2b-16 hex key from the request fields that fully
    determine the response.  The key covers:
      - canonical sorted leg tuples (symbol, qty, avg_cost, ltp, iv, expiry)
      - spot override (None → broker resolves)
      - span_pct, span_sigmas, points, time_slices
      - as_of_days (what-if DTE slider), only when non-null — see below

    Legs are sorted by (symbol, qty) so leg order doesn't create spurious
    cache misses for the same basket.
    """
    sorted_legs = sorted(
        [
            (
                (leg.symbol or "").upper().strip(),
                int(leg.qty),
                round(float(leg.avg_cost), 6) if leg.avg_cost is not None else None,
                round(float(leg.ltp), 6)      if leg.ltp      is not None else None,
                round(float(leg.iv),  6)       if leg.iv       is not None else None,
                leg.expiry,
            )
            for leg in data.legs
        ],
        key=lambda t: (t[0], t[1]),
    )
    payload: dict = {
        "legs":        sorted_legs,
        "spot":        round(float(data.spot), 6) if data.spot is not None else None,
        "span_pct":    round(float(data.span_pct), 6) if data.span_pct is not None else None,
        "span_sigmas": round(float(data.span_sigmas), 6),
        "points":      int(data.points),
        "time_slices": int(data.time_slices),
    }
    # Omitted entirely (not even as a `None` key) when the caller didn't
    # set it, so every existing default request hashes to the EXACT same
    # key it did before this field existed — the no-op invariant must
    # hold at the cache-key level too, not just in the returned value.
    # Included whenever set, so a what-if slider drag (as_of_days=5) can
    # never read back a sibling drag's (as_of_days=10) cached response
    # within the 5s TTL — each distinct value gets its own cache entry,
    # and a drag back to the default (as_of_days=None) always misses
    # into the real default-shaped key, never a poisoned reprice.
    if data.as_of_days is not None:
        payload["as_of_days"] = round(float(data.as_of_days), 6)
    encoded = json.dumps(
        payload,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    return hashlib.blake2b(encoded, digest_size=16).hexdigest()

def _strategy_validate_and_parse(data: "StrategyRequest") -> dict:
    """Validate the request shape and pre-parse every leg symbol.

    Returns:
        parsed_by_sym — {UPPERCASE_SYM: parse_tradingsymbol(sym) | None}

    Raises HTTPException(400) if data.legs is empty.
    """
    if not data.legs:
        raise HTTPException(status_code=400, detail="legs is required")
    return {
        (leg.symbol or "").upper().strip(): parse_tradingsymbol((leg.symbol or "").upper().strip())
        for leg in data.legs
    }

def _strategy_anchor_from_modal_expiry(
    leg_expiries: list[tuple[str, str, str]],
) -> tuple[Optional[str], Optional[date]]:
    """Counter-based modal-expiry picker with option-preferred anchor.

    leg_expiries: list of (expiry_iso, kind, symbol) tuples.
    Returns (anchor_symbol, expiry_hint) where expiry_hint uses
    date.fromisoformat (stdlib canonical).
    Tie-break: front-month (earliest expiry) wins when two months
    have equal leg counts.
    """
    from collections import Counter
    expiry_counts = Counter(e for (e, _k, _s) in leg_expiries)
    modal_expiry = min(
        expiry_counts.keys(),
        key=lambda e: (-expiry_counts[e], e),
    )
    modal_legs = [(k, s) for (e, k, s) in leg_expiries if e == modal_expiry]
    option_modal = next((s for (k, s) in modal_legs if k == "opt"), None)
    futures_modal = next((s for (k, s) in modal_legs if k == "fut"), None)
    anchor_symbol = option_modal or futures_modal
    try:
        expiry_hint: Optional[date] = date.fromisoformat(modal_expiry)
    except Exception:
        expiry_hint = None
    return anchor_symbol, expiry_hint

def _strategy_pick_spot_anchor(
    data: "StrategyRequest",
    parsed_by_sym: dict,
) -> tuple[Optional[str], Optional[date]]:
    """Pick the spot ANCHOR leg — modal-expiry, option-preferred, front-month
    tie-break. See the exhaustive rationale block in the caller.

    Returns:
        (anchor_symbol, expiry_hint)
        Falls back to legs[0] symbol if none of the legs parse (defensive).
    """
    leg_expiries: list[tuple[str, str, str]] = []
    for leg in data.legs:
        p = parsed_by_sym.get(leg.symbol.upper().strip())
        if not p:
            continue
        kind = p.get("kind") or ""
        expiry_iso = _leg_expiry_iso(leg, p)
        leg_expiries.append((expiry_iso, kind, leg.symbol.upper().strip()))
    anchor_symbol: Optional[str] = None
    expiry_hint: Optional[date] = None
    if leg_expiries:
        anchor_symbol, expiry_hint = _strategy_anchor_from_modal_expiry(leg_expiries)
    if anchor_symbol is None and data.legs:
        anchor_symbol = data.legs[0].symbol
    return anchor_symbol, expiry_hint

def _strategy_option_T_range(
    data: "StrategyRequest",
    parsed_by_sym: dict,
    close_time: tuple[int, int],
) -> tuple[float, float]:
    """Compute (eval_T, T_yrs_shared) — earliest and latest option leg T_years.
    Returns (0.0, 0.0) if the basket has no option legs (fut-only).
    """
    _option_T_list = [
        days_to_expiry(
            date.fromisoformat(_leg_expiry_iso(leg, parsed_by_sym.get(leg.symbol.upper().strip()))),
            close_time=close_time,
        ) / 365.0
        for leg in data.legs
        if parsed_by_sym.get(leg.symbol.upper().strip()) and
           parsed_by_sym.get(leg.symbol.upper().strip()).get("kind") == "opt"
    ]
    eval_T = min(_option_T_list) if _option_T_list else 0.0
    T_yrs_shared = max(_option_T_list) if _option_T_list else 0.0
    return eval_T, T_yrs_shared

def _strategy_resolve_as_of_elapsed(as_of_days: float, current_dte_days: float) -> float:
    """Convert a caller-supplied "days remaining" what-if value into the
    `elapsed` fraction `_accumulate_leg_slice()` expects (0 = today's
    full time-to-expiry, 1 = expiry/intrinsic).

    `current_dte_days <= 0` means the basket is already at or past its
    own near-leg expiry — there is no "days remaining" left to fit a
    reprice to, so `elapsed` is forced to 1 (intrinsic), matching the
    `eval_T<=0` branch's own at/past-expiry convention.

    `as_of_days` is clamped to `[0, current_dte_days]` so a caller can't
    request a negative days-remaining or more than the position's own
    real current DTE. A non-finite input (NaN/±inf — not reachable via a
    real JSON request, but defended anyway) also resolves to 1.0 rather
    than propagating NaN through the curve.
    """
    if current_dte_days <= 0 or not math.isfinite(as_of_days):
        return 1.0
    clamped_days = min(max(float(as_of_days), 0.0), float(current_dte_days))
    return 1.0 - clamped_days / float(current_dte_days)

def _strategy_apply_as_of_days_override(
    curve: list[dict],
    resolved_legs: list[dict],
    S: float,
    span_pct_resolved: float,
    pts: int,
    as_of_days: float,
    current_dte_days: float,
    S_grid: "Optional[np.ndarray]" = None,
) -> None:
    """Overwrite `curve[i]["today_value"]` IN PLACE with a what-if reprice
    at `as_of_days` days remaining to the basket's own near-leg expiry.

    Reuses `_accumulate_leg_slice()` — the SAME elapsed-fraction machinery
    `multileg_intermediate_curves()` already uses for its fixed-count
    T-33%/T-67% slices — rather than a second, independently-derived
    reprice path. `expiry_value`/`spot` are left completely untouched;
    only `today_value` is replaced.

    `S_grid` is the exact (unrounded) spot axis the curve was built on —
    `payoff_spot_grid()`, passed through by `_strategy_compute_curves()`.
    When absent it is rebuilt from the curve's own (4 dp) spots, which
    keeps the reprice index-aligned with the curve.
    """
    elapsed = _strategy_resolve_as_of_elapsed(as_of_days, current_dte_days)
    if S_grid is None:
        S_grid = np.array([pt["spot"] for pt in curve], dtype=np.float64)
    total_cost = sum(
        float(l.get("entry_price") or 0) * int(l.get("qty") or 0)
        for l in resolved_legs
    )
    slice_arr = _accumulate_leg_slice(
        resolved_legs, S_grid, elapsed, DEFAULT_RISK_FREE,
    ) - total_cost
    for _i, _pt in enumerate(curve):
        if _i < len(slice_arr):
            _pt["today_value"] = round(float(slice_arr[_i]), 2)

def _build_leg_details_list(leg_details: list) -> list:
    """Convert leg_details dicts to LegDetail instances."""
    return [
        LegDetail(
            symbol=l["symbol"], opt_type=l["opt_type"], strike=l["strike"],
            qty=l["qty"], avg_cost=l["avg_cost"], ltp=l["ltp"], iv=l["iv"],
            theoretical=l["theoretical"], discrepancy=l["discrepancy"],
            greeks=OptionGreeks(**l["greeks"]),
            ltp_source=l["ltp_source"], iv_source=l["iv_source"],
        )
        for l in leg_details
    ]

def _strategy_option_expiry_set(
    data: "StrategyRequest",
    parsed_by_sym: dict,
) -> tuple[set, str, date]:
    """Return (option_expiries, shared_expiry_iso, shared_expiry).
    Prefers min(option leg expiries); falls back to min of all expiries
    when there are no option legs (futures-only basket)."""
    all_expiries = {
        _leg_expiry_iso(leg, parsed_by_sym.get(leg.symbol.upper().strip()))
        for leg in data.legs
    }
    option_expiries = {
        _leg_expiry_iso(leg, parsed_by_sym.get(leg.symbol.upper().strip()))
        for leg in data.legs
        if (p := parsed_by_sym.get(leg.symbol.upper().strip())) and p.get("kind") == "opt"
    }
    shared_expiry_iso = min(option_expiries) if option_expiries else min(all_expiries)
    shared_expiry = date.fromisoformat(shared_expiry_iso)
    return option_expiries, shared_expiry_iso, shared_expiry

async def _strategy_fetch_bulk_quote(
    need_quote: dict,
    _price_broker,
) -> dict:
    """Fire a bulk broker.quote() for all symbols in need_quote.
    Returns an empty dict when need_quote is empty or the call fails."""
    quote_resp: dict = {}
    if need_quote:
        try:
            quote_resp = await gateway_quote(
                _price_broker, list(need_quote.keys()), 10.0, "strategy", raise_on_fail=True,
            )
        except asyncio.TimeoutError:
            logger.warning("Strategy quote() timed out (10s)")
        except Exception as e:
            logger.warning(f"Strategy quote() failed: {e}")
    return quote_resp

def _strategy_collect_leg_metadata(
    data: "StrategyRequest",
    parsed_by_sym: dict,
) -> tuple[set[str], set[str], dict[str, str]]:
    """Validate each leg + collect roots/expiries + build need_quote map.

    Returns:
        (roots, expiries, need_quote)
          - roots: {parsed[root]} across all legs
          - expiries: {leg_expiry_iso} across all legs
          - need_quote: {option_quote_key(sym): sym} for legs whose LTP
            wasn't supplied by the caller (ltp<=0 → broker fetch)

    Raises HTTPException(400) for empty/unrecognised legs or mixed roots.
    """
    roots: set[str] = set()
    expiries: set[str] = set()
    need_quote: dict[str, str] = {}
    for leg in data.legs:
        sym = (leg.symbol or "").upper().strip()
        if not sym:
            raise HTTPException(status_code=400, detail="leg.symbol is required")
        parsed = parsed_by_sym.get(sym)
        if not parsed or parsed.get("kind") not in ("opt", "fut"):
            raise HTTPException(
                status_code=400,
                detail=f"'{sym}' isn't a recognised option or futures contract."
            )
        roots.add(parsed["root"])
        leg_expiry = _leg_expiry_iso(leg, parsed)
        expiries.add(leg_expiry)
        # SIM leg LTP fast path: only queue legs that need a broker quote.
        if leg.ltp is None or leg.ltp <= 0:
            need_quote[option_quote_key(sym)] = sym
    if len(roots) > 1:
        raise HTTPException(
            status_code=400,
            detail=f"All legs must share an underlying; got {sorted(roots)}"
        )
    return roots, expiries, need_quote

def _strategy_build_futures_leg(
    leg,
    sym: str,
    quote_resp: dict,
    S_leg: float,
    scale_ratio: float,
    qty: int,
) -> tuple[dict, dict]:
    """Resolve a futures leg → (resolved_leg dict, leg_detail dict).
    LTP chain: operator override → broker quote → avg_cost → S_leg estimate.
    """
    fut_ltp: Optional[float] = None
    fut_src: str = "none"
    if leg.ltp is not None and leg.ltp > 0:
        fut_ltp, fut_src = float(leg.ltp), "override"
    else:
        q = quote_resp.get(option_quote_key(sym)) or {}
        fut_ltp, fut_src = _ltp_from_quote(q)
    if fut_ltp is None and leg.avg_cost is not None and leg.avg_cost > 0:
        fut_ltp, fut_src = float(leg.avg_cost), "avg_cost"
    if fut_ltp is None or fut_ltp <= 0:
        fut_ltp, fut_src = float(S_leg), "estimated"
    fut_entry = float(leg.avg_cost) if leg.avg_cost is not None else fut_ltp
    resolved = {
        "kind":        "fut",
        "qty":         qty,
        "entry_price": fut_entry,
        "scale_ratio": scale_ratio,
    }
    fut_g = {"delta": 1.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}
    detail = {
        "symbol":      sym,
        "opt_type":    "FUT",
        "strike":      0.0,
        "qty":         qty,
        "avg_cost":    fut_entry,
        "ltp":         fut_ltp,
        "iv":          0.0,
        "theoretical": fut_ltp,
        "discrepancy": 0.0,
        "greeks":      fut_g,
        "ltp_source":  fut_src,
        "iv_source":   "n/a",
    }
    return resolved, detail

def _strategy_ltp_from_leg_or_quote(
    leg,
    sym: str,
    quote_resp: dict,
) -> tuple[Optional[float], str]:
    """First two steps of the option LTP chain: operator override → broker quote.
    Returns (ltp_val, ltp_source) where ltp_val may be None when both miss."""
    if leg.ltp is not None and leg.ltp > 0:
        return float(leg.ltp), "override"
    q = quote_resp.get(option_quote_key(sym)) or {}
    return _ltp_from_quote(q)

async def _strategy_snapshot_quote_fallback(need_quote: dict) -> dict:
    """Closed-hours `snapshot_fn` counterpart to `_strategy_fetch_bulk_quote`
    — reads each needed leg's most recent frozen `daily_book.ltp` instead
    of calling the live broker (P2-A, 2026-11-29 audit).

    Returns the SAME shape `_price_broker.quote()` would (keyed by
    `option_quote_key(sym)`, values shaped `{"last_price": None, "ohlc":
    {"close": <frozen ltp>}}`), so it slots into the existing `_ltp_from_quote()`
    LTP chain unchanged — it picks up the frozen value via its own `ohlc.close`
    branch, never `last_price` (that branch is reserved for a genuinely LIVE
    read, which this is not). A symbol with no daily_book row at all is
    simply absent from the result — same as an empty `quote_resp` today —
    so the existing avg_cost/estimated fallbacks in `_strategy_ltp_apply_fallbacks`
    /`_strategy_build_futures_leg` still apply unchanged for it.

    `kind IN ('positions', 'holdings')` because an F&O leg's own frozen
    snapshot can be filed under either kind depending on account state;
    `ltp > 0` excludes a genuinely null/zero capture (same guard every
    other closed-hours daily_book reader in this codebase already uses).
    One row per symbol — the latest `captured_at` — via `DISTINCT ON`.
    """
    symbols = list(need_quote.values())
    if not symbols:
        return {}
    from sqlalchemy import text as _sa_text
    from backend.api.database import async_session

    out: dict = {}
    try:
        async with async_session() as session:
            result = await session.execute(
                _sa_text(
                    "SELECT DISTINCT ON (symbol) symbol, ltp "
                    "FROM daily_book "
                    "WHERE symbol = ANY(:syms) AND kind IN ('positions', 'holdings') "
                    "AND ltp IS NOT NULL AND ltp > 0 "
                    "ORDER BY symbol, captured_at DESC"
                ),
                {"syms": symbols},
            )
            rows = result.all()
    except Exception as e:
        logger.warning(f"Strategy snapshot-quote fallback failed: {e}")
        return {}
    by_sym = {r[0]: float(r[1]) for r in rows}
    for quote_key, sym in need_quote.items():
        ltp = by_sym.get(sym)
        if ltp is not None:
            out[quote_key] = {"last_price": None, "ohlc": {"close": ltp}}
    return out


def _mcx_leg_scale_ratio(fut_sym: Optional[str], s_leg: float, S: float,
                         anchor_contract: Optional[str]) -> float:
    """Per-leg MCX scale ratio S_leg / S.

    A leg whose scaling future IS the contract the spot anchor `S` was priced
    from is 1.0 by definition (the cached `s_leg` and live `S` only differ by
    cache age). Contracts compare after dropping an exchange prefix, trimming
    and upper-casing; no anchor, or any other future, keeps `s_leg / S`.
    """
    if not (s_leg > 0):
        return 1.0
    def _norm(sym: Optional[str]) -> str:
        return (sym or "").rsplit(":", 1)[-1].strip().upper()
    if anchor_contract and _norm(fut_sym) and _norm(fut_sym) == _norm(anchor_contract):
        return 1.0
    return s_leg / S
