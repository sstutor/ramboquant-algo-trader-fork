<script>
  // Payoff diagram for a single-leg option position.
  //
  // X-axis: underlying spot, ranging ±span_pct around current spot.
  // Y-axis: position P&L in rupees (already net of entry cost).
  // Two curves:
  //   - Today's value (BS @ current DTE/IV) — amber, what the position
  //     would be worth if the underlying moves NOW.
  //   - Expiry value (intrinsic only) — sky-blue dashed, what it'd be
  //     worth at settlement.
  // Three spot×curve darts: amber (today, theoretical), sky (expiry,
  // theoretical), and violet (real, broker-reported Day P&L — `dayPnl`).
  // Markers: current spot (cyan), strike (white), breakeven (amber).
  // Profit zone shaded green, loss zone shaded red.

  /** @type {{
   *   payoff: Array<{spot:number,today_value:number,expiry_value:number}>,
   *   spot:         number,
   *   breakeven?:   number,
   *   breakevens?:  number[],
   *   intermediateCurves?: Array<{label:string,elapsed_pct:number,days_left:number,values:number[]}>,
   *   height?:      number,
   *   currentPnl?:  number|null,
   *   spanSigmas?:  number,
   *   spanPct?:     number,
   *   dte?:         number|null,
   *   ivProxy?:     number|null,
   *   legCount?:    number|null,
   *   realizedPnl?: number,
   *   expiryPnlOffset?: number,
   *   dayPnl?:      number|null,
   *   dayPnlPct?:   number|null,
   *   modelDayPnl?: number|null,
   *   onRefresh?:   (() => void) | null,
   *   loading?:     boolean,
   *   refreshing?:  boolean,
   *   prevClose?:   number|null,
   *   multiExpiry?: boolean,
   *   legSymbols?:  string[],
   *   spotAnchor?:  {contract:string, source:string, expiryISO?:string} | null,
   *   includeHoldings?: boolean | null,
   *   onToggleHoldings?: (() => void) | null,
   *   includeDraft?: boolean | null,
   *   onToggleDraft?: (() => void) | null,
   *   draftToggleTitle?: string | null,
   *   netCost?:     number|null,
   *   legSignature?: string,
   *   expPnlCostBasis?: number|null,
   *   asOfDays?:    number|null,
   *   onAsOfDaysChange?: ((days: number|null) => void) | null,
   *   spotState?:   'ready'|'loading'|'error'|'unavailable',
   *   decision?: {maxProfit:number|null,maxLoss:number|null,pop:number|null,ev:number|null}|null,
   * }} */
  let {
    payoff = [],
    spot,
    breakeven  = undefined,
    breakevens = /** @type {number[]|undefined} */ (undefined),
    // Time-slice curves between Today and Expiry. Each entry's
    // `values` is parallel-indexed to `payoff` (same spot grid).
    // Empty array → no slices (default; legacy single-leg mode
    // and any caller that doesn't opt-in via `time_slices` keeps
    // the original two-curve chart).
    intermediateCurves = /** @type {Array<{label:string,elapsed_pct:number,days_left:number,values:number[]}>} */ ([]),
    height     = 280,
    currentPnl = null,
    spanSigmas = 0,
    spanPct    = 0,
    dte        = /** @type {number|null|undefined} */ (null),
    ivProxy    = /** @type {number|null|undefined} */ (null),
    legCount   = /** @type {number|null|undefined} */ (null),
    // Realised P&L from positions closed today (qty=0). Surfaced as
    // REAL + TOTAL rows in the stat overlay so the chart's day-P&L
    // reconciles with the dashboard's per-underlying P&L:
    //   TDAY (open-leg theoretical) + REAL (closed-leg realised)
    //   ≈ dashboard ₹ for this underlying
    // 0 (default) → REAL + TOTAL rows hide; chart reads as before.
    realizedPnl = 0,
    // Realised P&L offset applied only to the expiry curve — locked-in
    // gains from partially/fully closed F&O legs. Unlike `realizedPnl`
    // (which is the full BS-vs-broker MTM drift used for the today
    // curve), this carries only the closed-leg component so the expiry
    // curve shifts by exactly the realised gain without incorporating
    // any mark-to-market noise that has no meaning at settlement.
    expiryPnlOffset = /** @type {number} */ (0),
    // Sum of baseDayPnlForPosition (the baseline-diff Day P&L formula:
    // current_total_profit − prev_settlement_pnl) for the enabled
    // candidates — purely poll-driven (§1 redesign), no live-tick delta
    // term. Rendered as the DAY row in the stat overlay so the operator
    // can compare it against the PositionStrip's P∆ chip. Subset
    // relationship: when the basket covers EVERY open position in the
    // operator's book, DAY equals P∆ exactly. null / 0 → DAY row hides.
    dayPnl = /** @type {number|null} */ (null),
    // % companion to `dayPnl` — Σ day P&L ÷ Σ previous-market-value over
    // the same enabled-leg basket, via the shared `dayChangePct()`
    // formula (nav.js) every other Day P&L % in the app already uses.
    // Computed by the caller (not here) because the per-leg previous
    // market value lives on the raw candidate rows the caller already
    // iterates to build `dayPnl` — see +page.svelte's
    // `candidatesDayPnlPct`. null → the gold Day P&L decoration below
    // renders ₹ only, no fabricated 0%.
    dayPnlPct = /** @type {number|null} */ (null),
    // Portfolio-wide model Day P&L move (frozen-vol Black-Scholes/
    // Black-76 reprice since this morning's baseline) over the SAME
    // enabled-leg basket `dayPnl` above uses — Σ `modelDayPnlStrict`
    // (nav.js, no actual-Day-P&L fallback, so it can never equal the
    // Day P&L row by construction; the Pulse "Model P&L" column reads the
    // same raw field). Distinct from the "Model P&L" stat row further down
    // (this chart's own today-curve value). null → the DAY MDL row hides.
    modelDayPnl = /** @type {number|null} */ (null),
    // Cost-basis denominator for the Exp P&L pill's % companion
    // (2026-11-28, operator: both bottom-of-spot-line pills must show
    // a percentage, not just the ₹ amount). Σ |avg_cost × qty| over the
    // same enabled-leg basket `dayPnl`/`dayPnlPct` use — computed by
    // the caller (+page.svelte's `candidatesExpCostBasis`) because the
    // per-leg avg_cost/qty live on the raw candidate rows the caller
    // already iterates, same reasoning as `dayPnlPct` above. This is
    // ONLY the denominator, never a second Exp P&L ₹ figure — the
    // ratio is computed below from `curveAtSpot.expiry_value`, the
    // SAME single-sourced value the pill's ₹ text and the expiry dart
    // already read (C1 invariant). null → the Exp P&L pill renders ₹
    // only, no fabricated 0%.
    expPnlCostBasis = /** @type {number|null} */ (null),
    onRefresh  = /** @type {(() => void) | null} */ (null),
    loading    = false,
    // Distinct from `loading` above — that one is cold-start-only (false
    // again once `payoffDisplay` has rendered once), so it never fires
    // again for a routine re-fetch. `refreshing` covers every subsequent
    // reload, including the what-if DTE slider's own debounced re-fetch
    // (operator: "when slider changes, the payoff chart should show
    // some kind of indication... rotating circle like refresh process
    // is on") — the caller passes the same in-flight signal its own
    // CardHeader spinner already uses (`_strategyInFlight > 0` in
    // derivatives/+page.svelte), so this spinner and that one can never
    // disagree about whether a fetch is running.
    refreshing = false,
    prevClose  = /** @type {number|null|undefined} */ (null),
    multiExpiry = false,
    legSymbols = /** @type {string[]} */ ([]),
    // When the spot comes from a front-month MCX futures contract
    // rather than an index tick, this carries the contract symbol
    // and its expiry so the chip + roll warning can render.
    spotAnchor = /** @type {{contract:string, source:string, expiryISO?:string} | null} */ (null),
    // Optional Holdings toggle — renders a switch-style icon at the
    // right end of the chart legend when the caller wires both props.
    // Lets the operator flip whether equity-holding legs contribute
    // to the payoff curve + Greeks + Legs panel without leaving the
    // chart's eye-line. Omit both to hide the toggle entirely
    // (default — preserves the original legend layout for callers
    // that don't expose holdings).
    includeHoldings = /** @type {boolean | null} */ (null),
    onToggleHoldings = /** @type {(() => void) | null} */ (null),
    // Optional Draft toggle (iteration 3 relocation) — same prop-passing
    // convention as includeHoldings/onToggleHoldings above: the caller
    // (+page.svelte) owns the state (`_draftIncludeByUnderlying`) and
    // click handler (`_toggleDraftInclude`), since both are keyed on
    // `selectedUnderlying`, a page-level concern this chart component
    // has no notion of. Omit both to hide the toggle entirely (default).
    // `draftToggleTitle` carries the caller's own dynamic tooltip text
    // (it names the current underlying) rather than this component
    // re-deriving it — only the toggle's RENDER LOCATION moved from the
    // CardHeader into this chart's top-right corner; its gating logic
    // and click handler are unchanged.
    includeDraft = /** @type {boolean | null} */ (null),
    onToggleDraft = /** @type {(() => void) | null} */ (null),
    draftToggleTitle = /** @type {string | null} */ (null),
    // Net strategy cost (total premium paid/received across all option legs).
    // Positive = net debit (operator paid premium); negative = net credit
    // (operator received premium). Rendered as a single horizontal dashed
    // amber annotation line at the cost level so the operator can read the
    // breakeven profile without looking at the Greeks overlay. null/0 = hide.
    netCost = /** @type {number|null} */ (null),
    // Leg-composition identity (B1 fix) — a stable string that changes
    // ONLY when the operator genuinely changes the basket (add/remove/
    // qty-change a leg, switch underlying, flip holdings/draft toggle),
    // NOT when a routine refetch reassigns `payoff` to a new array with
    // identical content. Drives the full-chart cyan pulse (only fires on
    // a real signature change) instead of firing on every payoff-prop
    // identity change. '' (default) → treated as "no signature supplied"
    // — falls back to the old array-identity pulse behaviour so existing
    // callers that don't wire this prop (SimulatorPanel) keep working.
    legSignature = '',
    // What-if days-to-expiry slider (controlled-prop pair, same
    // lift-state-up convention as includeHoldings/onToggleHoldings and
    // includeDraft/onToggleDraft above, and as ReplayScrubber's own
    // value/onChange pair). `asOfDays` is the CALLER's committed value
    // (`null` = default/real DTE — the normal, unaffected case for
    // every existing caller that doesn't wire this pair); the caller
    // owns the actual `/strategy-analytics` re-fetch and feeds the
    // resulting what-if curve back down through the existing `payoff`
    // prop — this component only renders the slider and debounces the
    // emitted value. Omit `onAsOfDaysChange` (default) to hide the
    // slider entirely, same "omit to hide" convention as the toggles.
    asOfDays = /** @type {number|null} */ (null),
    onAsOfDaysChange = /** @type {((days: number|null) => void) | null} */ (null),
    // Three-state spot display (Fix 1, 2026-12-14) — the caller
    // (derivatives/+page.svelte) is the only one who knows WHY `spot` is
    // null: a strategy fetch still in flight/stale, a confirmed failure,
    // or a successful fetch that genuinely has nothing for this
    // underlying. `resolvePayoffSpotState()` (resolveUnderlying.js) is the
    // pure resolver; this component only renders the result. Default
    // 'ready' means "no information" — every existing caller that doesn't
    // wire this prop keeps the EXACT prior behaviour (a null spot renders
    // nothing, the pre-fix blank-pill case, which is also this prop's own
    // 'unavailable' meaning).
    spotState = /** @type {'ready'|'loading'|'error'|'unavailable'} */ ('ready'),
    // Decision overlays ({maxProfit,maxLoss,pop,ev}); null (default) = no extra rows/chips.
    decision = /** @type {{maxProfit:number|null,maxLoss:number|null,pop:number|null,ev:number|null}|null} */ (null),
  } = $props();

  // Days until the anchor contract expires — used to decide whether
  // to flip the chip to amber "rolls in N days" mode. Computed from
  // expiryISO vs "today" anchored to midnight IST (`todayIST()` — this
  // app's canonical calendar-day boundary), NOT the viewer's own browser/
  // system timezone. A bare `new Date().toISOString().slice(0, 10)` reads
  // UTC "now", which disagrees with the real IST calendar date for the
  // whole 00:00–05:29 IST window (IST is UTC+5:30) — e.g. 02:00 IST on a
  // given date is still 20:30 UTC the PREVIOUS day, so the old code would
  // read "today" as one day earlier than it actually is in IST, off-by-one
  // on the displayed DTE for that window every single day. This is a
  // plain calendar day-count display ("rolls in N days"), not a P&L-freeze
  // boundary, so the simpler midnight-IST `todayIST()` is used rather than
  // the heavier 08:00-IST `tradingSessionDateIST()`. Both sides are parsed
  // with the same `T00:00:00Z` anchor so the day-count subtraction stays
  // on one consistent basis.
  // 2026-11-27 audit note — the "rolls in N days" chip these two
  // derived feed (`anchorRollingSoon`) was removed from the legend per
  // operator request (see "Spot anchor chip / rolls-in-N-days chip
  // removed from the legend" below, near the legend markup). Neither
  // value has a rendered consumer any more; `anchorRollingSoon` is read
  // nowhere in this file. Left in place rather than deleted, since a
  // future reintroduction of that chip (or an equivalent) would want
  // this exact math back — this is flagged dead code, not a rounding
  // convention an operator currently sees, so there's no third visible
  // DTE display to reconcile with the OptionChainTab chip / the DTE
  // stat row below.
  const anchorDaysToExpiry = $derived.by(() => {
    if (!spotAnchor?.expiryISO) return null;
    try {
      const expMs  = new Date(spotAnchor.expiryISO + 'T00:00:00Z').getTime();
      const todayMs = new Date(todayIST() + 'T00:00:00Z').getTime();
      return Math.round((expMs - todayMs) / 86_400_000);
    } catch {
      return null;
    }
  });

  // True when the anchor is within 3 calendar days of expiry.
  const anchorRollingSoon = $derived(
    anchorDaysToExpiry !== null && anchorDaysToExpiry <= 3
  );

  // Day's direction — flag the SPOT readout green when trading above
  // yesterday's close, red below. Falls through to the neutral cyan
  // when prev_close isn't available (override / sim / fallback).
  const spotDir = $derived.by(() => {
    if (prevClose == null || prevClose <= 0) return 'flat';
    if (spot >  prevClose) return 'pos';
    if (spot <  prevClose) return 'neg';
    return 'flat';
  });

  const spotPct = $derived.by(() => {
    if (spot == null || prevClose == null || prevClose <= 0) return null;
    return recomputeDayChange(spot, prevClose)?.day_change_pct ?? null;
  });

  // Apply the realised-P&L offset to the entire payoff curve. Closed
  // positions (qty=0) contribute realised P&L that doesn't move with
  // spot — a constant vertical shift on both today and expiry curves.
  // The shift makes the chart's TDAY at current spot match the
  // dashboard's per-underlying P&L (which is broker pnl total).
  // Without this, closed-out CRUDEOIL trades caused a permanent gap.
  // When realizedPnl=0, this is a no-op (returns the original array
  // by reference is not safe under Svelte 5; we rebuild defensively).
  const adjustedPayoff = $derived.by(() => {
    if (!payoff.length) return payoff;
    const todayOff  = realizedPnl || 0;
    const expiryOff = expiryPnlOffset || 0;
    if (!todayOff && !expiryOff) return payoff;
    return payoff.map(p => ({
      spot:         p.spot,
      today_value:  p.today_value != null ? p.today_value + todayOff : null,
      expiry_value: p.expiry_value + expiryOff,
    }));
  });

  // Recompute breakevens only when the EXPIRY curve is shifted
  // (`expiryPnlOffset`). `realizedPnl` moves the today curve alone, so it
  // never changes where the expiry curve crosses zero — recomputing on it
  // (it is non-zero almost always) used to swap the backend's exact
  // breakevens for a grid interpolation that wobbled every tick.
  // The backend's spot axis contains every strike and breakeven, so for a
  // single-expiry basket `curveBreakevens()` on the shifted curve is exact.
  const adjustedBreakevens = $derived.by(() => {
    const expiryOff = expiryPnlOffset || 0;
    if (!expiryOff) return null;
    if (!payoff || payoff.length < 2) return null;
    return curveBreakevens(payoff, { offset: expiryOff });
  });

  // Linearly interpolated curve value at the EXACT current spot (C4 fix)
  // — drives the on-chart TDAY/EXP readouts AND the expiry-dart y-position
  // so the operator sees position P&L right beside the chart. Reads from
  // the offset-adjusted curve so the overlay value equals the dashboard's
  // per-underlying P&L. Previously snapped to the nearest grid point,
  // which "stepped" the readout in grid increments and could visibly
  // float the dart off the drawn curve line on steep sections — masked
  // for NSE before the C2 live-tick fix (payoffSpot happened to equal a
  // grid point exactly). `spot` itself (not a grid point) is kept as
  // the `.spot` field — nothing downstream reads it (the dart's x
  // position already comes from the raw `spot` prop via `spotX`).
  const curveAtSpot = $derived.by(() => {
    const src = adjustedPayoff;
    if (!src.length) return null;
    return {
      spot,
      today_value:  interpAt(src, spot, 'today_value'),
      expiry_value: interpAt(src, spot, 'expiry_value'),
    };
  });

  /** P2-B fix follow-up (2026-11-29, operator-caught regression): true
   *  when `spot` falls within the curve's own DATA range — the exact
   *  array `interpAt()` (above) interpolates over — NOT `sMin`/`sMax`
   *  (the VISIBLE zoom/pan window the dart/pill guards elsewhere
   *  correctly use, since those are on-chart SVG markers that should
   *  hide once scrolled out of view). The Mark P&L/Exp P&L text
   *  readouts live in the stats panel, off the chart entirely — using
   *  `sMin`/`sMax` for them meant a drag-pan or zoom away from the
   *  current spot hid these numbers even though the underlying data
   *  was still perfectly in-range, a regression introduced by the
   *  original P2-B commit and caught only after it shipped. */
  const _spotInDataRange = $derived.by(() => {
    const src = adjustedPayoff;
    if (!src.length || spot == null || !Number.isFinite(spot)) return false;
    return spot >= src[0].spot && spot <= src[src.length - 1].spot;
  });

  // Multi-leg charts pass `breakevens` array; single-leg charts pass
  // a scalar. Normalise to an array so the render code is one path;
  // undefined / empty falls through to no markers.
  // strike / strikes props are kept on the API surface for back-
  // compat but no longer rendered (operator removed strike verticals
  // from the chart — see "spot/strike removal" below).
  // When the expiry curve is shifted by expiryPnlOffset, the backend-
  // supplied breakevens are stale (their zero-crossings were on the
  // unshifted curve). Use the locally-recomputed list instead.
  const breakevenList = $derived(adjustedBreakevens
    ? adjustedBreakevens.filter(b => b != null)
    : (breakevens
       ? breakevens.filter(b => b != null)
       : (breakeven != null ? [breakeven] : [])));

  // BE label pin positions — vertical text, alternating sides per BE
  // so adjacent labels never overlap each other or the central spot
  // marker.
  // Y-position (2026-11-28, same-day follow-up to the z-order +
  // white-fill fixes on the label itself — operator: the label must
  // sit ABOVE both the Exp P&L and Day P&L pills with clear vertical
  // separation, not merely paint on top of them with contrast; the
  // z-order and colour work stay, this is additive). The label used
  // to anchor at `(height - PAD_B) - 6` — just above the chart
  // BASELINE — which is exactly the band the two pills occupy
  // (confirmed: that old anchor sat between the Exp pill's own span,
  // `[height-PAD_B-21, height-PAD_B-3]`, and the Day pill's,
  // `[height-PAD_B-48, height-PAD_B-30]`).
  // `_dayPillTop` re-derives the Day pill's own top-edge formula
  // independently — `dayChipY = (height - PAD_B - 18 - 3) - 27`,
  // i.e. `height - PAD_B - 48` — rather than reading it from the
  // template, since `bePins` is computed here in <script>, outside
  // that pill's own `{@const}` scope anyway (same reasoning the Day
  // pill's own comment gives for re-deriving the Exp pill's formula).
  // Targets the DAY pill specifically because it is the topmost
  // (smallest-y) of the two — clearing it automatically clears the
  // Exp P&L pill beneath it too. Computed unconditionally, even when
  // `dayPnl` is null and the Day pill itself doesn't render — bePins
  // has no visibility into that prop, and the small extra headroom
  // costs nothing when the pill is genuinely absent.
  // `_beGap` (10px) is the intended clear whitespace above that
  // edge. `_beFloor` protects against a pathologically short chart
  // pushing the label off the TOP edge: `PAD_T` (14) plus an
  // approximate worst-case label height (~80px, enough for an 11-
  // character "1,25,000.00"-style price at this font size, plus a
  // small margin — the same per-character-width heuristic the pills'
  // own chip-width formulas use elsewhere in this file). `Math.max`
  // means the floor only ever WINS when the "ideal" gap-above-the-
  // pill value would be smaller than it — i.e. only in that
  // pathologically short case — accepting some residual closeness to
  // the pills there rather than rendering the label invisibly off-
  // chart. At this component's real default height (280) and every
  // larger height a real caller uses, the ideal value wins outright.
  // All labels share this same Y position — only `dx`/`anchor`
  // (left/right side) differ per breakeven. Computed INSIDE this
  // `$derived.by` (not as a bare top-level `const`) so it stays
  // reactive to `height` the same way `expChipY`/`dayChipY` do via
  // their own `{@const}` — a plain top-level `const` referencing a
  // reactive prop only evaluates once, at component init, and would
  // never follow a later `height` change.
  /** @type {Array<{be:number,label:string,pinY:number,dx:number,anchor:string}>} */
  const bePins = $derived.by(() => {
    const dayPillTop = height - PAD_B - 48;
    const beGap = 10;
    const beFloor = PAD_T + 90;
    const bePinY = Math.max(dayPillTop - beGap, beFloor);
    return breakevenList.map((be, i) => {
      const label = priceFmt(be);
      // Operator: "verticals at the same position for breakeven
      // lines the first label before the line and the next label
      // after the line". Alternate side per BE — even-index labels
      // sit BEFORE the vertical line (left side), odd-index labels
      // sit AFTER it (right side). For the typical 2-BE iron condor /
      // vertical spread shape that's first BE on left, second BE on
      // right so the two labels never overlap each other or the
      // chart's central spot marker.
      const side = i % 2 === 0 ? 'left' : 'right';
      // Right-side labels nudged further out (+10 vs -4 on the
      // left). Operator: "the right side label move towards right
      // a little bit". The asymmetry is intentional — left labels
      // sit close to their line because the chart's left padding
      // gives them room; right labels need extra breathing room
      // so they don't crowd into the chart's right edge / spot
      // marker area.
      const dx = side === 'left' ? -4 : 10;
      const pinY = bePinY;
      const anchor = 'start';
      return { be, label, pinY, dx, anchor };
    });
  });

  /** @type {{x:number,y:number,spot:number,today:number,expiry:number}|null} */
  let hover = $state(null);

  // ── Geometry ──────────────────────────────────────────────────────
  const W = 720;
  // PAD_L widened to 36 to accommodate horizontal left-edge Y-axis labels.
  // PAD_B widened to 36 — milestone σ ticks (±1σ / ±2σ / ±2.5σ) draw a
  // stacked two-line label (colored σ-tag above the price) so the chart
  // bottom needs ~26 px clearance below the plot baseline. Non-milestone
  // whole-σ ticks still use a single-line label that fits in the same
  // budget.
  // Top padding tight since BE labels no longer overlap the top edge —
  // they sit BELOW the x-axis baseline now (see bePins above).
  // PAD_B bumped 36 → 50 to make room for BE labels under the σ-tick
  // price labels (σ row at +12/+25, BE row at +28 from baseline).
  const PAD_L = 52, PAD_R = 12, PAD_T = 14, PAD_B = 50;
  const innerW = $derived(W - PAD_L - PAD_R);
  const innerH = $derived(height - PAD_T - PAD_B);

  // ── Zoom + pan state ──────────────────────────────────────────────
  // Operator can wheel-zoom into one strike or breakeven cluster, then
  // drag-pan to scan along the spot axis. Reset button (visible when
  // zoomed) snaps back to the auto ±2.5σ range supplied by the API.
  /** @type {{xMin: number, xMax: number} | null} */
  let zoom = $state(null);
  /** @type {{startClientX: number, startMin: number, startMax: number} | null} */
  let pan = $state(null);

  // Payoff-stats overlay tooltip triggers — field-as-trigger (the
  // overlay is too tight for a separate chip), hideButton + anchor +
  // bind:open, same mechanism as ChartWorkspace's Greeks strip.
  let _psHintOpen = $state({ ltp: false, chg: false, dayPnl: false, dayModelPnl: false, pnl: false, adj: false, expPnl: false, dayPill: false, expPill: false, dte: false, iv: false });
  /** @type {Record<string, HTMLElement>} */
  let _psHintAnchor = $state({});
  function _psHintKeydown(/** @type {KeyboardEvent} */ e, /** @type {() => void} */ fn) {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fn(); }
  }

  // B2 fix — a genuine leg-composition change (underlying switch, leg
  // add/remove/qty-change) invalidates any manual zoom window from the
  // PREVIOUS strategy — its spot range rarely even overlaps the new
  // strategy's. Auto-reset so the operator doesn't land on a new
  // underlying still zoomed into the old one's strike cluster.
  let _lastZoomSig = /** @type {string|null} */ (null);
  $effect(() => {
    const sig = legSignature;
    untrack(() => {
      if (_lastZoomSig !== null && sig !== _lastZoomSig) { zoom = null; pan = null; }
      _lastZoomSig = sig;
    });
  });

  // X domain — `zoom` overrides the auto-derived spot range.
  const dataMin = $derived(payoff.length ? payoff[0].spot : (spot - 1));
  const dataMax = $derived(payoff.length ? payoff[payoff.length - 1].spot : (spot + 1));

  // B2 fix — pin the auto (unzoomed) x-domain across routine refetches.
  // The backend rebuilds `payoff`'s grid centered on the CURRENT spot on
  // every fetch (np.linspace(S*(1-span), S*(1+span), 51)), so `dataMin`/
  // `dataMax` above silently shift every ~5s even with an unchanged
  // strategy — the σ-tick labels and visible plot range visibly jumped
  // on every refetch. `_pinnedX` is a plain closure variable (NOT
  // $state) mutated synchronously inside this $derived.by — driving it
  // from a separate $effect would lag one frame (Svelte flushes effects
  // AFTER the render that reads the still-stale $state), during which a
  // newly-refetched grid whose points fall outside the still-old pinned
  // domain would overflow the plot area for that one frame. A $derived
  // may freely read-and-write a plain local variable within its own
  // synchronous body; only writing a *tracked* $state from inside a
  // $derived is disallowed (state_unsafe_mutation).
  //
  // Reset triggers (any one forces a fresh pin to the raw grid):
  //   1. `legSignature` changed — a genuine leg/underlying change, not a
  //      routine refetch; the operator should see the new range immediately.
  //   2. Coverage failure — the raw refetched grid no longer covers the
  //      pinned range within a 3% tolerance (the backend's spot-centered
  //      grid drifted far enough that clamping to the old pin would leave
  //      a visible gap at one edge where no curve data exists).
  // Otherwise: re-center only once `spot` drifts outside the middle 60%
  // (±20% margin) of the CURRENTLY PINNED range — not the raw range,
  // which would defeat the pin by re-centering on its own drift.
  // Opt-in: callers that don't wire `legSignature` (e.g. SimulatorPanel,
  // which intentionally wants a domain that tracks its scrub scenario
  // tick-by-tick, not a pinned one) get the original always-fresh
  // domain — pinning only engages when the caller supplies a real
  // signature to pin against.
  /** @type {{xMin: number, xMax: number, sig: string, refSpot: number} | null} */
  let _pinnedX = null;
  const _autoXDomain = $derived.by(() => {
    const rawMin = dataMin, rawMax = dataMax;
    const sig = legSignature;
    if (!sig || !payoff.length) { _pinnedX = null; return { xMin: rawMin, xMax: rawMax }; }
    const rawSpan = Math.max(1e-6, rawMax - rawMin);
    const coverageFailed = !!_pinnedX && (
      rawMin > _pinnedX.xMin + rawSpan * 0.03 ||
      rawMax < _pinnedX.xMax - rawSpan * 0.03
    );
    if (!_pinnedX || _pinnedX.sig !== sig || coverageFailed) {
      _pinnedX = { xMin: rawMin, xMax: rawMax, sig, refSpot: spot };
      return { xMin: rawMin, xMax: rawMax };
    }
    const pinnedSpan = _pinnedX.xMax - _pinnedX.xMin;
    const bandLo = _pinnedX.xMin + pinnedSpan * 0.20;
    const bandHi = _pinnedX.xMax - pinnedSpan * 0.20;
    if (spot < bandLo || spot > bandHi) {
      _pinnedX = { xMin: rawMin, xMax: rawMax, sig, refSpot: spot };
    }
    return { xMin: _pinnedX.xMin, xMax: _pinnedX.xMax };
  });
  const sMin  = $derived(zoom ? zoom.xMin : _autoXDomain.xMin);
  const sMax  = $derived(zoom ? zoom.xMax : _autoXDomain.xMax);
  const sSpan = $derived(Math.max(0.001, sMax - sMin));
  const isZoomed = $derived(zoom !== null);
  // Unique per-instance clip id (two OptionsPayoff instances can be
  // mounted at once — derivatives page + SimulatorPanel) so the plot-area
  // clipPath below doesn't collide across instances.
  const _clipId = 'payoff-plot-clip-' + Math.random().toString(36).slice(2, 9);

  // Y domain: union of both curves over the *visible* x-range. When
  // the operator zooms into a narrow spot range, the y-axis tightens
  // to the P&L excursion that's actually on screen — otherwise an
  // out-of-view +∞ wing of a long call would dominate the y-axis even
  // after zooming away from it. Force zero into the domain so the
  // loss/profit shading lands on the actual breakeven line.
  const visiblePayoff = $derived(
    adjustedPayoff.filter(p => p.spot >= sMin && p.spot <= sMax)
  );
  // B2 fix — hysteresis on the (unzoomed) y-domain so it doesn't rescale
  // on every routine refetch. Grows immediately in either direction (a
  // curve must never clip against a too-tight domain); shrinks only once
  // the raw range has pulled in by more than 15% of the current pinned
  // span, so a one-cycle wobble (BS drift, a live-tick nudge) doesn't
  // visibly rescale the y-axis every 5s. Same plain-closure-variable
  // technique as `_autoXDomain` above (grow/shrink decided synchronously
  // within this $derived.by, not via a lagging $effect). Reset (snap to
  // the raw range immediately) on a genuine leg-signature change, or
  // while the operator has manually zoomed — zoom already narrows to
  // "the P&L excursion actually on screen" and should track precisely,
  // not lag behind a hysteresis band.
  /** @type {{lo: number, hi: number, sig: string} | null} */
  let _yHyst = null;
  const yDomain = $derived.by(() => {
    const src = visiblePayoff.length ? visiblePayoff : adjustedPayoff;
    let lo = 0, hi = 0;
    for (const p of src) {
      if (p.today_value < lo)  lo = p.today_value;
      if (p.expiry_value < lo) lo = p.expiry_value;
      if (p.today_value > hi)  hi = p.today_value;
      if (p.expiry_value > hi) hi = p.expiry_value;
    }
    const pad = Math.max((hi - lo) * 0.10, 100);
    const rawLo = lo - pad, rawHi = hi + pad;
    const sig = legSignature;
    // Opt-in, same as _autoXDomain above — no signature wired (e.g.
    // SimulatorPanel) keeps the original always-fresh y-domain.
    if (!sig || !payoff.length || isZoomed || !_yHyst || _yHyst.sig !== sig) {
      _yHyst = { lo: rawLo, hi: rawHi, sig };
      return { lo: rawLo, hi: rawHi, span: Math.max(1, rawHi - rawLo) };
    }
    const curSpan = Math.max(1, _yHyst.hi - _yHyst.lo);
    let { lo: hLo, hi: hHi } = _yHyst;
    if (rawLo < hLo) hLo = rawLo;                                  // grow immediately
    else if (rawLo > hLo && (rawLo - hLo) > curSpan * 0.15) hLo = rawLo; // shrink past threshold
    if (rawHi > hHi) hHi = rawHi;                                  // grow immediately
    else if (rawHi < hHi && (hHi - rawHi) > curSpan * 0.15) hHi = rawHi; // shrink past threshold
    _yHyst = { lo: hLo, hi: hHi, sig };
    return { lo: hLo, hi: hHi, span: Math.max(1, hHi - hLo) };
  });

  function xOf(/** @type {number} */ s) {
    return PAD_L + ((s - sMin) / sSpan) * innerW;
  }
  function yOf(/** @type {number} */ v) {
    const { lo, span } = yDomain;
    return PAD_T + (1 - (v - lo) / span) * innerH;
  }
  // Y position of zero P&L line — the breakeven horizontal.
  const zeroY = $derived(yOf(0));

  // Smooth-redraw guard (operator: "make payoff transition smooth" on a
  // routine value update — a 5s poll landing new curve/spot values, or a
  // live tick moving the spot — covered by `.data-path`'s `d` transition
  // and the today/expiry/actual dart circles' `cy` transition, both in the
  // style rules below). Those same CSS properties are ALSO driven by the
  // plotted DOMAIN (`sMin`/`sMax`/`yDomain`), which moves on wheel-zoom,
  // drag-pan, the B2 x/y rescale hysteresis, or a genuine leg-signature
  // switch — none of those are "a value changed", they're "the axes
  // themselves moved", and every other geometry on this chart that shares
  // that same domain (grid lines, σ ticks, the zero line, breakeven
  // verticals) is drawn with SVG `<line>`/`<text>` elements, whose x1/x2/
  // x/y attributes are NOT CSS-animatable (confirmed empirically — see
  // this commit's own handback notes) and therefore always snap instantly
  // regardless of what triggers the change. If the curve/dart were left to
  // glide smoothly through a domain change while the grid/zero-line/σ-ticks
  // snap under it, the curve would visibly detach from its own axis for the
  // transition's duration. `_snapTransition` forces the smoothed elements
  // to snap too, for a short window, whenever the DOMAIN itself moves —
  // armed by this effect, which watches only domain-shaping values (never
  // the plotted curve/spot/dayPnl values themselves) — so a routine poll
  // that leaves the domain untouched (the common case; see the B2 pinning
  // comments on `_autoXDomain`/`yDomain` above) still gets the smooth
  // transition, while any domain-moving event snaps everything together
  // coherently. `untrack()` because this effect's own job is to react to
  // domain changes, not to re-arm itself on reading `_snapTransition`.
  /** @type {ReturnType<typeof setTimeout> | null} */
  let _snapTimer = null;
  let _snapTransition = $state(false);
  // `yDomain` is a $derived OBJECT: every routine poll that re-evaluates it
  // hands the effect a brand-new object (identity changed) even when lo/hi are
  // numerically identical, which re-armed the snap window on every 5s refetch
  // and defeated the smooth transition. Compare the domain-shaping VALUES.
  let _prevDomainSig = '';
  $effect(() => {
    // Read every domain-shaping value so the effect reruns exactly when
    // one of them changes — never on a routine curve/spot/dayPnl update.
    const sig = `${sMin}|${sMax}|${yDomain.lo}|${yDomain.hi}|${legSignature}|${pan ? JSON.stringify(pan) : ''}`;
    untrack(() => {
      if (sig === _prevDomainSig) return;
      _prevDomainSig = sig;
      _snapTransition = true;
      if (_snapTimer) clearTimeout(_snapTimer);
      _snapTimer = setTimeout(() => { _snapTransition = false; }, 350);
    });
  });

  // Net strategy cost annotation — Y position of the cost/credit level.
  // For a net debit (paid premium), the break-even-at-expiry line sits at
  //   y = −netCost (the P&L when intrinsic = cost, i.e. exactly breaks even).
  // For a net credit (received premium), it sits at y = +|netCost|.
  // Only render when netCost is non-zero and the Y level is within the chart.
  const _netCostY = $derived.by(() => {
    if (!netCost || netCost === 0 || !payoff.length) return null;
    const level = -netCost;  // on the payoff P&L axis: debit → negative level, credit → positive
    const y = yOf(level);
    // Suppress if outside the visible plot area (e.g. very deep debit strategy
    // where the cost line is off the bottom of the chart).
    if (y < PAD_T || y > height - PAD_B) return null;
    return { y, level, label: netCost > 0 ? `Cost ₹${aggFmt(netCost)}` : `Credit ₹${aggFmt(-netCost)}` };
  });

  // Y position of the REAL (actual-money, broker-reported) current Day
  // P&L marker — `dayPnl` is the baseline-diff Day P&L (today's change
  // only, see its own prop doc above), a different basis from the curve's
  // P&L-since-entry, so it is NOT guaranteed to land inside the curve's
  // y-domain the way the model-curve darts do. Suppress (rather than
  // clamp to the edge) when it would fall outside the visible plot area —
  // same convention as `_netCostY` above.
  const dayPnlY = $derived.by(() => {
    if (dayPnl == null) return null;
    const y = yOf(dayPnl);
    if (y < PAD_T || y > height - PAD_B) return null;
    return y;
  });

  // True when every payoff point carries a real today_value (not null/undefined).
  // The client-side intrinsic stub sets today_value: null to signal that BS
  // pricing hasn't arrived yet from the backend. Suppressing the path here
  // prevents a false flat-line at zero from rendering before real values land.
  const hasTodayValues = $derived(
    adjustedPayoff.length > 0 && adjustedPayoff.every(p => p.today_value != null)
  );

  // SVG paths — read from adjustedPayoff so the curve renders WITH
  // the realised-P&L offset applied. At realizedPnl=0 this equals
  // payoff (no-op pass-through).
  const pathToday = $derived.by(() => {
    if (!adjustedPayoff.length || !hasTodayValues) return '';
    return adjustedPayoff.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.spot).toFixed(1)},${yOf(p.today_value).toFixed(1)}`).join(' ');
  });
  const pathExpiry = $derived.by(() => {
    if (!adjustedPayoff.length) return '';
    return adjustedPayoff.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.spot).toFixed(1)},${yOf(p.expiry_value).toFixed(1)}`).join(' ');
  });

  // Time-slice curves — one path per intermediate slice, parallel-
  // indexed against `payoff` (same spot grid). Stroke colour is
  // interpolated from amber (today) to sky-cyan (expiry) via HSL,
  // so the operator reads the family of curves as a smooth time
  // gradient. Dashed at the same cadence as the expiry curve so
  // they sit visually between today's solid and the dashed expiry
  // line. Thinner than the two anchor curves so they don't crowd.
  function _slerpAmberToSky(/** @type {number} */ t) {
    // Amber: hsl(43, 96%, 56%) — Tailwind amber-400 / `#fbbf24`
    // Sky:   hsl(199, 95%, 74%) — Tailwind sky-300 / `#7dd3fc`
    const h = 43  + (199 - 43)  * t;
    const s = 96  + (95  - 96)  * t;
    const l = 56  + (74  - 56)  * t;
    return `hsl(${h.toFixed(1)} ${s.toFixed(1)}% ${l.toFixed(1)}%)`;
  }
  const intermediatePaths = $derived.by(() => {
    if (!payoff.length || !intermediateCurves.length) return [];
    return intermediateCurves.map((c) => {
      const vals = c.values || [];
      // Defensive: only walk the part of the curve that has values
      // for. Mismatched lengths shouldn't happen (the backend builds
      // both arrays off the same spot grid) but it'd silently render
      // a broken path otherwise. Each `vals[i]` gets the same
      // realised offset as today + expiry curves so the slice
      // family stays vertically aligned with them.
      const n = Math.min(vals.length, payoff.length);
      let d = '';
      for (let i = 0; i < n; i++) {
        d += `${i === 0 ? 'M' : 'L'}${xOf(payoff[i].spot).toFixed(1)},${yOf(vals[i] + (realizedPnl || 0)).toFixed(1)} `;
      }
      return {
        label:    c.label,
        days:     c.days_left,
        elapsed:  c.elapsed_pct,
        d:        d.trim(),
        color:    _slerpAmberToSky(c.elapsed_pct ?? 0.5),
      };
    });
  });

  import { untrack, onDestroy } from 'svelte';
  import { priceFmt, aggFmt, aggCompact } from '$lib/format';
  import { moneyFmt } from '$lib/data/moneyFmt';
  import { recomputeDayChange } from '$lib/data/symbolStoreArbitration.js';
  import { interpAt } from '$lib/data/derivativesMath.js';
  import { curveBreakevens } from '$lib/data/payoffBreakevens.js';
  import { todayIST } from '$lib/dateFormat.js';
  import LegLabel from '$lib/LegLabel.svelte';
  import InfoHint from '$lib/InfoHint.svelte';
  import PayoffDecisionLayer from '$lib/payoff/PayoffDecisionLayer.svelte';
  import PayoffChartDteSlider from '$lib/payoff/PayoffChartDteSlider.svelte';
  import PayoffChartLegend from '$lib/payoff/PayoffChartLegend.svelte';
  import PayoffChartStats from '$lib/payoff/PayoffChartStats.svelte';
  import PayoffChartPills from '$lib/payoff/PayoffChartPills.svelte';
  import { createChartRefreshPulse } from '$lib/data/chartRefreshPulse.svelte.js';
  import { createTickFlash } from '$lib/data/tickFlash.svelte.js';
  import ChartCrosshair from '$lib/ChartCrosshair.svelte';
  import {
    defaultDteSliderValue, dteSliderMax, hasDteSliderRange,
    resolveAsOfDaysForChange, resolveSliderDisplayValue,
  } from '$lib/data/dteSlider.js';

  // ── What-if days-to-expiry slider ──────────────────────────────────
  // Renders below the chart, above the legend (`.payoff-dte-shell`).
  // Controlled-prop pair: this component only owns the slider's own
  // debounce/display mechanics; the caller owns the actual
  // `/strategy-analytics` re-fetch and feeds the resulting what-if
  // `today_value` curve back down through the existing `payoff` prop,
  // so the SAME `pathToday`/`curveAtSpot`/dart rendering above is
  // reused unchanged — no new curve-drawing code.
  //
  // Hidden entirely unless the caller wires `onAsOfDaysChange` AND the
  // strategy has at least one whole day of real DTE left — otherwise
  // the slider would offer a single, inert [0,0] position (an expiry-
  // day-afternoon strategy, or no strategy loaded yet).
  const _dteMax = $derived(dteSliderMax(dte));
  const _showDteSlider = $derived(!!onAsOfDaysChange && hasDteSliderRange(dte));

  /** @type {number} */
  let _dteSliderValue = $state(0);
  // Plain (non-reactive) flag — mutated synchronously by the input
  // handler, read inside the resync effect's own untrack() block below.
  // Same "plain closure var read via untrack" technique _pinnedX/
  // _yHyst/_lastZoomSig already use elsewhere in this file: while the
  // operator is mid-drag, a routine `dte` tick (periodic refetch) must
  // not yank the slider back to the live default out from under their
  // thumb.
  let _dteDragging = false;
  /** @type {ReturnType<typeof setTimeout> | null} */
  let _dteDebounceTimer = null;

  // Resync the displayed value from the caller's committed `asOfDays`
  // (controlled prop — `null` after a reset, or the caller's own
  // periodic `dte` update while `asOfDays` stays null) whenever either
  // changes. `untrack()` on the write side only — `asOfDays`/`dte` are
  // read OUTSIDE untrack so this effect still reruns when either moves.
  $effect(() => {
    const extAsOfDays = asOfDays;
    const d = dte;
    untrack(() => {
      if (_dteDragging) return;
      _dteSliderValue = resolveSliderDisplayValue(extAsOfDays, d);
    });
  });

  function _onDteSliderInput(/** @type {Event} */ e) {
    const target = /** @type {HTMLInputElement} */ (e.currentTarget);
    const val = Number(target.value);
    if (!Number.isFinite(val)) return;
    _dteSliderValue = val;
    _dteDragging = true;
    if (_dteDebounceTimer) clearTimeout(_dteDebounceTimer);
    _dteDebounceTimer = setTimeout(() => {
      _dteDragging = false;
      _dteDebounceTimer = null;
      onAsOfDaysChange?.(resolveAsOfDaysForChange(val, dte));
    }, 200);
  }

  // Reset the slider straight back to the real (live) DTE — same `null`
  // "real DTE" convention resolveAsOfDaysForChange()'s own equality
  // check produces when the slider is dragged back to its default
  // position, just reached directly instead of via the track. Cancels
  // any in-flight debounce so a pending drag-release commit can never
  // overwrite this reset a moment later, and updates the displayed
  // value immediately (same instant-feedback pattern the input handler
  // above already uses) rather than waiting on the resync effect.
  function _resetDte() {
    if (_dteDebounceTimer) {
      clearTimeout(_dteDebounceTimer);
      _dteDebounceTimer = null;
    }
    _dteDragging = false;
    _dteSliderValue = defaultDteSliderValue(dte) ?? 0;
    onAsOfDaysChange?.(null);
  }

  onDestroy(() => {
    if (_dteDebounceTimer) clearTimeout(_dteDebounceTimer);
  });

  // True whenever the slider sits away from the real-DTE default —
  // drives the WHAT-IF/LIVE mode pill, same visual role as
  // ReplayScrubber's own LIVE/SCRUB pill. Updates immediately on input
  // (before the debounced emit fires) so the operator gets instant
  // visual feedback that they're viewing a hypothetical curve.
  const _dteIsWhatIf = $derived(_dteSliderValue !== (defaultDteSliderValue(dte) ?? 0));

  const _pulse = createChartRefreshPulse();
  // B1 fix — fire the full-chart cyan pulse ONLY when the leg
  // composition genuinely changes (a real add/remove/qty-change leg, an
  // underlying switch, or a holdings/draft toggle flip), not on every
  // routine refetch. Previously this fired on every `payoff` array
  // IDENTITY change, which the derivatives page now does every ~5s even
  // with unchanged legs (each refetch reassigns `strategy` — and
  // therefore `_mergedPayoff` — to a brand-new array with identical
  // content) — the whole chart flashed on a routine background refresh
  // that carried no visible change. `legSignature` (content-keyed, not
  // identity-keyed) is the caller's SSOT for "same strategy vs. actually
  // different legs" (see +page.svelte's `_legSignature` derived).
  // '' (no signature wired, e.g. SimulatorPanel) falls back to the
  // original array-identity behaviour so existing callers are unaffected.
  let _lastPulseSig = /** @type {string|null} */ (null);
  $effect(() => {
    const sig = legSignature;
    const len = payoff.length;
    untrack(() => {
      if (!len) return;
      if (sig) {
        if (sig !== _lastPulseSig) {
          _lastPulseSig = sig;
          _pulse.notify('payoff');
        }
      } else {
        // No signature supplied — preserve the prior identity-based pulse.
        _pulse.notify('payoff');
      }
    });
  });

  const _spotFlash = createTickFlash({ threshold: 0, durationMs: 300 });
  $effect(() => { _spotFlash.update('spot', spot); });
  // CHG% moves with the previous close as well as with spot, so it gets
  // its own key. Keying it off 'spot' missed flashes when only the % moved.
  $effect(() => { _spotFlash.update('chg', spotPct); });
  // Real tick-to-tick direction for the CHG% chip (fixed 2026-10-19,
  // direction bug) — the chip used to colour its flash from the SIGN of
  // spotPct (today's aggregate % move), not from whether the most recent
  // tick moved it up or down. `_spotFlash` already diffs consecutive 'chg'
  // values in update() above (the same mechanism that decides whether to
  // flash at all), so classOf('chg') always carries the real direction.
  // (2026-10-19, second fix, same date — rendering bug): the chip used to
  // feed that direction into `_tcFlashClass`/`.ltp-tc-flash-up/down`, a
  // TEXT-ONLY `color` animation that an audit confirmed has ZERO visible
  // effect — `color` animations are always beaten by this app's
  // `!important` directional-color rules (`.ltp-day-pos/neg/flat`),
  // regardless of specificity. The chip now uses `_spotFlash.classOf('chg')`
  // directly — the SAME background `tf-up`/`tf-down` mechanism its own
  // Spot value (above) already uses, which animates
  // `-webkit-text-fill-color` instead of `color` and so actually renders.
  // The removed `_chgDir` derived is no longer needed — classOf('chg')
  // IS the class to apply, with no up/down remapping required.

  // Compact axis label for the Y axis — e.g. "+50K", "0", "−1.20L".
  // Same Indian-scale units as the rest of the app (aggCompact), so the
  // axis agrees with the P&L figures in the header and legend.
  function _axisFmt(/** @type {number} */ v) {
    if (v === 0) return '0';
    const sign = v > 0 ? '+' : '−';
    const a = Math.abs(v);
    // Below ₹1K aggCompact would print decimals; show whole rupees.
    // From ₹1K up, ticks are 1/2/5 × 10^n so K/L/C never rounds away a step.
    if (a < 1_000) return sign + a.toLocaleString('en-IN', { maximumFractionDigits: 2 });
    return sign + aggCompact(a);
  }

  // Profit + loss zones — shade above and below zero on the today curve
  // up to the chart bounds. Two filled paths whose top/bottom rides the
  // today curve and whose other edge is the chart's boundary.
  const fillProfit = $derived.by(() => {
    if (!adjustedPayoff.length || !hasTodayValues) return '';
    const top = adjustedPayoff.map(p => `${xOf(p.spot).toFixed(1)},${yOf(Math.max(0, p.today_value)).toFixed(1)}`);
    const lastX  = xOf(adjustedPayoff[adjustedPayoff.length - 1].spot).toFixed(1);
    const firstX = xOf(adjustedPayoff[0].spot).toFixed(1);
    return `M${firstX},${zeroY.toFixed(1)} L${top.join(' L')} L${lastX},${zeroY.toFixed(1)} Z`;
  });
  const fillLoss = $derived.by(() => {
    if (!adjustedPayoff.length || !hasTodayValues) return '';
    const bot = adjustedPayoff.map(p => `${xOf(p.spot).toFixed(1)},${yOf(Math.min(0, p.today_value)).toFixed(1)}`);
    const lastX  = xOf(adjustedPayoff[adjustedPayoff.length - 1].spot).toFixed(1);
    const firstX = xOf(adjustedPayoff[0].spot).toFixed(1);
    return `M${firstX},${zeroY.toFixed(1)} L${bot.join(' L')} L${lastX},${zeroY.toFixed(1)} Z`;
  });

  function fmtMoney(/** @type {number} */ v) {
    return moneyFmt(v);
  }
  function fmtSpot(/** @type {number} */ v) {
    return `₹${priceFmt(v)}`;
  }
  // Label for the gold Day P&L decoration (below) — "+₹12,345 (+1.23%)".
  // Explicit "+"/"-" on BOTH the ₹ and % halves (2026-11-28, operator:
  // "no color-coding by sign... text shows the signed value with its
  // own +/- as plain text") — the decoration's gold fill stays constant
  // regardless of sign; only the text carries direction. `aggFmt`
  // already prefixes a negative value with "-", so only the "+" for a
  // non-negative value needs adding here. `pct` is omitted entirely
  // (never shown as a fabricated "—" or "0%") when the caller has no
  // usable previous-market-value basis for it — see `dayPnlPct`'s own
  // prop doc above.
  // Segment formatters shared by the pill labels AND their click popups,
  // so a popup value is the pill's own text segment by construction.
  const fmtSignedMoney = (/** @type {number} */ n) => `${n >= 0 ? '+' : ''}${fmtMoney(n)}`;
  const fmtPillPart = (/** @type {number|null|undefined} */ n) =>
    (n == null || !isFinite(n)) ? '—' : fmtMoney(n);
  function fmtDayPnlPillLabel(/** @type {number} */ v, /** @type {number|null|undefined} */ modelV) {
    const signed = fmtSignedMoney;
    const money = signed(v);
    // Operator (2026-12-15): the % companion is replaced by the Day MODEL
    // P&L, separated by a slash — "Market Day P&L / Day Model P&L". The
    // model figure is the strict per-leg value (never the actual-Day-P&L
    // fallback), so it is simply omitted — never a fabricated 0 or "—" —
    // when no enabled leg has a real model value.
    if (modelV == null || !isFinite(modelV)) return money;
    return `${money} / ${signed(modelV)}`;
  }

  // Label for the Exp P&L pill (below) — "₹98,150 (+12.34%)". Mirrors
  // fmtDayPnlPillLabel's shape (money + a signed "(±X.XX%)" suffix when
  // available) but keeps the Exp P&L ₹ half's EXISTING bare `fmtMoney()`
  // form with no forced "+" prefix — matching the Exp P&L stat row
  // immediately above, which this pill's ₹ text has always mirrored
  // exactly (C1 invariant) and which this fix does not touch. `pct` is
  // omitted entirely (never a fabricated "—" or "0%") when the caller
  // has no usable cost-basis denominator — see `expPnlCostBasis`'s own
  // prop doc above.
  // Operator (2026-12-19): the pill reads "Market P&L / Model P&L / Exp P&L"
  // (the % companion is dropped). Market = the pre-adjustment lifetime
  // figure (the Mark P&L stat row), Model = the chart's own today-curve value
  // (the Model P&L stat row), Exp = the expiry value. All three are the same
  // single-sourced curve values the stat rows already print.
  function fmtExpPnlPillLabel(
    /** @type {number} */ expV,
    /** @type {number|null|undefined} */ marketV,
    /** @type {number|null|undefined} */ modelV,
  ) {
    const part = fmtPillPart;
    return `${part(marketV)} / ${part(modelV)} / ${part(expV)}`;
  }

  // After dismiss, suppress hover for a short window so the cursor's
  // pointermove (still on the chart since the operator just clicked
  // there) doesn't immediately re-create the tooltip — the visible
  // glitch was "click sometimes works, sometimes not", actually a
  // dismiss-then-instant-rehover. 350 ms gives the operator time to
  // move the cursor away if they don't want the tooltip back; if
  // they DO want it back, any movement after the window re-arms.
  let _hoverSuppressUntil = 0;
  // Click-to-pin — operator: "make this default action for all the
  // charts". When pinned, pointermove + pointerleave don't change the
  // popup until the operator clicks again (or hits Esc / the × close
  // button). Touch tap toggles via onPointerDown; desktop click goes
  // through the click event so the existing pan/drag gestures aren't
  // accidentally treated as taps.
  let pinned = $state(false);
  function _dismissHover() {
    hover = null;
    pinned = false;
    _hoverSuppressUntil = Date.now() + 350;
  }

  // Re-snap a pinned hover tooltip whenever the underlying curve
  // changes (e.g. the operator toggles a leg in the Candidates
  // panel and strategy reloads). Without this, the popup keeps
  // displaying the today/expiry values captured at click time,
  // so a stale tooltip lingers showing the OLD curve's P&L at
  // the hovered spot.
  //
  // untrack() on the hover read so this $effect re-runs ONLY
  // when adjustedPayoff changes — not on every hover update.
  // Without untrack the write below (`hover = {...}`) would
  // re-trigger the effect infinitely.
  $effect(() => {
    const src = adjustedPayoff;
    untrack(() => {
      if (!hover || !src.length) return;
      const hoverSpot = hover.spot;
      let best = src[0];
      let bestDiff = Math.abs(best.spot - hoverSpot);
      for (const p of src) {
        const d = Math.abs(p.spot - hoverSpot);
        if (d < bestDiff) { best = p; bestDiff = d; }
      }
      hover = {
        x:      hover.x,
        y:      yOf(best.today_value != null ? best.today_value : best.expiry_value),
        spot:   best.spot,
        today:  best.today_value,
        expiry: best.expiry_value,
      };
    });
  });

  // Snap the tooltip to the payoff point nearest to the given client X.
  // Shared between hover (mouse pointermove) and tap (touch pointerdown)
  // so the touch path produces the same tooltip as desktop hover.
  function _setHoverFromClientX(/** @type {SVGSVGElement} */ svg,
                                /** @type {number} */ clientX) {
    if (Date.now() < _hoverSuppressUntil) return;
    // Hover tooltip reads values from adjustedPayoff so the
    // displayed TDAY / EXP at the hover spot already include the
    // realised offset — same as the on-chart curves they're
    // probing.
    const src = adjustedPayoff;
    if (!src.length) return;
    const rect = svg.getBoundingClientRect();
    const xPx  = (clientX - rect.left) * (W / rect.width);
    const xVal = sMin + ((xPx - PAD_L) / innerW) * sSpan;
    let best = src[0];
    let bestDiff = Math.abs(best.spot - xVal);
    for (const p of src) {
      const d = Math.abs(p.spot - xVal);
      if (d < bestDiff) { best = p; bestDiff = d; }
    }
    hover = {
      x: xOf(best.spot), y: yOf(best.today_value != null ? best.today_value : best.expiry_value),
      spot: best.spot, today: best.today_value, expiry: best.expiry_value,
    };
  }

  function onPointerMove(/** @type {PointerEvent} */ e) {
    if (!payoff.length) return;
    const svg = /** @type {SVGSVGElement} */ (e.currentTarget);
    if (pan) {
      const rect = svg.getBoundingClientRect();
      const dxPx = (e.clientX - pan.startClientX) * (W / rect.width);
      const dxVal = (dxPx / innerW) * (pan.startMax - pan.startMin);
      zoom = { xMin: pan.startMin - dxVal, xMax: pan.startMax - dxVal };
      hover = null;
      pinned = false;
      return;
    }
    if (pinned) return;
    _setHoverFromClientX(svg, e.clientX);
  }
  // Mouse leave clears hover unless pinned. Touch keeps it pinned
  // until the operator taps again (toggle behaviour, see onPointerDown).
  function onPointerLeave(/** @type {PointerEvent} */ e) {
    if (pinned) return;
    if (e.pointerType !== 'touch') hover = null;
  }
  // Desktop click → toggle pin. Browsers only fire `click` when there's
  // no significant drag between pointerdown and pointerup, so the
  // existing pan/zoom flow doesn't accidentally pin on every release.
  function onClick(/** @type {MouseEvent} */ e) {
    if (!payoff.length || pan) return;
    if (pinned) { _dismissHover(); return; }
    _setHoverFromClientX(/** @type {SVGSVGElement} */ (e.currentTarget), e.clientX);
    if (hover) pinned = true;
  }
  // Esc dismisses a pinned tooltip on desktop too — keyboard equivalent
  // of the touch-tap-to-toggle path. Listener mounts only while hover
  // is non-null so we don't sit on a global keydown for nothing.
  $effect(() => {
    if (!hover) return;
    const onKey = (/** @type {KeyboardEvent} */ e) => {
      if (e.key === 'Escape') _dismissHover();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  function onWheel(/** @type {WheelEvent} */ e) {
    if (!payoff.length) return;
    e.preventDefault();
    const svg  = /** @type {SVGSVGElement} */ (e.currentTarget);
    const rect = svg.getBoundingClientRect();
    const xPx  = (e.clientX - rect.left) * (W / rect.width);
    const xVal = sMin + ((xPx - PAD_L) / innerW) * sSpan;
    const factor = e.deltaY > 0 ? 1.25 : 1 / 1.25;
    const newMin = xVal - (xVal - sMin) * factor;
    const newMax = xVal + (sMax - xVal) * factor;
    // B2 fix — "zoomed all the way back out" must compare against the
    // PINNED auto domain (_autoXDomain), not the raw per-refetch
    // dataMin/dataMax — those shift every ~5s (backend re-centers the
    // grid on spot), so comparing against them could leave `zoom` stuck
    // non-null (never quite reaching the ever-moving raw bounds) or
    // reset prematurely against a domain the chart isn't even showing.
    if (newMin <= _autoXDomain.xMin && newMax >= _autoXDomain.xMax) { zoom = null; return; }
    if (newMax - newMin < (_autoXDomain.xMax - _autoXDomain.xMin) * 0.02) return;   // floor at 2% of the pinned range
    zoom = { xMin: newMin, xMax: newMax };
  }
  function onPointerDown(/** @type {PointerEvent} */ e) {
    if (!payoff.length || e.button !== 0) return;
    /** @type {any} */ const tgt = e.currentTarget;
    // Touch tap → toggle. If a tooltip is already pinned, the next
    // tap dismisses it (operator: "is there any way to hide it once
    // displayed"). Tap on a different spot pins to that spot. No
    // pan: native scroll on a chart-cell on mobile is rarely what
    // the operator wants when reading a value at a strike.
    if (e.pointerType === 'touch') {
      if (hover) { _dismissHover(); return; }
      _setHoverFromClientX(/** @type {SVGSVGElement} */ (tgt), e.clientX);
      return;
    }
    // Clear any residual hover tooltip on click start so the click
    // never has a popup flickering (operator: "popup appears and
    // disappears when clicking under refresh").
    hover = null;
    tgt.setPointerCapture?.(e.pointerId);
    pan = { startClientX: e.clientX, startMin: sMin, startMax: sMax };
  }
  function onPointerUp(/** @type {PointerEvent} */ e) {
    if (pan) {
      /** @type {any} */ const tgt = e.currentTarget;
      tgt.releasePointerCapture?.(e.pointerId);
    }
    pan = null;
  }
  function resetZoom() { zoom = null; pan = null; }

  // Y-axis ticks — round values (1/2/5 × 10^n) across the visible
  // domain, always including 0 so the breakeven line is labelled.
  // Evenly spaced raw bounds (e.g. -23,517 / 11,200) read as noise.
  const yTicks = $derived.by(() => {
    if (!payoff.length) return [];
    const { lo, hi } = yDomain;
    const range = hi - lo;
    if (!(range > 0)) return [];
    const rough = range / 5;
    const mag = Math.pow(10, Math.floor(Math.log10(rough)));
    const step = [1, 2, 5, 10].map(m => m * mag).find(s => s >= rough) ?? 10 * mag;
    const first = Math.ceil(lo / step) * step;
    const vals = [];
    for (let v = first; v <= hi + step * 1e-9; v += step) {
      vals.push(Math.abs(v) < step * 1e-9 ? 0 : v);
    }
    return vals.map(v => ({ v, y: yOf(v) }));
  });

  // Spot x-coordinate — used for the Y-label chips column and the
  // spot price label so they share a single vertical axis.
  const spotX = $derived(xOf(spot));

  // Pill visibility — the SAME conditions the SVG pills use; the stat
  // overlay's fallback rows are their exact negation (2026-12-20).
  const _expPillShown = $derived(curveAtSpot != null && curveAtSpot.expiry_value != null && spot >= sMin && spot <= sMax);
  const _dayPillShown = $derived(dayPnl != null && spot > sMin && spot < sMax);
  const _spotOutOfView = $derived(!(spot >= sMin && spot <= sMax));
  // Pre-adjustment lifetime ("Market P&L") — identical to the pill's expMarketV.
  const _expMarketV = $derived(curveAtSpot?.today_value != null ? curveAtSpot.today_value - realizedPnl : null);
  const _DAY_MARKET_TEXT = "Today's mark-to-market change on enabled basket positions (baseline-diff Day P&amp;L, live-tick-adjusted). Compare to the PositionStrip's P∆ chip — they match exactly when the basket covers every open position.";
  const _DAY_MODEL_TEXT = "Frozen-vol model Day P&amp;L move since this morning's baseline, summed over enabled legs that have a real model value (same per-row value as the Market Pulse Positions \"Model P&amp;L\" column; NavStrip's Model P&amp;L pill additionally substitutes actual Day P&amp;L for legs with no model value, this never does).";
  const _EXP_MODEL_TEXT = "Market P&amp;L adjusted to match the dashboard exactly — includes realised P&amp;L from today's closed positions plus the theoretical-vs-LTP gap on open legs. Same figure as the chart's own TODAY curve at this spot.";
  const _EXP_EXP_TEXT = "Strategy P&amp;L at expiry for the current spot — the same backend-computed curve value the expiry marker (dart) is plotted at, plus any locked-in realised P&amp;L from closed/expired legs (ADJ).";
  const _expMarketText = $derived(realizedPnl !== 0
    ? "Position lifetime P&amp;L at the current spot (open + closed legs combined), before adjustment. Model P&amp;L shows the adjusted figure that matches the dashboard exactly and the chart's own curve."
    : "Position lifetime P&amp;L at the current spot — Black-Scholes value of all open legs minus entry cost. NOT today's intraday move — use the Day P&amp;L pill for that.");
  // Pill hit targets: HTML buttons over the click-through foreground SVG.
  const _pillHitStyle = (/** @type {number} */ chipW, /** @type {number} */ chipY) =>
    `left:${(spotX / W) * 100}%;top:${((chipY + 9) / height) * 100}%;width:max(44px, ${((chipW + 8) / W) * 100}%)`;
  const _pillAria = (/** @type {string} */ k, /** @type {string} */ v) => `${k} ${v}`;
  const _expChipYv = $derived(height - PAD_B - 18 - 3);
  const _dayChipYv = $derived(_expChipYv - 27);


  // X-axis ticks — sigma marks at every 0.5σ across ±spanSigmas
  // around the spot, when spanSigmas + spanPct are supplied (the API
  // returns both for auto-derived ranges). Each k-σ point sits at
  //   spot * (1 + k * spanPct / spanSigmas)
  // since the chart's spot range is ±spanPct and that range maps
  // 1-to-1 to ±spanSigmas. Falls back to evenly-spaced spot ticks
  // when spanSigmas isn't provided (operator-overridden span_pct).
  const _xTicksRaw = $derived.by(() => {
    if (!payoff.length) return [];
    // B2 fix — anchor σ-tick VALUES to the pinned domain's reference
    // spot (captured once, at pin time), not the live-ticking `spot`
    // prop. Post-C2, `spot` ticks continuously for NSE underlyings too;
    // recomputing `spot * (1 + k*spanPct/spanSigmas)` on every tick would
    // jitter every σ-tick's price label continuously. `xOf(s)` below
    // still maps through the pinned `sMin`/`sMax`, so the tick's PIXEL
    // position stays correct even though its dollar VALUE is now stable
    // between pins.
    const refSpot = _pinnedX?.refSpot || spot;
    if (spanSigmas > 0 && spanPct > 0 && refSpot > 0) {
      const ticks = [];
      // -spanSigmas → +spanSigmas in 0.5 steps. Round to single
      // decimal so floating math doesn't push 0 to 0.0000001.
      for (let k = -spanSigmas; k <= spanSigmas + 1e-9; k += 0.5) {
        const kRounded = Math.round(k * 2) / 2;
        const s = refSpot * (1 + (kRounded * spanPct) / spanSigmas);
        if (s < sMin - 1e-6 || s > sMax + 1e-6) continue;
        ticks.push({
          s,
          x: xOf(s),
          sigma: kRounded,
          label: kRounded === 0 ? '0' :
                 (kRounded > 0 ? '+' : '−') +
                 (Math.abs(kRounded) % 1 === 0
                   ? Math.abs(kRounded).toFixed(0)
                   : Math.abs(kRounded).toFixed(1)) + 'σ',
        });
      }
      return ticks;
    }
    // Fallback — evenly spaced spot prices when sigma metadata is
    // unavailable (custom span_pct).
    const n = 5;
    return Array.from({ length: n }, (_, i) => {
      const s = sMin + (sSpan * i) / (n - 1);
      return { s, x: xOf(s), sigma: null, label: s.toFixed(0) };
    });
  });

  // Cache the last non-empty xTicks so the σ axis doesn't flicker on
  // refresh when `payoff` briefly transitions through empty (parent
  // strategy state cycles when fetchStrategyAnalytics is in flight or
  // legs reactivity briefly empties cleanLegs). Without this the σ
  // verticals + their rotated price labels blink off then back on.
  let _stickyXTicks = $state(/** @type {any[]} */ ([]));
  $effect(() => {
    if (_xTicksRaw && _xTicksRaw.length > 0) {
      _stickyXTicks = _xTicksRaw;
    }
  });
  const xTicks = $derived(
    _xTicksRaw.length > 0 ? _xTicksRaw : _stickyXTicks
  );
</script>

<div class="payoff-chart algo-chart-frame" style="--chart-h: {height}px">
  {#if (legCount ?? 0) === 0 && !payoff.length}
    <!-- No legs selected — chart has nothing to plot. Tell the
         operator instead of leaving a stale "Resolving spot…" message
         that implied an in-flight fetch when there's actually nothing
         to fetch. -->
    <div class="payoff-empty">
      Pick legs to see payoff.
    </div>
  {:else if loading && (!payoff.length || spot == null)}
    <!-- Loading state — shown while the backend is actively resolving
         a real spot price with at least one leg in flight. Suppresses
         the brief "fallback strike" flash for MCX commodities when
         the instruments cache is cold and the spot resolver falls
         back to the strike. Unchanged by Fix 1 below — this branch is
         keyed off the pre-existing `loading` prop only, which the
         caller only ever sets true during the genuine first-load window
         (never during a routine underlying switch once anything has
         loaded this session — see `spotState` for that case). -->
    <div class="payoff-empty">
      Resolving spot…
    </div>
  {:else if !payoff.length && spotState === 'error'}
    <!-- Fix 1 (2026-12-14) — a cold-start underlying (no cached curve to
         fall back to yet) whose strategy fetch has genuinely failed must
         not keep saying "Resolving spot…" forever; the backend retries
         on its own 5s cadence, this is just telling the operator why
         nothing has rendered yet. -->
    <div class="payoff-empty payoff-empty-error" data-testid="payoff-spot-state-error">
      Spot price unavailable — retrying automatically.
    </div>
  {:else if !payoff.length && spotState === 'loading'}
    <!-- Fix 1 (2026-12-14) — same cold-start window as the `loading`
         branch above, but for the case where the page's own curve-level
         `loading` flag has already gone false this session (a strategy
         loaded for SOME underlying earlier) while THIS underlying's own
         first fetch is still in flight/stale. Without this the operator
         sees the generic, inaccurate "No payoff data." below. -->
    <div class="payoff-empty" data-testid="payoff-spot-state-loading">
      Resolving spot…
    </div>
  {:else if !payoff.length}
    <div class="payoff-empty">
      No payoff data.
    </div>
  {:else}
    {#if isZoomed}
      <button type="button" class="payoff-reset"
              aria-label="Reset zoom"
              onclick={resetZoom}>reset zoom</button>
    {/if}
    <!-- RefreshButton is now rendered by the parent page in the card
         header (canonical icon placement) — never on the chart canvas.
         The legacy `onRefresh` prop remains so existing callsites stay
         compatible without re-wiring; the prop just isn't surfaced as
         a chart-overlay control any more. -->

    <!-- Top-left stat overlay — the chart's at-a-glance numerics so the
         operator doesn't have to glance at the Greeks / Risk cards just
         to read TDAY P&L or max profit. Pointer-events: none so the
         SVG hover / zoom / pan stay click-through. -->
    <!-- Stat overlay. aria-hidden was set so screen readers don't see
         the abbreviated keys; each row's label now carries an InfoHint
         popup (house style — see ChartWorkspace.svelte's Greeks strip)
         instead of a plain `title=` attribute, so the meaning of each
         label is reachable on touch devices too, not just mouse hover
         (operator: "what is meaning of σ"). -->
    <!-- SPOT is the first row of the overlay so every other value
         (TDAY / EXP / DTE / σ) is anchored to the price they're
         derived from. Sign-tinted by day direction (green above
         yesterday's close, red below, cyan when prev_close is
         unknown). Mirrors the top-of-chart SVG SPOT label and the
         dashboard's directional palette. -->
    {#snippet popRow(/** @type {string} */ k, /** @type {string} */ v, /** @type {string} */ meaning, /** @type {string} */ tid)}
      <div class="pp-row" data-testid={tid}>
        <div class="pp-head"><span class="pp-k">{k}</span><span class="pp-v">{v}</span></div>
        <div class="pp-m">{@html meaning}</div>
      </div>
    {/snippet}
    {#snippet dayPopupBody()}
      {@render popRow('Market Day P&L', dayPnl != null ? fmtSignedMoney(dayPnl) : '—', _DAY_MARKET_TEXT, 'pp-day-market')}
      {#if modelDayPnl != null && isFinite(modelDayPnl)}
        {@render popRow('Day Model P&L', fmtSignedMoney(modelDayPnl), _DAY_MODEL_TEXT, 'pp-day-model')}
      {/if}
    {/snippet}
    {#snippet expPopupBody()}
      {@render popRow('Market P&L', fmtPillPart(_expMarketV), _expMarketText, 'pp-market')}
      {@render popRow('Model P&L', fmtPillPart(curveAtSpot?.today_value), _EXP_MODEL_TEXT, 'pp-model')}
      {@render popRow('Exp P&L', fmtPillPart(curveAtSpot?.expiry_value), _EXP_EXP_TEXT, 'pp-exp')}
    {/snippet}
    <PayoffChartStats bind:_psHintOpen bind:_psHintAnchor {_psHintKeydown} {_spotFlash}
      {legCount} {spot} {spotState} {spotPct} {prevClose} {spotAnchor}
      {dayPnl} {modelDayPnl} {_spotOutOfView} {_spotInDataRange} {curveAtSpot}
      {realizedPnl} {dte} {ivProxy} {decision} {breakevens} {fmtMoney} {fmtSpot} />

    <!--
      SVG stack wrapper — both SVGs sit absolute inside a
      relatively-positioned box whose dimensions are pinned to
      --chart-h. On viewport rotation (portrait ↔ landscape) the
      wrapper resizes and BOTH SVGs reflow simultaneously, so the
      bg / fg layers stay pixel-aligned. Without the wrapper, the
      fg SVG (absolute top/left/right) could race with the bg SVG
      (relative width:100%) on iOS Safari rotation and end up with
      different effective widths — the garble the operator was
      seeing was the fg curve drifting off the bg coordinate grid.
    -->
    <div class="payoff-svg-stack {_pulse.classOf('payoff')}" class:payoff-snap={_snapTransition}>
    <!-- Top-right toggle stack (iteration 3 relocation) — mirrors
         `.payoff-stats`'s top-left placement (position:absolute;
         top:0.5rem) but anchored `right` instead of `left`, reclaiming
         the chart canvas's genuinely empty top-right corner. Holdings
         moved out of the bottom `.payoff-legend` row; Draft moved out
         of the CardHeader `right()` snippet. Stacked two rows, Holdings
         first. Both buttons reuse their existing classes verbatim
         (`.legend-toggle`/`.legend-toggle-on`, `.payoff-draft-toggle`)
         — only the render location changed, not the gating logic,
         click handler, or button styling. -->
    {#if (onToggleHoldings && includeHoldings !== null) || (onToggleDraft && includeDraft !== null)}
      <div class="payoff-toggle-stack">
        {#if onToggleHoldings && includeHoldings !== null}
          <!-- Holdings toggle — compact press-button (slice AX). Default
               OFF. Active state: cyan filled chip. Inactive: bare dim
               outline. -->
          <button type="button" class="legend-toggle"
                  class:legend-toggle-on={includeHoldings}
                  aria-pressed={includeHoldings}
                  title={includeHoldings
                    ? 'Holdings ON — equity holdings included in Legs + overlaid on payoff. Click to hide.'
                    : 'Holdings OFF — equity holdings hidden. Click to include.'}
                  onclick={() => onToggleHoldings && onToggleHoldings()}>HOLDINGS</button>
        {/if}
        {#if onToggleDraft && includeDraft !== null}
          <!-- Draft toggle — relocated out of the CardHeader (iteration
               3). Gating logic / click handler owned by the caller
               (+page.svelte), unchanged — see onToggleDraft's own prop
               comment above. -->
          <button type="button" class="payoff-draft-toggle"
                  class:is-on={includeDraft}
                  onclick={() => onToggleDraft && onToggleDraft()}
                  title={draftToggleTitle ?? (includeDraft
                    ? 'Draft legs count toward payoff/Greeks/Snapshot — click to exclude'
                    : 'Draft legs are excluded from payoff/Greeks/Snapshot — click to include')}>
            DRAFT {includeDraft ? 'ON' : 'OFF'}
          </button>
        {/if}
      </div>
    {/if}
    <!-- svelte-ignore a11y_click_events_have_key_events -->
    <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
    <!-- Payoff SVG: wheel-zoom + drag-pan + click-pin are pointer-native.
         role="application" communicates this to AT; keyboard zoom/pan is
         not practical for this chart type. -->
    <svg viewBox="0 0 {W} {height}" preserveAspectRatio="none"
         class="payoff-svg" class:payoff-panning={pan !== null}
         role="application" aria-label="Option payoff diagram — wheel to zoom, drag to pan, click to pin"
         onwheel={onWheel}
         onpointerdown={onPointerDown}
         onpointerup={onPointerUp}
         onpointermove={onPointerMove}
         onpointerleave={onPointerLeave}
         onclick={onClick}>
      <!-- B2 fix — plot-area clip so curve/fill paths never draw into
           the axis-label padding for the ~3% coverage-tolerance window
           the pinned x-domain allows between a re-pin and the next
           refetch (see _autoXDomain above). Referenced by id from BOTH
           SVGs in this stack (clip-path url() references resolve by
           document-wide id, not scoped to one <svg>), so a single <defs>
           here suffices. -->
      <defs>
        <clipPath id={_clipId}>
          <rect x={PAD_L} y={PAD_T} width={innerW} height={innerH}/>
        </clipPath>
      </defs>
      <!-- Plot-area background tint — first child so it sits behind
           profit/loss shading, grid lines, and payoff curves.
           --chart-bg-tint in app.css. -->
      <rect class="chart-bg" x={PAD_L} y={PAD_T} width={innerW} height={innerH}
            fill="var(--chart-bg-tint)" rx="0"/>
      <!-- Profit / loss shading (under the curves so the lines pop) -->
      <path d={fillProfit} fill="var(--algo-green-bg)" stroke="none" class="data-path" clip-path="url(#{_clipId})"/>
      <path d={fillLoss}   fill="var(--algo-red-bg)" stroke="none" class="data-path" clip-path="url(#{_clipId})"/>
      {#if decision}<PayoffDecisionLayer {decision} {spot} iv={ivProxy} {dte} {sMin} {sMax} {xOf} {yOf} left={PAD_L} right={W - PAD_R} top={PAD_T} bottom={height - PAD_B} avoidYs={_netCostY ? [_netCostY.y] : []} clipId={_clipId} />{/if}

      <!-- Y-axis grid lines only — left-edge tick marks and faint
           numeric labels are gone; the spot-vertical chip column is
           the sole source of P&L axis values. PAD_L tightened so
           the chart uses the recovered horizontal space. -->
      {#each yTicks as t}
        <line x1={PAD_L} x2={W - PAD_R} y1={t.y} y2={t.y}
              class={Math.abs(t.v) < 0.5 ? 'chart-grid-zero' : 'chart-grid-line'}/>
      {/each}

      <!-- X-axis grid — sigma tick lines at every 0.5σ across ±spanSigmas.
           Milestone σ levels (±1σ / ±2σ / ±2.5σ) get color-coded dotted
           verticals + a stacked two-line label (σ-tag above price). The
           color scheme is the classic risk-band gradient: ±1σ emerald
           (~68% containment, "typical move"), ±2σ amber (~95%, "wider
           than typical"), ±2.5σ rose (~98.8%, "tail event"). Non-milestone
           whole-σ ticks keep the subtle steel grid + single-line price.
           Half-σ ticks (0.5, 1.5) are reference grid only.
           The center tick (0σ = spot) draws via the spot-line block below;
           skip it here to avoid overdrawing. -->
      {#each xTicks as xt}
        {@const wholeSigma  = xt.sigma != null && xt.sigma % 1 === 0}
        {@const isCenter    = xt.sigma === 0}
        {@const absSigma    = xt.sigma != null ? Math.abs(xt.sigma) : null}
        {@const isMilestone = absSigma === 1 || absSigma === 2 || absSigma === 2.5}
        {@const mColor      = absSigma === 1   ? 'var(--c-long)'
                            : absSigma === 2   ? 'var(--c-action)'
                            : absSigma === 2.5 ? 'var(--c-short)'
                            : null}
        {#if !isCenter}
          {#if isMilestone}
            <!-- Milestone σ vertical — color-coded dotted line, kept at
                 the LEAST prominent tier per operator request ("make
                 spot most prominent, breakeven prominent, sigma least
                 prominent"). Hairline 0.75px stroke + 0.28 alpha so the
                 σ bands read as a quiet risk-zone reference rather than
                 a structural axis competing with the curves / spot /
                 breakeven lines on top. -->
            <line x1={xt.x} x2={xt.x} y1={PAD_T} y2={height - PAD_B}
                  stroke={mColor} stroke-width="0.75"
                  stroke-dasharray="2 4" stroke-opacity="0.28"/>
          {:else}
            <!-- Neutral grid: even quieter than milestone sigmas — kept
                 deliberately faint so the σ family stays the
                 least-prominent tier. -->
            <!-- A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha
                 preserved. Verified var()/color-mix() resolve correctly
                 in SVG stroke= presentation attributes (same finding as
                 ChartWorkspace.svelte's equivalent sites). -->
            <line x1={xt.x} x2={xt.x} y1={PAD_T} y2={height - PAD_B}
                  stroke={wholeSigma ? 'color-mix(in srgb, var(--algo-slate) 10%, transparent)' : 'color-mix(in srgb, var(--algo-slate) 6%, transparent)'}
                  stroke-width="0.75"
                  stroke-dasharray={wholeSigma ? '2 4' : '1 5'}/>
          {/if}
        {/if}
        {#if isMilestone}
          <!-- Stacked label: colored σ-tag (top) + price (bottom). The
               σ-tag inherits the milestone color so each band reads as a
               single visual unit. -->
          <text x={xt.x} y={height - PAD_B + 12}
                text-anchor="middle"
                fill={mColor}
                font-size="10" font-weight="700"
                style="font-family: var(--font-numeric)">
            {xt.label}
          </text>
          <text x={xt.x} y={height - PAD_B + 25}
                text-anchor="middle"
                fill={mColor}
                font-size="10" font-weight="600"
                style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
            {Math.round(xt.s).toLocaleString('en-IN')}
          </text>
        {:else if wholeSigma && !isCenter}
          <!-- Non-milestone whole-σ price label (only renders when
               spanSigmas > 2 so we'd see ±3σ etc; typical default
               spanSigmas=2.5 means every whole-σ is a milestone). -->
          <text x={xt.x} y={height - PAD_B + 14}
                text-anchor="middle"
                fill="var(--c-white)"
                font-size="11" font-weight="600"
                style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
            {Math.round(xt.s).toLocaleString('en-IN')}
          </text>
        {/if}
      {/each}

      <!-- Zero line — solid, slightly stronger than the grid -->
      <line x1={PAD_L} x2={W - PAD_R} y1={zeroY} y2={zeroY}
            stroke="rgba(255,255,255,0.25)" stroke-width="1"/>

      <!-- Net strategy cost annotation — thin dashed amber horizontal at the
           cost/credit level. Debit strategies: line sits below zero (loss zone)
           at −netCost; the breakeven at expiry is exactly where the expiry
           curve crosses this line. Credit strategies: line sits above zero
           (profit zone) at +|netCost| — the max profit if all legs expire OTM.
           Omitted when netCost is zero or out of the chart Y range. -->
      {#if _netCostY != null}
        <line x1={PAD_L} x2={W - PAD_R} y1={_netCostY.y} y2={_netCostY.y}
              stroke="var(--algo-amber)" stroke-width="0.75"
              stroke-dasharray="4 3" stroke-opacity="0.55"
              pointer-events="none"/>
        <text x={W - PAD_R - 2} y={_netCostY.y - 3}
              text-anchor="end"
              fill="var(--algo-amber)" fill-opacity="0.70"
              font-size="9" font-weight="600"
              style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums"
              pointer-events="none">
          {_netCostY.label}
        </text>
      {/if}

      <!-- Breakeven markers — full-height amber vertical line + a
           Kite-style dart at the curve intersection. The LABEL
           itself is NOT rendered here any more — see the dedicated
           foreground-svg block near the Day P&L pill below, and that
           block's own comment for why. (Historical note: an older
           version of this comment said the label sat "pinned ABOVE
           the chart top edge"; the real `pinY` formula below has
           always anchored it to the BASELINE, growing upward INTO
           the plot — the comment was stale, not the code.) -->
      {#each bePins as pin}
        {#if pin.be > sMin && pin.be < sMax}
          {@const bx = xOf(pin.be)}
          <!-- Full-height amber breakeven vertical — middle prominence
               tier. 1.5px stroke at 0.65 alpha sits above the σ band
               grid but quieter than the bright cyan spot line so the
               eye reads spot → breakevens → σ-band in descending
               order of visual weight. -->
          <line x1={bx} x2={bx} y1={PAD_T} y2={height - PAD_B}
                stroke="var(--algo-amber)" stroke-width="1.5"
                stroke-opacity="0.65"
                stroke-dasharray="6 3"/>
          <!-- Breakeven × curve intersection — Kite-style dart at
               (bx, zeroY). Tiny inner pin + a snug halo so the
               marker reads as a quiet secondary anchor under the
               brighter spot dart. -->
          <circle cx={bx} cy={zeroY} r="4"
                  fill="var(--algo-amber-12)"
                  pointer-events="none"/>
          <circle cx={bx} cy={zeroY} r="3.5"
                  fill="none" stroke="var(--algo-amber)" stroke-width="1"
                  stroke-opacity="0.55"
                  pointer-events="none"/>
          <circle cx={bx} cy={zeroY} r="2.25"
                  fill="var(--algo-amber)" stroke="var(--navy-ink)" stroke-width="0.75"
                  fill-opacity="0.85"
                  pointer-events="none"/>
        {/if}
      {/each}

      <!-- Time-slice curves (between Today and Expiry) — drawn FIRST
           so the today + expiry anchor curves render on top. Dashed,
           thinner than the anchors, with HSL-interpolated colour
           from amber → sky so the operator reads them as a temporal
           gradient. -->
      {#each intermediatePaths as ip (ip.elapsed)}
        <path d={ip.d} fill="none" stroke={ip.color}
              stroke-width="1" stroke-dasharray="2 2"
              stroke-opacity="0.65" class="data-path" clip-path="url(#{_clipId})"/>
      {/each}
      <!-- Expiry curve (dashed sky) -->
      <path d={pathExpiry} fill="none" stroke="var(--c-sky)"
            stroke-width="1.25" stroke-dasharray="4 3" stroke-opacity="0.85"
            class="data-path" clip-path="url(#{_clipId})"/>
      <!-- Today curve (solid amber, primary) -->
      <path d={pathToday}  fill="none" stroke="var(--algo-amber)" stroke-width="1.75"
            class="data-path" clip-path="url(#{_clipId})"/>

      <!-- Spot × today-curve dart — operator: "The one intersection
           point between the spot price line and today's payoff line
           should have the filled circle with outer circle." Two
           concentric circles in the today curve's amber hue so the
           marker ties to its curve. Filled inner + outer ring; halo
           dropped per "outer circle close to inner".
           2026-12-04 fix: `currentPnl` is a documented prop no caller
           has ever actually passed (grepped — zero call sites), so this
           dart never drew. It belongs exactly on the TODAY curve at the
           current spot — the same `curveAtSpot.today_value` the
           "Model P&L" stat row now reads directly — so default to that
           instead of the unwired prop; an explicit `currentPnl` still
           wins if a future caller ever passes one. -->
      {#if (currentPnl ?? curveAtSpot?.today_value) != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={yOf(currentPnl ?? curveAtSpot?.today_value)} r="6" class="payoff-dart-today"
                fill="none" stroke="var(--algo-amber)" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={yOf(currentPnl ?? curveAtSpot?.today_value)} r="3" class="payoff-dart-today"
                fill="var(--algo-amber)" fill-opacity="0.85"
                stroke="var(--navy-ink)" stroke-width="1"
                pointer-events="none"/>
      {/if}

      <!-- Spot × expiry-curve dart — same two-circle pattern in the
           expiry curve's sky-blue hue so the operator can tell at a
           glance which curve they're reading the value from
           (operator: "Similarly the spot price line and expiry curve
           intersection point"). -->
      {#if curveAtSpot != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={yOf(curveAtSpot.expiry_value)} r="6" class="payoff-dart-expiry"
                fill="none" stroke="var(--c-sky)" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={yOf(curveAtSpot.expiry_value)} r="3" class="payoff-dart-expiry"
                fill="var(--c-sky)" fill-opacity="0.85"
                stroke="var(--navy-ink)" stroke-width="1"
                pointer-events="none"/>
      {/if}

      <!-- Spot × REAL (actual-money) current Day P&L dart — violet,
           same two-circle pattern as the amber/sky darts above. Unlike
           those two (both theoretical model-curve values), this one is
           the genuine broker-reported P&L the operator's book shows
           today — `dayPnl` (baseline-diff Day P&L; see its own prop doc).
           Color matches --algo-violet in app.css: chosen to stay visually
           distinct from the amber "today" dart, the sky "expiry" dart,
           and this app's green/red long-short convention (--c-long/
           --c-short), so the operator never mistakes model P&L for the
           real figure. -->
      {#if dayPnlY != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={dayPnlY} r="6" class="payoff-dart-actual"
                fill="none" stroke="var(--algo-violet)" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={dayPnlY} r="3" class="payoff-dart-actual"
                fill="var(--algo-violet)" fill-opacity="0.85"
                stroke="var(--navy-ink)" stroke-width="1"
                pointer-events="none"/>
      {/if}

      <!-- Spot vertical line — operator: "remove decoration for spot
           price line. but still make more prominent". No dart sits
           on the line itself; instead the line gets a halo (wider
           translucent cyan underneath) + a sharp solid stroke on top
           so it reads as the most prominent structural marker on the
           chart without any pin clutter. Halo glow widens the
           apparent weight without making the inner stroke fat. -->
      {#if spot > sMin && spot < sMax}
        <!-- Halo glow — trimmed to 3 px α 0.10 per operator: "make
             the spot price line and darts less prominent". -->
        <line x1={spotX} x2={spotX} y1={PAD_T} y2={height - PAD_B}
              stroke="var(--algo-cyan)" stroke-width="3"
              stroke-opacity="0.10"
              pointer-events="none"/>
        <!-- Inner solid stroke — thinner + lower alpha so the
             spot line reads as a quieter reference. -->
        <line x1={spotX} x2={spotX} y1={PAD_T} y2={height - PAD_B}
              stroke="var(--algo-cyan)" stroke-width="1.25" stroke-opacity="0.65"
              pointer-events="none"/>
      {/if}

      <!-- Y-axis labels — left-edge, horizontal. One label per yTicks
           entry (including the zero row). No navy-rect chip or border;
           labels sit just outside the plot area on a clean background.
           text-anchor="end" anchors the right edge of each label to
           PAD_L-6 so labels hug the plot frame without overlapping it.
           Convention: TradingView / IBKR / Sensibull all use horizontal
           left-edge P&L axis labels. -->
      {#each yTicks as t}
        {#if t.y > PAD_T + 8 && t.y < height - PAD_B - 8}
          <text x={PAD_L - 6} y={t.y + 4}
                text-anchor="end"
                transform="rotate(-45 {PAD_L - 6} {t.y + 4})"
                fill="var(--c-white)"
                font-size="11" font-weight="600"
                style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
            {_axisFmt(t.v)}
          </text>
        {/if}
      {/each}

      <!-- Spot-price pill and Exp P&L pill moved to the FOREGROUND
           svg (.payoff-svg-fg, below) — 2026-11-27, same-day follow-up,
           operator: "the current underlying price shown with
           background and border in payoff chart is not clearly
           visible, may be because of background." Root cause,
           confirmed via rendered screenshots at several spot/P&L
           combinations: this bg svg (z-index 1) draws BELOW the fg
           svg (z-index 4), which repaints the today/expiry/
           intermediate-DTE curves and all three darts on top of
           EVERYTHING in this layer — including these two pills and
           their navy masks. Whenever a curve's y-value at spotX
           happened to land near a pill's fixed top/bottom band (a
           routine case, not an edge case — e.g. any position with a
           sizeable profit or loss pushes the today/expiry curve
           toward the chart's own y-extremes), the curve or the
           vertical spot-reference line painted straight across the
           pill's fill/border/digits, exactly the "not clearly
           visible... because of background" symptom reported. The
           mask rect sitting a layer below a layer that is itself
           ABOVE it cannot block anything. Fix: render both pills as
           the LAST children of the fg svg instead, so they always
           paint after every curve/dart/vertical-line in BOTH svgs —
           guaranteed on top regardless of where the current price or
           P&L value happens to fall. No fill/border/hue change was
           needed or made; see the pills' own comments in the fg svg
           below for the full styling rationale (unchanged from the
           earlier-today "distinct Payoff pill colour schemes" commit). -->

      <!-- Hover crosshair — vertical line only; SPOT/TDAY/EXP values
           are rendered in the HTML .chart-tooltip overlay below,
           matching ChartWorkspace's popup approach so both chart
           surfaces share the same canonical styling. Canonical shared
           component (ChartCrosshair.svelte) — this used to be its own
           white/solid line (rgba(255,255,255,0.20), no dash, no dot);
           now adopts the same amber/dashed look as every other chart.
           showDot is explicitly false here: this bg <svg> uses
           preserveAspectRatio="none" (a circle would render as a
           squashed ellipse, not a dot), the payoff curve is
           multi-line so no single curve-y value corresponds to the
           pointer position, and the existing payoff-stats hover
           overlay already marks SPOT/TDAY/EXP values at this x — a
           second dot here would be redundant, not additive. -->
      {#if hover}
        <ChartCrosshair
          x={hover?.x} y={null}
          bounds={{ top: PAD_T, bottom: height - PAD_B, left: PAD_L, right: W - PAD_R }}
          mode="vertical"
          showDot={false}
        />
      {/if}
    </svg>
    <!-- Foreground SVG — just the curves + the live spot dot,
         redrawn ON TOP of the .payoff-stats overlay so the curve
         reads through the panel while text labels (breakeven
         chips, σ ticks, price values) stay underneath. Same
         viewBox / dimensions as the bg SVG so coords align. No
         event handlers + pointer-events:none so hover / zoom /
         pan stay on the bg SVG; this layer is purely visual. -->
    <svg viewBox="0 0 {W} {height}" preserveAspectRatio="none"
         class="payoff-svg-fg"
         aria-hidden="true"
         pointer-events="none">
      {#each intermediatePaths as ip (ip.elapsed)}
        <path d={ip.d} fill="none" stroke={ip.color}
              stroke-width="1" stroke-dasharray="2 2"
              stroke-opacity="0.65" class="data-path" clip-path="url(#{_clipId})"/>
      {/each}
      <path d={pathExpiry} fill="none" stroke="var(--c-sky)"
            stroke-width="1.25" stroke-dasharray="4 3" stroke-opacity="0.85"
            class="data-path" clip-path="url(#{_clipId})"/>
      <path d={pathToday}  fill="none" stroke="var(--algo-amber)" stroke-width="1.75"
            class="data-path" clip-path="url(#{_clipId})"/>
      <!-- Foreground spot × today-curve dart — amber (today curve hue).
           Re-painted on the fg layer so the marker sits cleanly on
           top of the curves regardless of paint order.
           2026-12-04 fix: see the background-layer dart above for why
           this defaults to `curveAtSpot.today_value` instead of the
           never-wired `currentPnl` prop. -->
      {#if (currentPnl ?? curveAtSpot?.today_value) != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={yOf(currentPnl ?? curveAtSpot?.today_value)} r="6" class="payoff-dart-today"
                fill="none" stroke="var(--algo-amber)" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={yOf(currentPnl ?? curveAtSpot?.today_value)} r="3" class="payoff-dart-today"
                fill="var(--algo-amber)" fill-opacity="0.85"
                stroke="var(--navy-ink)" stroke-width="1"
                pointer-events="none"/>
      {/if}
      <!-- Foreground spot × expiry-curve dart — sky-blue (expiry hue). -->
      {#if curveAtSpot != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={yOf(curveAtSpot.expiry_value)} r="6" class="payoff-dart-expiry"
                fill="none" stroke="var(--c-sky)" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={yOf(curveAtSpot.expiry_value)} r="3" class="payoff-dart-expiry"
                fill="var(--c-sky)" fill-opacity="0.85"
                stroke="var(--navy-ink)" stroke-width="1"
                pointer-events="none"/>
      {/if}
      <!-- Foreground spot × actual Day P&L dart — violet (--algo-violet),
           the real broker-reported current P&L. Re-painted on the fg
           layer for the same reason as the two darts above. -->
      {#if dayPnlY != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={dayPnlY} r="6" class="payoff-dart-actual"
                fill="none" stroke="var(--algo-violet)" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={dayPnlY} r="3" class="payoff-dart-actual"
                fill="var(--algo-violet)" fill-opacity="0.85"
                stroke="var(--navy-ink)" stroke-width="1"
                pointer-events="none"/>
      {/if}

      <PayoffChartPills {spot} {sMin} {sMax} {spotX} {height} {PAD_T} {PAD_B}
        {curveAtSpot} {realizedPnl} {dayPnl} {modelDayPnl} {bePins} {xOf}
        {fmtExpPnlPillLabel} {fmtDayPnlPillLabel} />
    </svg>
    <!-- Pill click targets (2026-12-20). The foreground SVG is
         pointer-events:none, so each pill gets a transparent HTML button
         centred on it (percent coords track the stretched viewBox). The
         ::after extends the hit area outward to 44px tall without the two
         buttons overlapping (Day extends up, Exp extends down). The pill
         visuals are untouched; the popup is the shared InfoHint panel. -->
    {#if _expPillShown && curveAtSpot}
      {@const _eLabel = fmtExpPnlPillLabel(curveAtSpot.expiry_value, _expMarketV, curveAtSpot.today_value)}
      <button type="button" class="payoff-pill-hit payoff-pill-hit--exp" data-testid="payoff-exp-pill-hit"
              bind:this={_psHintAnchor.expPill}
              aria-expanded={_psHintOpen.expPill}
              aria-label={_pillAria('Market / Model / Exp P\u0026L', _eLabel)}
              style={_pillHitStyle(_eLabel.length * 8 + 14, _expChipYv)}
              onpointerdown={(e) => e.stopPropagation()}
              onclick={(e) => { e.stopPropagation(); _psHintOpen.expPill = !_psHintOpen.expPill; }}
              onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.expPill = !_psHintOpen.expPill)}></button>
      <InfoHint popup hideButton id="ps-hint-exp-pill" anchor={_psHintAnchor.expPill} bind:open={_psHintOpen.expPill}
        panel title="Market / Model / Exp P&amp;L">
        {@render expPopupBody()}
      </InfoHint>
    {/if}
    {#if _dayPillShown && dayPnl != null}
      {@const _dLabel = fmtDayPnlPillLabel(dayPnl, modelDayPnl)}
      <button type="button" class="payoff-pill-hit payoff-pill-hit--day" data-testid="payoff-day-pill-hit"
              bind:this={_psHintAnchor.dayPill}
              aria-expanded={_psHintOpen.dayPill}
              aria-label={_pillAria('Day P\u0026L', _dLabel)}
              style={_pillHitStyle(_dLabel.length * 8 + 14, _dayChipYv)}
              onpointerdown={(e) => e.stopPropagation()}
              onclick={(e) => { e.stopPropagation(); _psHintOpen.dayPill = !_psHintOpen.dayPill; }}
              onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.dayPill = !_psHintOpen.dayPill)}></button>
      <InfoHint popup hideButton id="ps-hint-day-pill" anchor={_psHintAnchor.dayPill} bind:open={_psHintOpen.dayPill}
        panel title="Day P&amp;L">
        {@render dayPopupBody()}
      </InfoHint>
    {/if}
    <!-- HTML hover tooltip overlay — SPOT / TDAY / EXP values at hover
         spot. Positioned absolutely inside .payoff-svg-stack (position:
         relative) using percentage coordinates derived from the viewBox
         dimensions so the box tracks the crosshair across viewport widths.
         Click-anywhere-to-close preserved: pointer-events:auto on the div
         itself; stopPropagation on pointerdown so the SVG pan handler
         never fires when tapping the popup. -->
    {#if hover}
      {@const _tx = Math.min(W - 165 - PAD_R, Math.max(PAD_L, (hover?.x ?? 0) + 10))}
      {@const _ty = Math.max(PAD_T, (hover?.y ?? 0) - 58)}
      <div class="chart-tooltip chart-tooltip-pinned payoff-hover-tooltip"
           style="left: {(_tx / W) * 100}%; top: {(_ty / height) * 100}%;"
           role="button" tabindex="0"
           aria-label="Close tooltip — press anywhere"
           onclick={(e) => { e.stopPropagation(); _dismissHover(); }}
           onpointerdown={(e) => { e.stopPropagation(); _dismissHover(); }}
           onkeydown={(e) => {
             if (e.key === 'Enter' || e.key === ' ' || e.key === 'Escape') {
               e.preventDefault();
               _dismissHover();
             }
           }}>
        <div class="chart-tooltip-row">
          <span class="chart-tooltip-label">Spot</span>
          <span class="chart-tooltip-value payoff-tt-spot">{fmtSpot(hover?.spot)}</span>
        </div>
        {#if hover?.today != null}
        <div class="chart-tooltip-row">
          <span class="chart-tooltip-label">P&amp;L</span>
          <span class="chart-tooltip-value" class:up={(hover?.today ?? 0) >= 0} class:down={(hover?.today ?? 0) < 0}>
            {fmtMoney(hover?.today)}
          </span>
        </div>
        {/if}
        <div class="chart-tooltip-row">
          <span class="chart-tooltip-label">Exp P&amp;L</span>
          <span class="chart-tooltip-value" class:up={(hover?.expiry ?? 0) >= 0} class:down={(hover?.expiry ?? 0) < 0}>
            {fmtMoney(hover?.expiry)}
          </span>
        </div>
      </div>
    {/if}
    </div>
    <!-- What-if days-to-expiry slider — sits below the chart canvas,
         above the legend row (operator-confirmed placement). Hidden
         entirely unless the caller wires onAsOfDaysChange AND the
         strategy has at least one whole day of real DTE left. -->
    {#if _showDteSlider}
      <PayoffChartDteSlider {refreshing} {_dteIsWhatIf} {_dteSliderValue} {_dteMax}
        {_resetDte} {_onDteSliderInput} />
    {/if}
    <PayoffChartLegend {dayPnl} {intermediatePaths} {decision} />
  {/if}
</div>

<style>
  .payoff-chart {
    /* REVERTED (2026-09-30, same day, explicit operator request) — was
       briefly switched to --chain-depth-bg to match Chain/Depth/price
       chart; back to the plain canonical card surface every other
       generic card uses. background/border/border-radius/box-sizing now
       live in the shared `.algo-chart-frame` class (app.css, 2026-10
       CardHeader sweep round 3, Part C) — this component just adds its
       own padding/width/position on top. */
    padding: 6px 8px 8px;
    width: 100%;
    position: relative;
  }
  /* Stack container for the two SVG layers. Both SVGs use
     position:absolute; inset:0 so they ALWAYS occupy the same
     box regardless of reflow timing — critical for iOS Safari
     orientation changes, where the prior top/left/right pinning
     of the fg SVG could race against the bg SVG's width:100%
     and end up with mismatched effective widths after rotation.
     Pinned height via --chart-h makes the wrapper deterministic
     so the viewBox maps the same way every frame. */
  .payoff-svg-stack {
    position: relative;
    width: 100%;
    height: var(--chart-h, 280px);
  }
  /* Fullscreen card → chart fills the viewport. The parent card has
     `.fs-card-on` (position: fixed; inset: 2rem); take everything
     minus the card header (~5rem) + a comfortable bottom pad for
     stats + legend. */
  :global(.fs-card-on) .payoff-svg-stack {
    height: calc(100vh - 12rem) !important;
    min-height: 360px;
  }
  @media (max-width: 600px) {
    :global(.fs-card-on) .payoff-svg-stack {
      height: calc(100vh - 9rem) !important;
    }
  }
  .payoff-svg {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    display: block;
    cursor: crosshair;
    touch-action: pan-y;
    /* Background layer — text labels, axis ticks, breakeven chips,
       grid. Sits BELOW the .payoff-stats overlay so the overlay
       covers any text underneath when they collide. */
    z-index: 1;
  }
  .payoff-svg.payoff-panning { cursor: grabbing; }
  /* Smooth-redraw polish (operator: "make payoff transition smooth" —
     the chart "looks good", this is purely cosmetic, no values/math
     touched). Transitions `d` on the curve/fill/intermediate-DTE paths
     (all `.data-path`) and `cy` on the today/expiry/actual dart circles,
     so a routine ~5s poll or a live spot tick glides the curve and its
     darts into place instead of an abrupt snap.
     Gated behind `@supports (d: path("M0 0"))` — confirmed empirically
     (`CSS.supports('d', 'path("M0 0")')`) that Chromium/Firefox support
     animating the SVG `d` property but WebKit/Safari does NOT. Both the
     curve's `d` transition and the darts' `cy` transition are gated by
     the SAME feature query so they can only ever run together: a dart
     riding a curve that's morphing smoothly while the curve itself snaps
     (or vice versa) would visibly detach from it for the transition's
     duration. On Safari this entire block is inert — the chart repaints
     exactly as it did before this change, with no behaviour change and
     no regression, just no added smoothing (see this commit's own
     handback notes for the cross-browser follow-up option).
     `cx` is deliberately NOT transitioned on any dart — it tracks
     `spotX`, the same horizontal position the spot vertical reference
     line (an SVG `<line>`, whose `x1`/`x2` are not CSS-animatable in any
     browser — also confirmed empirically) always snaps to. Transitioning
     `cx` alone would make a dart visibly drift sideways off that line on
     every tick.
     `.payoff-snap` (applied to `.payoff-svg-stack`, see the script's
     `_snapTransition` effect) forces `transition: none` back on for a
     short window whenever the plotted DOMAIN itself moves — wheel-zoom,
     drag-pan, the B2 x/y-domain rescale hysteresis, or a genuine
     leg-signature switch. Every other geometry sharing that domain
     (grid lines, σ ticks, the zero line, breakeven verticals) is drawn
     with `<line>`/`<text>` and always snaps regardless of cause, so a
     domain move must snap the curve/darts too or they'd visibly slide
     out of alignment with their own axes. A routine value-only update
     (the common case — see `_autoXDomain`/`yDomain`'s own pinning/
     hysteresis comments) never touches the domain, so it keeps the
     smooth transition. */
  @supports (d: path("M0 0")) {
    .data-path,
    .payoff-dart-today,
    .payoff-dart-expiry,
    .payoff-dart-actual {
      transition: d 0.3s ease, cy 0.3s ease;
    }
    .payoff-snap .data-path,
    .payoff-snap .payoff-dart-today,
    .payoff-snap .payoff-dart-expiry,
    .payoff-snap .payoff-dart-actual {
      transition: none;
    }
  }
  /* Foreground layer — curves only, redrawn on top of the
     overlay so the chart line stays readable across the stats
     panel. Same absolute box as the bg SVG via inset:0. */
  .payoff-svg-fg {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    display: block;
    pointer-events: none;
    z-index: 4;
  }
  .payoff-reset {
    position: absolute;
    /* Iteration 3 — the top-right corner now also hosts the Holdings/
       Draft toggle stack (`.payoff-toggle-stack`, top:0.5rem; right:
       0.6rem; up to two rows). Dropped below it (clearing the stack's
       worst-case two-row height) and right-aligned to the SAME 0.6rem
       edge, reading as a third row in that column rather than racing
       the old 2.3rem reservation (which was sized for a RefreshButton
       icon that, per the comment a few lines up this file's render
       site, is no longer rendered on the chart canvas at all).
       3.4rem was a pre-deploy estimate that proved too tight — a real
       Playwright bounding-box measurement against the live two-row
       stack (derivatives_payoff_toggle_relocation.spec.js's own
       worst-case overlap test) found a genuine few-px overlap, not a
       test artifact. Bumped to 4.2rem with real margin. */
    top: 4.2rem;
    right: 0.6rem;
    font-family: monospace;
    font-size: var(--fs-md);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 1px 6px;
    border-radius: 2px;
    border: 1px solid var(--algo-amber-45);
    background: var(--algo-amber-10);
    color: var(--c-action);
    cursor: pointer;
    /* SVG has z-index: 2 — reset must sit above it too. */
    z-index: 5;
  }
  .payoff-reset:hover {
    background: var(--algo-amber-20);
    border-color: var(--algo-amber-65);
  }

  @keyframes pulse-opacity {
    0%, 100% { opacity: 0.7; }
    50%       { opacity: 1.0; }
  }
  .payoff-empty {
    height: var(--chart-h, 280px);
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--algo-slate);
    font-size: var(--fs-sm);
    font-family: monospace;
    animation: pulse-opacity 1.5s ease-in-out infinite;
  }
  /* Fix 1 (2026-12-14) — a confirmed fetch failure is a stable fact, not
     an in-progress state; the pulsing opacity animation above reads as
     "still loading" and is misleading here. Flat, dimly red-tinted text
     instead, matching this file's own `--c-short` negative-value colour. */
  .payoff-empty-error {
    animation: none;
    color: var(--c-short);
  }
  /* Holdings toggle — right-anchored slider-style switch. Track is a
     12-wide pill; thumb is a 7-tall circle that slides between left
     (OFF) and right (ON). Sky-cyan palette matches the legend's
     existing accent. `margin-left: auto` pushes it to the far right
     so it never crowds the legend keys. */
  .legend-toggle {
    margin-left: auto;
    padding: 0.1rem 0.35rem;
    border-radius: 3px;
    background: transparent;
    border: 1px solid rgba(126, 151, 184, 0.35);
    color: var(--algo-muted);
    font-family: var(--font-numeric);
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.06em;
    cursor: pointer;
    user-select: none;
    transition: background 0.12s, border-color 0.12s, color 0.12s;
  }
  .legend-toggle:hover {
    color: #cfe3f8;
    border-color: rgba(126, 151, 184, 0.6);
  }
  /* 2026-12-19 (operator): selected vs deselected must be unmistakable.
     OFF = dashed, dim outline + hollow dot; ON = SOLID sky fill, dark text +
     filled dot. The dot is a pseudo-element, so the button gains only ~10px. */
  .legend-toggle::before {
    content: '';
    display: inline-block;
    width: 6px;
    height: 6px;
    margin-right: 0.3rem;
    border-radius: var(--radius-dot, 50%);
    border: 1px solid currentColor;
    background: transparent;
    vertical-align: 0.05em;
  }
  .legend-toggle:not(.legend-toggle-on) {
    border-style: dashed;
    opacity: 0.75;
  }
  .legend-toggle-on {
    background: var(--c-sky);
    border-color: var(--c-sky);
    color: var(--algo-bg-elev2);
  }
  .legend-toggle-on::before { background: currentColor; }
  .legend-toggle-on:hover {
    background: var(--algo-sky-bg-strong);
    color: var(--c-sky);
  }
  /* Top-right toggle stack (iteration 3 relocation) — mirrors
     `.payoff-stats`'s top-left placement (position:absolute; top:
     0.5rem) but anchored `right` instead of `left`, in the chart
     canvas's own empty top-right corner. Holdings (`.legend-toggle`,
     moved out of `.payoff-legend` below) and Draft (`.payoff-draft-
     toggle`, moved out of +page.svelte's CardHeader) stack here,
     Holdings first. z-index matches `.payoff-stats` — between the bg
     SVG (z=1) and fg SVG (z=4) — so it reads consistently with the
     existing top-left overlay. */
  .payoff-toggle-stack {
    position: absolute;
    top: 0.5rem;
    right: 0.6rem;
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: 0.3rem;
    z-index: 3;
  }
  /* Payoff draft-inclusion toggle (2026-10 round 2; relocated here from
     +page.svelte iteration 3) — scoped per-underlying replacement for
     the deleted global showDraftInPayoff toggle. Visible only when the
     current underlying has a draft leg (gating logic lives in the
     caller, +page.svelte — see the includeDraft/onToggleDraft prop
     comments above). Amber action-palette "on" state (matches the
     app's action/amber convention for a live toggle), neutral/muted
     when off. Styling is byte-identical to the pre-relocation rule in
     +page.svelte — only the render location (and therefore which
     component's scoped CSS owns the rule) changed. */
  .payoff-draft-toggle {
    padding: 0.1rem 0.35rem;
    border: 1px solid var(--algo-amber-border, var(--algo-amber-45));
    border-radius: var(--btn-radius);
    cursor: pointer;
    font-family: var(--font-numeric);
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.06em;
    flex-shrink: 0;
    white-space: nowrap;
    background: transparent;
    color: var(--algo-muted);
  }
  .payoff-draft-toggle.is-on {
    color: var(--c-action);
    background: var(--algo-amber-bg);
  }
  .payoff-draft-toggle:hover { background: var(--algo-amber-bg); }
  .legend-legs {
    display: inline-flex;
    align-items: baseline;
    flex-wrap: wrap;
    gap: 0.5rem;
    font-size: var(--fs-sm);
  }
  .legend-sep {
    display: inline-block;
    width: 1px;
    height: 0.8em;
    /* A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha preserved. */
    background: color-mix(in srgb, var(--algo-slate) 20%, transparent);
    align-self: center;
  }

  /* Pill click targets (see markup comment). */
  .payoff-pill-hit {
    position: absolute;
    z-index: var(--z-raised, 20);
    height: 26px;
    transform: translate(-50%, -50%);
    background: transparent;
    border: 0;
    padding: 0;
    cursor: pointer;
  }
  .payoff-pill-hit::after {
    content: '';
    position: absolute;
    left: 0; right: 0;
  }
  .payoff-pill-hit--day::after { top: -18px; bottom: 0; }
  .payoff-pill-hit--exp::after { top: 0; bottom: -18px; }
  .payoff-pill-hit:focus-visible { outline: 1px solid var(--c-action); outline-offset: 1px; }
  :global(.pp-row) { padding: 0.25rem 0; }
  :global(.pp-row + .pp-row) { border-top: 1px solid var(--algo-card-border); }
  :global(.pp-head) { display: flex; justify-content: space-between; gap: 1rem; font-weight: 700; }
  :global(.pp-v) { font-variant-numeric: tabular-nums; font-family: var(--font-numeric); }
  :global(.pp-m) { font-size: var(--fs-sm); opacity: 0.8; margin-top: 0.1rem; }
  .payoff-multi-expiry-note {
    margin: 0.25rem 0 0;
    font-size: var(--fs-sm);
    font-family: var(--font-numeric);
    font-style: italic;
    /* Contrast raised 0.55 → 0.85 alpha — earlier rendered ~2.5:1
       against the navy chart bg, below the 4.5:1 target for body
       text. Operator's only multi-expiry context cue.
       A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha preserved. */
    color: color-mix(in srgb, var(--algo-slate) 85%, transparent);
  }

  /* Spot-anchor chip — slate-blue palette for normal state;
     flips to amber when the contract expires within 3 days. */
  .payoff-anchor-chip {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    margin: 0.25rem 0 0;
    padding: 1px 6px;
    font-size: var(--fs-xs);
    font-family: var(--font-numeric);
    color: var(--algo-muted);
    background: var(--algo-muted-bg-soft);
    border: 1px solid var(--algo-muted-bg-strong);
    border-radius: 3px;
    cursor: default;
  }
  /* In-line variant — sits next to the "Spot" legend label rather
     than below the legend row. Tighter padding + zero top margin so
     the chip reads as a trailing tag on the Spot item, not a
     standalone block. */
  .payoff-anchor-chip--inline {
    margin: 0 0 0 0.35rem;
    padding: 0 5px;
    font-size: var(--fs-xs);
    line-height: 1.4;
  }
  /* Amber roll-warning state */
  .payoff-anchor-chip--amber {
    color: var(--c-action);
    background: var(--algo-amber-bg);
    border-color: rgba(251, 191, 36, 0.42);
  }
  /* ── Payoff chart hover tooltip local overrides ───────────────────────
     Canonical shell + colors come from app.css (.chart-tooltip family).
     Local additions: z-index above the fg SVG layer (z:4), pointer
     cursor, and min-width to accommodate the wide SPOT/TDAY/EXP labels.
     The .payoff-tt-spot sky-cyan color overrides the default slate value
     so SPOT reads as a reference/info value, matching the stat overlay. */
  .payoff-hover-tooltip {
    cursor: pointer;
    z-index: 6;
    min-width: 10rem;
    max-width: 14rem;
  }
  .payoff-tt-spot {
    color: var(--c-sky);
  }
  @media (prefers-reduced-motion: reduce) {
    .data-path,
    .payoff-dart-today,
    .payoff-dart-expiry,
    .payoff-dart-actual {
      transition: none;
    }
  }
</style>
