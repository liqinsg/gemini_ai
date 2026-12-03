# Regime evaluation report

Dataset: `out/weekly/dataset.parquet` | pairs: 12 | valid rows: 2,496 | range: 2022-11-14 -> 2026-11-02
Predictor: `persistence` | H=5 bars | groups: JPY=4, USD=4, CHF=1

### Predictor `persistence` — daily sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 2436 | 0.556 | 0.355 | 0.355 | 0.678 |
| group-vote | 609 | 0.562 | 0.537 | 0.537 | 0.657 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.432 | 0.430 | 0.431 | 235 |
| NEUTRAL | 0.643 | 0.644 | 0.644 | 374 |
| CONSOLIDATION | 0.000 | 0.000 | 0.000 | 0 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 101 | 134 | 0 |
| NEUTRAL | 133 | 241 | 0 |
| CONSOLIDATION | 0 | 0 | 0 |

### Predictor `persistence` — stride-H (H=5) sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 492 | 0.573 | 0.366 | 0.366 | 0.654 |
| group-vote | 123 | 0.577 | 0.556 | 0.556 | 0.634 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.458 | 0.458 | 0.458 | 48 |
| NEUTRAL | 0.653 | 0.653 | 0.653 | 75 |
| CONSOLIDATION | 0.000 | 0.000 | 0.000 | 0 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 22 | 26 | 0 |
| NEUTRAL | 26 | 49 | 0 |
| CONSOLIDATION | 0 | 0 | 0 |

## Summary — balanced accuracy / macro-F1 (primary), accuracy, weighted cost
Balanced accuracy and macro-F1 are the primary metrics (imbalance-safe, spec 5.2). Persistence self-transition is inflated under daily sampling by the ~80% window overlap — read the stride-H rows (spec 4.2 / 6.1).
| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| persistence / daily / per-pair | 2436 | 0.556 | 0.355 | 0.355 | 0.678 |
| persistence / daily / group-vote | 609 | 0.562 | 0.537 | 0.537 | 0.657 |
| persistence / stride-H (H=5) / per-pair | 492 | 0.573 | 0.366 | 0.366 | 0.654 |
| persistence / stride-H (H=5) / group-vote | 123 | 0.577 | 0.556 | 0.556 | 0.634 |

## Notes
- Group-vote replicates `_get_group_mc_regime`: missing pair → skipped; blank → NEUTRAL; tie → regime first encountered in declared pair order (insertion order).
- Weighted cost uses the spec 7.2 impact matrix (a false STRONG_MOMENTUM in a true CONSOLIDATION costs 4; the reverse costs 1).
- Plug a trained model in with `--predictor column:<name>` once a prediction column exists.
