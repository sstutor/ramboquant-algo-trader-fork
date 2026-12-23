/**
 * Breakevens (zero crossings) of a payoff curve's expiry values.
 *
 * The backend's spot axis (`payoff_spot_grid()` in
 * backend/api/algo/derivatives.py) contains every leg's strike and every
 * breakeven inside the chart window. For a single-expiry basket the expiry
 * payoff is piecewise linear with kinks only at the strikes, so between two
 * neighbouring curve points it is a straight line and linear interpolation
 * gives the exact zero — including after a constant vertical shift
 * (`offset`, e.g. the payoff chart's `expiryPnlOffset`). For a calendar or
 * diagonal basket the far leg is curved, so the result is a close
 * approximation; the backend's own `risk.breakevens` stays exact there.
 *
 * A point that is exactly zero counts once, and only when it borders a
 * non-zero point, so a flat zero stretch reports its ends rather than
 * every sample, and no breakeven is listed twice.
 *
 * Only crossings inside the curve's range are found; when no offset is
 * applied, prefer the backend list, which also covers breakevens beyond
 * the chart window.
 *
 * @param {Array<{spot:number, [k:string]:any}>} curve
 * @param {{key?: string, offset?: number}} [opts]
 * @returns {number[]} ascending, rounded to 2 dp
 */
export function curveBreakevens(curve, { key = 'expiry_value', offset = 0 } = {}) {
  if (!Array.isArray(curve) || curve.length < 2) return [];
  const EPS = 1e-6;
  const xs = [];
  const ys = [];
  for (const p of curve) {
    const v = p?.[key];
    if (v == null || !Number.isFinite(Number(v)) || !Number.isFinite(Number(p.spot))) continue;
    xs.push(Number(p.spot));
    ys.push(Number(v) + (offset || 0));
  }
  const n = xs.length;
  /** @type {number[]} */
  const out = [];
  for (let i = 0; i < n; i++) {
    const zi = Math.abs(ys[i]) <= EPS;
    if (zi) {
      const prevNz = i > 0 && Math.abs(ys[i - 1]) > EPS;
      const nextNz = i < n - 1 && Math.abs(ys[i + 1]) > EPS;
      if (prevNz || nextNz) out.push(xs[i]);
      continue;
    }
    if (i < n - 1 && Math.abs(ys[i + 1]) > EPS && (ys[i] < 0) !== (ys[i + 1] < 0)) {
      const t = ys[i] / (ys[i] - ys[i + 1]);
      out.push(xs[i] + t * (xs[i + 1] - xs[i]));
    }
  }
  const rounded = out.map((x) => Math.round(x * 100) / 100);
  return [...new Set(rounded)].sort((a, b) => a - b);
}
