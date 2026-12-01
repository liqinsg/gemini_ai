# Weekly-structure SL / TP: revised definition (replaces §4, §5.2, §6)

> Status: DESIGN PROPOSAL, for owner decision. No code changes.
> Replaces: §4 (algorithm), §4.1, §4.2, §4.3, §5.2 (parameters), §6 (sizing) of the 2026-12-01 draft.
> All numeric defaults marked **[calibrate]** are placeholders. Replay (see W_STRUCTURE_REPLAY_SPEC.md) sets them, not intuition.

---

## 0. Decisions this section makes

| # | Topic | Proposed resolution |
|---|-------|---------------------|
| D1 | SL anchor | Last confirmed weekly higher low (BUY) / lower high (SELL) on closed bars, with trend-context check. Skip if ambiguous. |
| D2 | Far structure | Keep: no distance cap, size down. Add: skip if units fall below minimum. Never round up. |
| D3 | Switch | Keep `SL_MODE` ("atr" / "weekly_structure") **during the sandbox period** so regression can be byte-identical. Remove the switch only when the branch is promoted. |
| D4 | TP | Partial at next structure or fixed R, runner trails structure. No fixed full-size TP. Shared 6R tail block is modified. |
| D5 | Invalidation exit | Optional weekly-close soft exit. Hard broker stop is the primary and the only one used for sizing. |
| ATR | Timeframe | One timeframe only: **W-ATR(14) on closed weekly bars**. D-ATR is no longer used in SL/TP. `ENABLE_ATR_MIN_FILTER` (dead-market filter) is unchanged. |

---

## 1. Definitions

- **Closed bar**: a weekly bar whose period has ended. The in-progress week is never used for pivots, ATR or trailing.
- **Confirmed pivot**: a swing low/high with `W_SWING_WINDOW` closed bars on each side. With window=2 a pivot is confirmed two closed weeks after it forms.
- **Fallback level**: any level returned by `get_support_resistance()` when no eligible fractal exists (lowest/highest candle in the lookback). **A fallback is not a pivot.** The helper (or a wrapper) must return an `is_pivot` flag. Fallbacks are never used as SL anchor, TP1 or trail.
- **Live entry**: actual ask (BUY) / bid (SELL) at order time, not the last candle close.

## 2. Anchor selection (D1)

BUY:
1. Take the confirmed weekly swing lows `L1` (most recent) and `L2` (the one before).
2. Require `L1 > L2` (higher low) as the trend-context check. Otherwise skip: `SKIP_STRUCTURE_AMBIGUOUS`.
3. `anchor = L1`. Require `anchor < live_entry`, else `SKIP_ANCHOR_WRONG_SIDE`.

SELL is the mirror (lower high, `anchor > live_entry`).

Notes:
- Using the latest higher low, not the nearest fractal below price, avoids anchoring on minor pullback lows.
- If replay shows the HL/LH sequence rule skips too many valid trades, relax it to "last confirmed pivot is on the correct side" and re-measure. This is a replay question, not a design principle.

## 3. Stop-loss (hard stop)

```
A       = ATR(14) on closed weekly bars                 # single timeframe
spread  = current spread (price units)
buffer  = spread + BUF_ATR_FRAC * A                     # BUF_ATR_FRAC [calibrate, start 0.10]
struct  = |live_entry - anchor| + buffer
floor   = FLOOR_ATR_MULT * A                            # [calibrate, start 0.5]

if struct < floor:  skip  (SKIP_TOO_CLOSE_TO_STRUCTURE)  # floor never overrides structure
SL = live_entry -/+ struct
sl_reference = "W SwingLow/High (HL/LH) + buf"
```

Why skip instead of widening: a widened stop is no longer "beyond structure", so the design's own semantics break. If the trade is too close to the pivot for the structure stop to clear noise, the setup has poor risk geometry. Skip it, and log the count.

No upper cap (D2). Distance is handled by sizing in §5 and the R-based TP rules in §4.

## 4. Take-profit and exit (D4, D5)

Two legs. `risk = |live_entry - SL|`.

**Leg 1: partial (`TP1_FRAC` of units, [calibrate, start 0.5])**
- Next structure: nearest **confirmed** weekly pivot ahead of live entry (high for BUY, low for SELL), pulled in by `FRONT_RUN_PIPS`.
- If a valid next pivot exists: `TP1 = min(next_structure_adjusted, live_entry +/- TP1_MAX_R * risk)`. `TP1_MAX_R` [calibrate, start 3.0].
- If **no valid pivot ahead** (breakout, or only a fallback exists): `TP1 = live_entry +/- TP1_R * risk`, `TP1_R` [calibrate, start 2.0]. This is the case the draft would have skipped. Do not skip trend breakouts on missing overhead.

**Leg 2: runner**
- No fixed TP.
- Trailing stop to the latest confirmed weekly higher low (BUY) / lower high (SELL) minus the same `buffer`, updated only on closed weekly bars, and only in the favorable direction.
- After TP1 fills, move the runner stop to at least breakeven + costs if the trail is not yet above it. [calibrate: or leave at structure, replay decides.]

**R:R gate (always enforced in weekly mode, not behind `ENABLE_MIN_RR_GATE`)**
- Applies only when a valid overhead pivot exists: `(next_structure_adjusted - live_entry) / risk >= MIN_RR`, else `SKIP_RR_BELOW_MIN`.
- `MIN_RR` [calibrate, start 1.5]: long holds pay swap and spread, so 1.0 is too low.
- State which config key governs it. The weekly-mode gate has its own key (`W_MIN_RR`) so it cannot be silently disabled by the legacy toggle.

**Soft exit (D5, optional, separate follow-up)**
- Weekly close beyond anchor (below for BUY, above for SELL) closes the position at market.
- Hard stop remains in place; the soft exit can only exit earlier on a closed-bar breach, never later.
- Not required for this change. If deferred, the trailing stop already expresses "structure no longer holds".

**Shared tail-target block**
- The existing fixed-6R tail-target block (after the SL/TP branch) overwrites TP. In weekly mode it must be bypassed or replaced by the two-leg logic above.
- Stale or missing forward levels: if the next pivot was computed before a gap or fast move and is now behind or at live entry, treat as "no valid pivot ahead" and use the R-based TP1.
- The draft's `max(next_structure, TAIL_R * risk)` is dropped: for a long it can push the target past resistance, contradicting its own rule.

## 5. Position sizing (risk cap, prerequisite)

Account-currency definition, not pips:

```
risk_per_unit_acct = |live_entry - SL| * conv(quote_ccy -> account_ccy)   # per 1 unit
units_cap          = floor(RISK_BUDGET_ACCT / risk_per_unit_acct)
units              = min(units_regime_probzone, units_cap)
if units < MIN_UNITS:  skip (SKIP_BELOW_MIN_SIZE)        # never round up to MIN_UNITS
```

- `RISK_BUDGET_ACCT`: single-trade risk in account currency, derived from account equity x risk %. Defined by the owner. [no default proposed]
- `conv`: pair-specific quote→account conversion using a live or last-close rate. For pairs whose quote currency is the account currency it is 1.
- Prefer the existing risk-budget planner if it already does this conversion. Verify before building a second one. The runner's `existing_risk_amount=0.0` is not a single-trade cap and must not be treated as one.
- Composition order: regime units → prob-zone reduction → single-trade cap (min of the two) → portfolio risk layer.
- Gap headroom: weekends and rollovers mean the realized loss at the stop can exceed budget. Set `RISK_BUDGET_ACCT` below the true tolerance, and track realized-vs-planned loss in replay.

## 6. Removed / changed

- STRONG_MOMENTUM anti-whipsaw patch (L884-L898): **removed** with the ATR-multiplier branch. The weekly floor and buffer define the replacement behavior.
- D-ATR in SL/TP: **removed**. W-ATR is used only for buffer and floor.
- `get_atr_with_volatility_context`: must accept a timeframe argument (currently hard-coded "D") and must use closed bars only.
- `get_support_resistance`: must expose `is_pivot` and use closed bars only.

## 7. Skip reasons (log all, count in replay and shadow)

`SKIP_STRUCTURE_AMBIGUOUS`, `SKIP_ANCHOR_WRONG_SIDE`, `SKIP_FALLBACK_LEVEL`, `SKIP_TOO_CLOSE_TO_STRUCTURE`, `SKIP_RR_BELOW_MIN`, `SKIP_BELOW_MIN_SIZE`.

## 8. Parameters

| Param | Meaning | Start value |
|-------|---------|-------------|
| `W_SWING_WINDOW` | Fractal window | 2 |
| `W_LOOKBACK` | Weekly bars fetched | 52 |
| `ATR_TF` / `ATR_PERIOD` | ATR timeframe / period | W / 14 |
| `BUF_ATR_FRAC` | ATR share of buffer | 0.10 [calibrate] |
| `FLOOR_ATR_MULT` | Min stop distance in W-ATR | 0.5 [calibrate] |
| `TP1_FRAC` | Partial fraction | 0.5 [calibrate] |
| `TP1_R` | R-based TP1 when no structure ahead | 2.0 [calibrate] |
| `TP1_MAX_R` | Cap on structural TP1 | 3.0 [calibrate] |
| `W_MIN_RR` | Min R:R when structure exists | 1.5 [calibrate] |
| `FRONT_RUN_PIPS` | Inset from target | existing value |
| `MIN_SL_BUFFER_PIPS` | Spread-inclusive minimum buffer | set from typical spread per pair |
| `RISK_BUDGET_ACCT` | Single-trade risk, account ccy | owner to define |
| `MIN_UNITS` | Broker minimum tradable | broker constant |

## 9. Open items for owner

1. Confirm W-ATR as the single ATR timeframe (or choose D-ATR and re-derive floor/buffer defaults).
2. Confirm "floor skips, never overrides".
3. Confirm two-leg exit (partial + structural trail) in place of a fixed full-size TP.
4. Define `RISK_BUDGET_ACCT`.
5. Confirm branch name (`feature/mc-algo-realign` vs workspace `v2c`).
