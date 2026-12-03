# Regime evaluation report

Dataset: `out/weekly/v3/dataset.parquet` | pairs: 12 | valid rows: 2,496 | range: 2022-11-14 -> 2026-11-02
Predictor: `persistence` | H=5 bars | groups: JPY=4, USD=4, CHF=1

### Predictor `persistence` — daily sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 2436 | 0.420 | 0.406 | 0.406 | 1.256 |
| group-vote | 609 | 0.424 | 0.397 | 0.397 | 1.305 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.477 | 0.473 | 0.475 | 264 |
| NEUTRAL | 0.459 | 0.461 | 0.460 | 217 |
| CONSOLIDATION | 0.256 | 0.258 | 0.257 | 128 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 125 | 78 | 61 |
| NEUTRAL | 82 | 100 | 35 |
| CONSOLIDATION | 55 | 40 | 33 |

### Predictor `persistence` — stride-H (H=5) sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 492 | 0.425 | 0.408 | 0.407 | 1.244 |
| group-vote | 123 | 0.455 | 0.403 | 0.403 | 1.187 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.509 | 0.509 | 0.509 | 53 |
| NEUTRAL | 0.510 | 0.510 | 0.510 | 49 |
| CONSOLIDATION | 0.190 | 0.190 | 0.190 | 21 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 27 | 15 | 11 |
| NEUTRAL | 18 | 25 | 6 |
| CONSOLIDATION | 8 | 9 | 4 |

## Summary — balanced accuracy / macro-F1 (primary), accuracy, weighted cost
Balanced accuracy and macro-F1 are the primary metrics (imbalance-safe, spec 5.2). Persistence self-transition is inflated under daily sampling by the ~80% window overlap — read the stride-H rows (spec 4.2 / 6.1).
| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| persistence / daily / per-pair | 2436 | 0.420 | 0.406 | 0.406 | 1.256 |
| persistence / daily / group-vote | 609 | 0.424 | 0.397 | 0.397 | 1.305 |
| persistence / stride-H (H=5) / per-pair | 492 | 0.425 | 0.408 | 0.407 | 1.244 |
| persistence / stride-H (H=5) / group-vote | 123 | 0.455 | 0.403 | 0.403 | 1.187 |

## Notes
- Group-vote replicates `_get_group_mc_regime`: missing pair → skipped; blank → NEUTRAL; tie → regime first encountered in declared pair order (insertion order).
- Weighted cost uses the spec 7.2 impact matrix (a false STRONG_MOMENTUM in a true CONSOLIDATION costs 4; the reverse costs 1).
- Plug a trained model in with `--predictor column:<name>` once a prediction column exists.
