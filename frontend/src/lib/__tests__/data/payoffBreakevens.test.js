import { describe, it, expect } from 'vitest';
import { curveBreakevens } from '../../data/payoffBreakevens.js';

// Bull call spread: buy 120000 CE @2000, sell 125000 CE @800 (net debit 1200).
const bull = (s) => Math.max(0, s - 120000) - Math.max(0, s - 125000) - 1200;
// Both long: buy 120000 CE @2000 and 125000 CE @800 (net debit 2800).
const bothLong = (s) => Math.max(0, s - 120000) + Math.max(0, s - 125000) - 2800;

/** Curve on an axis that includes the strikes, like the backend's. */
function curveOf(fn, extra = []) {
  const xs = new Set(extra);
  for (let i = 0; i <= 50; i++) xs.add(115000 + i * 260.37);
  return [...xs].sort((a, b) => a - b).map((spot) => ({ spot, expiry_value: fn(spot) }));
}

describe('curveBreakevens', () => {
  it('bull call spread → 121200', () => {
    expect(curveBreakevens(curveOf(bull, [120000, 125000]))).toEqual([121200]);
  });

  it('both long → 122800', () => {
    expect(curveBreakevens(curveOf(bothLong, [120000, 125000]))).toEqual([122800]);
  });

  it('offset shifts the breakeven exactly (strikes on the grid)', () => {
    // +500 realised: bull spread now breaks even at 120700.
    expect(curveBreakevens(curveOf(bull, [120000, 125000]), { offset: 500 })).toEqual([120700]);
  });

  it('a grid point exactly at zero is reported once', () => {
    expect(curveBreakevens(curveOf(bull, [120000, 121200, 125000]))).toEqual([121200]);
  });

  it('a flat zero stretch reports its edges only', () => {
    const c = [0, 1, 2, 3, 4].map((s) => ({ spot: s, expiry_value: s < 1 ? -1 : s > 3 ? 1 : 0 }));
    expect(curveBreakevens(c)).toEqual([1, 3]);
  });

  it('ignores null values and short curves', () => {
    expect(curveBreakevens([])).toEqual([]);
    expect(curveBreakevens([{ spot: 1, expiry_value: null }, { spot: 2, expiry_value: 1 }])).toEqual([]);
  });
});
