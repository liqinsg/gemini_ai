#!/usr/bin/env python
"""P0-4 / Phase-1: dual-level regime evaluation + baselines (regime_label_spec.md).

Sections implemented:
  * 6.2 dual-level metrics  — per-pair vs consumption-group majority vote
  * 6.3 baselines           — persistence (daily + stride-H) and MC snapshot alignment
  * 7.2 impact-weighted cost matrix

The group vote replicates ``scheduled_runner_v3._get_group_mc_regime`` EXACTLY:
pairs with no MC item are skipped (``None``); a present-but-blank value ("") is
normalised to NEUTRAL and IS counted; on an equal count ``Counter(...).most_common(1)[0]``
returns the regime FIRST inserted while iterating the group in pair order
(insertion order, NOT lexicographic).

Usage:
  python regime_eval.py --dataset out/dataset.parquet --out out/regime_eval.md \
      [--groups groups.json] [--static-regimes mc_history.csv] \
      [--predictor persistence|label|column:<name>] [--params-json params.json]

  --groups          JSON {"JPY": ["USD_JPY", ...], ...}; default = quote-ccy groups
                    (JPY/USD/CHF) derived from the pairs present in the dataset.
  --static-regimes  CSV ``timestamp, mc_regime [, pair]`` — history of MC snapshot values.
  --predictor       "persistence" (default; next regime = regime H bars ago), "label"
                    (identity — sanity/upper bound) or "column:<name>" (a model output column).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from regime_labels import REGIMES, clean_regime  # noqa: F401  (re-exported)

NO_MC_DATA = "NO_MC_DATA"
DEFAULT_GROUP_CCYS = ("JPY", "USD", "CHF")

# spec 7.2 — impact-weighted cost matrix, rows = true, cols = predicted
COST = {
    "STRONG_MOMENTUM": {"STRONG_MOMENTUM": 0, "NEUTRAL": 1, "CONSOLIDATION": 3},
    "NEUTRAL":         {"STRONG_MOMENTUM": 2, "NEUTRAL": 0, "CONSOLIDATION": 2},
    "CONSOLIDATION":   {"STRONG_MOMENTUM": 4, "NEUTRAL": 2, "CONSOLIDATION": 0},
}
EMPTY = {"n": 0, "accuracy": float("nan"), "balanced_accuracy": float("nan"),
         "macro_f1": float("nan"), "weighted_cost": float("nan")}


# --------------------------------------------------------------------------- #
# Vote logic — exact mirror of scheduled_runner_v3
# --------------------------------------------------------------------------- #
def group_vote(regimes_in_order) -> str:
    """Majority vote over a group, mirroring ``_get_group_mc_regime``.

    ``None`` marks a pair with no MC item → skipped (never counted). Any other
    value is normalised with :func:`clean_regime`. Ties resolve to the regime
    first inserted (Counter insertion order).
    """
    regimes = [clean_regime(r) for r in regimes_in_order if r is not None]
    if not regimes:
        return NO_MC_DATA
    return Counter(regimes).most_common(1)[0][0]


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def confusion(y_true, y_pred) -> pd.DataFrame:
    y_true, y_pred = pd.Series(list(y_true), name="true"), pd.Series(list(y_pred), name="pred")
    return pd.crosstab(y_true, y_pred).reindex(index=list(REGIMES), columns=list(REGIMES), fill_value=0)


def _prf(y_true, y_pred) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]:
    cm = confusion(y_true, y_pred).to_numpy(float)
    tp = np.diag(cm)
    support = cm.sum(axis=1)
    predicted = cm.sum(axis=0)
    recall = np.divide(tp, support, out=np.zeros_like(tp), where=support > 0)
    precision = np.divide(tp, predicted, out=np.zeros_like(tp), where=predicted > 0)
    denom = precision + recall
    f1 = np.divide(2 * precision * recall, denom, out=np.zeros_like(tp), where=denom > 0)
    return precision, recall, f1, support, int(cm.sum())


def weighted_cost(y_true, y_pred) -> float:
    """Mean impact-weighted cost per decision (spec 7.2). 0 = perfect policy match."""
    pairs = [(t, p) for t, p in zip(y_true, y_pred) if t in COST and p in COST[t]]
    return float(np.mean([COST[t][p] for t, p in pairs])) if pairs else float("nan")


def classification_metrics(y_true, y_pred) -> dict:
    """Balanced accuracy / macro-F1 (primary, imbalance-safe) + accuracy + weighted cost."""
    _, recall, f1, support, n = _prf(y_true, y_pred)
    if n == 0:
        return dict(EMPTY)
    present = support > 0
    return {
        "n": n,
        "accuracy": float(recall[present].dot(support[present]) / support[present].sum()),
        "balanced_accuracy": float(recall[present].mean()),
        "macro_f1": float(f1[present].mean()),
        "weighted_cost": weighted_cost(y_true, y_pred),
    }


def per_class_table(y_true, y_pred) -> pd.DataFrame:
    precision, recall, f1, support, _ = _prf(y_true, y_pred)
    return pd.DataFrame({"precision": precision, "recall": recall, "f1": f1,
                         "support": support.astype(int)}, index=list(REGIMES))


# --------------------------------------------------------------------------- #
# Predictions / sampling
# --------------------------------------------------------------------------- #
def add_predictions(long: pd.DataFrame, predictor: str, horizon: int) -> pd.DataFrame:
    """Attach a ``pred`` column. Persistence at t = label(t - H): that label's forward
    window (t-H, t] has already closed by t, so the value is known at t (no leakage)."""
    long = long.sort_values(["pair", "close_time"]).reset_index(drop=True)
    if predictor == "persistence":
        long["pred"] = long.groupby("pair")["label"].shift(horizon)
    elif predictor == "label":
        long["pred"] = long["label"]
    elif predictor.startswith("column:"):
        col = predictor.split(":", 1)[1]
        if col not in long.columns:
            raise SystemExit(f"--predictor column:{col}: dataset has no column {col!r}")
        long["pred"] = long[col]
    else:
        raise SystemExit(f"unknown --predictor {predictor!r}")
    return long


def stride_frame(v: pd.DataFrame, stride: int) -> pd.DataFrame:
    """One independent window every ``stride`` bars per pair (spec 4.2)."""
    return v[v.groupby("pair").cumcount() % stride == 0].copy()


# --------------------------------------------------------------------------- #
# Dual-level evaluation
# --------------------------------------------------------------------------- #
def group_vote_table(long: pd.DataFrame, groups: dict, true_col: str, pred_col: str) -> pd.DataFrame:
    """Per (group, timestamp): majority vote of ``true_col`` and of ``pred_col`` over the
    pairs of the group that have BOTH values present — the group is iterated in declared
    pair order so tie-breaking matches the shipped consumption layer."""
    present = set(long["pair"].unique())
    rows = []
    for g, pairs in groups.items():
        pairs = [p for p in pairs if p in present]
        if not pairs:
            continue
        sub = long[long["pair"].isin(pairs)]
        piv_t = sub.pivot_table(index="close_time", columns="pair", values=true_col, aggfunc="first").reindex(columns=pairs)
        piv_p = sub.pivot_table(index="close_time", columns="pair", values=pred_col, aggfunc="first").reindex(columns=pairs)
        both = piv_t.notna() & piv_p.notna()
        for t in piv_t.index:
            mask = both.loc[t].to_numpy(bool)
            if not mask.any():
                continue
            sp = [p for p, m in zip(pairs, mask) if m]
            rows.append((g, t, group_vote([piv_t.at[t, p] for p in sp]),
                         group_vote([piv_p.at[t, p] for p in sp])))
    return pd.DataFrame(rows, columns=["group", "close_time", true_col, pred_col])


def evaluate_levels(long: pd.DataFrame, groups: dict, true_col: str = "label", pred_col: str = "pred") -> dict:
    usable = long.dropna(subset=[true_col, pred_col])
    gt = group_vote_table(long, groups, true_col, pred_col)
    return {
        "per_pair": classification_metrics(usable[true_col], usable[pred_col]),
        "per_pair_cm": confusion(usable[true_col], usable[pred_col]),
        "per_pair_class": per_class_table(usable[true_col], usable[pred_col]),
        "group": classification_metrics(gt[true_col], gt[pred_col]) if len(gt) else dict(EMPTY),
        "group_cm": confusion(gt[true_col], gt[pred_col]) if len(gt) else confusion([], []),
        "group_class": per_class_table(gt[true_col], gt[pred_col]) if len(gt) else per_class_table([], []),
        "group_rows": gt,
    }


# --------------------------------------------------------------------------- #
# Groups / static MC alignment / IO
# --------------------------------------------------------------------------- #
def default_groups(pairs, ccys=DEFAULT_GROUP_CCYS) -> dict:
    pairs = sorted({str(p).upper() for p in pairs})
    groups = {}
    for c in ccys:
        g = [p for p in pairs if p.endswith(f"_{c}")]
        if g:
            groups[c] = g
    if not groups:                                  # no JPY/USD/CHF quotes → single group
        groups = {"ALL": pairs}
    return groups


def load_groups(path: Path) -> dict:
    g = json.loads(Path(path).read_text())
    return {str(k): [str(p).upper() for p in v] for k, v in g.items()}


def align_static(long: pd.DataFrame, path: Path) -> pd.DataFrame:
    """Backward-join historical MC snapshot regimes (``timestamp, mc_regime [, pair]``)."""
    s = pd.read_csv(path)
    s["timestamp"] = pd.to_datetime(s["timestamp"], utc=True)
    s = s.sort_values("timestamp")
    left = long[["pair", "close_time"]].sort_values("close_time")
    if "pair" in s.columns:
        s = s.assign(pair=s["pair"].str.upper())
        m = pd.merge_asof(left, s.rename(columns={"timestamp": "close_time"}), on="close_time", by="pair")
    else:
        m = pd.merge_asof(left, s.rename(columns={"timestamp": "close_time"}), on="close_time")
    # normalise, but keep merge-misses (NaN) as NaN so rows with no snapshot are excluded
    m["static"] = m["mc_regime"].map(clean_regime).where(m["mc_regime"].notna())
    return long.merge(m[["pair", "close_time", "static"]], on=["pair", "close_time"], how="left")


def read_dataset(path: Path) -> pd.DataFrame:
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    df["close_time"] = pd.to_datetime(df["close_time"], utc=True)
    return df.sort_values(["pair", "close_time"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def md(df: pd.DataFrame, fmt: str = "{:.3f}", index: bool = True) -> str:
    d = df.reset_index() if index else df
    cols = [str(c) for c in d.columns]
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in d.iterrows():
        cells = []
        for v in r:
            if isinstance(v, (float, np.floating)):
                cells.append("" if np.isnan(v) else fmt.format(v))
            else:
                cells.append(str(v))
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def metrics_row(level: str, m: dict) -> dict:
    return {"level": level, "n": m["n"], "accuracy": m["accuracy"],
            "balanced_accuracy": m["balanced_accuracy"], "macro_f1": m["macro_f1"],
            "weighted_cost": m["weighted_cost"]}


def level_block(title: str, res: dict, contrasts: str = "per-pair model output vs group-vote consumption") -> list[str]:
    return [f"### {title}", contrasts, "",
            md(pd.DataFrame([metrics_row("per-pair", res["per_pair"]),
                             metrics_row("group-vote", res["group"])]).set_index("level")), "",
            "**Per-class (group-vote)**", md(res["group_class"]), "",
            "**Confusion (group-vote, counts; rows = true, cols = predicted)**",
            md(res["group_cm"], fmt="{:.0f}"), ""]


def write_report(a, df: pd.DataFrame, p, groups: dict, predictor: str) -> str:
    v = df[df["label_valid"] & df["label"].notna()].copy()
    if v.empty:
        sys.exit("no rows with valid labels")
    H = p.horizon
    sec = ["# Regime evaluation report", "",
           f"Dataset: `{a.dataset}` | pairs: {df['pair'].nunique()} | valid rows: {len(v):,} | "
           f"range: {v['close_time'].min():%Y-%m-%d} -> {v['close_time'].max():%Y-%m-%d}",
           f"Predictor: `{predictor}` | H={H} bars | groups: "
           + ", ".join(f"{g}={len(ps)}" for g, ps in groups.items()), ""]

    v = add_predictions(v, predictor, H)
    summary = []
    for name, frame in (("daily", v), (f"stride-H (H={H})", stride_frame(v, H))):
        res = evaluate_levels(frame, groups)
        sec += level_block(f"Predictor `{predictor}` — {name} sampling", res)
        summary.append(metrics_row(f"{predictor} / {name} / per-pair", res["per_pair"]))
        summary.append(metrics_row(f"{predictor} / {name} / group-vote", res["group"]))

    if a.static_regimes:
        sv = align_static(v, a.static_regimes)
        compared = sv["static"].notna().sum()
        sres = evaluate_levels(sv, groups, true_col="label", pred_col="static")
        sec += [f"## MC snapshot baseline", f"Rows aligned to a static MC regime: {compared:,}. "
                "Here the *prediction* is the existing MC snapshot value (spec 6.3); the "
                "confusion shows where our labels disagree with production.", ""]
        sec += level_block("Labels vs static MC snapshot — daily sampling", sres)
        summary.append(metrics_row("MC snapshot / daily / per-pair", sres["per_pair"]))
        summary.append(metrics_row("MC snapshot / daily / group-vote", sres["group"]))

    sec += ["## Summary — balanced accuracy / macro-F1 (primary), accuracy, weighted cost",
            "Balanced accuracy and macro-F1 are the primary metrics (imbalance-safe, spec 5.2). "
            "Persistence self-transition is inflated under daily sampling by the ~80% window "
            "overlap — read the stride-H rows (spec 4.2 / 6.1).",
            md(pd.DataFrame(summary).set_index("level")), "",
            "## Notes",
            "- Group-vote replicates `_get_group_mc_regime`: missing pair → skipped; blank → NEUTRAL; "
            "tie → regime first encountered in declared pair order (insertion order).",
            "- Weighted cost uses the spec 7.2 impact matrix (a false STRONG_MOMENTUM in a true "
            "CONSOLIDATION costs 4; the reverse costs 1).",
            "- Plug a trained model in with `--predictor column:<name>` once a prediction column exists."]
    return "\n".join(sec) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--groups", type=Path)
    ap.add_argument("--static-regimes", type=Path)
    ap.add_argument("--predictor", default="persistence")
    ap.add_argument("--params-json", type=Path)
    args = ap.parse_args(argv)

    df = read_dataset(args.dataset)
    meta_path = args.dataset.with_suffix("").with_suffix(".meta.json")
    if args.params_json:
        from regime_labels import LabelParams
        p = LabelParams.from_json(args.params_json)
    elif meta_path.exists():
        from regime_labels import LabelParams
        p = LabelParams.from_dict(json.loads(meta_path.read_text())["params"])
    else:
        from regime_labels import LabelParams
        p = LabelParams()
        print("no meta.json found: using default LabelParams", file=sys.stderr)

    groups = load_groups(args.groups) if args.groups else default_groups(df["pair"].unique())

    report = write_report(args, df, p, groups, args.predictor)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report)
    print(f"report written to {args.out}")


if __name__ == "__main__":
    main()
