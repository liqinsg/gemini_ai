# Label distribution report
Dataset: `out/dataset.parquet` | pairs: 12 | rows: 15,600 | valid labels: 12,540 | range: 2022-11-18 -> 2026-11-27
Params: `{"cadence": "1D", "horizon": 5, "er_trend": 0.35, "d_trend": 1.0, "vp_low": 30.0, "d_consol": 0.5, "r_consol": 1.0, "min_dwell": 2, "rv_hist_days": 250, "max_missing_bars": 1, "gap_multiplier": 2.5}`

## 1. Class distribution (% of valid rows)
| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| AUD_JPY | 32.6 | 66.0 | 1.3 |
| AUD_USD | 32.4 | 67.0 | 0.6 |
| EUR_AUD | 33.7 | 65.0 | 1.3 |
| EUR_GBP | 31.5 | 67.4 | 1.1 |
| EUR_JPY | 35.6 | 62.3 | 2.1 |
| EUR_USD | 37.9 | 61.0 | 1.1 |
| GBP_AUD | 33.9 | 65.1 | 1.1 |
| GBP_JPY | 31.3 | 67.0 | 1.7 |
| GBP_USD | 36.3 | 62.5 | 1.2 |
| NZD_USD | 37.8 | 61.3 | 0.9 |
| USD_CHF | 35.0 | 63.7 | 1.2 |
| USD_JPY | 37.2 | 59.0 | 3.7 |
| ALL | 34.6 | 63.9 | 1.5 |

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
| 2022Q4 | 25.5 | 70.6 | 3.9 |
| 2023Q1 | 25.8 | 72.4 | 1.8 |
| 2023Q2 | 37.1 | 61.7 | 1.3 |
| 2023Q3 | 31.6 | 67.4 | 1.0 |
| 2023Q4 | 38.5 | 60.3 | 1.3 |
| 2024Q1 | 30.4 | 65.6 | 4.0 |
| 2024Q2 | 32.1 | 66.0 | 1.9 |
| 2024Q3 | 51.7 | 46.7 | 1.7 |
| 2024Q4 | 35.6 | 64.1 | 0.3 |
| 2025Q1 | 32.5 | 67.2 | 0.3 |
| 2025Q2 | 23.5 | 75.1 | 1.3 |
| 2025Q3 | 30.8 | 68.2 | 1.0 |
| 2025Q4 | 37.8 | 62.2 | 0.0 |
| 2026Q1 | 36.9 | 63.1 | 0.0 |
| 2026Q2 | 34.6 | 61.8 | 3.6 |
| 2026Q3 | 46.7 | 51.5 | 1.8 |
| 2026Q4 | 30.8 | 68.7 | 0.6 |

## 3. Transition matrices (row = from, % to)
### Daily sampling (every timestamp)
Self-transition here is inflated by the ~80% forward-window overlap (spec 6.1).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 79.7 | 19.8 | 0.5 |
| NEUTRAL | 10.9 | 88.6 | 0.5 |
| CONSOLIDATION | 5.5 | 28.4 | 66.1 |

### Stride-H sampling (H=5, non-overlapping windows)
Self-transition target 65-85% applies to this scheme only (spec 6.1).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 35.5 | 62.4 | 2.2 |
| NEUTRAL | 35.2 | 63.9 | 0.8 |
| CONSOLIDATION | 31.4 | 62.9 | 5.7 |

## 4. Dwell time (bars per uninterrupted run)
| regime | runs | mean | median | p90 |
|---|---|---|---|---|
| STRONG_MOMENTUM | 883 | 4.9 | 4.0 | 9.0 |
| NEUTRAL | 921 | 8.7 | 6.0 | 18.0 |
| CONSOLIDATION | 62 | 3.0 | 3.0 | 4.9 |

## 5. Threshold sensitivity
Share of valid labels that change when one threshold is perturbed (others fixed). Percentile thresholds are moved by 5 points because +/-20% would leave the 0-100 range. High values mean the labels are unstable around that threshold.
| parameter | value | % labels changed | % NEUTRAL |
|---|---|---|---|
| er_trend | 0.28 (-20%) | 0.9 | 63.0 |
| er_trend | 0.42 (+20%) | 1.4 | 65.4 |
| d_trend | 0.8 (-20%) | 10.2 | 53.8 |
| d_trend | 1.2 (+20%) | 8.1 | 72.0 |
| vp_low | 25 (-5 pts) | 0.1 | 64.0 |
| vp_low | 35 (+5 pts) | 0.1 | 63.9 |
| d_consol | 0.4 (-20%) | 0.2 | 64.2 |
| d_consol | 0.6 (+20%) | 0.2 | 63.8 |
| r_consol | 0.8 (-20%) | 1.3 | 65.3 |
| r_consol | 1.2 (+20%) | 2.5 | 61.4 |

## 7. Agreement with the production MC snapshot regimes
Rows compared: 414 | agreement: 51.4% (both sides normalised via clean_regime)
Rows = new label, columns = MC snapshot regime (counts).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 57 | 71 | 0 |
| NEUTRAL | 125 | 156 | 2 |
| CONSOLIDATION | 0 | 3 | 0 |

## 8. Manual spot-check
`spot_check_sample.csv` holds 50 stratified random rows. Fill `reviewer_agrees` (y/n) against the chart; acceptance target is >= 80% agreement (spec section 9).
