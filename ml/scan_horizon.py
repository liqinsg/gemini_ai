#!/usr/bin/env python
"""P0-3 diagnostic: does lengthening H resolve the spec section 6.1 conflict?

Sweeps horizon (and optionally min_dwell) over a fixed threshold set and reports,
for each combination, the class shares and the stride-H self-transition rates,
WITHOUT writing datasets. Used to choose the H that the spec locks.

Usage:
  python scan_horizon.py --data-dir data/daily --params-json params_consol_v3.json \
      --horizons 5,10,15,20 --min-dwells 2,3,4
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from build_features import build_dataset, load_pair_file
from regime_labels import REGIMES, LabelParams

NEUTRAL_MAX_PCT = 40.0   # spec 6.1
SELF_LO, SELF_HI = 65.0, 85.0


def load_raw(data_dir: Path, p: LabelParams) -> dict[str, pd.DataFrame]:
    files = {f.stem.upper(): f for f in sorted(data_dir.iterdir())
             if f.suffix in (".csv", ".parquet")}
    return {k: load_pair_file(f, p) for k, f in files.items()}


def shares(v: pd.DataFrame) -> dict[str, float]:
    s = v["label"].value_counts(normalize=True) * 100
    return {r: float(s.get(r, 0.0)) for r in REGIMES}


def self_transition(v: pd.DataFrame, stride: int) -> dict[str, float]:
    d = v[v.groupby("pair").cumcount() % stride == 0]
    nxt = d.groupby("pair")["label"].shift(-1)
    m = d["label"].notna() & nxt.notna()
    out = {}
    for r in REGIMES:
        sel = m & (d["label"] == r)
        out[r] = float((nxt[sel] == r).mean() * 100) if sel.any() else float("nan")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=Path("data/daily"))
    ap.add_argument("--params-json", type=Path)
    ap.add_argument("--horizons", default="5,10,15,20")
    ap.add_argument("--min-dwells", default="2")
    a = ap.parse_args(argv)

    base = LabelParams.from_json(a.params_json) if a.params_json else LabelParams()
    horizons = [int(x) for x in a.horizons.split(",")]
    min_dwells = [int(x) for x in a.min_dwells.split(",")]

    rows = []
    for md in min_dwells:
        for H in horizons:
            p = base.replace(horizon=H, min_dwell=md)
            raw = load_raw(a.data_dir, p)
            ds = build_dataset(raw, p)
            v = ds[ds["label_valid"] & ds["label"].notna()].copy()
            sh = shares(v)
            st = self_transition(v, H)
            rows.append({
                "min_dwell": md, "H": H, "n": len(v),
                "SM%": round(sh["STRONG_MOMENTUM"], 1),
                "NEU%": round(sh["NEUTRAL"], 1),
                "CON%": round(sh["CONSOLIDATION"], 1),
                "self_SM": round(st["STRONG_MOMENTUM"], 1),
                "self_NEU": round(st["NEUTRAL"], 1),
                "self_CON": round(st["CONSOLIDATION"], 1),
            })
            print("done md=%d H=%d" % (md, H), flush=True)

    df = pd.DataFrame(rows)
    df["dist_ok"] = (df["NEU%"] <= NEUTRAL_MAX_PCT) & (df[["SM%", "NEU%", "CON%"]].min(axis=1) >= 8.0)
    df["self_ok"] = (df[["self_SM", "self_NEU", "self_CON"]].min(axis=1) >= SELF_LO) & \
                    (df[["self_SM", "self_NEU", "self_CON"]].max(axis=1) <= SELF_HI)
    df["BOTH"] = df["dist_ok"] & df["self_ok"]
    with pd.option_context("display.width", 200):
        print("\n" + df.to_string(index=False))
    out = Path("out") / "h_scan.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
