import { describe, it, expect } from 'vitest';
import {
  layerLinearLegsOnCurve, riskFromMergedCurve, buildClientPayoffGrid,
  greeksWithLinearDelta, riskOfRuinRatio, rrRatioFromRisk,
} from '$lib/data/derivativesPayoffCurve.js';

const curve = [
  { spot: 90, today_value: -10, expiry_value: -20 },
  { spot: 100, today_value: 0, expiry_value: 0 },
  { spot: 110, today_value: 10, expiry_value: 30 },
];

describe('layerLinearLegsOnCurve', () => {
  it('passes the same array through when no linear legs', () => {
    expect(layerLinearLegsOnCurve(curve, [])).toBe(curve);
  });
  it('adds (spot - cost) * qty to both curves', () => {
    const out = layerLinearLegsOnCurve(curve, [{ qty: 2, cost: 100 }]);
    expect(out.map(p => p.expiry_value)).toEqual([-40, 0, 50]);
    expect(out.map(p => p.today_value)).toEqual([-30, 0, 30]);
    expect(out[0].spot).toBe(90);
  });
});

describe('riskFromMergedCurve', () => {
  it('computes max/min and interpolated breakevens', () => {
    const r = riskFromMergedCurve({ ev: 5 }, [
      { spot: 90, expiry_value: -20 }, { spot: 100, expiry_value: 10 }, { spot: 110, expiry_value: -10 },
    ]);
    expect(r.max_profit).toBe(10);
    expect(r.max_loss).toBe(-20);
    expect(r.ev).toBe(5);
    expect(r.breakevens[0]).toBeCloseTo(96.67, 6); // curveBreakevens rounds to 2 dp
    expect(r.breakevens[1]).toBeCloseTo(105, 6);
  });
  it('skips flat zero segments (av === bv)', () => {
    const r = riskFromMergedCurve({}, [{ spot: 1, expiry_value: 0 }, { spot: 2, expiry_value: 0 }]);
    expect(r.breakevens).toEqual([]);
  });
});

describe('buildClientPayoffGrid', () => {
  it('returns [] for non-positive spot', () => {
    expect(buildClientPayoffGrid(0, [], 0)).toEqual([]);
  });
  it('flat line at the expired constant when no active legs', () => {
    const g = buildClientPayoffGrid(100, [], 7);
    expect(g).toHaveLength(41);
    expect(g[0].spot).toBeCloseTo(80);
    expect(g[40].spot).toBeCloseTo(120);
    expect(g.every(p => p.today_value === 7 && p.expiry_value === 7)).toBe(true);
  });
  it('intrinsic expiry curve with null today_value for a future leg', () => {
    const g = buildClientPayoffGrid(100, [{ kind: 'fut', qty: 1, avg: 100, avg_price: 100 }], 0);
    expect(g).toHaveLength(41);
    expect(g[0].today_value).toBeNull();
    expect(g[20].spot).toBeCloseTo(100);
    expect(typeof g[20].expiry_value).toBe('number');
  });
});

describe('greeksWithLinearDelta', () => {
  const base = { delta: 1.5, gamma: 0.1 };
  it('passes through with no legs or zero net delta', () => {
    expect(greeksWithLinearDelta(base, [])).toBe(base);
    expect(greeksWithLinearDelta(base, [{ qty: 3 }, { qty: -3 }])).toBe(base);
  });
  it('adds net equity qty to delta', () => {
    expect(greeksWithLinearDelta(base, [{ qty: 2 }, { qty: 1 }])).toEqual({ delta: 4.5, gamma: 0.1 });
  });
});

describe('riskOfRuinRatio / rrRatioFromRisk', () => {
  it('ror is null on unbounded loss or near-zero cost', () => {
    expect(riskOfRuinRatio(null, 100)).toBeNull();
    expect(riskOfRuinRatio(Infinity, 100)).toBeNull();
    expect(riskOfRuinRatio(-50, 1)).toBeNull();
    expect(riskOfRuinRatio(-50, null)).toBeNull();
    expect(riskOfRuinRatio(-50, -100)).toBe(0.5);
  });
  it('rr falls back to base rr_ratio when merged is missing or identical', () => {
    const base = { rr_ratio: 2.5 };
    expect(rrRatioFromRisk(null, base)).toBe(2.5);
    expect(rrRatioFromRisk(base, base)).toBe(2.5);
    expect(rrRatioFromRisk(null, undefined)).toBeNull();
  });
  it('rr from merged: mp/|ml|, null when unbounded or ml tiny', () => {
    const base = { rr_ratio: 9 };
    expect(rrRatioFromRisk({ max_profit: 300, max_loss: -100 }, base)).toBe(3);
    expect(rrRatioFromRisk({ max_profit: null, max_loss: -100 }, base)).toBeNull();
    expect(rrRatioFromRisk({ max_profit: 10, max_loss: -0.5 }, base)).toBeNull();
    expect(rrRatioFromRisk({ max_profit: Infinity, max_loss: -5 }, base)).toBeNull();
  });
});
