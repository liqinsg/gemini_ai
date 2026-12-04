# Short-Term D/W-Aware Stop-Loss and Take-Profit Design Plan

**Status:** Design draft; no implementation authorization  
**Date:** 2026-12-03  
**Scope:** Short-term SL/TP calculation for the strategy path in `scheduled_runner_v3`  
**Related:** `docs/plans/2026-12-01-weekly-structure-sl.md`, `docs/plans/2026-12-01-global-entry-exit-position-control-plan.md`

## 1. Objective

Design an SL/TP method for the existing short-term system that:

1. Uses a confirmed short-term price structure to define where the trade thesis is invalidated.
2. Uses entry-timeframe ATR to scale the structural buffer, with a floor so quiet conditions do not collapse the buffer.
3. Gives D1 and W1 ATR explicit, measurable volatility-context effects without combining raw ATR values from different timeframes.
4. Sets take profit from a defined holding horizon and attainable historical movement, constrained by nearby D1 structure.
5. Evaluates reward and risk after costs, and skips trades whose available net opportunity is inadequate.
6. Applies consistently to a new position and to a same-direction add. MC remains the existing prior/probability and position-management input; this work does not reinterpret MC direction or regime.

This design accepts that a short-term SL can be hit during ordinary market movement or a reversal. The goal is to define the stop consistently and measure its trade-off, not to prevent stop-outs by widening stops after losses.

## 2. Design boundary

### In scope

- SL anchor selection from confirmed H4/H1 swings.
- Entry-timeframe ATR floor and structural buffer.
- D1/W1 ATR volatility context and its explicit gate/size effect.
- D1 target obstacle, horizon-based MFE target, time exit, and net R:R gate.
- Quote-side price handling, replay requirements, shadow comparison, and an isolated activation switch.

### Out of scope

- Changing MC direction probabilities, regime classification, entry qualification, or MC-based position sizing policy.
- Replacing the short-term SL with a D1/W1 extreme.
- Using the existing 13-week extreme / W-ATR / weekly-target design as this short-term algorithm. That design targets a different holding horizon.
- Pair Timeframe Adapter changes, portfolio-wide exit arbitration redesign, deployment, or live configuration changes.

## 3. Separation of responsibilities

| Input | Responsibility | Must not do |
|---|---|---|
| MC prior / regime | Existing direction-probability and position-management role | Determine SL price or be treated as reversal confirmation |
| Confirmed H4/H1 swing | Short-term structural invalidation anchor | Be selected opportunistically to improve R:R |
| ATR on the execution timeframe | Scale the buffer beyond the swing | Replace the structural anchor |
| D1/W1 ATR context | Apply a documented volatility gate or additional size adjustment | Be added as raw price distances to execution-timeframe ATR |
| Confirmed D1 structure | Cap or reject an otherwise reachable target | Force a short-term trade to hold for a weekly target |
| W1 structure | Context and optional extension after separate position-management approval | Silently replace the initial TP or SL |

## 4. Required data and timing rules

1. Use only completed candles for ATR, swing confirmation, D1 levels, and volatility percentiles. The currently forming candle is excluded from decisions and historical features.
2. Store the signal/execution timeframe on each candidate. Current checked-in entry alignment uses H4, H1, and M30 (`config.py`); the SL/TP path must not infer an execution timeframe from alignment alone.
3. Configure one explicit `SLTP_EXEC_TIMEFRAME` for the initial rollout, or carry an explicit timeframe per signal if the strategy can emit timeframe-specific candidates. The same rule must be used in live decisions and replay.
4. Use broker-executable quote sides for trigger prices: long exits are evaluated on bid; short exits on ask. Prefer bid/ask candles when available. If only mid candles are available, use a documented spread model to translate the anchor/trigger and do not charge the same spread again as a cost.
5. Persist the data timestamp, candle completeness, selected anchor timeframe, quote side, ATR values, and calculation inputs with each shadow decision.

## 5. Stop-loss algorithm

### 5.1 Confirmed swing selection

Use the most recent eligible confirmed H4 swing first. If H4 has no eligible anchor, try H1. Skip if neither timeframe has an eligible anchor.

A swing low/high is confirmed only after `N_SWING` fully closed bars on both sides. Replay may use the swing only after the right-side confirmation bars have closed. The high/low must also be on the correct side of the executable entry price, not exceed `MAX_SWING_AGE_BARS`, and produce a stop distance between `MIN_STOP_DISTANCE` and `MAX_STOP_DISTANCE`.

The H1 fallback is based only on H4 invalidity under these rules. Do not choose H1 because it produces a closer stop, higher R:R, or preferred trade outcome. If the chosen eligible anchor produces poor net R:R, reject the candidate rather than shopping across anchors.

### 5.2 ATR scale and volatility context

Let `ATR_exec` be ATR(14) on the candidate's configured execution timeframe, calculated from completed bars. Let `median_ATR_exec` be the rolling median over `ATR_BASELINE_LOOKBACK` completed ATR observations.

```text
ATR_eff = max(ATR_exec, ATR_FLOOR_FRACTION × median_ATR_exec)
buffer  = BUFFER_ATR_MULTIPLIER × ATR_eff + execution_allowance
```

`execution_allowance` covers expected slippage and any quote conversion not already represented by the executable-price anchor. It must not duplicate spread already embedded in bid/ask prices.

Compute higher-timeframe volatility context separately:

```text
D_vol = percentile_rank(current ATR_D, trailing completed ATR_D history)
W_vol = percentile_rank(current ATR_W, trailing completed ATR_W history)
```

Do not compare raw D-ATR with raw W-ATR or add either to `ATR_eff`. Define these explicit outcomes:

- At/above `D_VOL_SIZE_CUT_PERCENTILE` or `W_VOL_SIZE_CUT_PERCENTILE`: apply the configured additional size multiplier, if enabled.
- At/above `D_VOL_SKIP_PERCENTILE` or `W_VOL_SKIP_PERCENTILE`: reject the candidate, if enabled.
- Below those thresholds: no D/W volatility adjustment.

Fixed-risk sizing already reduces units as stop distance increases. Any D/W multiplier is an additional policy and must be evaluated separately. Thresholds, lookback lengths, and multipliers remain calibration parameters; they are not assigned production values in this draft.

### 5.3 Side-specific stop placement

Let `anchor` be the eligible swing price translated to the relevant executable quote side. For a long, use the bid-side swing low and place the stop below it. For a short, use the ask-side swing high and place the stop above it.

```text
BUY:  SL = bid_swing_low − buffer
SELL: SL = ask_swing_high + buffer
```

Reject the candidate if the stop is on the wrong side of entry, outside configured distance bounds, or cannot be submitted at valid broker precision. Do not widen or tighten the stop after placement except through an explicitly approved management rule.

## 6. Take-profit algorithm

### 6.1 Holding horizon and MFE target

Choose a fixed `HOLDING_HORIZON_BARS = H` on the configured execution timeframe. From the historical replay/training window, calculate maximum favourable excursion over the next H bars for comparable direction and instrument/timeframe observations. Select a configured MFE percentile `MFE_TARGET_PERCENTILE` and use that distance as the unconstrained target.

The MFE feature must be computed using only observations available before the candidate timestamp. Use a rolling or walk-forward reference set; never calculate an entry's target from future observations in its own evaluation window.

Add a time exit after H completed execution-timeframe bars if neither SL nor TP has closed the position. Define the time-exit execution and precedence with the existing exit paths before implementation.

### 6.2 D1 structure constraint

Detect confirmed D1 swing levels using a defined pivot window and completed daily candles. For a long, find the nearest valid D1 resistance ahead of entry; for a short, find the nearest valid D1 support ahead of entry. Apply a configured front-run distance using the appropriate executable quote side.

```text
candidate_target = entry ± MFE_target_distance
TP = nearer of candidate_target and the valid D1 obstacle adjusted by front_run
```

If there is no valid D1 obstacle, use the MFE target. If the obstacle is behind price, inside the minimum net reward distance, or otherwise invalid, do not use it as a target. The target must remain on the profitable side of entry after costs. A W1 level may be recorded as context, but an extension beyond the initial broker TP requires a separately approved partial-close or TP-change policy.

## 7. Net reward/risk and position risk

Where distances are measured from mid prices, use all-in round-trip costs on both reward and risk:

```text
net_reward = gross_reward − cost_to_target
net_risk   = gross_risk + cost_to_stop
net_RR     = net_reward / net_risk
```

If a common all-in cost estimate is used, this reduces to `(gross_reward − cost) / (gross_risk + cost)`. If distances already use executable bid/ask prices, spread is embedded; add only costs not embedded in those prices, such as commission and separately modelled slippage. Use scenario-specific costs if stop-side and target-side execution costs differ.

Reject candidates when net reward is non-positive or net R:R is below the calibrated `MIN_NET_RR` threshold. Existing `MIN_RR`/gate configuration has different current wiring and default behavior; do not silently reuse it without checking the effective runtime source.

Before opening or adding, size units against the approved per-trade and aggregate risk budgets using the actual stop distance, instrument pip value, account currency conversion, and existing exposure. MC/regime target units remain an upper bound, not a reason to exceed risk limits. New entries and adds use the same SL/TP calculation; an add must not reset or widen the initial trade's risk accounting.

## 8. Candidate evaluation order

```text
1. Receive a strategy-qualified entry/add candidate and its execution timeframe.
2. Load the latest completed execution, H4, H1, D1, and W1 candle snapshots.
3. Apply the D/W volatility skip/size rules.
4. Select H4 swing; use H1 only if H4 is invalid; reject if neither is valid.
5. Calculate quote-aware SL using ATR_eff and execution allowance.
6. Calculate the H-bar MFE target; cap it at the nearest valid D1 obstacle.
7. Calculate executable-price net reward, net risk, and net R:R.
8. Reject invalid/uneconomic candidates; otherwise apply risk-budget sizing.
9. Emit a complete decision record for shadow comparison or, after separate approval, execution.
10. Manage the open position with SL, TP, and the H-bar time exit under defined exit precedence.
```

## 9. Shadow record and rejection reasons

Record at least:

- candidate/instrument/direction, initial entry versus add, source signal, and execution timeframe;
- candle snapshot timestamps and whether each candle was closed;
- selected swing timeframe, swing timestamp/price, fallback reason, and age;
- ATR_exec, median_ATR_exec, ATR_eff, D/W ATR percentile, and applied volatility action;
- bid/ask or mid source, spread/slippage/commission assumptions, and stop/target prices;
- raw and net reward/risk, MFE horizon/percentile/reference sample window, D1 level and front-run;
- requested units, risk-budget units, applied D/W multiplier, final units;
- deterministic rejection reason (missing swing, stale swing, distance bound, volatility gate, no target room, net R:R, risk budget, data unavailable, etc.).

Report rejection rate by reason and by pair/timeframe/regime. Do not treat a higher rejection rate as a defect by itself.

## 10. Validation plan

1. Replay the new and current SL/TP calculations on the same historical entry candidates. Keep entry generation fixed so the comparison isolates exit/risk design.
2. Use walk-forward splits. Calibrate only a small set of parameters per pass; do not tune on the final holdout period.
3. Resolve bars that touch both SL and TP with M1/M5 data where available. If the sequence cannot be resolved, label the outcome ambiguous or use a predeclared conservative convention; never assume TP first.
4. Compare net expectancy in R, drawdown, tail loss, average holding time, trade count, rejection rate/reasons, and costs. Stop frequency alone is not an acceptance metric.
5. Verify no look-ahead in swing confirmation, ATR percentile, D1 levels, and MFE target construction.
6. Shadow the decision record before enabling any order effect. Review outcomes across pairs, volatility states, and long/short directions.

## 11. Integration and rollout constraints

- Add a dedicated short-term SL/TP mode switch with an explicit off-state that preserves the current behavior. Do not reuse `ENABLE_ATR_SLTP` to silently activate this design.
- Keep the new mode isolated from the Pair Timeframe Adapter. Do not combine their changes in the same comparison or rollout.
- Do not enable the mode until candidate timeframe semantics, cost model, thresholds, and exit precedence are approved and shadow/replay criteria pass.
- Existing exit paths are not globally arbitrated. The new time exit and any TP updates must not be wired in as an independent competing order path; define precedence, idempotency, and broker reconciliation first, in line with the global entry/exit plan.
- This document authorizes planning only. It does not authorize code changes, live configuration changes, deployment, or live orders.

## 12. Decisions required before implementation

| ID | Decision | Proposed treatment | Blocking |
|---|---|---|---|
| D1 | Execution timeframe | Explicit `SLTP_EXEC_TIMEFRAME` or timeframe carried on each candidate; do not infer from H4/H1/M30 alignment | Yes |
| D2 | Swing pivot confirmation `N_SWING` | Calibrate on closed-bar replay; require symmetric left/right bars and confirmation delay | Yes |
| D3 | Swing maximum age and stop-distance bounds | Set per instrument or pip-normalized rules from replay; reject outside bounds | Yes |
| D4 | ATR floor fraction and buffer multiplier | Calibrate on training windows; keep ATR_exec as the scale and D/W as separate context | Yes |
| D5 | D/W ATR percentiles and effects | Approve size-cut and skip thresholds separately; avoid an unmeasured second penalty | Yes |
| D6 | D1 pivot and front-run rules | Specify pivot window, age, quote side, and minimum usable distance | Yes |
| D7 | MFE horizon and percentile | Select H and percentile per execution timeframe; enforce walk-forward calculation | Yes |
| D8 | Costs and quote source | Bid/ask candles preferred; otherwise approve spread/slippage model and prevent double counting | Yes |
| D9 | Net R:R threshold and size risk budget | Approve net threshold and define per-trade/aggregate risk handling for adds | Yes |
| D10 | Time-exit precedence | Resolve interaction with SL/TP, scale-out, and other exit paths before wiring | Yes |
| D11 | W1 extension policy | No automatic extension until partial close or TP-change semantics are approved | Yes |

## 13. Implementation stages after approval

1. **Data contract:** identify candidate timeframe and completed-candle guarantees; define quote-side candle availability and cost fields.
2. **Pure calculation layer:** implement swing eligibility, ATR context, stop/target, and net R:R as deterministic functions without broker side effects.
3. **Historical replay:** produce shadow decisions and rejection attribution; verify no look-ahead and same-entry baseline comparison.
4. **Exit integration:** define time-exit and TP/SL precedence, idempotency, live validation, and broker reconciliation within the runner's execution boundary.
5. **Dedicated switch and shadow:** verify off-state matches legacy behavior; observe new decisions without order effects.
6. **Separate rollout decision:** only after documented review of shadow/replay results approve any live switch change or deployment.
