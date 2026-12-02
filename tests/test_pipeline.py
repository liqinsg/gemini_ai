"""Synthetic-data tests: leakage (truncation), label sanity, persistence filter, CLI smoke test.

Daily ("1D") bars. Run:  pytest -q tests/test_pipeline.py   (or: python tests/test_pipeline.py)
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from build_features import LABEL_COLS, build_dataset
from regime_labels import REGIMES, LabelParams, persistence_filter

ML = Path(__file__).resolve().parent.parent / "ml"
P = LabelParams(rv_hist_days=60)   # shorter history so the synthetic set can stay small
PAIRS = ["EUR_USD", "GBP_USD", "USD_JPY", "EUR_JPY", "GBP_JPY"]


SPEC = {"mom": (0.0006, 0.0006, (30, 80)),      # drift, vol, run-length range
        "cons": (0.0, 0.00003, (60, 200)),
        "neu": (0.0, 0.0005, (40, 150))}
PROBS = {"mom": 0.25, "cons": 0.30, "neu": 0.45}


def synth_pair(seed: int, days: int = 600, start="2023-01-02", base=1.1) -> pd.DataFrame:
    """Daily FX bars, Mon-Fri only, regime-switching drift/vol."""
    rng = np.random.default_rng(seed)
    all_days = pd.date_range(start, periods=int(days * 7 / 5) + 15, freq="D", tz="UTC")
    ts = all_days[all_days.dayofweek < 5][:days]
    n = len(ts)
    keys = list(SPEC)
    pr = np.array([PROBS[k] for k in keys]); pr = pr / pr.sum()
    r = np.empty(n)
    i = 0
    while i < n:
        k = rng.choice(keys, p=pr)
        mu, sd, (lo, hi) = SPEC[k]
        L = int(rng.integers(lo, hi))
        sgn = rng.choice([-1, 1]) if k == "mom" else 1
        r[i:i + L] = sgn * mu + sd * rng.standard_normal(len(r[i:i + L]))
        i += L
    close = base * np.exp(np.cumsum(r))
    open_ = np.r_[close[0], close[:-1]].copy()
    gap_days = pd.Series(ts).diff().dt.days.to_numpy()
    is_open_gap = np.r_[False, gap_days[1:] >= 2]          # >= 2 calendar days = weekend/holiday gap
    open_[is_open_gap] *= np.exp(rng.normal(0, 0.002, is_open_gap.sum()))
    sd_loc = np.abs(r).mean()
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, sd_loc, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, sd_loc, n)))
    return pd.DataFrame({"timestamp": ts, "open": open_, "high": high, "low": low, "close": close})


def synth_all(**kw):
    return {p: synth_pair(i, **kw) for i, p in enumerate(PAIRS)}


def synth_macro(raw):
    t0, t1 = raw["EUR_USD"]["timestamp"].min(), raw["EUR_USD"]["timestamp"].max()
    ts = pd.date_range(t0, t1, freq="D", tz="UTC")
    rng = np.random.default_rng(99)
    return pd.DataFrame({"timestamp": ts, "vix": 15 + np.cumsum(rng.normal(0, .2, len(ts))),
                         "dxy": 100 + np.cumsum(rng.normal(0, .05, len(ts)))})


def _same(a: pd.Series, b: pd.Series) -> bool:
    a, b = a.to_numpy(float), b.to_numpy(float)
    return bool(np.allclose(a, b, rtol=1e-9, atol=1e-12, equal_nan=True))


def test_no_lookahead_via_truncation():
    raw = synth_all()
    macro = synth_macro(raw)
    full = build_dataset(raw, P, macro=macro)

    cut_time = raw["EUR_USD"]["timestamp"].iloc[int(len(raw["EUR_USD"]) * 0.6)]
    cut_close = cut_time + P.step
    raw_cut = {k: v[v["timestamp"] <= cut_time].reset_index(drop=True) for k, v in raw.items()}
    trunc = build_dataset(raw_cut, P, macro=macro[macro["timestamp"] <= cut_close])
    feat_cols = [c for c in full.columns if c not in LABEL_COLS + ["pair", "close_time"]]
    safe_cols = feat_cols + ["atr_d"]
    for pair in PAIRS:
        a = full[(full.pair == pair) & (full.close_time <= cut_close)].reset_index(drop=True)
        b = trunc[trunc.pair == pair].reset_index(drop=True)
        assert len(a) == len(b), (pair, len(a), len(b))
        for c in safe_cols:
            assert _same(a[c], b[c]), f"LOOKAHEAD in feature {c} ({pair})"
        # forward label inputs must also match wherever the full window fits inside the cut
        n_ok = len(b) - P.horizon
        for c in ("D", "ER", "R", "RV_percentile"):
            assert _same(a[c].iloc[:n_ok], b[c].iloc[:n_ok]), f"label input {c} depends on data after t ({pair})"
    print("OK  no look-ahead in features / scale factors (truncation test, incl. macro)")


def test_labels_sane():
    ds = build_dataset(synth_all(), P)
    v = ds[ds.label_valid]
    assert len(v) > 1_500
    assert set(v["label"].unique()) <= set(REGIMES)
    assert v["label"].notna().all()
    share = v["label"].value_counts(normalize=True)
    assert share.min() > 0.02, share.to_dict()      # every regime appears in the synthetic data
    # last H rows of each pair can never be labelled
    for _, g in ds.groupby("pair"):
        assert not g["label_valid"].iloc[-P.horizon:].any()
    # persistence filter: no run shorter than min_dwell inside a valid stretch
    from regime_labels import runs_of
    for _, g in v.groupby("pair"):
        runs = runs_of(g["label"].to_numpy(object))
        short = sum(1 for s, e, _ in runs[1:-1] if e - s < P.min_dwell)
        assert short / max(len(runs), 1) < 0.02, "too many short runs after persistence filter"
    print("OK  label sanity; shares:", {k: round(x, 3) for k, x in share.items()})


def test_persistence_filter_rules():
    s = pd.Series(["NEUTRAL"] * 5 + ["STRONG_MOMENTUM"] + ["CONSOLIDATION"] * 6, dtype=object)
    out = persistence_filter(s, 2).tolist()
    assert out[5] == "CONSOLIDATION"            # 1-bar run takes longer neighbour (6 > 5)
    s = pd.Series(["NEUTRAL"] * 4 + ["STRONG_MOMENTUM"] + ["CONSOLIDATION"] * 4, dtype=object)
    assert persistence_filter(s, 2)[4] == "NEUTRAL"   # tie (4 vs 4) -> NEUTRAL
    s = pd.Series([None, None, "STRONG_MOMENTUM", None, "NEUTRAL", "NEUTRAL", "NEUTRAL"], dtype=object)
    assert persistence_filter(s, 2)[2] == "NEUTRAL"   # no valid neighbours -> NEUTRAL
    print("OK  persistence filter rules")


def test_weekend_gap_not_a_trend():
    # quiet, trendless market with a step at every weekend open must not be labelled momentum
    raw = synth_pair(1, days=400).copy()
    rng = np.random.default_rng(5)
    noise = rng.normal(0, 0.00003, len(raw))
    close = 1.10 + noise
    raw["close"] = close
    raw["open"] = np.r_[close[0], close[:-1]]
    raw["high"] = np.maximum(raw["open"], raw["close"]) + 0.0001
    raw["low"] = np.minimum(raw["open"], raw["close"]) - 0.0001
    gap_days = raw["timestamp"].diff().dt.days.to_numpy()
    gap_idx = np.where(gap_days >= 2)[0]
    for i in gap_idx:                    # step up 300 pips at every weekend open and stay there
        raw.loc[i:, ["open", "high", "low", "close"]] += 0.03
    ds = build_dataset({"EUR_USD": raw}, P)
    v = ds[ds.label_valid]
    assert len(v) > 200, len(v)
    assert (v["label"] == "STRONG_MOMENTUM").mean() < 0.02, v["label"].value_counts().to_dict()
    print("OK  weekend gaps are excluded from trend measurement")


def test_cli_smoke():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "in").mkdir()
        for k, df in synth_all(days=500).items():
            df.to_csv(d / "in" / f"{k}.csv", index=False)
        (d / "params.json").write_text('{"rv_hist_days": 60}')
        ev = pd.DataFrame({"timestamp": pd.date_range("2023-02-01", periods=20, freq="30D", tz="UTC")})
        ev.to_csv(d / "events.csv", index=False)
        py = sys.executable
        out = d / "out" / "dataset.parquet"
        r = subprocess.run([py, str(ML / "build_features.py"), "--data-dir", str(d / "in"), "--out", str(out),
                            "--params-json", str(d / "params.json"), "--events-file", str(d / "events.csv")],
                           capture_output=True, text=True, cwd=str(ML))
        assert r.returncode == 0, r.stderr
        ds_path = out if out.exists() else out.with_suffix(".csv.gz")
        assert ds_path.exists() and (d / "out" / "data_dictionary.md").exists()
        r = subprocess.run([py, str(ML / "label_distribution.py"), "--dataset", str(ds_path),
                            "--outdir", str(d / "rep"), "--charts"], capture_output=True, text=True, cwd=str(ML))
        assert r.returncode == 0, r.stderr
        rep = (d / "rep" / "label_report.md").read_text()
        for needle in ("Class distribution", "Transition matrices", "Threshold sensitivity", "spot-check"):
            assert needle in rep, needle
        print("OK  CLI smoke test (build_features -> label_distribution)")
        print(rep[:1800])


if __name__ == "__main__":
    test_persistence_filter_rules()
    test_no_lookahead_via_truncation()
    test_labels_sane()
    test_weekend_gap_not_a_trend()
    test_cli_smoke()
    print("\nALL TESTS PASSED")
