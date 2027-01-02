# FX State Machine and Transition Gate v0.2

2 Jan 2027 · @Linda Lee

## Decision and scope

Build the work in `gemini_ai`, on daily bars, and test whether states have memory before building any Markov gate. If they do not, keep the state labels and drop the transition matrix.

- **In scope:** a read-only offline replay, then shadow logging.
- **Out of scope:** any change to orders, sizing or `scheduled_runner_v3.py` gating. `ai_training_cnn` is not touched.
- **Role of the matrix:** a gate prior on state persistence and deterioration. It never predicts price direction.

Repository facts below come from a static reading of `main` at `4d99e5b` (2027-01-02). No code was run.

## What gemini\_ai already has

Most parts exist, including an earlier transition-matrix study on regime labels.

| Component | Where | Use in v0.2 |
| --- | --- | --- |
| Efficiency ratio (ER) and displacement D = \|net\| / ATR | `utils/range_detector.py`; `CHOPPY_TREND` gate, enabled in `run.env` | Same definitions, rewritten as a pure function of past bars |
| MC regime group vote | `scheduled_runner_v3.py` | Baseline gate |
| Regime labeller with `min_dwell` | `ml/regime_labels.py` | Confirmation logic reference only: its labels look forward |
| Transition and dwell tables | `ml/label_distribution.py` | `transitions()` already supports strided sampling |
| Persistence baseline | `ml/regime_eval.py` | Comparison standard |
| Daily OHLC, 12 pairs, about 1,300 bars each | `ml/data/daily/` | Replay input; ends 2026-12-03, so refresh first |

The earlier study (daily, H = 5, forward-looking labels) shows how overlap creates apparent memory:

| Regime | Stays, daily sampling | Stays, non-overlapping | Share of all bars |
| --- | --- | --- | --- |
| Strong momentum | 81.1% | 38.9% | 36.3% |
| Neutral | 82.3% | 44.9% | 39.6% |
| Consolidation | 80.5% | 30.7% | 24.1% |

Sources: `ml/out/v3/label_report/label_report.md` and `docs/ml/regime_label_spec.md`. The same work found a trained regime model (0.357 balanced accuracy) behind the persistence baseline (0.403). These results concern forward labels, so they warn about the method but do not decide the question for trailing states.

## Gate 0: do the states have memory?

No transition estimator is built until trailing states persist more than their construction alone would produce. Rolling windows overlap, so high self-transition is expected even on random data.

Run the tagger from the next section on daily bars, then apply two tests:

1. **Random-walk control.** Shuffle each pair’s daily returns, rebuild prices and re-tag, at least 500 times. Compare real and shuffled p\_stay at horizons of 1 and 5 bars. Shuffled bars need synthetic highs and lows, so resample each bar’s whole shape (open, high, low relative to the prior close).
2. **Non-overlapping sample.** Take every 20th bar, equal to the longest lookback. Compare each state’s p\_stay with that state’s share of all bars.

**Proposed pass rule**, fixed before the first run:

- For at least one of `TREND` or `ACCEL`, real p\_stay exceeds the shuffled 95th percentile.
- The same state beats its share by at least 10 points in the non-overlapping sample.
- The sign of that excess is the same in both halves of the history.

About 1,300 bars × 12 pairs gives only about 780 non-overlapping transitions, and the pairs are correlated. Report confidence intervals from a date-block bootstrap, resampling all pairs together.

Passing shows only that states persist. The estimator also has to show that the 5-bar deterioration rate from `TREND` or `ACCEL` differs from the shuffled control. Otherwise `q_i` carries nothing beyond the label.

**If Gate 0 fails**, drop the transition estimator. Continue with state labels alone through the evaluation below.

## State definition

Five states, each with a separate direction field, computed only from closed daily bars. A direction flip out of a trend counts as a break, so the matrix never treats up-to-down as persistence.

**Inputs**

- `ER20`: |close\_t − close\_t−20| divided by the sum of the 20 absolute daily changes.
- `D`: |close\_t − close\_t−20| / ATR14.
- `dir`: sign of the 20-bar net move.
- `break`: close beyond the prior 10 bars’ low (up trend) or high (down trend). This is a new rule; no structure flag was found in the code.

**Rules, first match wins.** “In trend” means the previous committed state is `TREND`, `ACCEL` or `EXHAUST`, and its direction is the reference.

| Order | State | Condition |
| --- | --- | --- |
| 1 | `BREAK` | In trend, and either `break` is true or `dir` flipped with D ≥ 1.0 |
| 2 | `ACCEL` | ER20 ≥ 0.50 and D ≥ 2.0 |
| 3 | `TREND` | ER20 ≥ 0.35 and D ≥ 1.0 |
| 4 | `EXHAUST` | In trend, ER20 < 0.35 and D ≥ 1.0 |
| 5 | `CHOP` | Everything else |

- **Confirmation:** a non-`BREAK` change commits after 2 consecutive bars. `BREAK` commits at once.
- **Exhaustion can persist:** `EXHAUST` is part of “in trend”, so it no longer expires by construction.
- **Thresholds:** 0.35 and 1.0 match the existing `CHOPPY_TREND` settings. 0.50, 2.0 and the 10-bar break are uncalibrated starting values.
- **Calibration:** check state shares first. D ≥ 1.0 over 20 days is a low bar and may rarely exclude anything. Any threshold change happens before Gate 0 is scored.

## Transition estimator (only if Gate 0 passes)

The estimator answers one question: how likely is this state to deteriorate within the next 5 bars? Let `q_i` be the probability of reaching `EXHAUST` or `BREAK` within 5 bars, starting from state i.

Count outcomes directly, without raising a one-step matrix to a power. A past bar’s outcome is added only after its 5 bars have closed.

- **Decay:** half-life of 250 daily bars, λ = 0.5^(1/250) ≈ 0.99723. Total effective samples per pair cap near 360.
- **Shrinkage:** `q_i = (hits_i + α·q0_i) / (n_i + α)`, where `q0_i` is the pooled 12-pair rate and α starts at 20.
- **Fallback:** if `n_i` < 30, mark `FALLBACK` and use the existing filters only.
- **Overlap:** consecutive 5-bar outcomes share data, so `n_i` overstates independent evidence. Judge significance with the block bootstrap, not with `n_i`.

For `EXHAUST` and `BREAK` themselves, `q_i` is not used: the state label already says what has happened.

## Offline replay and telemetry

One new read-only script, `ml/state_replay.py`, reads the daily CSVs and writes results. It needs no broker connection and imports nothing from the runner.

1. Refresh `ml/data/daily/` and drop any bar that has not closed.
2. Tag each pair and bar using data up to that bar only.
3. Run Gate 0 and print state shares, dwell times and both tests.
4. If it passes, compute `q_i` walk-forward.
5. Write one JSONL record per pair and bar.

**Record fields:** `bar_date`, `pair`, `timeframe`, `er20`, `d_atr`, `dir`, `break_flag`, `state_raw`, `state_prev`, `state_curr`, `dwell_bars`, `n_i`, `q_i`, `matrix_status` (`OK`, `FALLBACK`, `OFF`), `data_source`, `tagger_version`.

**Live shadow logging** comes after the replay. It adds `raw_action`, `spread_bps`, `choppy_gate_result`, `mc_regime` and `hypo_gate`.

**Parity check:** confirm that the tagger’s ER matches the live `CHOPPY_TREND` value for the same date. Price source, daily bar alignment and an unfinished current bar can each cause a mismatch.

## Evaluation and promotion criteria

The matrix must beat the state label alone, and the state label must beat today’s gates.

**Whipsaw definition (proposed):** after an entry at a daily close, price first moves at least 0.5 ATR in favour, then hits a 1.0 ATR stop within 10 bars. It is price-based, so it does not depend on the few logged reversals.

**Variants compared on the same candidate signals:**

| Variant | Gate applied |
| --- | --- |
| A | Existing `CHOPPY_TREND` and MC regime gates |
| B | A, plus no add-on in `EXHAUST` or `BREAK` |
| C | B, plus no add-on when `q_i` is high (top fifth of past values) |

A replay without logged candidates can only compare whipsaw rates by state, not A/B/C.

**Measure:** whipsaw rate, net return after spread, maximum drawdown, turnover, and share of sustained trends cut short.

**Promotion:** B or C goes to shadow mode only if it lowers whipsaw rate or drawdown without lowering net return, in both halves of the history. C replaces B only if it beats B. Live hard gating needs a separate decision after the shadow period.

## Open decisions

These need the owner’s call before the first scored run.

- [ ] Daily bars first, rather than M15? Recommended: yes, because data and the live ER gate are daily.
- [ ] The 12 pairs in `ml/data/daily/`, or extend to 28? Recommended: 12 first.
- [ ] Accept the Gate 0 pass rule and the whipsaw definition as written?
- [ ] Which branch holds the work? `main` was read here; a local `v20261206` branch is not on the remote.

**Next step:** write `ml/state_replay.py` up to the Gate 0 report.
