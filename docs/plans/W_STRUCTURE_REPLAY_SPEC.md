# Replay spec: ATR-SL/TP vs weekly-structure SL/TP

> Purpose: decide parameters and whether the weekly-structure definition is worth shipping, using historical signals. Runs offline. Touches no live system.
> Pairs with: W_STRUCTURE_SLTP_REVISED_SECTION.md

---

## 1. Questions the replay must answer

1. What fraction of current signals survive the new gates, and which skip reason removes the most?
2. Do winning trades routinely draw down past the structural stop? If yes, the anchor definition is wrong.
3. Expectancy (R and account currency), hit rate and max drawdown: ATR mode vs weekly mode, same signals.
4. How often does weekly mode get stopped and then see price reach where the trade was going? (Whipsaw rate.)
5. Does the single-trade risk cap push too many trades below minimum size?
6. How correlated is aggregate currency exposure under wide stops with small sizes?

## 2. Inputs

- **Signals**: historical entry signals (pair, direction, timestamp, regime units, prob-zone factor) from the MC producer outputs / runner logs. Same signal set feeds both modes.
- **Candles**: OANDA W, D and an execution timeframe (M15 or H1) with bid/ask if available, otherwise mid plus a per-pair spread table.
- **Costs**: spread per pair (time-of-day aware if possible), swap per pair/direction, account currency, FX rates for quote→account conversion.
- **Config**: parameter grid (section 5), `RISK_BUDGET_ACCT`, `MIN_UNITS`.

## 3. No-lookahead rules (most common source of bad replays)

- At signal time `t`, weekly pivots, ATR and `L1/L2` use **only weekly bars closed before `t`**. The in-progress week is excluded.
- A window=2 pivot is usable only two closed weeks after it forms. Do not use a pivot earlier than its confirmation time.
- Entry price = ask (BUY) / bid (SELL) at the first execution-timeframe bar at or after `t`, not the signal candle close.
- Trailing stop updates only on weekly close times.
- Weekend/gap handling: a stop or TP inside a gap fills at the next available open, not at the level.

## 4. Simulation

For every signal, run two simulations from the same entry:

**A. Current mode (baseline)**
- D-ATR(14) × regime multiplier (incl. STRONG_MOMENTUM floor) for SL, 6R TP, current sizing.

**B. Weekly mode (candidate)**
- Anchor, buffer, floor, skips as in the design section.
- Two-leg exit: TP1 (structure or R-based), runner trailing on weekly HL/LH.
- Sizing: account-currency single-trade cap, floor down, skip below `MIN_UNITS`.

Fill model (both modes):
- Stop and TP evaluated on execution-timeframe highs/lows (wick-triggered). If both are touched in one bar, assume the stop first unless the bar's intrabar order is known.
- Spread applied at entry and at stop/exit; swap accrued per day held (include Wednesday triple where applicable).
- Max holding time cap (for example 26 weeks) to close stale runners at market. Report separately.

Record per trade: mode, skip reason (if any), entry, SL, TP1, risk in price and in account currency, units, exit time/price/reason, R multiple, P&L, MAE and MFE (in R and in "multiples of structural distance"), bars held, swap paid.

## 5. Parameter grid

Run as a coarse grid, not a fine search. Few parameters, wide steps.

| Param | Values |
|-------|--------|
| ATR timeframe | W(14), D(14) (confirm the single-timeframe decision) |
| `BUF_ATR_FRAC` | 0, 0.10, 0.25 |
| `FLOOR_ATR_MULT` | 0.25, 0.5, 1.0 |
| `TP1_FRAC` | 0.33, 0.5, 0.75 |
| `TP1_R` | 1.5, 2.0, 3.0 |
| `W_MIN_RR` | 1.0, 1.5, 2.0 |
| Anchor rule | strict HL/LH sequence vs "last confirmed pivot on correct side" |

## 6. Outputs

1. **Retention table**: signals total, retained, by skip reason, by pair, by year.
2. **Performance table** (ATR vs weekly, retained signals only and also all signals counting skips as zero): trades, win rate, avg R, expectancy R, expectancy account ccy, profit factor, max drawdown, longest drawdown, avg holding time, swap total.
3. **Winner MAE analysis**: distribution of winners' MAE as a fraction of structural distance. Report the share of winners whose MAE would have breached the weekly SL (those would be stopped out in weekly mode in a counterfactual where only the stop differs).
4. **Whipsaw rate**: stopped out, then within N weeks price reached TP1 level or the original ATR-mode TP. Both modes.
5. **Sizing diagnostics**: units distribution, % at cap, % skipped below `MIN_UNITS`, realized loss vs planned loss at stop (gap slippage).
6. **Exposure**: peak concurrent open risk in account currency; net exposure by currency (e.g. net long USD) over time; compare modes.
7. **Parameter sensitivity**: heat maps of expectancy and retention across the grid. Flat regions are good; a single sharp peak is overfit.

## 7. Overfitting controls

- Split by time: calibrate on the earlier period, report final numbers on the later hold-out. Do not tune on the hold-out.
- Prefer parameters in flat regions of the grid.
- Report results by pair group and by regime, not just overall. A pass that depends on one pair is not a pass.
- Count the grid cells tried and state it with the result.

## 8. Decision rules (set thresholds before running)

Proposed, owner to adjust:

- Retention of signals >= [X]% of baseline, or skipped signals must have lower average R than retained ones (show it).
- Weekly mode expectancy (R) >= baseline on hold-out, with max drawdown not worse than [Y]% above baseline.
- Winners whose MAE breaches the structural SL: below [Z]%.
- Skip rate from `SKIP_BELOW_MIN_SIZE` below [W]%.
- If anchor-sequence skips dominate, test the relaxed anchor rule before concluding.

Fail → revisit anchor definition (D1) before touching other parameters.

## 9. Tests for the replay code

- Pivot confirmation timing: pivot not usable before two closed weeks.
- In-progress week excluded from ATR and pivots.
- Fallback level never used as anchor/TP1/trail.
- Gap fill at next open, not at the stop price.
- Account-currency conversion for a USD-quote pair and a non-USD-quote pair against hand-calculated values.
- Units floor down; below-minimum skips; no round-up.
- Baseline mode reproduces the current production SL/TP on a sample of logged trades (sanity check that the baseline matches reality).

## 10. Suggested file layout (in repo, sandbox branch only)

```
tools/replay_w_structure/
  load_signals.py     # signals + candles + cost tables
  structure.py        # closed-bar pivots, HL/LH, is_pivot
  modes.py            # baseline_atr(), weekly_structure()
  sizing.py           # account-currency risk cap
  simulate.py         # fill model, trailing, costs
  report.py           # tables and plots
  run_grid.py         # parameter grid + hold-out split
tests/test_replay_w_structure.py
```
