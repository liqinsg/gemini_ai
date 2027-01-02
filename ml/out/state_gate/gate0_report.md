# Gate 0 report: FX state machine v0.2.0

Data source: `ml/data/daily`

## Data

12 pairs, 2021-12-31 to 2026-12-02 tagged. Latest closed bar: **2026-12-02**, 31 days before 2027-01-02. **DATA NEEDS REFRESHING.**

| pair | bars | last_closed | dropped | dropped_range_vs_median | median_abs_close_open_over_range | bars_ohlc_inconsistent |
|---|---|---|---|---|---|---|
| AUD_JPY | 1299 | 2026-12-02 | 2026-12-03 | 0.37 | 0.0 | 73 |
| AUD_USD | 1299 | 2026-12-02 | 2026-12-03 | 0.36 | 0.0 | 51 |
| EUR_AUD | 1299 | 2026-12-02 | 2026-12-03 | 0.46 | 0.0 | 40 |
| EUR_GBP | 1299 | 2026-12-02 | 2026-12-03 | 0.2 | 0.0 | 16 |
| EUR_JPY | 1299 | 2026-12-02 | 2026-12-03 | 0.18 | 0.0 | 68 |
| EUR_USD | 1299 | 2026-12-02 | 2026-12-03 | 0.31 | 0.0 | 36 |
| GBP_AUD | 1299 | 2026-12-02 | 2026-12-03 | 0.5 | 0.0 | 65 |
| GBP_JPY | 1299 | 2026-12-02 | 2026-12-03 | 0.24 | 0.0 | 53 |
| GBP_USD | 1299 | 2026-12-02 | 2026-12-03 | 0.31 | 0.0136 | 28 |
| NZD_USD | 1299 | 2026-12-02 | 2026-12-03 | 0.3 | 0.0 | 62 |
| USD_CHF | 1299 | 2026-12-02 | 2026-12-03 | 0.4 | 0.0 | 35 |
| USD_JPY | 1299 | 2026-12-02 | 2026-12-03 | 0.33 | 0.0 | 70 |

## Parity with CHOPPY_TREND code (same CSV bars; no broker data)

Checked 15348 pair-dates. Mismatches: **0**. Max |ER diff| 0.00e+00, max |D diff| 5.00e-04 (live D is rounded).

## State summary

D < 1.0 on 30.2% of bars; D >= 2.0 on 42.9%. D quartiles [0.82, 1.71, 2.82]. ER >= 0.35 on 20.7%; ER >= 0.50 on 5.5%.

| state | bars | share | runs | mean dwell | median | p90 | max |
|---|---|---|---|---|---|---|---|
| CHOP | 9863 | 64.3% | 315 | 31.3 | 24.0 | 69.0 | 131 |
| TREND | 2158 | 14.1% | 482 | 4.5 | 3.0 | 8.0 | 27 |
| ACCEL | 820 | 5.3% | 143 | 5.7 | 4.0 | 10.799999999999997 | 23 |
| EXHAUST | 2300 | 15.0% | 361 | 6.4 | 5.0 | 12.0 | 39 |
| BREAK | 207 | 1.3% | 100 | 2.1 | 2.0 | 2.0 | 5 |

1-bar transition counts (row = from):

| from \ to | CHOP | TREND | ACCEL | EXHAUST | BREAK |
|---|---|---|---|---|---|
| CHOP | 9548 | 270 | 41 | 0 | 0 |
| TREND | 31 | 1676 | 95 | 325 | 28 |
| ACCEL | 2 | 92 | 677 | 36 | 9 |
| EXHAUST | 181 | 109 | 7 | 1939 | 63 |
| BREAK | 89 | 11 | 0 | 0 | 107 |

## Test 1: random-walk control (1000 shuffles each)

p = (1 + shuffles >= real) / (1 + shuffles), one-sided. Metrics for deterioration are two-sided.

### common-date shuffle (decisive)

| metric | state | real | shuffled median | shuffled 95% range | shuffled p95 | p |
|---|---|---|---|---|---|---|
| p_stay h=1 | CHOP | 96.8% | 96.6% | 96.1% to 97.0% | 97.0% | 0.141 |
| p_stay h=1 | TREND | 77.8% | 77.7% | 76.4% to 79.2% | 78.9% | 0.482 |
| p_stay h=1 | ACCEL | 83.0% | 85.8% | 83.7% to 87.6% | 87.4% | 0.991 |
| p_stay h=1 | EXHAUST | 84.3% | 82.5% | 80.9% to 84.2% | 83.9% | 0.019 |
| p_stay h=1 | BREAK | 51.7% | 51.6% | 50.5% to 53.0% | 52.8% | 0.464 |
| p_stay h=5 | CHOP | 84.8% | 83.6% | 81.3% to 85.7% | 85.4% | 0.139 |
| p_stay h=5 | TREND | 29.7% | 28.6% | 25.0% to 31.9% | 31.4% | 0.291 |
| p_stay h=5 | ACCEL | 35.6% | 45.7% | 38.5% to 51.9% | 50.9% | 0.997 |
| p_stay h=5 | EXHAUST | 42.7% | 38.0% | 33.2% to 43.0% | 42.2% | 0.031 |
| p_stay h=5 | BREAK | 1.4% | 0.3% | 0.0% to 1.6% | 1.4% | 0.044 |
| deterioration 5 bars | TREND | 59.2% | 54.7% | 50.4% to 58.9% | 58.4% | 0.048 |
| deterioration 5 bars | ACCEL | 35.6% | 29.3% | 23.8% to 35.8% | 34.2% | 0.056 |
| share | CHOP | 64.3% | 61.5% | 57.1% to 65.9% | 65.3% | 0.103 |
| share | TREND | 14.1% | 14.5% | 12.8% to 16.3% | 15.9% | 0.678 |
| share | ACCEL | 5.3% | 9.3% | 7.0% to 11.7% | 11.4% | 1.000 |
| share | EXHAUST | 15.0% | 12.5% | 10.8% to 14.2% | 14.0% | 0.002 |
| share | BREAK | 1.3% | 2.2% | 1.8% to 2.6% | 2.5% | 1.000 |

| volatility measure | real | shuffled mean | shuffled 95% range |
|---|---|---|---|
| abs_ret_acf1 | 0.166 | -0.001 | -0.025 to 0.021 |
| abs_ret_acf5 | 0.079 | -0.000 | -0.025 to 0.023 |
| cv_rolling20_vol | 0.427 | 0.309 | 0.296 to 0.321 |

### independent per-pair shuffle

| metric | state | real | shuffled median | shuffled 95% range | shuffled p95 | p |
|---|---|---|---|---|---|---|
| p_stay h=1 | CHOP | 96.8% | 96.6% | 96.3% to 96.9% | 96.9% | 0.084 |
| p_stay h=1 | TREND | 77.8% | 77.8% | 76.5% to 79.0% | 78.8% | 0.509 |
| p_stay h=1 | ACCEL | 83.0% | 85.8% | 84.1% to 87.3% | 87.1% | 1.000 |
| p_stay h=1 | EXHAUST | 84.3% | 82.6% | 81.0% to 84.0% | 83.8% | 0.011 |
| p_stay h=1 | BREAK | 51.7% | 51.6% | 50.6% to 53.1% | 52.8% | 0.465 |
| p_stay h=5 | CHOP | 84.8% | 83.7% | 82.0% to 85.2% | 84.9% | 0.072 |
| p_stay h=5 | TREND | 29.7% | 28.7% | 25.4% to 31.7% | 31.3% | 0.274 |
| p_stay h=5 | ACCEL | 35.6% | 45.7% | 40.8% to 50.5% | 49.8% | 1.000 |
| p_stay h=5 | EXHAUST | 42.7% | 38.0% | 33.6% to 42.4% | 41.5% | 0.019 |
| p_stay h=5 | BREAK | 1.4% | 0.3% | 0.0% to 1.6% | 1.4% | 0.047 |
| deterioration 5 bars | TREND | 59.2% | 54.7% | 50.8% to 58.5% | 57.9% | 0.016 |
| deterioration 5 bars | ACCEL | 35.6% | 29.4% | 25.3% to 33.7% | 33.1% | 0.008 |
| share | CHOP | 64.3% | 61.6% | 58.6% to 64.4% | 64.0% | 0.036 |
| share | TREND | 14.1% | 14.4% | 13.1% to 15.7% | 15.6% | 0.707 |
| share | ACCEL | 5.3% | 9.3% | 7.9% to 10.7% | 10.5% | 1.000 |
| share | EXHAUST | 15.0% | 12.5% | 11.0% to 14.1% | 13.8% | 0.003 |
| share | BREAK | 1.3% | 2.2% | 1.9% to 2.5% | 2.4% | 1.000 |

| volatility measure | real | shuffled mean | shuffled 95% range |
|---|---|---|---|
| abs_ret_acf1 | 0.166 | -0.001 | -0.016 to 0.015 |
| abs_ret_acf5 | 0.079 | -0.001 | -0.015 to 0.015 |
| cv_rolling20_vol | 0.427 | 0.309 | 0.299 to 0.317 |

## Test 2: non-overlapping sample (stride 20, offset 0)

Halves split at 2024-06-13. CI: 60-bar moving-block bootstrap of excess, 10,000 reps.

| state | n | p_stay | share | excess | 95% CI | 1st half n / excess | 2nd half n / excess |
|---|---|---|---|---|---|---|---|
| CHOP | 490 | 65.5% | 64.3% | 1.2% | -4.4% to 5.3% | 249 / -2.4% | 241 / 5.0% |
| TREND | 100 | 13.0% | 14.1% | -1.1% | -7.8% to 5.9% | 56 / -2.8% | 44 / 1.4% |
| ACCEL | 45 | 11.1% | 5.3% | 5.8% | -4.5% to 19.4% | 17 / 0.9% | 28 / 8.6% |
| EXHAUST | 114 | 15.8% | 15.0% | 0.8% | -5.7% to 7.1% | 59 / -0.1% | 55 / 1.8% |
| BREAK | 7 | 0.0% | 1.3% | -1.3% | -1.8% to -1.0% | 3 / -1.0% | 4 / -1.7% |

Sensitivity across all 20 offsets (not part of the rule):

| state | min excess | median | max | offsets >= 10 points |
|---|---|---|---|---|
| TREND | -7.3% | -1.4% | 4.0% | 0 |
| ACCEL | -5.3% | 0.5% | 8.5% | 0 |

## Verdict

| state | beats p95 h=1 | beats p95 h=5 | excess >= 10 | positive in both halves | result |
|---|---|---|---|---|---|
| TREND | no | no | no | no | FAIL |
| ACCEL | no | no | no | yes | FAIL |

# GATE 0: FAIL

- If either horizon were enough (instead of both): FAIL.
- Independent per-pair shuffle, beats p95 (h=1, h=5): TREND False, False; ACCEL False, False
- Deterioration rate outside the shuffled 95% range: TREND yes; ACCEL no

## Caveats

- In 12 of 12 files the close is almost always equal to the same bar's open, so `close` is a start-of-bar price, not a daily close. This affects ATR14 and `break`.
- Live OANDA CHOPPY_TREND values were not compared; parity is against the repo's ER code on these CSVs.
- The shuffled controls remove volatility clustering (see the volatility tables), so they are an imperfect null. Test 2 does not use them.
- Telemetry: 15348 rows in state_gate/state_telemetry.jsonl
