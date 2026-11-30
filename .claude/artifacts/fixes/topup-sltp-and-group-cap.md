# Bug: Top-up inherits arbitrary exits and basket over-selects a group

> Status: FIXED
> Mode: (default)
> Severity: functional / live trading risk
> Author: user
> Last updated: 2026-12-01

## Symptom
The user observed much tighter SL/TP on recently added trades than on earlier app entries. The user also observed multiple similar pairs selected from one strategy group, despite wanting only the best candidate per group in a cycle.

## Expected
- Top-ups use freshly calculated protection levels from a current, valid, same-direction strategy signal for the same pair.
- A top-up is skipped if no such signal exists.
- At most one accepted new entry per `STRATEGY_GROUPS` group per cycle; other groups remain eligible.

## Reproduction
- Tests: `tests/test_mc_min_position.py::TestTopupScan::test_topup_uses_fresh_signal_sltp_not_existing_trade_prices`; `tests/test_pick_global_basket_exposure.py::test_basket_selects_at_most_one_entry_per_group_but_keeps_other_groups`.
- Before the fix, the two tests failed on three consecutive runs.
- Reverse proof: temporarily stashing the runner fix while keeping the tests made both tests fail again.
- The screenshot alone does not identify which live trade supplied the exact protection values; the code-path defect is independently reproducible.

## Hypotheses & diagnosis
| # | Hypothesis | Verdict | Evidence |
|---|---|---|---|
| H1 | The top-up scanner copies SL/TP from an arbitrary existing trade instead of using fresh strategy output. | confirmed | The old aggregation overwrote `rec["sl"]` / `rec["tp"]` for each trade, then passed the final values to `execute_market_trade`; the regression with distinct trade protections fails before the fix. |
| H2 | SL/TP distances are converted to the wrong pip/price units in the execution layer. | eliminated | `TradingCore.execute_market_trade` formats and sends the supplied values as absolute OANDA prices; the wrong source values were selected upstream. |
| H3 | The basket already caps accepted entries by group. | eliminated | Before the fix, the regression selected both `EUR_JPY` and `GBP_JPY` from JPY, plus `EUR_USD` from USD. |

## Root cause
The top-up path aggregated each open trade's absolute SL/TP and retained whichever non-empty values appeared last in the open-trade iteration. It then attached those prices to a new independent trade, so one trade's tighter protection could govern an unrelated add-on. Separately, global basket ranking enforced currency exposure and `max_entries`, but had no per-group accepted-entry set.

## Fix
- `scheduled_runner_v3.py`: run top-up after strategy signal generation; require a valid same-pair, same-direction current signal; validate its entry/SL/TP geometry; attach its fresh SL/TP and log the exact values.
- `scheduled_runner_v3.py`: enforce one accepted new entry per strategy group per cycle, while continuing to consider other groups and preserving existing exposure and global entry caps.
- Tests updated for the new signal contract and cycle order.
- `docs/REVIEW_2026-11-30_STRENGTH28_CONSISTENCY_FILTER.md`: documented the signal gate, fresh protections, group limit, and verification.
- `run.env` and account state were not changed.

## Verification
- V-1: New regression tests failed three consecutive times before the fix.
- V-2: Temporarily removed the runner fix; both main regressions failed again.
- V-3: `python -m pytest tests/test_mc_min_position.py -q` → 39 passed.
- V-4: `python -m pytest tests/test_pick_global_basket_exposure.py -q` → 9 passed.
- V-5: `python -m pytest tests/test_stage2b_topup_cap_guard.py tests/test_stage1_topup_cap_order.py -q` → 39 passed.
- V-6: `python -m compileall -q scheduled_runner_v3.py` passed; final `git diff --check` passed.

## Regression tests
- `tests/test_mc_min_position.py::TestTopupScan::test_topup_uses_fresh_signal_sltp_not_existing_trade_prices`
- `tests/test_mc_min_position.py::TestTopupScan::test_topup_skips_without_fresh_same_direction_signal`
- `tests/test_pick_global_basket_exposure.py::test_basket_selects_at_most_one_entry_per_group_but_keeps_other_groups`

## Pattern analysis
| Search | Result | Same risk elsewhere? |
|---|---|---|
| `grep -R -n -E 'rec\\["sl"\\]|stopLossOrder.*price|takeProfitOrder.*price|fresh_signals_by_pair' --include='*.py' scheduled_runner_v3.py tests utils` | Existing trade SL/TP reads remain in guardian/exit-management paths; no second aggregate-to-new-entry copy path found. | No equivalent top-up defect found. |

## Open questions / Follow-ups
- Fresh strategy SL/TP may still be relatively close (for example 30–50 pips) when the current strategy calculates those levels. This fix does not forcibly widen stops or targets; a wider/trailing trend-hold exit policy would need a separate risk and sizing decision.
- The live process continues using its already-loaded code until the updated code is deployed and restarted. The user chose to keep current live operation during this work; no live orders were modified.
- `run.env` comments still describe the older `+1` behavior; its values were intentionally left untouched.
