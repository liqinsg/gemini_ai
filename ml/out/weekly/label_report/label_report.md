# Label distribution report
Dataset: `out/weekly/dataset.parquet` | pairs: 12 | rows: 3,144 | valid labels: 2,496 | range: 2022-11-14 -> 2026-11-02
Params: `{"cadence": "1W", "horizon": 5, "er_trend": 0.35, "d_trend": 1.0, "vp_low": 30.0, "d_consol": 0.5, "r_consol": 1.0, "min_dwell": 2, "rv_hist_days": 250, "max_missing_bars": 1, "gap_multiplier": 2.5}`

## 1. Class distribution (% of valid rows)
| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| AUD_JPY | 32.2 | 67.8 | 0.0 |
| AUD_USD | 33.7 | 64.4 | 1.9 |
| EUR_AUD | 34.1 | 65.9 | 0.0 |
| EUR_GBP | 25.0 | 71.6 | 3.4 |
| EUR_JPY | 31.2 | 66.8 | 1.9 |
| EUR_USD | 48.6 | 51.4 | 0.0 |
| GBP_AUD | 33.2 | 66.8 | 0.0 |
| GBP_JPY | 38.0 | 60.6 | 1.4 |
| GBP_USD | 37.5 | 62.5 | 0.0 |
| NZD_USD | 36.1 | 63.9 | 0.0 |
| USD_CHF | 47.1 | 52.9 | 0.0 |
| USD_JPY | 49.5 | 49.5 | 1.0 |
| ALL | 37.2 | 62.0 | 0.8 |

Sanity ranges (spec 6.1): NEUTRAL <= 40%, every class >= 8%.
| index | NEUTRAL <= 40% | min class >= 8% |
|---|---|---|
| AUD_JPY | FAIL | FAIL |
| AUD_USD | FAIL | FAIL |
| EUR_AUD | FAIL | FAIL |
| EUR_GBP | FAIL | FAIL |
| EUR_JPY | FAIL | FAIL |
| EUR_USD | FAIL | FAIL |
| GBP_AUD | FAIL | FAIL |
| GBP_JPY | FAIL | FAIL |
| GBP_USD | FAIL | FAIL |
| NZD_USD | FAIL | FAIL |
| USD_CHF | FAIL | FAIL |
| USD_JPY | FAIL | FAIL |
| ALL | FAIL | FAIL |

## 2. Stability over time (% by calendar quarter, all pairs)
| close_time | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| 2022Q4 | 38.1 | 61.9 | 0.0 |
| 2023Q1 | 34.0 | 64.1 | 1.9 |
| 2023Q2 | 34.6 | 65.4 | 0.0 |
| 2023Q3 | 35.3 | 60.9 | 3.8 |
| 2023Q4 | 47.4 | 52.6 | 0.0 |
| 2024Q1 | 25.6 | 71.8 | 2.6 |
| 2024Q2 | 35.9 | 62.8 | 1.3 |
| 2024Q3 | 58.3 | 41.7 | 0.0 |
| 2024Q4 | 44.2 | 55.8 | 0.0 |
| 2025Q1 | 46.2 | 53.8 | 0.0 |
| 2025Q2 | 26.3 | 73.7 | 0.0 |
| 2025Q3 | 5.1 | 91.7 | 3.2 |
| 2025Q4 | 36.5 | 63.5 | 0.0 |
| 2026Q1 | 50.0 | 50.0 | 0.0 |
| 2026Q2 | 30.8 | 69.2 | 0.0 |
| 2026Q3 | 40.4 | 59.6 | 0.0 |
| 2026Q4 | 50.0 | 50.0 | 0.0 |

## 3. Transition matrices (row = from, % to)
### Daily sampling (every timestamp)
Self-transition here is inflated by the ~80% forward-window overlap (spec 6.1).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 80.4 | 19.5 | 0.1 |
| NEUTRAL | 11.9 | 87.7 | 0.4 |
| CONSOLIDATION | 0.0 | 35.0 | 65.0 |

### Stride-H sampling (H=5, non-overlapping windows)
Self-transition target 65-85% applies to this scheme only (spec 6.1).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 43.8 | 55.1 | 1.1 |
| NEUTRAL | 33.0 | 66.0 | 1.0 |
| CONSOLIDATION | 0.0 | 100.0 | 0.0 |

## 4. Dwell time (bars per uninterrupted run)
| regime | runs | mean | median | p90 |
|---|---|---|---|---|
| STRONG_MOMENTUM | 188 | 4.9 | 4.0 | 10.0 |
| NEUTRAL | 194 | 8.0 | 5.0 | 17.7 |
| CONSOLIDATION | 7 | 2.9 | 3.0 | 4.0 |

## 5. Threshold sensitivity
Share of valid labels that change when one threshold is perturbed (others fixed). Percentile thresholds are moved by 5 points because +/-20% would leave the 0-100 range. High values mean the labels are unstable around that threshold.
| parameter | value | % labels changed | % NEUTRAL |
|---|---|---|---|
| er_trend | 0.28 (-20%) | 1.8 | 60.3 |
| er_trend | 0.42 (+20%) | 3.0 | 65.1 |
| d_trend | 0.8 (-20%) | 9.4 | 52.6 |
| d_trend | 1.2 (+20%) | 8.4 | 70.4 |
| vp_low | 25 (-5 pts) | 0.1 | 62.1 |
| vp_low | 35 (+5 pts) | 0.0 | 62.0 |
| d_consol | 0.4 (-20%) | 0.0 | 62.0 |
| d_consol | 0.6 (+20%) | 0.2 | 61.9 |
| r_consol | 0.8 (-20%) | 0.9 | 62.9 |
| r_consol | 1.2 (+20%) | 2.7 | 59.3 |

## 8. Manual spot-check
`spot_check_sample.csv` holds 50 stratified random rows. Fill `reviewer_agrees` (y/n) against the chart; acceptance target is >= 80% agreement (spec section 9).
