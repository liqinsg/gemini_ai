# Gate 0 report: FX state machine v0.2.0 (DATA CORRECTION RERUN)

Data source: `ml/data/daily_oanda`

## Data

12 pairs, 2021-12-31 to 2026-12-02 tagged. Latest closed bar: **2026-12-02**, 31 days before 2027-01-02. **DATA NEEDS REFRESHING.**

| pair | bars | last_closed | dropped | dropped_range_vs_median | median_abs_close_open_over_range | bars_ohlc_inconsistent |
|---|---|---|---|---|---|---|
| AUD_JPY | 1297 | 2026-12-02 | 2026-12-03 | 1.1 | 0.4639 | 0 |
| AUD_USD | 1297 | 2026-12-02 | 2026-12-03 | 0.71 | 0.4726 | 0 |
| EUR_AUD | 1297 | 2026-12-02 | 2026-12-03 | 0.79 | 0.44 | 0 |
| EUR_GBP | 1297 | 2026-12-02 | 2026-12-03 | 0.74 | 0.4366 | 0 |
| EUR_JPY | 1297 | 2026-12-02 | 2026-12-03 | 0.84 | 0.4686 | 0 |
| EUR_USD | 1297 | 2026-12-02 | 2026-12-03 | 0.55 | 0.4643 | 0 |
| GBP_AUD | 1297 | 2026-12-02 | 2026-12-03 | 0.8 | 0.4452 | 0 |
| GBP_JPY | 1297 | 2026-12-02 | 2026-12-03 | 1.07 | 0.4469 | 0 |
| GBP_USD | 1297 | 2026-12-02 | 2026-12-03 | 0.77 | 0.4671 | 0 |
| NZD_USD | 1297 | 2026-12-02 | 2026-12-03 | 0.78 | 0.4534 | 0 |
| USD_CHF | 1297 | 2026-12-02 | 2026-12-03 | 0.93 | 0.4761 | 0 |
| USD_JPY | 1297 | 2026-12-02 | 2026-12-03 | 0.78 | 0.4606 | 0 |

## Parity with CHOPPY_TREND code (same CSV bars; no broker data)

Checked 15324 pair-dates. Mismatches: **0**. Max |ER diff| 0.00e+00, max |D diff| 5.00e-04 (live D is rounded).

## State summary

D < 1.0 on 27.6% of bars; D >= 2.0 on 47.7%. D quartiles [0.9, 1.89, 3.14]. ER >= 0.35 on 20.4%; ER >= 0.50 on 5.5%.

| state | bars | share | runs | mean dwell | median | p90 | max |
|---|---|---|---|---|---|---|---|
| CHOP | 9944 | 64.9% | 315 | 31.6 | 25.0 | 67.20000000000005 | 133 |
| TREND | 2090 | 13.6% | 472 | 4.4 | 3.0 | 8.0 | 22 |
| ACCEL | 794 | 5.2% | 140 | 5.7 | 4.0 | 11.100000000000009 | 21 |
| EXHAUST | 2100 | 13.7% | 342 | 6.1 | 5.0 | 12.0 | 37 |
| BREAK | 396 | 2.6% | 190 | 2.1 | 2.0 | 2.0 | 4 |

1-bar transition counts (row = from):

| from \ to | CHOP | TREND | ACCEL | EXHAUST | BREAK |
|---|---|---|---|---|---|
| CHOP | 9629 | 273 | 38 | 0 | 0 |
| TREND | 20 | 1618 | 95 | 313 | 40 |
| ACCEL | 0 | 92 | 654 | 29 | 18 |
| EXHAUST | 103 | 97 | 7 | 1758 | 132 |
| BREAK | 180 | 10 | 0 | 0 | 206 |

## Test 1: random-walk control (1000 shuffles each)

p = (1 + shuffles >= real) / (1 + shuffles), one-sided. Metrics for deterioration are two-sided.

### common-date shuffle (decisive)

| metric | state | real | shuffled median | shuffled 95% range | shuffled p95 | p |
|---|---|---|---|---|---|---|
| p_stay h=1 | CHOP | 96.9% | 96.7% | 96.1% to 97.1% | 97.0% | 0.162 |
| p_stay h=1 | TREND | 77.6% | 77.6% | 76.1% to 79.0% | 78.8% | 0.507 |
| p_stay h=1 | ACCEL | 82.5% | 85.5% | 83.1% to 87.6% | 87.4% | 0.994 |
| p_stay h=1 | EXHAUST | 83.8% | 82.7% | 80.9% to 84.4% | 84.1% | 0.093 |
| p_stay h=1 | BREAK | 52.0% | 51.5% | 50.5% to 52.6% | 52.4% | 0.161 |
| p_stay h=5 | CHOP | 85.0% | 83.9% | 81.2% to 85.9% | 85.5% | 0.117 |
| p_stay h=5 | TREND | 28.7% | 28.5% | 24.9% to 31.7% | 31.2% | 0.417 |
| p_stay h=5 | ACCEL | 34.7% | 44.6% | 37.0% to 51.6% | 50.4% | 0.995 |
| p_stay h=5 | EXHAUST | 42.6% | 39.1% | 34.3% to 43.7% | 43.1% | 0.082 |
| p_stay h=5 | BREAK | 0.5% | 0.3% | 0.0% to 1.4% | 1.2% | 0.370 |
| deterioration 5 bars | TREND | 61.1% | 56.5% | 52.1% to 61.2% | 60.6% | 0.064 |
| deterioration 5 bars | ACCEL | 35.6% | 30.9% | 25.2% to 37.5% | 36.2% | 0.140 |
| share | CHOP | 64.9% | 61.8% | 57.0% to 65.7% | 65.1% | 0.065 |
| share | TREND | 13.6% | 14.2% | 12.7% to 16.1% | 15.8% | 0.758 |
| share | ACCEL | 5.2% | 8.9% | 6.8% to 11.3% | 10.8% | 1.000 |
| share | EXHAUST | 13.7% | 12.4% | 10.7% to 14.4% | 14.0% | 0.086 |
| share | BREAK | 2.6% | 2.7% | 2.3% to 3.1% | 3.1% | 0.689 |

| volatility measure | real | shuffled mean | shuffled 95% range |
|---|---|---|---|
| abs_ret_acf1 | 0.147 | -0.000 | -0.025 to 0.023 |
| abs_ret_acf5 | 0.079 | -0.001 | -0.027 to 0.026 |
| cv_rolling20_vol | 0.353 | 0.239 | 0.228 to 0.250 |

### independent per-pair shuffle

| metric | state | real | shuffled median | shuffled 95% range | shuffled p95 | p |
|---|---|---|---|---|---|---|
| p_stay h=1 | CHOP | 96.9% | 96.6% | 96.3% to 97.0% | 96.9% | 0.075 |
| p_stay h=1 | TREND | 77.6% | 77.6% | 76.3% to 78.9% | 78.7% | 0.539 |
| p_stay h=1 | ACCEL | 82.5% | 85.5% | 83.8% to 87.1% | 86.9% | 1.000 |
| p_stay h=1 | EXHAUST | 83.8% | 82.7% | 81.1% to 84.1% | 83.9% | 0.057 |
| p_stay h=1 | BREAK | 52.0% | 51.4% | 50.6% to 52.6% | 52.4% | 0.156 |
| p_stay h=5 | CHOP | 85.0% | 83.7% | 82.0% to 85.2% | 85.0% | 0.049 |
| p_stay h=5 | TREND | 28.7% | 28.5% | 25.4% to 31.5% | 31.0% | 0.450 |
| p_stay h=5 | ACCEL | 34.7% | 44.7% | 39.2% to 49.6% | 48.7% | 1.000 |
| p_stay h=5 | EXHAUST | 42.6% | 39.1% | 34.8% to 43.2% | 42.5% | 0.043 |
| p_stay h=5 | BREAK | 0.5% | 0.3% | 0.0% to 1.3% | 1.2% | 0.327 |
| deterioration 5 bars | TREND | 61.1% | 56.5% | 53.0% to 60.4% | 59.8% | 0.018 |
| deterioration 5 bars | ACCEL | 35.6% | 30.7% | 26.5% to 35.2% | 34.4% | 0.036 |
| share | CHOP | 64.9% | 61.6% | 58.7% to 64.4% | 64.0% | 0.012 |
| share | TREND | 13.6% | 14.3% | 13.1% to 15.6% | 15.4% | 0.842 |
| share | ACCEL | 5.2% | 9.0% | 7.6% to 10.4% | 10.2% | 1.000 |
| share | EXHAUST | 13.7% | 12.4% | 11.1% to 13.9% | 13.8% | 0.061 |
| share | BREAK | 2.6% | 2.7% | 2.4% to 3.1% | 3.0% | 0.772 |

| volatility measure | real | shuffled mean | shuffled 95% range |
|---|---|---|---|
| abs_ret_acf1 | 0.147 | -0.000 | -0.017 to 0.015 |
| abs_ret_acf5 | 0.079 | -0.000 | -0.016 to 0.016 |
| cv_rolling20_vol | 0.353 | 0.239 | 0.232 to 0.246 |

## Test 2: non-overlapping sample (stride 20, offset 0)

Halves split at 2024-06-17. CI: 60-bar moving-block bootstrap of excess, 10,000 reps.

| state | n | p_stay | share | excess | 95% CI | 1st half n / excess | 2nd half n / excess |
|---|---|---|---|---|---|---|---|
| CHOP | 495 | 63.8% | 64.9% | -1.1% | -6.3% to 2.2% | 252 / -1.5% | 243 / -0.6% |
| TREND | 96 | 11.5% | 13.6% | -2.2% | -8.3% to 5.5% | 48 / -3.2% | 48 / -1.2% |
| ACCEL | 35 | 0.0% | 5.2% | -5.2% | -6.9% to -3.5% | 19 / -5.1% | 16 / -5.3% |
| EXHAUST | 115 | 12.2% | 13.7% | -1.5% | -6.5% to 3.0% | 63 / -5.7% | 52 / 3.5% |
| BREAK | 15 | 0.0% | 2.6% | -2.6% | -3.2% to -2.1% | 2 / -2.3% | 13 / -2.9% |

Sensitivity across all 20 offsets (not part of the rule):

| state | min excess | median | max | offsets >= 10 points |
|---|---|---|---|---|
| TREND | -6.3% | -2.9% | 1.7% | 0 |
| ACCEL | -5.2% | -1.2% | 6.7% | 0 |

## Verdict

| state | beats p95 h=1 | beats p95 h=5 | excess >= 10 | positive in both halves | result |
|---|---|---|---|---|---|
| TREND | no | no | no | no | FAIL |
| ACCEL | no | no | no | no | FAIL |

# GATE 0: FAIL

- If either horizon were enough (instead of both): FAIL.
- Independent per-pair shuffle, beats p95 (h=1, h=5): TREND False, False; ACCEL False, False
- Deterioration rate outside the shuffled 95% range: TREND no; ACCEL no

## Caveats

- Live OANDA CHOPPY_TREND values were not compared; parity is against the repo's ER code on these CSVs.
- The shuffled controls remove volatility clustering (see the volatility tables), so they are an imperfect null. Test 2 does not use them.
- Telemetry: 15324 rows in state_gate_daily_oanda/state_telemetry.jsonl
