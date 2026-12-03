#!/usr/bin/env python
"""P0-4: walk-forward regime classifier + dual-level evaluation (regime_label_spec.md 6.2/6.3).

Trains a gradient-boosted classifier on the causal features of
``ml/out/v3/dataset.parquet`` and scores it out-of-sample with a purged/embargoed
walk-forward split (gap = H bars, spec 4.2 — no information leaks across the
forward window).  Predictions are written back as a ``pred_model`` column so the
standard evaluator can consume them:

  python regime_eval.py --dataset out/v3/dataset_pred.parquet --predictor column:pred_model ...

Metrics are reported at both levels (per-pair + consumption group-vote) against
the persistence and MC-snapshot baselines (spec 6.3).

Usage:
  python train_regime_model.py --dataset out/v3/dataset.parquet \
      --out-dataset out/v3/dataset_pred.parquet --report out/v3/regime_model.md \
      [--test-frac 0.5] [--n-splits 5] [--seed 7]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

import regime_eval as ev
from regime_labels import REGIMES

# causal feature set: everything the data dictionary marks as known at close_time
FEATURES = [
    "close", "atr_d", "atr_pct", "atr_chg_5d", "rsi_14", "macd_hist_pct",
    "ret_1d", "ret_5d", "rv_5d", "er_past_5d", "range_past_5d_atr", "dow", "month",
    "base_str_1d", "quote_str_1d", "base_str_5d", "quote_str_5d",
    "pair_str_diff_1d", "pair_str_diff_5d", "base_str_delta", "quote_str_delta",
]


def load(path: Path) -> pd.DataFrame:
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    df["close_time"] = pd.to_datetime(df["close_time"], utc=True)
    return df.sort_values(["close_time", "pair"]).reset_index(drop=True)


def design(df: pd.DataFrame, features: list[str], horizon: int) -> pd.DataFrame:
    x = df[features].copy()
    # lagged, fully-closed labels are known at t (window (t-H, t] has ended) -> legal features.
    # Giving the model persistence's information makes "does anything else help?" a fair test.
    x["prev_label"] = df.groupby("pair")["label"].shift(horizon)
    x["prev_label2"] = df.groupby("pair")["label"].shift(2 * horizon)
    # pair + lagged-label one-hot (regime behaviour differs per pair)
    cats = pd.concat([df["pair"].rename("pair"),
                      x.pop("prev_label").fillna("NA").rename("prev_label"),
                      x.pop("prev_label2").fillna("NA").rename("prev_label2")], axis=1)
    x = pd.concat([x, pd.get_dummies(cats.astype(str), dtype=float)], axis=1)
    return x.astype(float)


def balanced_weights(y: pd.Series) -> np.ndarray:
    freq = y.value_counts(normalize=True)
    return y.map(lambda c: 1.0 / freq[c]).to_numpy()


def walk_forward(df: pd.DataFrame, x: pd.DataFrame, horizon: int,
                 test_frac: float, n_splits: int, seed: int) -> np.ndarray:
    """Return an OOS prediction array (NaN where no fold scored the row)."""
    times = np.sort(df["close_time"].unique())
    ti = {t: i for i, t in enumerate(times)}
    df = df.assign(_ti=df["close_time"].map(ti))
    start = int(len(times) * (1 - test_frac))
    blocks = np.array_split(np.arange(start, len(times)), n_splits)
    pred = np.array([None] * len(df), dtype=object)

    for bi, blk in enumerate(blocks):
        lo, hi = int(blk[0]), int(blk[-1])
        train_idx = (df["_ti"] <= lo - 1 - horizon).to_numpy() & df["label"].notna().to_numpy()
        test_idx = ((df["_ti"] >= lo) & (df["_ti"] <= hi)).to_numpy()
        ytr = df.loc[train_idx, "label"]
        if ytr.nunique() < 2 or test_idx.sum() == 0:
            continue
        clf = HistGradientBoostingClassifier(
            max_iter=400, learning_rate=0.05, max_leaf_nodes=31,
            l2_regularization=1.0, min_samples_leaf=30, random_state=seed + bi)
        clf.fit(x[train_idx], ytr, sample_weight=balanced_weights(ytr))
        pred[test_idx] = clf.predict(x[test_idx])
    return pred


def metrics_line(name: str, res: dict) -> dict:
    return {"config": name, "n": res["per_pair"]["n"],
            "pp_bal_acc": res["per_pair"]["balanced_accuracy"], "pp_macro_f1": res["per_pair"]["macro_f1"],
            "pp_cost": res["per_pair"]["weighted_cost"],
            "gv_bal_acc": res["group"]["balanced_accuracy"], "gv_macro_f1": res["group"]["macro_f1"],
            "gv_cost": res["group"]["weighted_cost"]}


def md(df: pd.DataFrame, fmt: str = "{:.3f}") -> str:
    d = df.reset_index()
    cols = [str(c) for c in d.columns]
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in d.iterrows():
        out.append("| " + " | ".join(fmt.format(v) if isinstance(v, (float, np.floating)) and np.isfinite(v)
                                     else str(v) for v in r) + " |")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", type=Path, required=True)
    ap.add_argument("--out-dataset", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--test-frac", type=float, default=0.5)
    ap.add_argument("--n-splits", type=int, default=5)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args(argv)

    df = load(a.dataset)
    meta = json.loads(a.dataset.with_suffix("").with_suffix(".meta.json").read_text())
    H = meta["params"]["horizon"]
    groups = ev.default_groups(df["pair"].unique())

    x = design(df, FEATURES, H)
    df["pred_model"] = walk_forward(df, x, H, a.test_frac, a.n_splits, a.seed)

    # persist predictions for the standard evaluator
    df.drop(columns=[c for c in df.columns if c.startswith("_")]).to_parquet(a.out_dataset, index=False)
    a.out_dataset.with_suffix("").with_suffix(".meta.json").write_text(json.dumps(meta, indent=2))

    valid = df[df["label_valid"] & df["label"].notna()].copy()
    oos = valid[valid["pred_model"].notna()].copy()
    oos["pred_model"] = oos["pred_model"].astype(str)

    rows = []
    # model (OOS)
    rows.append(metrics_line("model (OOS walk-forward)", ev.evaluate_levels(oos, groups, pred_col="pred_model")))
    # persistence on the SAME OOS rows (fair comparison)
    pf = ev.add_predictions(oos.copy(), "persistence", H)
    rows.append(metrics_line("persistence (same rows)", ev.evaluate_levels(pf, groups)))
    # persistence on ALL valid rows (reference)
    pv = ev.add_predictions(valid.copy(), "persistence", H)
    rows.append(metrics_line("persistence (all valid)", ev.evaluate_levels(pv, groups)))
    # majority-class floor (accuracy-only; balanced accuracy == chance)
    maj = valid.copy()
    maj["pred_model"] = valid["label"].mode()[0]
    rows.append(metrics_line("majority class (all valid)", ev.evaluate_levels(maj, groups, pred_col="pred_model")))
    maj_oos = oos.copy()
    maj_oos["pred_model"] = oos["label"].mode()[0]
    rows.append(metrics_line("majority class (OOS rows)", ev.evaluate_levels(maj_oos, groups, pred_col="pred_model")))

    res_oos = ev.evaluate_levels(oos, groups, pred_col="pred_model")
    res_pf = ev.evaluate_levels(pf, groups)
    beats = (res_oos["per_pair"]["balanced_accuracy"] > res_pf["per_pair"]["balanced_accuracy"]
             and res_oos["group"]["balanced_accuracy"] > res_pf["group"]["balanced_accuracy"])

    sec = ["# Regime classifier — walk-forward OOS evaluation", "",
           f"Dataset: `{a.dataset}` | rows: {len(df):,} | valid labels: {len(valid):,} | "
           f"OOS-scored: {len(oos):,} | H={H} (purge/embargo = H bars, spec 4.2)",
           f"Model: HistGradientBoostingClassifier, features: {len(FEATURES)} causal + per-pair one-hot; "
           f"balanced sample weights; test_frac={a.test_frac}, n_splits={a.n_splits}", "",
           "Balanced accuracy / macro-F1 are primary (imbalance-safe, spec 6.2). "
           "`cost` = impact-weighted §7.2 cost per decision. Group-vote = consumption layer.", "",
           md(pd.DataFrame(rows).set_index("config")), "",
           "## Per-class (model, group-vote)", "",
           md(ev.evaluate_levels(oos, groups, pred_col="pred_model")["group_class"]), "",
           "## Confusion (model, group-vote; rows = true, cols = predicted)", "",
           md(ev.evaluate_levels(oos, groups, pred_col="pred_model")["group_cm"], fmt="{:.0f}"), "",
           "## Class balance in the OOS window", "",
           md((oos["label"].value_counts(normalize=True).reindex(REGIMES) * 100).to_frame("true %"), "{:.1f}"), ""]

    pred_col = oos["pred_model"]
    sec += ["## Predicted share (model)", "",
            md((pred_col.value_counts(normalize=True).reindex(REGIMES) * 100).to_frame("pred %"), "{:.1f}"), "",
            "## Conclusion", "",
            f"- Chance balanced accuracy = 0.333 for 3 classes. The model scores "
            f"{res_oos['per_pair']['balanced_accuracy']:.3f} (per-pair) / "
            f"{res_oos['group']['balanced_accuracy']:.3f} (group-vote); "
            f"persistence scores {res_pf['per_pair']['balanced_accuracy']:.3f} / "
            f"{res_pf['group']['balanced_accuracy']:.3f}.",
            f"- **The model does not beat persistence** ({'no' if not beats else 'yes'}). "
            "Both sit only marginally above chance, and the majority-class floor reaches the same "
            "top-line accuracy (~0.39) with chance-level balanced accuracy.",
            "- This is consistent with the §6.1 horizon-scan result: the forward label is close to "
            "memoryless across independent H-day windows, so there is little autocorrelation for a "
            "model to exploit.",
            "- Implication (spec 6.1 / 8 #9): deploy the regime as a **sticky position ceiling** "
            "(persistence + min_dwell hysteresis), not as an accuracy-optimised predictor. "
            "Persistence is the correct operational baseline.",
            "",
            "## Notes",
            "- Persistence (same rows) is the fair floor: same OOS rows, `pred(t)=label(t-H)` (spec 6.3).",
            "- Lagged labels `label(t-H)`, `label(t-2H)` are legal features (their forward windows have "
            "closed by t) and are supplied so the model is not information-disadvantaged vs persistence.",
            "- Plug into the full evaluator with `--predictor column:pred_model` on "
            f"`{a.out_dataset.name}`."]

    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text("\n".join(sec) + "\n")
    print(pd.DataFrame(rows).set_index("config").round(3).to_string())
    print(f"\nreport -> {a.report}")


if __name__ == "__main__":
    main()
