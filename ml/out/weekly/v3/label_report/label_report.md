# Label distribution report
Dataset: `out/weekly/v3/dataset.parquet` | pairs: 12 | rows: 3,144 | valid labels: 2,496 | range: 2022-11-14 -> 2026-11-02
Params: `{"cadence": "1W", "horizon": 5, "er_trend": 0.35, "d_trend": 1.0, "vp_low": 40.0, "d_consol": 0.75, "r_consol": 2.4, "min_dwell": 2, "rv_hist_days": 250, "max_missing_bars": 1, "gap_multiplier": 2.5}`

## 1. Class distribution (% of valid rows)
| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| AUD_JPY | 33.7 | 43.8 | 22.6 |
| AUD_USD | 36.1 | 40.9 | 23.1 |
| EUR_AUD | 36.5 | 30.8 | 32.7 |
| EUR_GBP | 31.2 | 40.4 | 28.4 |
| EUR_JPY | 32.2 | 38.9 | 28.8 |
| EUR_USD | 54.8 | 34.6 | 10.6 |
| GBP_AUD | 36.5 | 38.9 | 24.5 |
| GBP_JPY | 38.5 | 35.6 | 26.0 |
| GBP_USD | 42.8 | 41.8 | 15.4 |
| NZD_USD | 38.5 | 45.2 | 16.3 |
| USD_CHF | 50.0 | 25.5 | 24.5 |
| USD_JPY | 50.5 | 33.7 | 15.9 |
| ALL | 40.1 | 37.5 | 22.4 |

Sanity ranges (spec 6.1): NEUTRAL <= 40%, every class >= 8%.
| index | NEUTRAL <= 40% | min class >= 8% |
|---|---|---|
| AUD_JPY | FAIL | PASS |
| AUD_USD | FAIL | PASS |
| EUR_AUD | PASS | PASS |
| EUR_GBP | FAIL | PASS |
| EUR_JPY | PASS | PASS |
| EUR_USD | PASS | PASS |
| GBP_AUD | PASS | PASS |
| GBP_JPY | PASS | PASS |
| GBP_USD | FAIL | PASS |
| NZD_USD | FAIL | PASS |
| USD_CHF | PASS | PASS |
| USD_JPY | PASS | PASS |
| ALL | PASS | PASS |

## 2. Stability over time (% by calendar quarter, all pairs)
| close_time | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| 2022Q4 | 38.1 | 46.4 | 15.5 |
| 2023Q1 | 39.7 | 38.5 | 21.8 |
| 2023Q2 | 36.5 | 45.5 | 17.9 |
| 2023Q3 | 37.2 | 25.6 | 37.2 |
| 2023Q4 | 49.4 | 26.9 | 23.7 |
| 2024Q1 | 28.2 | 30.1 | 41.7 |
| 2024Q2 | 41.0 | 34.6 | 24.4 |
| 2024Q3 | 61.3 | 35.1 | 3.6 |
| 2024Q4 | 46.8 | 49.4 | 3.8 |
| 2025Q1 | 47.4 | 45.5 | 7.1 |
| 2025Q2 | 28.8 | 28.2 | 42.9 |
| 2025Q3 | 5.8 | 62.8 | 31.4 |
| 2025Q4 | 42.9 | 32.7 | 24.4 |
| 2026Q1 | 50.0 | 42.9 | 7.1 |
| 2026Q2 | 34.6 | 27.6 | 37.8 |
| 2026Q3 | 47.4 | 34.6 | 17.9 |
| 2026Q4 | 50.0 | 31.7 | 18.3 |

## 3. Transition matrices (row = from, % to)
### Daily sampling (every timestamp)
Self-transition here is inflated by the ~80% forward-window overlap (spec 6.1).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 82.9 | 11.2 | 5.9 |
| NEUTRAL | 13.8 | 81.6 | 4.6 |
| CONSOLIDATION | 8.1 | 10.2 | 81.7 |

### Stride-H sampling (H=5, non-overlapping windows)
Self-transition target 65-85% applies to this scheme only (spec 6.1).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 46.4 | 34.5 | 19.1 |
| NEUTRAL | 35.3 | 45.3 | 19.5 |
| CONSOLIDATION | 36.1 | 33.3 | 30.6 |

## 4. Dwell time (bars per uninterrupted run)
| regime | runs | mean | median | p90 |
|---|---|---|---|---|
| STRONG_MOMENTUM | 178 | 5.6 | 4.0 | 10.3 |
| NEUTRAL | 174 | 5.4 | 4.5 | 11.0 |
| CONSOLIDATION | 104 | 5.4 | 4.0 | 10.0 |

## 5. Threshold sensitivity
Share of valid labels that change when one threshold is perturbed (others fixed). Percentile thresholds are moved by 5 points because +/-20% would leave the 0-100 range. High values mean the labels are unstable around that threshold.
| parameter | value | % labels changed | % NEUTRAL |
|---|---|---|---|
| er_trend | 0.28 (-20%) | 1.9 | 35.7 |
| er_trend | 0.42 (+20%) | 3.3 | 40.7 |
| d_trend | 0.8 (-20%) | 8.7 | 30.2 |
| d_trend | 1.2 (+20%) | 10.1 | 46.9 |
| vp_low | 35 (-5 pts) | 3.0 | 40.4 |
| vp_low | 45 (+5 pts) | 1.9 | 35.7 |
| d_consol | 0.6 (-20%) | 6.1 | 42.9 |
| d_consol | 0.9 (+20%) | 4.5 | 34.3 |
| r_consol | 1.92 (-20%) | 1.9 | 39.1 |
| r_consol | 2.88 (+20%) | 0.2 | 37.4 |

## 8. Manual spot-check
`spot_check_sample.csv` holds 50 stratified random rows. Fill `reviewer_agrees` (y/n) against the chart; acceptance target is >= 80% agreement (spec section 9).
