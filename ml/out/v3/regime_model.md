# Regime classifier — walk-forward OOS evaluation

Dataset: `out/v3/dataset.parquet` | rows: 15,600 | valid labels: 12,540 | OOS-scored: 7,728 | H=5 (purge/embargo = H bars, spec 4.2)
Model: HistGradientBoostingClassifier, features: 21 causal + per-pair one-hot; balanced sample weights; test_frac=0.5, n_splits=5

Balanced accuracy / macro-F1 are primary (imbalance-safe, spec 6.2). `cost` = impact-weighted §7.2 cost per decision. Group-vote = consumption layer.

| config | n | pp_bal_acc | pp_macro_f1 | pp_cost | gv_bal_acc | gv_macro_f1 | gv_cost |
|---|---|---|---|---|---|---|---|
| model (OOS walk-forward) | 7728 | 0.351 | 0.349 | 1.375 | 0.357 | 0.354 | 1.292 |
| persistence (same rows) | 7668 | 0.386 | 0.386 | 1.285 | 0.403 | 0.403 | 1.212 |
| persistence (all valid) | 12480 | 0.379 | 0.379 | 1.342 | 0.378 | 0.378 | 1.318 |
| majority class (all valid) | 12540 | 0.333 | 0.189 | 0.846 | 0.333 | 0.191 | 0.829 |
| majority class (OOS rows) | 7728 | 0.333 | 0.192 | 0.812 | 0.333 | 0.195 | 0.790 |

## Per-class (model, group-vote)

| index | precision | recall | f1 | support |
|---|---|---|---|---|
| STRONG_MOMENTUM | 0.413 | 0.490 | 0.448 | 736 |
| NEUTRAL | 0.437 | 0.428 | 0.433 | 801 |
| CONSOLIDATION | 0.220 | 0.152 | 0.180 | 395 |

## Confusion (model, group-vote; rows = true, cols = predicted)

| true | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 361 | 282 | 93 |
| NEUTRAL | 338 | 343 | 120 |
| CONSOLIDATION | 175 | 160 | 60 |

## Class balance in the OOS window

| label | true % |
|---|---|
| STRONG_MOMENTUM | 37.8 |
| NEUTRAL | 40.5 |
| CONSOLIDATION | 21.7 |

## Predicted share (model)

| pred_model | pred % |
|---|---|
| STRONG_MOMENTUM | 45.9 |
| NEUTRAL | 36.9 |
| CONSOLIDATION | 17.2 |

## Conclusion

- Chance balanced accuracy = 0.333 for 3 classes. The model scores 0.351 (per-pair) / 0.357 (group-vote); persistence scores 0.386 / 0.403.
- **The model does not beat persistence** (no). Both sit only marginally above chance, and the majority-class floor reaches the same top-line accuracy (~0.39) with chance-level balanced accuracy.
- This is consistent with the §6.1 horizon-scan result: the forward label is close to memoryless across independent H-day windows, so there is little autocorrelation for a model to exploit.
- Implication (spec 6.1 / 8 #9): deploy the regime as a **sticky position ceiling** (persistence + min_dwell hysteresis), not as an accuracy-optimised predictor. Persistence is the correct operational baseline.

## Notes
- Persistence (same rows) is the fair floor: same OOS rows, `pred(t)=label(t-H)` (spec 6.3).
- Lagged labels `label(t-H)`, `label(t-2H)` are legal features (their forward windows have closed by t) and are supplied so the model is not information-disadvantaged vs persistence.
- Plug into the full evaluator with `--predictor column:pred_model` on `dataset_pred.parquet`.
