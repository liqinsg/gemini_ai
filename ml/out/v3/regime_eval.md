# Regime evaluation report

Dataset: `out/v3/dataset.parquet` | pairs: 12 | valid rows: 12,540 | range: 2022-11-18 -> 2026-11-27
Predictor: `persistence` | H=5 bars | groups: JPY=4, USD=4, CHF=1

### Predictor `persistence` — daily sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 12480 | 0.390 | 0.379 | 0.379 | 1.342 |
| group-vote | 3120 | 0.396 | 0.378 | 0.378 | 1.318 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.420 | 0.419 | 0.420 | 1152 |
| NEUTRAL | 0.447 | 0.450 | 0.448 | 1248 |
| CONSOLIDATION | 0.266 | 0.265 | 0.266 | 720 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 483 | 420 | 249 |
| NEUTRAL | 410 | 561 | 277 |
| CONSOLIDATION | 256 | 273 | 191 |

### Predictor `persistence` — stride-H (H=5) sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 2496 | 0.393 | 0.382 | 0.382 | 1.332 |
| group-vote | 624 | 0.394 | 0.376 | 0.376 | 1.301 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.412 | 0.410 | 0.411 | 244 |
| NEUTRAL | 0.438 | 0.441 | 0.440 | 247 |
| CONSOLIDATION | 0.280 | 0.278 | 0.279 | 133 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 100 | 95 | 49 |
| NEUTRAL | 92 | 109 | 46 |
| CONSOLIDATION | 51 | 45 | 37 |

## MC snapshot baseline
Rows aligned to a static MC regime: 414. Here the *prediction* is the existing MC snapshot value (spec 6.3); the confusion shows where our labels disagree with production.

### Labels vs static MC snapshot — daily sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 414 | 0.396 | 0.334 | 0.303 | 1.171 |
| group-vote | 138 | 0.420 | 0.346 | 0.308 | 1.094 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.393 | 0.449 | 0.419 | 49 |
| NEUTRAL | 0.439 | 0.590 | 0.503 | 61 |
| CONSOLIDATION | 0.000 | 0.000 | 0.000 | 28 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 22 | 27 | 0 |
| NEUTRAL | 25 | 36 | 0 |
| CONSOLIDATION | 9 | 19 | 0 |

## Summary — balanced accuracy / macro-F1 (primary), accuracy, weighted cost
Balanced accuracy and macro-F1 are the primary metrics (imbalance-safe, spec 5.2). Persistence self-transition is inflated under daily sampling by the ~80% window overlap — read the stride-H rows (spec 4.2 / 6.1).
| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| persistence / daily / per-pair | 12480 | 0.390 | 0.379 | 0.379 | 1.342 |
| persistence / daily / group-vote | 3120 | 0.396 | 0.378 | 0.378 | 1.318 |
| persistence / stride-H (H=5) / per-pair | 2496 | 0.393 | 0.382 | 0.382 | 1.332 |
| persistence / stride-H (H=5) / group-vote | 624 | 0.394 | 0.376 | 0.376 | 1.301 |
| MC snapshot / daily / per-pair | 414 | 0.396 | 0.334 | 0.303 | 1.171 |
| MC snapshot / daily / group-vote | 138 | 0.420 | 0.346 | 0.308 | 1.094 |

## Notes
- Group-vote replicates `_get_group_mc_regime`: missing pair → skipped; blank → NEUTRAL; tie → regime first encountered in declared pair order (insertion order).
- Weighted cost uses the spec 7.2 impact matrix (a false STRONG_MOMENTUM in a true CONSOLIDATION costs 4; the reverse costs 1).
- Plug a trained model in with `--predictor column:<name>` once a prediction column exists.
