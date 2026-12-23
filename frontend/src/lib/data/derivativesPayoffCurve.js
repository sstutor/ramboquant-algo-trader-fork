// Pure payoff-curve helpers extracted verbatim from admin/derivatives/+page.svelte
// (no behaviour change). Every function takes plain values; all reactive reads
// (strategy, _equityLinearLegs, _throttledTick, ...) stay in the page component.

import { expiryPnl } from '$lib/data/expiryPnl';
import { curveBreakevens } from '$lib/data/payoffBreakevens.js';

/** Backend payoff with the equity-holding contribution layered on
 *  per-spot. Operator: "include underlying from holdings in legs.
 *  show the cost price on it profit to offset option return in
 *  payoff graph."
 *
 *  When an eq leg is ENABLED it always contributes linearly:
 *    payoff_add(spot) = (spot − avg_cost) × effective_qty
 *  where effective_qty = current qty if still held, else
 *  opening_qty if the row was fully sold today. Both today AND
 *  expiry curves shift by the same amount (stock value doesn't
 *  decay).
 *
 *  Treating sold-today rows the same as held rows when enabled is
 *  a deliberate "what-if-still-held" simulation — the operator's
 *  opt-in is the signal that they want the underlying's full
 *  exposure reflected in the combined view. At the current spot
 *  the linear contribution ≈ the realised P&L (cost basis + sale
 *  near current LTP); at distant spots it shows the slope of
 *  having maintained the position. This is what makes the
 *  combined Δ chip change when the eq leg is checked.
 *
 *  Pass-through (same array identity) when `linearLegs` is empty
 *  (preserves strategy.payoff identity for OptionsPayoff $derived caches).
 *  @param {Array<{spot:number,today_value:number,expiry_value:number}>} base non-empty backend curve
 *  @param {Array<{qty:number,cost:number}>} linearLegs */
export function layerLinearLegsOnCurve(base, linearLegs) {
  if (linearLegs.length === 0) return base;
  return base.map(/** @param {{spot:number,today_value:number,expiry_value:number}} pt */ pt => {
    let add = 0;
    for (const l of linearLegs) add += (pt.spot - l.cost) * l.qty;
    return {
      ...pt,
      today_value:  pt.today_value  + add,
      expiry_value: pt.expiry_value + add,
    };
  });
}

/** Risk overlay values — recomputed from the merged curve when eq
 *  legs are present so MAX P / MAX L / breakevens reflect the
 *  combined position (stock + option) instead of the backend's
 *  option-only numbers. Caller guards the "no eq legs / empty curve"
 *  pass-through cases.
 *  @param {any} baseRisk
 *  @param {Array<{spot:number,expiry_value:number}>} curve non-empty */
export function riskFromMergedCurve(baseRisk, curve) {
  // Walk the expiry curve over the displayed range.
  let maxP = -Infinity, maxL = Infinity;
  for (const pt of curve) {
    const v = pt.expiry_value;
    if (v > maxP) maxP = v;
    if (v < maxL) maxL = v;
  }
  // Breakevens of the merged (stock + option) expiry curve. Equity legs
  // are straight lines and the backend's spot axis already contains
  // every option strike, so the shared helper's interpolation is exact.
  const breakevens = curveBreakevens(curve);
  return { ...baseRisk, max_profit: maxP, max_loss: maxL, breakevens };
}

/** Client-side intrinsic payoff grid: 41 points from 80 % to 120 % of
 *  `spot`. Returns [] when spot ≤ 0 (no price data at all).
 *
 *  Empty `activeLegs` → flat line at `expiredConstant` (y=0 on a cold
 *  start, or the frozen value when this root's ENTIRE F&O book is
 *  expired-but-held — the GOLD/GOLDM case). `today_value` also carries
 *  `expiredConstant` (not just `expiry_value`) — an expired-and-settled
 *  contract has no more time decay, so "today" and "at expiry" are the
 *  SAME frozen number.
 *
 *  Otherwise `today_value` is null (OptionsPayoff suppresses the amber
 *  today curve until the backend BS response arrives) and `expiry_value`
 *  is the intrinsic sum via the shared `expiryPnl()` SSOT.
 *  @param {number} spot
 *  @param {any[]} activeLegs
 *  @param {number} expiredConstant */
export function buildClientPayoffGrid(spot, activeLegs, expiredConstant) {
  if (spot <= 0) return [];

  // 41-point grid from 80 % to 120 % of spot.
  const lo = spot * 0.80;
  const hi = spot * 1.20;
  const n  = 41;
  const step = (hi - lo) / (n - 1);
  /** @type {Array<{spot: number, today_value: number|null, expiry_value: number}>} */
  const out = [];

  if (activeLegs.length === 0) {
    for (let i = 0; i < n; i++) {
      out.push({ spot: lo + i * step, today_value: expiredConstant, expiry_value: expiredConstant });
    }
    return out;
  }

  for (let i = 0; i < n; i++) {
    const s = lo + i * step;
    let sum = expiredConstant;
    let anyValid = expiredConstant !== 0;
    for (const l of activeLegs) {
      const v = expiryPnl({ ...l, kind: l.kind ?? 'fut' }, s);
      if (v != null) { sum += v; anyValid = true; }
    }
    if (!anyValid) { out.push({ spot: s, today_value: 0, expiry_value: 0 }); continue; }
    out.push({ spot: s, today_value: null, expiry_value: sum });
  }
  return out;
}

/** Aggregate Greeks with the equity-holding contribution layered on.
 *  Long stock has delta = +1 per share, gamma/theta/vega/rho = 0
 *  (linear payoff, no convexity, no decay, no IV/rate sensitivity).
 *  Short stock contributes -1 per share. Pass-through (same identity)
 *  when there is no net extra delta.
 *  @param {any} base @param {Array<{qty:number}>} linearLegs */
export function greeksWithLinearDelta(base, linearLegs) {
  if (linearLegs.length === 0) return base;
  let extraDelta = 0;
  for (const l of linearLegs) extraDelta += l.qty;
  if (extraDelta === 0) return base;
  return { ...base, delta: Number(base.delta || 0) + extraDelta };
}

/** Risk-of-ruin ratio (|max_loss| / |net_cost|). Null when the divisor is
 *  near zero or max_loss is unbounded; rendered as '—' in the UI.
 *  @param {number|null|undefined} ml @param {number|null|undefined} nc */
export function riskOfRuinRatio(ml, nc) {
  if (ml == null || !Number.isFinite(ml)) return null;
  if (nc == null || Math.abs(nc) <= 1) return null;
  return Math.abs(ml) / Math.abs(nc);
}

/** R:R ratio recomputed from the merged risk (max_profit / |max_loss|).
 *  Falls back to the backend's strategy.risk.rr_ratio when no eq
 *  legs are layered (merged missing, or identical to the base risk).
 *  Returns null when either side is unbounded.
 *  @param {any} merged @param {any} baseRisk */
export function rrRatioFromRisk(merged, baseRisk) {
  if (!merged || merged === baseRisk) return baseRisk?.rr_ratio ?? null;
  const mp = merged.max_profit;
  const ml = merged.max_loss;
  if (mp == null || ml == null || !Number.isFinite(mp) || !Number.isFinite(ml)) return null;
  if (Math.abs(ml) < 1) return null;
  return mp / Math.abs(ml);
}
