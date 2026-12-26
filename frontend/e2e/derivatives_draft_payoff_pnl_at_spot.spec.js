/**
 * derivatives_draft_payoff_pnl_at_spot.spec.js — issue #129.
 *
 * A draft leg has no broker `pnl`. It used to count as 0 in
 * `candidatesActualPnl`, so the today-curve alignment offset
 * (`chartPnlOffset = candidatesActualPnl − model P&L at spot`) cancelled the
 * draft's real P&L and the payoff hover tooltip read 0 at the current spot.
 * Now a draft counts as (backend leg ltp − entry) × qty, so the tooltip at
 * spot shows the draft's real P&L.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDrafts, futSymbol, draftInstrumentItems } from './fixtures/draftsMock.js';
import { blockLiveTicks, mockDerivativesApi } from './fixtures/derivMock.js';

const DERIV = '/admin/derivatives?u=NIFTY';
const DRAFT_SYMBOL = futSymbol('NIFTY', 1);
const DRAFT_AVG = 24777;
const DRAFT_QTY = 75;
const LTP = 24800; // backend's price for the draft leg
const EXPECTED = (LTP - DRAFT_AVG) * DRAFT_QTY; // 1,725
const ROWS = [
  { id: 9401, symbol: DRAFT_SYMBOL, exchange: 'NFO', transaction_type: 'BUY',
    quantity: DRAFT_QTY, initial_price: DRAFT_AVG, account: 'ZG0790' },
];

function strategy() {
  const pts = [LTP * 0.8, LTP, LTP * 1.2];
  // Linear futures curve: model P&L = (S − entry) × qty, so at spot = EXPECTED.
  return {
    underlying: 'NIFTY', spot: LTP, spot_prev_close: LTP,
    spot_anchor_contract: DRAFT_SYMBOL, spot_source: 'futures',
    legs: [{ symbol: DRAFT_SYMBOL, qty: DRAFT_QTY, kind: 'fut', avg_cost: DRAFT_AVG,
      ltp: LTP, ltp_source: 'live',
      greeks: { delta: DRAFT_QTY, gamma: 0, theta: 0, vega: 0, rho: 0 } }],
    payoff: pts.map((s) => ({ spot: s, today_value: (s - DRAFT_AVG) * DRAFT_QTY,
      expiry_value: (s - DRAFT_AVG) * DRAFT_QTY })),
    risk: { breakevens: [DRAFT_AVG] }, breakevens: [DRAFT_AVG],
    days_to_expiry: 20, iv: 0.15,
    aggregate_greeks: { delta: DRAFT_QTY, gamma: 0, theta: 0, vega: 0, rho: 0 },
  };
}

test('draft leg: payoff P&L at the current spot is (ltp − entry) × qty, not 0', async ({ page }) => {
  test.setTimeout(120_000);
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page, { rows: [], items: draftInstrumentItems(ROWS), strategy: strategy() });
  await mockDrafts(page, ROWS);
  await page.goto(DERIV, { waitUntil: 'domcontentloaded', timeout: 30_000 });

  const svg = page.locator('.payoff-svg').first();
  await expect(svg).toBeVisible({ timeout: 60_000 });
  const box = await svg.boundingBox();
  if (!box) throw new Error('payoff svg has no bounding box');

  const pnlRow = page.locator('.payoff-hover-tooltip .chart-tooltip-row', { hasText: /^\s*P&L/ }).first();
  // The curve has 3 points (0.8·spot, spot, 1.2·spot); the middle of the plot
  // snaps to the spot point. Poll: the strategy fetch and offset land async.
  await expect.poll(async () => {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    return (await pnlRow.textContent().catch(() => '')) || '';
  }, { timeout: 30_000 }).toMatch(/1,725/);
  expect(EXPECTED).toBe(1725);
});
