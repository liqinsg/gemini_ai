# Label distribution report
Dataset: `out/v3/dataset.parquet` | pairs: 12 | rows: 15,600 | valid labels: 12,540 | range: 2022-11-18 -> 2026-11-27
Params: `{"cadence": "1D", "horizon": 5, "er_trend": 0.35, "d_trend": 1.0, "vp_low": 40.0, "d_consol": 0.75, "r_consol": 2.4, "min_dwell": 2, "rv_hist_days": 250, "max_missing_bars": 1, "gap_multiplier": 2.5}`

## 1. Class distribution (% of valid rows)
| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| AUD_JPY | 34.1 | 39.7 | 26.2 |
| AUD_USD | 34.5 | 42.4 | 23.1 |
| EUR_AUD | 35.1 | 42.6 | 22.3 |
| EUR_GBP | 32.5 | 39.4 | 28.0 |
| EUR_JPY | 36.6 | 38.1 | 25.4 |
| EUR_USD | 39.4 | 37.0 | 23.5 |
| GBP_AUD | 36.2 | 39.3 | 24.5 |
| GBP_JPY | 32.6 | 41.9 | 25.5 |
| GBP_USD | 38.2 | 40.8 | 21.1 |
| NZD_USD | 40.1 | 37.2 | 22.7 |
| USD_CHF | 37.4 | 39.8 | 22.8 |
| USD_JPY | 39.0 | 36.4 | 24.6 |
| ALL | 36.3 | 39.6 | 24.1 |

Sanity ranges (spec 6.1): NEUTRAL <= 40%, every class >= 8%.
| index | NEUTRAL <= 40% | min class >= 8% |
|---|---|---|
| AUD_JPY | PASS | PASS |
| AUD_USD | FAIL | PASS |
| EUR_AUD | FAIL | PASS |
| EUR_GBP | PASS | PASS |
| EUR_JPY | PASS | PASS |
| EUR_USD | PASS | PASS |
| GBP_AUD | PASS | PASS |
| GBP_JPY | FAIL | PASS |
| GBP_USD | FAIL | PASS |
| NZD_USD | PASS | PASS |
| USD_CHF | PASS | PASS |
| USD_JPY | PASS | PASS |
| ALL | PASS | PASS |

## 2. Stability over time (% by calendar quarter, all pairs)
| close_time | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| 2022Q4 | 26.3 | 50.5 | 23.2 |
| 2023Q1 | 26.3 | 46.0 | 27.7 |
| 2023Q2 | 39.6 | 28.7 | 31.7 |
| 2023Q3 | 32.8 | 39.0 | 28.2 |
| 2023Q4 | 40.4 | 39.1 | 20.5 |
| 2024Q1 | 32.1 | 32.6 | 35.4 |
| 2024Q2 | 34.6 | 37.4 | 27.9 |
| 2024Q3 | 52.2 | 34.6 | 13.2 |
| 2024Q4 | 37.0 | 50.9 | 12.1 |
| 2025Q1 | 33.5 | 53.6 | 13.0 |
| 2025Q2 | 24.2 | 57.9 | 17.9 |
| 2025Q3 | 32.8 | 38.5 | 28.7 |
| 2025Q4 | 39.8 | 33.2 | 27.0 |
| 2026Q1 | 38.2 | 43.4 | 18.4 |
| 2026Q2 | 35.5 | 30.8 | 33.7 |
| 2026Q3 | 51.9 | 22.1 | 26.0 |
| 2026Q4 | 33.3 | 41.7 | 25.0 |

## 3. Transition matrices (row = from, % to)
### Daily sampling (every timestamp)
Self-transition here is inflated by the ~80% forward-window overlap (spec 6.1).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 81.1 | 12.9 | 6.0 |
| NEUTRAL | 11.4 | 82.3 | 6.3 |
| CONSOLIDATION | 9.9 | 9.6 | 80.5 |

### Stride-H sampling (H=5, non-overlapping windows)
Self-transition target 65-85% applies to this scheme only (spec 6.1).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 38.9 | 38.1 | 23.0 |
| NEUTRAL | 35.6 | 44.9 | 19.5 |
| CONSOLIDATION | 37.3 | 32.0 | 30.7 |

## 4. Dwell time (bars per uninterrupted run)
| regime | runs | mean | median | p90 |
|---|---|---|---|---|
| STRONG_MOMENTUM | 864 | 5.3 | 5.0 | 10.0 |
| NEUTRAL | 881 | 5.6 | 4.0 | 11.0 |
| CONSOLIDATION | 593 | 5.1 | 4.0 | 10.0 |

## 5. Threshold sensitivity
Share of valid labels that change when one threshold is perturbed (others fixed). Percentile thresholds are moved by 5 points because +/-20% would leave the 0-100 range. High values mean the labels are unstable around that threshold.
| parameter | value | % labels changed | % NEUTRAL |
|---|---|---|---|
| er_trend | 0.28 (-20%) | 0.9 | 38.6 |
| er_trend | 0.42 (+20%) | 1.5 | 41.0 |
| d_trend | 0.8 (-20%) | 10.6 | 29.7 |
| d_trend | 1.2 (+20%) | 9.0 | 48.0 |
| vp_low | 35 (-5 pts) | 3.0 | 42.3 |
| vp_low | 45 (+5 pts) | 2.7 | 37.0 |
| d_consol | 0.6 (-20%) | 5.0 | 44.2 |
| d_consol | 0.9 (+20%) | 4.6 | 35.5 |
| r_consol | 1.92 (-20%) | 4.2 | 43.1 |
| r_consol | 2.88 (+20%) | 1.1 | 38.7 |

## 7. Agreement with the production MC snapshot regimes
Rows compared: 414 | agreement: 39.6% (both sides normalised via clean_regime)
Rows = new label, columns = MC snapshot regime (counts).
| label | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 62 | 75 | 0 |
| NEUTRAL | 90 | 100 | 0 |
| CONSOLIDATION | 30 | 55 | 2 |

## 8. Manual spot-check
`spot_check_sample.csv` holds 50 stratified random rows. Fill `reviewer_agrees` (y/n) against the chart; acceptance target is >= 80% agreement (spec section 9).
