# Regime evaluation report

Dataset: `out/dataset.parquet` | pairs: 12 | valid rows: 12,540 | range: 2022-11-18 -> 2026-11-27
Predictor: `persistence` | H=5 bars | groups: JPY=4, USD=4, CHF=1

### Predictor `persistence` — daily sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 12480 | 0.534 | 0.342 | 0.342 | 0.728 |
| group-vote | 3120 | 0.575 | 0.349 | 0.349 | 0.648 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.365 | 0.364 | 0.365 | 1032 |
| NEUTRAL | 0.683 | 0.684 | 0.683 | 2073 |
| CONSOLIDATION | 0.000 | 0.000 | 0.000 | 15 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 376 | 651 | 5 |
| NEUTRAL | 646 | 1417 | 10 |
| CONSOLIDATION | 7 | 8 | 0 |

### Predictor `persistence` — stride-H (H=5) sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 2496 | 0.531 | 0.351 | 0.351 | 0.735 |
| group-vote | 624 | 0.553 | 0.342 | 0.342 | 0.686 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.369 | 0.367 | 0.368 | 218 |
| NEUTRAL | 0.658 | 0.659 | 0.658 | 402 |
| CONSOLIDATION | 0.000 | 0.000 | 0.000 | 4 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 80 | 136 | 2 |
| NEUTRAL | 135 | 265 | 2 |
| CONSOLIDATION | 2 | 2 | 0 |

## MC snapshot baseline
Rows aligned to a static MC regime: 414. Here the *prediction* is the existing MC snapshot value (spec 6.3); the confusion shows where our labels disagree with production.

### Labels vs static MC snapshot — daily sampling
per-pair model output vs group-vote consumption

| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| per-pair | 414 | 0.514 | 0.332 | 0.325 | 0.800 |
| group-vote | 138 | 0.572 | 0.541 | 0.531 | 0.696 |

**Per-class (group-vote)**
| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.339 | 0.463 | 0.392 | 41 |
| NEUTRAL | 0.732 | 0.619 | 0.670 | 97 |
| CONSOLIDATION | 0.000 | 0.000 | 0.000 | 0 |

**Confusion (group-vote, counts; rows = true, cols = predicted)**
| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 19 | 22 | 0 |
| NEUTRAL | 37 | 60 | 0 |
| CONSOLIDATION | 0 | 0 | 0 |

## Summary — balanced accuracy / macro-F1 (primary), accuracy, weighted cost
Balanced accuracy and macro-F1 are the primary metrics (imbalance-safe, spec 5.2). Persistence self-transition is inflated under daily sampling by the ~80% window overlap — read the stride-H rows (spec 4.2 / 6.1).
| level | n | accuracy | balanced_accuracy | macro_f1 | weighted_cost |
|---|---|---|---|---|---|
| persistence / daily / per-pair | 12480 | 0.534 | 0.342 | 0.342 | 0.728 |
| persistence / daily / group-vote | 3120 | 0.575 | 0.349 | 0.349 | 0.648 |
| persistence / stride-H (H=5) / per-pair | 2496 | 0.531 | 0.351 | 0.351 | 0.735 |
| persistence / stride-H (H=5) / group-vote | 624 | 0.553 | 0.342 | 0.342 | 0.686 |
| MC snapshot / daily / per-pair | 414 | 0.514 | 0.332 | 0.325 | 0.800 |
| MC snapshot / daily / group-vote | 138 | 0.572 | 0.541 | 0.531 | 0.696 |

## Notes
- Group-vote replicates `_get_group_mc_regime`: missing pair → skipped; blank → NEUTRAL; tie → regime first encountered in declared pair order (insertion order).
- Weighted cost uses the spec 7.2 impact matrix (a false STRONG_MOMENTUM in a true CONSOLIDATION costs 4; the reverse costs 1).
- Plug a trained model in with `--predictor column:<name>` once a prediction column exists.
