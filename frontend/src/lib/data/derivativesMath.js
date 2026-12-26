/**
 * derivativesMath.js — Pure math helpers for the derivatives workspace.
 *
 * All functions are pure (no Svelte reactive state, no DOM access).
 * The $derived.by() shells in +page.svelte read reactive state, run any
 * untrack() wraps, then call into these helpers with plain values.
 *
 * Extracted from frontend/src/routes/(algo)/admin/derivatives/+page.svelte
 * to reduce cyclomatic complexity in the three hotspots:
 *   expiryCloseAnalysis (cc=126), _byUnderlyingTotals (cc=56),
 *   and the shared matcher closures repeated across 5+ $derived.by blocks.
 */

import { decomposeSymbol, isFOSymbol, isOptionSymbol } from '$lib/data/decomposeSymbol.js';
import { getInstrument } from '$lib/data/instruments';
import { closedDisplayContracts } from '$lib/data/closedQty.js';

// ─────────────────────────────────────────────────────────────────────────────
// Leg display primitives — extracted VERBATIM (2026-11, no formula changes)
// from CandidateLegRow.svelte's own inline `$derived`s. This is the shared
// SSOT a column-sort accessor and the rendered cell both read, so they can
// never disagree (see the column-sort plan's Section D/5).
//
// `legLiveLtp` deliberately does NOT import `symbolStore.svelte.js` itself
// (unlike the component's own pre-refactor inline derived) — this file is a
// plain, framework-agnostic `.js` module imported transitively by nav.js /
// portfolioStore.svelte.js / pageLoad.js and exercised directly by Vitest,
// which has no Svelte-rune compiler in its toolchain (see every
// `*.svelte.js` test file's own documented constraint). A module-level
// `$state(...)` call inside `symbolStore.svelte.js` would throw
// `$state is not defined` the instant anything imports this file under
// Vitest. Callers (CandidateLegRow.svelte, +page.svelte — both already
// import `liveSnap`) resolve the live tick themselves and pass it in as
// `liveLtp`, keeping every function here genuinely pure.
// ─────────────────────────────────────────────────────────────────────────────

/**
 * True when a candidate leg's live quantity is flat (net zero) — the row
 * still renders (CLOSED split tag, realised P&L feeding TOTAL/Day P&L),
 * but its LIVE price feed is frozen (no further ticks read).
 *
 * 2026-12-03 fix: the Qty cell used to render a hardcoded literal `0`
 * for a closed leg regardless of `legDisplayQty`'s own restored entry
 * size — inconsistent with the Lots/Avg/P&L cells on the SAME row,
 * which already read that restored value. Qty now reads
 * `legDisplayQty(c)` like every sibling cell; `legIsClosed` itself is
 * unchanged — still the shared gate for `cand-closed` row dimming,
 * `isClosable` (Close-button gating), and the frozen-LTP branch above.
 * @param {any} c
 * @returns {boolean}
 */
export function legIsClosed(c) {
  return Number(c.qty || 0) === 0;
}

/**
 * Live LTP for a candidate leg. Closed legs freeze on the strategy
 * analytics (or row) LTP rather than reading a possibly-still-ticking SSE
 * snapshot (a closed position shouldn't visibly keep moving). Open legs
 * prefer the live tick, falling back to the same frozen sources.
 *
 * `liveLtp` is the caller's own `liveSnap(symbol)?.ltp` lookup — this
 * function stays pure (no `symbolStore.svelte.js` import, see the module
 * header above) and simply decides which of the three values wins.
 * @param {any} c
 * @param {any} lg - legAnalyticsBySymbol[c.symbol], or undefined
 * @param {number | null | undefined} liveLtp - caller's `liveSnap(sym)?.ltp`
 * @returns {number | null | undefined}
 */
export function legLiveLtp(c, lg, liveLtp) {
  return legIsClosed(c)
    ? (lg?.ltp ?? c.ltp)
    : (liveLtp ?? (lg?.ltp ?? c.ltp));
}

/**
 * Pure price-% change (ltp vs prev_close) — decoupled from the Day P&L
 * baseline. A symbol can move price-wise even on a flat/new position
 * where Day P&L reads ~0.
 * @param {any} c
 * @param {number | null | undefined} ltp - legLiveLtp(c, lg)
 * @returns {number | null}
 */
export function legChgPct(c, ltp) {
  const px = Number(c?.prev_close);
  if (!(px > 0) || ltp == null) return null;
  return ((ltp - px) / px) * 100;
}

/**
 * Display quantity for a candidate leg — the SAME value the Qty/Lots/
 * dir/cost/pnl cells all read (2026-12-03: the Qty cell previously showed
 * a hardcoded literal 0 for a closed leg instead of this value — fixed,
 * see `legIsClosed`'s doc). Falls back to the entry size for a closed eq
 * row (sold-today, shows opening_qty) or a closed F&O row (backend-
 * restored `c.lots`, multiplied by the instrument's own lot size to get
 * contracts).
 * @param {any} c
 * @returns {number}
 */
export function legDisplayQty(c) {
  const isClosed = legIsClosed(c);
  const eqDisplayQty = (
    c.kind === 'eq' && isClosed && Number(c.opening_qty || 0) !== 0
  ) ? Number(c.opening_qty) : null;
  // Closed F&O leg (PLAN A3 item 14): show the ACTUAL closed contracts
  // (piece's own `_closedQty`, or the matched day/overnight volume), not the
  // backend's whole-life entry lots. Falls back to that restored `lots` ×
  // lot size (row.lot_size preferred over the instruments cache) when no
  // closed volume is known (Groww hidden overnight, provisional/draft rows).
  const closedQ = (c.kind !== 'eq' && isClosed) ? closedDisplayContracts(c) : 0;
  const foDisplayQty = closedQ > 0 ? closedQ : (
    c.kind !== 'eq' && isClosed && c.lots != null && Number(c.lots) !== 0
  ) ? Number(c.lots) * (
        Number(c.lot_size)
        || Number(getInstrument(String(c.symbol || '').toUpperCase())?.ls)
        || 1
      ) : null;
  return c._residualQty != null
    ? Number(c._residualQty)
    : (eqDisplayQty ?? foDisplayQty ?? Number(c.qty || 0));
}

/**
 * Avg cost for a candidate leg — row-own `avg_cost` first, falling back
 * to the strategy analytics leg's own `avg_cost`. No live-tick dependency.
 * @param {any} c
 * @param {any} lg - legAnalyticsBySymbol[c.symbol], or undefined
 * @returns {number | null}
 */
export function legCost(c, lg) {
  return c.avg_cost != null ? c.avg_cost : (lg ? lg.avg_cost : null);
}

/**
 * P&L as a % of cost basis (|avg × qty|) — same ratio Pulse's
 * `_pnlPctValueGetter` computes (`pulseColumns.js`, `_cost_basis = avg ×
 * qty`), so the two surfaces agree on this formula rather than two
 * independently-derived ones that happen to share a label. Null when
 * either input is unknown, or the cost basis itself is 0 (no exposure to
 * divide against).
 * @param {number|null|undefined} pnl
 * @param {number|null|undefined} cost - legCost(c, lg)
 * @param {number|null|undefined} displayQty - legDisplayQty(c)
 * @returns {number|null}
 */
export function legPnlPct(pnl, cost, displayQty) {
  if (pnl == null || cost == null || displayQty == null) return null;
  const p = Number(pnl);
  const costBasis = Math.abs(Number(cost) * Number(displayQty));
  if (!Number.isFinite(p) || !Number.isFinite(costBasis) || costBasis === 0) return null;
  return (p / costBasis) * 100;
}

// Below this magnitude (rupees), Exp P&L is treated as "no meaningful
// theoretical payoff yet" — same epsilon convention as
// pulseColumns.js:mkCaptPctCol so the two surfaces blank the same cases.
const _CAPT_PCT_EPSILON = 1;

/**
 * Capt % — lifetime P&L as a % of theoretical Exp P&L (how much of the
 * eventual expiry payoff has already been captured). Null when either
 * input is unknown, or |expPnl| is below the epsilon (e.g. a freshly
 * opened ATM leg with ~zero theoretical payoff).
 * @param {number|null|undefined} pnl
 * @param {number|null|undefined} expPnl - _legExpPnlLive(c) / the Exp P&L cell's own value
 * @returns {number|null}
 */
export function legCaptPct(pnl, expPnl) {
  if (pnl == null || expPnl == null) return null;
  const p = Number(pnl);
  const e = Number(expPnl);
  if (!Number.isFinite(p) || !Number.isFinite(e) || Math.abs(e) < _CAPT_PCT_EPSILON) return null;
  return (p / e) * 100;
}

// ─────────────────────────────────────────────────────────────────────────────
// Shared filter factories (eliminate repeated closure boilerplate)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Build an account-match predicate from the page's selectedAccounts array.
 * Empty array = all accounts pass (fail-open / no filter).
 *
 * @param {string[]} selectedAccounts
 * @returns {(acct: string|null|undefined) => boolean}
 */
export function buildAcctMatcher(selectedAccounts) {
  const wanted = new Set(
    selectedAccounts.map(a => String(a || '').trim().toUpperCase())
  );
  if (wanted.size === 0) return () => true;
  return (acct) => wanted.has(String(acct || '').trim().toUpperCase());
}

/**
 * Build a strategy-symbol-match predicate.
 * Null strategyId = no filter (fail-open).
 * Empty openSymbols set = fail-open (still loading / empty strategy).
 *
 * @param {string|number|null|undefined} strategyId
 * @param {Set<string>} openSymbols
 * @returns {(sym: string|null|undefined) => boolean}
 */
export function buildStrategyMatcher(strategyId, openSymbols) {
  if (strategyId == null) return () => true;
  if (!openSymbols || openSymbols.size === 0) return () => true;
  return (sym) => openSymbols.has(String(sym || '').toUpperCase());
}

// Expiry-close netting, moneyness and band classification moved to the backend
// close plan (GET /api/expiry/close-plan, issue 126); see $lib/data/expiryClosePlan.js.

// ─────────────────────────────────────────────────────────────────────────────
// Per-underlying rollup (extracted inner body of _byUnderlyingTotals)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Build a per-underlying snapshot rollup from positions + holdings.
 * Returns an array of group objects sorted by |pnl_with| descending.
 *
 * @param {{
 *   positions: any[],
 *   holdings: any[],
 *   wantedSource: 'live'|'sim',
 *   matchAccount: (acct: string|null|undefined) => boolean,
 *   matchStrategy: (sym: string|null|undefined) => boolean,
 *   filterQ: string,
 *   decomposeSymbol: (sym: string) => { root: string },
 *   targetsForProxy: (sym: string) => string[],
 *   getOptionUnderlyingLot: (root: string) => number,
 *   baseDayPnlForPosition: (p: any) => number,
 *   holdingsDayPnlByKey?: Record<string, number>,
 *   holdingsDayPnlGet?: (sym: string, fallback: number|null) => { day_pnl: number|null },
 * }} params
 * @returns {Array<{
 *   underlying: string,
 *   qty_fno: number, qty_eq: number,
 *   legs_with: number, legs_without: number,
 *   pnl_with: number, pnl_without: number,
 *   day_with: number, day_without: number,
 * }>}
 */
export function rollupByUnderlying({
  positions, holdings, wantedSource,
  matchAccount, matchStrategy,
  filterQ,
  decomposeSymbol, targetsForProxy, getOptionUnderlyingLot,
  baseDayPnlForPosition,
  holdingsDayPnlByKey = {},
  holdingsDayPnlGet = null,
}) {
  const groups = new Map();
  const ensure = (root) => {
    let g = groups.get(root);
    if (!g) {
      g = {
        underlying: root,
        qty_fno: 0, qty_eq: 0,
        legs_with: 0, legs_without: 0,
        pnl_with: 0, pnl_without: 0,
        day_with: 0, day_without: 0,
      };
      groups.set(root, g);
    }
    return g;
  };

  for (const _p of positions) {
    const p = /** @type {any} */ (_p);
    if (p.source !== wantedSource) continue;
    if (!matchAccount(p.account)) continue;
    if (!matchStrategy(p.symbol || p.tradingsymbol)) continue;
    const sym = String(p.symbol || p.tradingsymbol || '').toUpperCase();
    if (!sym) continue;
    // 2026-10-23 fix (3E): was a bare `/FUT$/.test(sym) || /(CE|PE)$/.test(sym)`
    // gate — matched "ACE"/"RELIANCE"/"BAJFINANCE" (real NSE equities ending
    // in CE) as F&O, the same bug Commit 7/9 already fixed everywhere else
    // via the shared isFOSymbol predicate (see _accumulateFnOTotal in
    // +page.svelte) but missed here, so a misclassified equity position
    // produced a spurious underlying row in the Snapshot grid whose TOTAL
    // row (already on isFOSymbol) correctly excluded it.
    if (!isFOSymbol(sym)) continue;
    const root = (decomposeSymbol(sym).root || sym).toUpperCase();
    if (!root) continue;
    const g = ensure(root);
    const qty = Number(p.quantity ?? p.qty) || 0;
    const pnl = Number(p.pnl) || 0;
    const day = baseDayPnlForPosition(p);
    g.qty_fno      += qty;
    g.legs_with++;
    g.legs_without++;
    g.pnl_with     += pnl;
    g.pnl_without  += pnl;
    g.day_with     += day;
    g.day_without  += day;
  }

  for (const _h of holdings) {
    const h = /** @type {any} */ (_h);
    if (!matchAccount(h.account)) continue;
    const sym = String(h.symbol || h.tradingsymbol || '').toUpperCase();
    if (!sym) continue;
    const qty = Number(h.opening_qty ?? h.opening_quantity ?? h.quantity ?? h.qty) || 0;
    const pnl = Number(h.pnl) || 0;
    // Use holdingsDayPnlByKey[sym] if present (nullish coalescing), else fallback to day_change_val.
    // `holdingsDayPnlGet` (= holdingsDayPnlStore.get) is the preferred accessor;
    // the plain map stays for callers/tests that pass one.
    const day = (holdingsDayPnlGet
      ? (holdingsDayPnlGet(sym, Number(h.day_change_val) || 0).day_pnl ?? 0)
      : (holdingsDayPnlByKey[sym] ?? Number(h.day_change_val))) || 0;
    const _targets = targetsForProxy(sym);
    const credits = _targets.length ? _targets : [sym];
    for (const root of credits) {
      const g = ensure(root);
      g.qty_eq += qty;
      const _lot = getOptionUnderlyingLot(root);
      if (_lot > 0) {
        g.legs_with += qty / _lot;
        g.pnl_with  += pnl;
        g.day_with  += day;
      }
    }
  }

  if (filterQ) {
    const q = filterQ.toUpperCase();
    for (const [k] of groups) if (!k.includes(q)) groups.delete(k);
  }

  // Hide eq-only rows (no F&O on this underlying).
  for (const [k, g] of groups) {
    if (g.legs_without === 0) groups.delete(k);
  }

  return Array.from(groups.values()).sort(
    (a, b) => Math.abs(b.pnl_with) - Math.abs(a.pnl_with)
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Per-root reduce (extracted inner body of _perRootReduce)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Walk F&O positions and accumulate a per-root value via an accessor.
 * Equity holdings are excluded — they surface via separate _h* maps.
 *
 * @param {{
 *   positions: any[],
 *   wantedSource: 'live'|'sim',
 *   matchAccount: (acct: string|null|undefined) => boolean,
 *   matchStrategy: (sym: string|null|undefined) => boolean,
 *   decomposeSymbol: (sym: string) => { root: string },
 *   getSpot: (root: string, p: any) => number|null,
 *   accessor: (c: any, spot: number|null) => number|null|undefined,
 * }} params
 * @returns {Record<string, number>} root → summed value
 */
export function perRootReduce({
  positions, wantedSource,
  matchAccount, matchStrategy,
  decomposeSymbol, getSpot,
  accessor,
}) {
  /** @type {Record<string, number>} */
  const out = {};
  for (const _p of positions) {
    const p = /** @type {any} */ (_p);
    if (p.source !== wantedSource) continue;
    if (!matchAccount(p.account)) continue;
    if (!matchStrategy(p.symbol || p.tradingsymbol || '')) continue;
    const sym = String(p.symbol || p.tradingsymbol || '').toUpperCase();
    if (!sym) continue;
    // 2026-10-23 fix (3E) — same isFOSymbol gate swap as rollupByUnderlying
    // above. isOpt is still computed (now gated behind a confirmed real
    // F&O symbol) to classify kind — that part was never the bug.
    if (!isFOSymbol(sym)) continue;
    const isOpt = isOptionSymbol(sym);
    const c = { ...p, kind: isOpt ? 'opt' : 'fut' };
    const root = (decomposeSymbol(sym).root || sym).toUpperCase();
    if (!root) continue;
    const spot = getSpot(root, p);
    const v = accessor(c, spot);
    if (v == null || !isFinite(Number(v))) continue;
    out[root] = (out[root] || 0) + Number(v);
  }
  return out;
}

// ─────────────────────────────────────────────────────────────────────────────
// Payoff-curve interpolation (C4 fix — see derivatives Payoff-chart plan)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Linearly interpolate a curve field at an exact x-position, instead of
 * snapping to the nearest grid point. Used by OptionsPayoff.svelte's
 * on-chart P&L/Exp-P&L readout and the expiry-dart y-position (both
 * previously "stepped" in grid increments and could visibly float the
 * dart off the drawn curve line on steep sections), and by the
 * derivatives page's `chartTheoreticalAtSpot` helper — both call sites
 * must interpolate consistently or the chart's own overlay and the
 * dashboard-alignment offset it feeds would disagree again.
 *
 * `arr` must be sorted ascending by `spot` (true of every payoff/merged
 * curve produced in this codebase — the backend's np.linspace grid and
 * the client-side stub both build ascending arrays).
 *
 * Clamps to the grid edges rather than extrapolating beyond them —
 * matches the prior nearest-point behaviour for out-of-range spots
 * (e.g. a zoomed-out view or a spot that has drifted past the ±span
 * the grid was built for).
 *
 * @param {Array<Record<string, number|null|undefined>>} arr
 * @param {number|null|undefined} x
 * @param {string} key - field to interpolate, e.g. 'today_value' | 'expiry_value'
 * @returns {number|null} null when the array is empty, x isn't finite, or
 *   the bracketing points don't both carry a real value for `key` (e.g.
 *   the client-side stub's today_value:null before real BS pricing lands).
 */
// Options: a digit must sit immediately before the CE/PE suffix (the
// strike's last digit) — this rules out a plain equity tradingsymbol that
// merely happens to END in the letters "CE"/"PE" (e.g. ACE, a real NSE
// stock, matched the old bare `/(CE|PE|FUT)$/` suffix regex). Futures:
// Kite's FUT contracts always carry a YY+3-letter-month tail immediately
// before FUT (e.g. GOLDM24SEPFUT) — requiring that shape similarly excludes
// any equity symbol that happened to end in the literal "FUT".

/**
 * Single shared F&O classification predicate (2026-09 fix) — replaces two
 * independently-drifting gates: portfolioStore.svelte.js used to gate on
 * `exchange ∈ {NFO,MCX,CDS,BFO}` while derivatives/pageLoad.js's
 * `isFOSymbol` gated on a bare `/(CE|PE|FUT)$/` symbol suffix (matched
 * "ACE", a real NSE equity). A Groww-sourced F&O row whose adapter passes
 * `exchange` through unchanged (e.g. reporting 'NSE' for an NFO contract)
 * could be excluded by the store's gate while the page's regex still
 * included it. Removing the exchange dependency entirely and requiring a
 * digit/expiry segment immediately before the CE/PE/FUT suffix makes both
 * classifications agree on any input, for any broker.
 *
 * @param {string|null|undefined} sym
 * @returns {boolean}
 */
export { isFOSymbol };

// Options only — a digit must sit immediately before the CE/PE suffix,
// same requirement as `_FO_SYMBOL_RE`'s option branch above (and
// `lotPairSplit.js`'s `_optTypeFallback`), but WITHOUT the FUT branch.
// `isFOSymbol` is the wrong gate for an "is this a long OPTION premium"
// classification (2026-12 Wave 2 Fix 3): it also matches a futures
// contract's `\d{2}[A-Z]{3}FUT$` tail, so gating a premium-paid sum on
// `isFOSymbol` alone would start counting a long future's own notional
// as option premium — a new bug, not a fix, for any account holding a
// long future. `/\d(CE|PE)$/i` requires the digit directly before the
// suffix so a plain equity ticker ending in the literal "CE"/"PE"
// (confirmed real example: PRINCEPIPE) is never misclassified either.

/**
 * True only for a real option contract (CE/PE, digit-anchored) — never a
 * future, and never a plain equity ticker that happens to end in the
 * letters "CE"/"PE". The shared classifier for every "long option
 * premium paid" computation in the app (NavStrip M/C pills via
 * `portfolioStore.svelte.js`'s `_longOptionsCashPaid`, MarketPulse's
 * funds-grid cash column, NavBreakdown's C-slot Total Cash) — see
 * CLAUDE.md's Wave 2 Fix 3 entry for the three sites this replaced a
 * bare, non-digit-anchored `endsWith('CE')||endsWith('PE')` check at.
 *
 * @param {string|null|undefined} sym
 * @returns {boolean}
 */
export { isOptionSymbol };

/**
 * Legs-grid per-row lifetime P&L cell (2026-09 fix, revised). Row-own
 * fields ONLY for the common (non-residual) case — NEVER
 * positionsDerivedStore, whose `.byKey[symbol].pnl` sums across every
 * account holding that symbol AND across a closed/open split's two display
 * rows, so a per-row cell reading it double- (or N-account-) counted
 * whenever more than one account held the symbol, or a CLOSED/OPEN split
 * existed for it (CandidateLegRow.svelte's old `pnl` $derived).
 *
 * The FIRST attempt at this fix (since corrected) removed the residual/
 * non-residual branch entirely and always preferred the live-price formula
 * — but the Legs TOTAL row (legPnlTotal below / `_legsTotalsBase.reduce(...,
 * Number(c.pnl ?? 0), 0)`) sums `c.pnl` directly (poll-time), so a cell that
 * always ticks live would diverge from its own TOTAL on every tick, and
 * also on Kite's documented `realised: 0`-alongside-`pnl` settlement rows.
 * Restored: non-residual rows read `c.pnl` directly (matching the TOTAL by
 * construction, same pattern as the Day P&L cell's `baseDayPnlForPosition`).
 * `_residualQty`-carrying rows (Expiry-tab MCX netting-pass synthetic rows,
 * the retired browser netting pass — NOT part of candidatePositions/the
 * ordinary Legs tab) keep the ORIGINAL live-price-formula-first behavior,
 * unchanged from before this whole fix — those rows have no reliable
 * standalone `pnl` field of their own to prefer.
 *
 * @param {{ pnl?: number|string|null, realised?: number|string|null }} c
 * @param {number|null|undefined} ltp        live/poll LTP for the row's own symbol
 * @param {number|null|undefined} cost       avg_cost / leg-analytics avg_cost
 * @param {number} displayQty                the row's own displayed qty (post-split/residual)
 * @param {boolean} [ltpFromFallback=false]  true when ltp is itself synthesised from avg_cost
 *   (no real market price yet) — formula would be tautologically ~realised, so prefer c.pnl.
 * @param {boolean} [isResidual=false]       true when `c._residualQty != null`
 *   (Expiry-tab MCX netting rows) — keeps the pre-fix live-formula-first path.
 * @returns {number|null}
 */
export function legPnlDisplay(c, ltp, cost, displayQty, ltpFromFallback = false, isResidual = false) {
  if (!isResidual && c?.pnl != null) return Number(c.pnl);
  if (ltp != null && cost != null && !ltpFromFallback) {
    return (Number(ltp) - Number(cost)) * Number(displayQty || 0) + Number(c?.realised || 0);
  }
  return c?.pnl != null ? Number(c.pnl) : null;
}

/**
 * P&L of a DRAFT leg for the payoff chart's today-curve alignment
 * (`candidatesActualPnl` in derivatives/+page.svelte). A draft has no
 * broker `pnl`, so it used to count as 0, and `chartPnlOffset` then
 * cancelled the draft's real P&L at the current spot. Uses the price the
 * backend priced the leg with (`strategy.legs[i].ltp`), so the draft's
 * offset contribution is ~0 and the curve keeps its model value.
 *
 * Returns null for a non-draft row (caller keeps its own rule), and 0
 * when the entry or backend price is missing.
 *
 * @param {any} c   candidate row (`source === 'draft'`)
 * @param {any} lg  the backend leg for the same symbol, or undefined
 * @returns {number|null}
 */
export function draftLegPnl(c, lg) {
  if (c?.source !== 'draft') return null;
  const ltp = Number(lg?.ltp);
  const avg = Number(c?.avg_cost);
  const qty = Number(c?.qty || 0);
  if (!(ltp > 0) || !(avg > 0) || !Number.isFinite(qty)) return 0;
  return (ltp - avg) * qty || 0;
}

/**
 * Legs TOTAL row — same row-own `c.pnl` sum the cell now agrees with by
 * construction (legPnlDisplay above, non-residual path). Pulled into a
 * named, shared function (2026-09) instead of the previously-inline
 * `_legsTotalsBase.filter(...).reduce((s, c) => s + Number(c.pnl ?? 0), 0)`
 * expression in +page.svelte, so a test can assert Σ(cell) === TOTAL for
 * the same row set rather than each being tested against itself.
 *
 * @param {Array<{ pnl?: number|string|null }>} rows
 * @returns {number}
 */
export function legPnlTotal(rows) {
  return rows.reduce((s, c) => s + Number(c?.pnl ?? 0), 0);
}

/**
 * Effective (qty, cost) for one equity/proxy-hedge leg, after beta-scaling
 * a proxy ETF leg (e.g. GOLDBEES) into the hedged root's own price space
 * (e.g. GOLDM) — 2026-09 fix, deferred out of Commit 4, landed alongside
 * Commit 5's Exp P&L work since it's the same eq branch.
 *
 * `targetSpot` is the ONE basis this function scales against — the caller
 * MUST pass the SAME spot it intends to VALUE the returned {qty,cost} at
 * (i.e. `(spot - cost) * qty` downstream), not a different one. The old
 * code baked `effQty`/`effCost` at a FIXED `strategy.spot` (the backend's
 * anchor-priced value, refreshed only every 5s) regardless of which spot
 * basis the DOWNSTREAM valuation actually used (liveSpot for the Legs
 * TOTAL, payoffSpot for the chart) — mixing the anchor price with a
 * different valuation spot silently inflated/deflated a proxy leg's Exp
 * P&L on any contango/backwardation MCX root where strategy.spot and
 * liveSpot/payoffSpot meaningfully diverge.
 *
 * When basis matches (targetSpot === the spot the caller values at), the
 * math collapses to a spot-INDEPENDENT identity:
 *   effQty  = (beta × rawQty × proxyLtp) / targetSpot
 *   effCost = (rawQty × cost) / effQty
 *   (targetSpot − effCost) × effQty
 *     = targetSpot·effQty − effCost·effQty
 *     = targetSpot·effQty − (rawQty × cost)      [effCost·effQty ≡ investmentValue by construction]
 *     = beta × rawQty × proxyLtp − rawQty × cost
 * — i.e. "beta-scaled market value minus cost basis," independent of
 * targetSpot's actual value. This is WHY passing the caller's own spot as
 * `targetSpot` (instead of a fixed strategy.spot) fixes the bug: the
 * result becomes basis-consistent by construction, not just numerically
 * coincidentally correct when the two happened to agree.
 *
 * Non-proxy legs (plain equity holdings, no `proxy_for`) are NOT
 * beta-scaled at all — `targetSpot` is irrelevant to them; they pass
 * through at their own raw (qty, cost) unchanged, same as before.
 *
 * @param {{ qty?:number|string, opening_qty?:number|string, avg_cost?:number|string, proxy_for?:string, symbol?:string, ltp?:number|string }} eq
 * @param {number} targetSpot - the SAME spot basis the caller will value the result at
 * @param {(proxySymbol:string, targetRoot:string) => {beta?:number}|null} getProxyRow
 * @returns {{qty:number, cost:number}|null} null when the leg is unusable
 *   (no cost, zero qty, or — for a proxy leg only — no proxy LTP/target spot yet)
 */
export function equityLinearLeg(eq, targetSpot, getProxyRow) {
  const cost = Number(eq?.avg_cost);
  if (!Number.isFinite(cost)) return null;
  const rawQty = Number(eq?.qty) || Number(eq?.opening_qty) || 0;
  if (rawQty === 0) return null;
  if (!eq?.proxy_for) return { qty: rawQty, cost };
  const proxyLtp = Number(eq.ltp);
  if (!(proxyLtp > 0) || !(targetSpot > 0)) return null;
  const row = getProxyRow(eq.symbol, eq.proxy_for);
  const beta = row?.beta != null ? Number(row.beta) : 1.0;
  const marketValue = rawQty * proxyLtp;
  const investmentValue = rawQty * cost;
  const effQty = (beta * marketValue) / targetSpot;
  if (effQty === 0) return null;
  const effCost = investmentValue / effQty;
  return { qty: effQty, cost: effCost };
}

/**
 * Value an equity/proxy leg using the PAYOFF CURVE's own scaling basis
 * (`curveSpot`), but VALUED at a potentially different spot (`valueSpot`)
 * — 2026-09 D4(b) post-ship audit fix (the C1 invariant: "chart marker
 * position = chart number").
 *
 * `_mergedPayoff` (+page.svelte) scales every eq/proxy leg's effective
 * (qty, cost) at `strategy.spot` (S0, the curve's own anchor basis) via
 * `_equityLinearLegs`, then adds `(pt.spot − leg.cost) × leg.qty` at every
 * grid point — so the curve's value AT `pt.spot === payoffSpot` is
 * mathematically `(payoffSpot − leg.cost) × leg.qty` where `leg` was
 * computed with `targetSpot = S0`. The on-chart Exp P&L READOUT must use
 * this SAME (S0-scaled, payoffSpot-valued) formula, not
 * `equityLinearLeg(eq, payoffSpot)` (scale-and-value both at payoffSpot —
 * `_legExpPnlDisplay`'s existing, CORRECT-for-ITS-OWN-purpose behavior for
 * the Legs grid, which deliberately uses liveSpot as both bases). Using
 * the wrong pairing here reintroduces a real gap between the curve and the
 * readout — `β·MV·(payoffSpot−S0)/S0` — whenever the two spots diverge
 * (e.g. a contango MCX root where the anchor future and front-month price
 * meaningfully differ), breaking C1: the marker's on-chart NUMBER would
 * disagree with what the CURVE itself draws at that same spot.
 *
 * @param {any} eq
 * @param {number} curveSpot - the SAME spot `_equityLinearLegs`/`_mergedPayoff` scaled the leg at (strategy.spot / S0)
 * @param {number|null} valueSpot - the spot to VALUE the leg at (payoffSpot)
 * @param {(proxySymbol:string, targetRoot:string) => {beta?:number}|null} getProxyRow
 * @returns {number|null}
 */
export function curveBasisEqValue(eq, curveSpot, valueSpot, getProxyRow) {
  if (valueSpot == null) return null;
  const leg = equityLinearLeg(eq, curveSpot, getProxyRow);
  if (!leg) return null;
  return (valueSpot - leg.cost) * leg.qty;
}

// ─────────────────────────────────────────────────────────────────────────────
// Scoped per-underlying draft-inclusion gate (2026-10 round 2)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Draft-inclusion gate for the derivatives page's per-underlying payoff
 * draft toggle. Pure — extracted from `_isLegEnabled`'s inline body so it
 * has a unit-testable surface (that function also folds in the operator's
 * own per-leg checkbox state, which is page-local and not pure).
 *
 * A non-draft leg is always included — this function only ever narrows
 * `source === 'draft'` legs, never anything else. Missing map key = include
 * (default ON, per operator confirmation) — the map only ever records an
 * EXPLICIT toggle-OFF for an underlying; reverting to the default deletes
 * the key rather than writing `true`, so the map only grows with real
 * operator choices.
 *
 * `key` must be the SAME canonical underlying-key form every other
 * `selectedUnderlying` comparison in the derivatives page already uses
 * (`selectedUnderlying.toUpperCase()` — see that page's `_strategyStale`
 * derived) — deliberately not a fresh root-resolution helper, to avoid the
 * MCX virtual-root-aliasing drift the architect review flagged.
 *
 * @param {{source?: string}} c
 * @param {Map<string, boolean> | { get(k: string): boolean|undefined }} map
 * @param {string} key
 * @returns {boolean}
 */
export function isDraftLegIncluded(c, map, key) {
  if (c?.source !== 'draft') return true;
  return map?.get(key) !== false;
}

export function interpAt(arr, x, key) {
  if (!arr || arr.length === 0 || x == null || !Number.isFinite(x)) return null;
  if (arr.length === 1) {
    const v = arr[0][key];
    return v == null ? null : Number(v);
  }
  const first = arr[0], last = arr[arr.length - 1];
  if (x <= first.spot) return first[key] == null ? null : Number(first[key]);
  if (x >= last.spot)  return last[key]  == null ? null : Number(last[key]);
  for (let i = 1; i < arr.length; i++) {
    const a = arr[i - 1], b = arr[i];
    if (x >= a.spot && x <= b.spot) {
      const av = a[key], bv = b[key];
      if (av == null || bv == null) return null;
      const span = b.spot - a.spot;
      if (span === 0) return Number(av);
      const t = (x - a.spot) / span;
      return Number(av) + t * (Number(bv) - Number(av));
    }
  }
  return null;
}

