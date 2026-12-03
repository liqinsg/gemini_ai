#!/usr/bin/env python
"""P0-3: label distribution & quality report (spec section 6).

Usage:
  python label_distribution.py --dataset out/dataset.parquet --outdir out/label_report \
      [--static-regimes mc_history.csv] [--charts] [--params-json params.json]

--static-regimes : CSV with columns timestamp, mc_regime [, pair]  (history of mc_data.yml values)
Outputs: label_report.md, spot_check_sample.csv, (optional) spot_check_charts/*.png
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from regime_labels import REGIMES, LabelParams, classify, clean_regime, persistence_filter, runs_of

NEUTRAL_MAX_PCT = 40.0   # spec section 6.1
MIN_CLASS_PCT = 8.0
SENS_PCT = 0.20
SENS_PARAMS = ["er_trend", "d_trend", "vp_low", "d_consol", "r_consol"]


# --------------------------------------------------------------------------- #
def read_dataset(path: Path) -> pd.DataFrame:
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    df["close_time"] = pd.to_datetime(df["close_time"], utc=True)
    return df.sort_values(["pair", "close_time"]).reset_index(drop=True)


def md_table(df: pd.DataFrame, fmt: str = "{:.1f}", index: bool = True) -> str:
    d = df.reset_index() if index else df
    cols = [str(c) for c in d.columns]
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in d.iterrows():
        cells = [fmt.format(v) if isinstance(v, (float, np.floating)) else str(v) for v in r]
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def per_pair_labels(df: pd.DataFrame, p: LabelParams) -> pd.Series:
    raw = classify(df["D"], df["ER"], df["R"], df["RV_percentile"], df["label_valid"], p)
    raw.index = df.index
    out = pd.Series(index=df.index, dtype=object)
    for _, idx in df.groupby("pair").groups.items():
        out.loc[idx] = persistence_filter(raw.loc[idx], p.min_dwell).to_numpy()
    return out


# --------------------------------------------------------------------------- #
def distribution(v: pd.DataFrame) -> pd.DataFrame:
    ct = pd.crosstab(v["pair"], v["label"]).reindex(columns=list(REGIMES), fill_value=0)
    pct = ct.div(ct.sum(axis=1), axis=0) * 100
    all_row = ct.sum().to_frame("ALL").T
    all_pct = all_row.div(all_row.sum(axis=1), axis=0) * 100
    return pd.concat([pct, all_pct])


def sanity(dist: pd.DataFrame) -> pd.DataFrame:
    s = pd.DataFrame(index=dist.index)
    s["NEUTRAL <= 40%"] = np.where(dist["NEUTRAL"] <= NEUTRAL_MAX_PCT, "PASS", "FAIL")
    s["min class >= 8%"] = np.where(dist.min(axis=1) >= MIN_CLASS_PCT, "PASS", "FAIL")
    return s


def transitions(v: pd.DataFrame, stride: int | None) -> pd.DataFrame:
    d = v
    if stride:
        d = v[v.groupby("pair").cumcount() % stride == 0]
    nxt = d.groupby("pair")["label"].shift(-1)
    m = d["label"].notna() & nxt.notna()
    t = pd.crosstab(d.loc[m, "label"], nxt[m]).reindex(index=list(REGIMES), columns=list(REGIMES), fill_value=0)
    return t.div(t.sum(axis=1).replace(0, np.nan), axis=0) * 100


def dwell(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for _, g in df.groupby("pair"):
        for s, e, lab in runs_of(g["label"].to_numpy(object)):
            if not pd.isna(lab):
                rows.append((lab, e - s))
    r = pd.DataFrame(rows, columns=["regime", "bars"])
    if r.empty:
        return pd.DataFrame()
    g = r.groupby("regime")["bars"]
    out = pd.DataFrame({"runs": g.size(), "mean": g.mean(), "median": g.median(), "p90": g.quantile(0.9)})
    return out.reindex(list(REGIMES))


def by_quarter(v: pd.DataFrame) -> pd.DataFrame:
    q = v["close_time"].dt.tz_localize(None).dt.to_period("Q").astype(str)
    ct = pd.crosstab(q, v["label"]).reindex(columns=list(REGIMES), fill_value=0)
    return ct.div(ct.sum(axis=1), axis=0) * 100


def sensitivity(df: pd.DataFrame, p: LabelParams, base: pd.Series) -> pd.DataFrame:
    valid = df["label_valid"].to_numpy(bool)
    rows = []
    for name in SENS_PARAMS:
        cur = getattr(p, name)
        for sign in (-1, 1):
            if name.startswith("vp_"):      # +/-20% would exceed the 0-100 range
                val = float(np.clip(cur + sign * 5.0, 0, 100))
                desc = f"{val:.0f} ({sign * 5:+d} pts)"
            else:
                val = cur * (1 + sign * SENS_PCT)
                desc = f"{val:.3g} ({sign * 20:+d}%)"
            alt = per_pair_labels(df, p.replace(**{name: val}))
            changed = (alt[valid].to_numpy() != base[valid].to_numpy()).mean() * 100
            rows.append({"parameter": name, "value": desc, "% labels changed": changed,
                         "% NEUTRAL": (alt[valid] == "NEUTRAL").mean() * 100})
    return pd.DataFrame(rows)


def static_agreement(v: pd.DataFrame, path: Path) -> tuple[pd.DataFrame, float, int]:
    s = pd.read_csv(path)
    s["timestamp"] = pd.to_datetime(s["timestamp"], utc=True)
    s["mc_regime"] = s["mc_regime"].map(clean_regime)   # normalise BEFORE comparing
    s = s.sort_values("timestamp")
    left = v[["pair", "close_time", "label"]].sort_values("close_time")
    if "pair" in s.columns:
        s["pair"] = s["pair"].str.upper()
        m = pd.merge_asof(left, s.rename(columns={"timestamp": "close_time"}), on="close_time", by="pair")
    else:
        m = pd.merge_asof(left, s.rename(columns={"timestamp": "close_time"}), on="close_time")
    m = m.dropna(subset=["mc_regime"])
    conf = pd.crosstab(m["label"], m["mc_regime"]).reindex(
        index=list(REGIMES), columns=list(REGIMES), fill_value=0)
    agree = float((m["label"] == m["mc_regime"]).mean() * 100) if len(m) else float("nan")
    return conf, agree, len(m)


def spot_sample(v: pd.DataFrame, n: int = 50, seed: int = 7) -> pd.DataFrame:
    per = int(np.ceil(n / len(REGIMES)))
    parts = [g.sample(min(per, len(g)), random_state=seed) for _, g in v.groupby("label")]
    s = pd.concat(parts).sample(frac=1, random_state=seed).head(n).sort_values("close_time")
    s = s[["pair", "close_time", "label", "D", "ER", "R", "RV_percentile"]].copy()
    s["reviewer_agrees"] = ""
    s["notes"] = ""
    return s


def charts(df: pd.DataFrame, sample: pd.DataFrame, outdir: Path, H: int):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        print("matplotlib not available: skipping charts", file=sys.stderr)
        return 0
    outdir.mkdir(parents=True, exist_ok=True)
    n = 0
    for i, r in enumerate(sample.itertuples(), 1):
        g = df[df["pair"] == r.pair].reset_index(drop=True)
        k = g.index[g["close_time"] == r.close_time]
        if len(k) == 0:
            continue
        k = int(k[0])
        seg = g.iloc[max(0, k - 72): min(len(g), k + H + 1)]
        fig, ax = plt.subplots(figsize=(8, 3.2))
        ax.plot(seg["close_time"], seg["close"], lw=1)
        ax.axvline(r.close_time, color="k", ls="--", lw=0.8)
        end = g["close_time"].iloc[min(len(g) - 1, k + H)]
        ax.axvspan(r.close_time, end, alpha=0.12)
        ax.set_title(f"{r.pair} {r.close_time:%Y-%m-%d %H:%M} -> {r.label} "
                     f"(D={r.D:.2f} ER={r.ER:.2f} R={r.R:.2f} RVpct={r.RV_percentile:.0f})", fontsize=9)
        fig.autofmt_xdate()
        fig.tight_layout()
        fig.savefig(outdir / f"{i:02d}_{r.pair}_{r.label}.png", dpi=90)
        plt.close(fig)
        n += 1
    return n


# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", required=True, type=Path)
    ap.add_argument("--outdir", required=True, type=Path)
    ap.add_argument("--static-regimes", type=Path)
    ap.add_argument("--params-json", type=Path)
    ap.add_argument("--charts", action="store_true")
    a = ap.parse_args(argv)

    df = read_dataset(a.dataset)
    meta_path = a.dataset.with_suffix("").with_suffix(".meta.json")
    if a.params_json:
        p = LabelParams.from_json(a.params_json)
    elif meta_path.exists():
        p = LabelParams.from_dict(json.loads(meta_path.read_text())["params"])
    else:
        p = LabelParams()
        print("no meta.json found: using default LabelParams", file=sys.stderr)

    v = df[df["label_valid"] & df["label"].notna()].copy()
    if v.empty:
        sys.exit("no rows with valid labels")
    a.outdir.mkdir(parents=True, exist_ok=True)

    dist = distribution(v)
    sec = [f"# Label distribution report",
           f"Dataset: `{a.dataset}` | pairs: {df['pair'].nunique()} | rows: {len(df):,} | "
           f"valid labels: {len(v):,} | range: {v['close_time'].min():%Y-%m-%d} -> {v['close_time'].max():%Y-%m-%d}",
           f"Params: `{json.dumps(p.to_dict())}`", ""]

    sec += ["## 1. Class distribution (% of valid rows)", md_table(dist), "",
            f"Sanity ranges (spec 6.1): NEUTRAL <= {NEUTRAL_MAX_PCT:.0f}%, every class >= {MIN_CLASS_PCT:.0f}%.",
            md_table(sanity(dist), index=True), ""]

    sec += ["## 2. Stability over time (% by calendar quarter, all pairs)", md_table(by_quarter(v)), ""]

    sec += ["## 3. Transition matrices (row = from, % to)",
            "### Daily sampling (every timestamp)",
            "Self-transition here is inflated by the ~80% forward-window overlap (spec 6.1).",
            md_table(transitions(v, None)), "",
            f"### Stride-H sampling (H={p.horizon}, non-overlapping windows)",
            "Self-transition target 65-85% applies to this scheme only (spec 6.1).",
            md_table(transitions(v, p.horizon)), ""]

    dw = dwell(v)
    if not dw.empty:
        sec += ["## 4. Dwell time (bars per uninterrupted run)", md_table(dw), ""]

    base = per_pair_labels(df, p)
    sec += ["## 5. Threshold sensitivity",
            "Share of valid labels that change when one threshold is perturbed (others fixed). "
            "Percentile thresholds are moved by 5 points because +/-20% would leave the 0-100 range. "
            "High values mean the labels are unstable around that threshold.",
            md_table(sensitivity(df, p, base), index=False), ""]

    if "event_in_window" in v and v["event_in_window"].any():
        ev = pd.crosstab(v["event_in_window"], v["label"]).reindex(columns=list(REGIMES), fill_value=0)
        sec += ["## 6. Event windows (% by whether a calendar event falls in the window)",
                md_table(ev.div(ev.sum(axis=1), axis=0) * 100), ""]

    if a.static_regimes:
        conf, agree, n = static_agreement(v, a.static_regimes)
        sec += ["## 7. Agreement with the production MC snapshot regimes",
                f"Rows compared: {n:,} | agreement: {agree:.1f}% (both sides normalised via clean_regime)",
                "Rows = new label, columns = MC snapshot regime (counts).", md_table(conf, fmt="{:.0f}"), ""]

    sample = spot_sample(v)
    sample.to_csv(a.outdir / "spot_check_sample.csv", index=False)
    sec += ["## 8. Manual spot-check",
            f"`spot_check_sample.csv` holds {len(sample)} stratified random rows. Fill `reviewer_agrees` "
            "(y/n) against the chart; acceptance target is >= 80% agreement (spec section 9)."]
    if a.charts:
        n = charts(df, sample, a.outdir / "spot_check_charts", p.horizon)
        sec.append(f"{n} charts written to `spot_check_charts/`.")

    (a.outdir / "label_report.md").write_text("\n".join(sec) + "\n")
    print(f"report written to {a.outdir / 'label_report.md'}")


if __name__ == "__main__":
    main()
