#!/usr/bin/env python
"""P0-2 / P0-4: point-in-time feature pipeline + regime labels (see regime_label_spec.md).

Bars are at the LABEL cadence (default daily "1D"; weekly "1W" runs through the
same path). One OHLC file per pair in --data-dir (EUR_USD.csv / .parquet ...):
    timestamp (bar OPEN time, UTC), open, high, low, close [, volume]
Output: long-format dataset (parquet, csv.gz fallback) + <stem>.meta.json + data_dictionary.md

Point-in-time rule: every feature at row t uses only bars that have CLOSED at or
before t (row index = bar close time = open time + cadence step). Labels are the
only columns that look forward. Rolling windows are expressed as trading-day
targets and converted to bars via LabelParams.bars_per_day, so the same code
serves daily and weekly cadences.

Usage:
  python build_features.py --data-dir data/daily --out out/dataset.parquet \
      [--cadence 1D] [--pairs EUR_USD,GBP_USD] [--macro-file macro.csv] \
      [--events-file events.csv] [--params-json params.json] [--start 2021-01-01]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from regime_labels import (LabelParams, forward_measurements, gap_info,
                           label_from_measurements)

log = logging.getLogger("build_features")
LABEL_COLS = ["atr_d", "D", "ER", "R", "RV_percentile", "fwd_missing", "label_valid",
              "label_raw", "label", "event_in_window"]

# --------------------------------------------------------------------------- #
# IO
# --------------------------------------------------------------------------- #
_ALIASES = {"time": "timestamp", "datetime": "timestamp", "date": "timestamp",
            "o": "open", "h": "high", "l": "low", "c": "close"}


def load_pair_file(path: Path, p: LabelParams) -> pd.DataFrame:
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    df.columns = [_ALIASES.get(c.strip().lower(), c.strip().lower()) for c in df.columns]
    missing = {"timestamp", "open", "high", "low", "close"} - set(df.columns)
    if missing:
        raise ValueError(f"{path.name}: missing columns {sorted(missing)}")
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp")
    bad = (df[["open", "high", "low", "close"]].le(0).any(axis=1)
           | df[["open", "high", "low", "close"]].isna().any(axis=1)
           | (df["high"] < df["low"]))
    if bad.any():
        log.warning("%s: dropping %d invalid bars", path.name, int(bad.sum()))
        df = df[~bad]
    step = df["timestamp"].diff().dropna().median()
    if abs(step - p.step) > 0.25 * p.step:      # weekend/holiday gaps do not move the median
        raise ValueError(f"{path.name}: expected {p.cadence} bars (step {p.step}), "
                         f"median step is {step}")
    return df.reset_index(drop=True)


def _write(df: pd.DataFrame, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        df.to_parquet(out, index=False)
        return out
    except Exception as e:  # pyarrow missing
        alt = out.with_suffix(".csv.gz")
        log.warning("parquet unavailable (%s); writing %s", e, alt.name)
        df.to_csv(alt, index=False)
        return alt


# --------------------------------------------------------------------------- #
# Window sizing (trading days -> bars, cadence-aware)
# --------------------------------------------------------------------------- #
def day_windows(p: LabelParams) -> dict[str, int]:
    """Rolling-window lengths in BARS converted from trading-day targets.

    Daily ("1D", bars_per_day=1.0) -> short=1, long=5. Weekly ("1W", 0.2) -> 1, 2.
    """
    bpd = p.bars_per_day
    return {"short": max(1, int(round(1 * bpd))),   # ~1 trading day
            "long": max(2, int(round(5 * bpd)))}     # ~5 trading days (1 week)


# --------------------------------------------------------------------------- #
# Indicators (all causal)
# --------------------------------------------------------------------------- #
def true_range(h, l, c):
    pc = c.shift()
    return pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)


def atr(h, l, c, n=14):
    return true_range(h, l, c).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rsi(c, n=14):
    d = c.diff()
    up, dn = d.clip(lower=0), -d.clip(upper=0)
    ru = up.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rd = dn.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    r = 100 - 100 / (1 + ru / rd.replace(0, np.nan))
    return r.where(rd != 0, 100.0).where(ru.notna())


def macd_hist(c, fast=12, slow=26, sig=9):
    m = c.ewm(span=fast, adjust=False).mean() - c.ewm(span=slow, adjust=False).mean()
    return m - m.ewm(span=sig, adjust=False).mean()


def _ns(idx) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(idx)
    return idx.as_unit("ns") if hasattr(idx, "as_unit") else idx


def asof(series: pd.Series, times, tolerance: pd.Timedelta | None = None) -> np.ndarray:
    """Value of `series` (indexed by availability time) as known at each of `times`."""
    s = series.dropna().sort_index()
    left = pd.DataFrame({"t": _ns(times)})
    right = pd.DataFrame({"t": _ns(s.index), "v": s.to_numpy()})
    return pd.merge_asof(left, right, on="t", tolerance=tolerance)["v"].to_numpy()


# --------------------------------------------------------------------------- #
# Per-pair price features
# --------------------------------------------------------------------------- #
def split_pair(pair: str) -> tuple[str, str]:
    p = pair.upper().replace("/", "_")
    if "_" in p:
        a, b = p.split("_", 1)
    else:
        a, b = p[:3], p[3:]
    return a, b


def pair_price_features(raw: pd.DataFrame, p: LabelParams):
    """Returns (frame indexed by close_time, gap-aware log returns, base OHLC)."""
    ohlc_open = raw.set_index("timestamp")[["open", "high", "low", "close"]]
    base = ohlc_open.copy()
    base.index = base.index + p.step
    base.index.name = "close_time"
    gi = gap_info(base, p)
    times = base.index
    short, long = (w := day_windows(p))["short"], w["long"]

    ac, ah, al = gi["adj_close"], gi["adj_high"], gi["adj_low"]
    a = atr(ah, al, ac, 14)

    out = pd.DataFrame(index=times)
    out["close"] = base["close"]
    out["atr_d"] = a                                      # label scale, price units
    out["atr_pct"] = 100 * a / base["close"]
    out["atr_chg_5d"] = a / a.shift(long) - 1
    out["rsi_14"] = rsi(ac, 14)
    out["macd_hist_pct"] = 100 * macd_hist(ac) / base["close"]

    lr = gi["lr"]
    out["ret_1d"] = lr.rolling(short, min_periods=short).sum()
    out["ret_5d"] = lr.rolling(long, min_periods=long).sum()
    out["rv_5d"] = lr.rolling(long, min_periods=long).std()
    net = (ac - ac.shift(long)).abs()
    path = ac.diff().abs().rolling(long).sum()
    out["er_past_5d"] = net / path.where(path > 0)
    out["range_past_5d_atr"] = ((ah.rolling(long).max() - al.rolling(long).min())
                                / out["atr_d"].where(out["atr_d"] > 0))

    out["dow"] = times.dayofweek
    out["month"] = times.month
    return out, lr, base


# --------------------------------------------------------------------------- #
# Currency strength (cross-sectional, from the pairs supplied)
# --------------------------------------------------------------------------- #
def currency_strength(lr_panel: pd.DataFrame, windows) -> dict[int, pd.DataFrame]:
    res = {}
    for w in windows:
        roll = lr_panel.rolling(w, min_periods=max(1, int(0.8 * w))).sum()
        parts: dict[str, list[pd.Series]] = {}
        for pair in roll.columns:
            b, q = split_pair(pair)
            parts.setdefault(b, []).append(roll[pair])
            parts.setdefault(q, []).append(-roll[pair])
        res[w] = pd.DataFrame({c: pd.concat(v, axis=1).mean(axis=1) for c, v in parts.items()})
    return res


def strength_features(pair: str, strengths: dict[int, pd.DataFrame], times, w: dict[str, int]) -> pd.DataFrame:
    short, long = w["short"], w["long"]
    ratio = long / short                                 # short-vs-long per-day normaliser
    b, q = split_pair(pair)
    ss, sl = strengths[short].reindex(times), strengths[long].reindex(times)
    out = pd.DataFrame(index=times)
    out["base_str_1d"], out["quote_str_1d"] = ss[b], ss[q]
    out["base_str_5d"], out["quote_str_5d"] = sl[b], sl[q]
    out["pair_str_diff_1d"] = ss[b] - ss[q]
    out["pair_str_diff_5d"] = sl[b] - sl[q]
    out["base_str_delta"] = ss[b] - sl[b] / ratio
    out["quote_str_delta"] = ss[q] - sl[q] / ratio
    return out


# --------------------------------------------------------------------------- #
# Optional external inputs
# --------------------------------------------------------------------------- #
def macro_features(macro: pd.DataFrame, times, tolerance_h: int, long: int) -> pd.DataFrame:
    """macro: 'timestamp' = time the value became AVAILABLE (UTC); other columns numeric
    (e.g. vix, dxy, spx). Joined backward only; values older than tolerance -> NaN.
    `_chg` = change over the long window (5 trading days by default), causal."""
    tol = pd.Timedelta(hours=tolerance_h)
    m = macro.copy()
    m["timestamp"] = pd.to_datetime(m["timestamp"], utc=True)
    m = m.sort_values("timestamp").set_index("timestamp")
    out = pd.DataFrame(index=times)
    for col in m.columns:
        s = pd.to_numeric(m[col], errors="coerce")
        now = pd.Series(asof(s, times, tol), index=times)
        out[f"macro_{col}"] = now
        out[f"macro_{col}_chg"] = now / now.shift(long) - 1
    return out


def event_flag(events: pd.DataFrame, times: pd.DatetimeIndex, window_end: pd.Series) -> np.ndarray:
    ev = np.sort(pd.to_datetime(events["timestamp"], utc=True).astype("int64").to_numpy())
    t0 = _ns(times).asi8
    t1 = _ns(pd.DatetimeIndex(window_end.fillna(pd.Series(times, index=times)))).asi8
    return np.searchsorted(ev, t1, side="right") > np.searchsorted(ev, t0, side="right")


# --------------------------------------------------------------------------- #
# Dataset assembly
# --------------------------------------------------------------------------- #
def build_dataset(raw_by_pair: dict[str, pd.DataFrame], p: LabelParams,
                  macro: pd.DataFrame | None = None, events: pd.DataFrame | None = None,
                  macro_tolerance_h: int = 168) -> pd.DataFrame:
    w = day_windows(p)
    stage1 = {pair: pair_price_features(raw, p) for pair, raw in raw_by_pair.items()}
    if len(stage1) < 4:
        log.warning("only %d pair(s): currency-strength features are weak/degenerate", len(stage1))

    lr_panel = pd.concat({k: v[1] for k, v in stage1.items()}, axis=1)
    strengths = currency_strength(lr_panel, (w["short"], w["long"]))

    frames = []
    for pair, (feat, _lr, base) in stage1.items():
        times = feat.index
        f = feat.join(strength_features(pair, strengths, times, w))
        if macro is not None:
            f = f.join(macro_features(macro, times, macro_tolerance_h, w["long"]))

        m = forward_measurements(base, feat["atr_d"], p)
        raw_lab, lab = label_from_measurements(m, p)
        f = f.join(m)
        f["label_raw"], f["label"] = raw_lab, lab
        win_end = pd.Series(times, index=times).shift(-p.horizon)
        f["event_in_window"] = event_flag(events, times, win_end) if events is not None else False

        f.insert(0, "pair", pair)
        frames.append(f.reset_index())
    ds = pd.concat(frames, ignore_index=True).sort_values(["pair", "close_time"]).reset_index(drop=True)
    return ds


# --------------------------------------------------------------------------- #
# Data dictionary (P0-4)
# --------------------------------------------------------------------------- #
DICT = {
    "pair": "Currency pair, BASE_QUOTE",
    "close_time": "Bar close time, UTC (= open time + cadence step). All features are known at this time.",
    "close": "Bar close price (raw)",
    "atr_d": "ATR(14) on label-cadence bars (gap-adjusted), price units. Label scale factor.",
    "atr_pct": "ATR(14) as % of close",
    "atr_chg_5d": "atr_d / value 5 trading days (1 week) earlier - 1",
    "rsi_14": "RSI(14), Wilder, gap-adjusted closes",
    "macd_hist_pct": "MACD(12,26,9) histogram as % of close",
    "ret_1d": "Sum of gap-aware log returns, last 1 trading day",
    "ret_5d": "Sum of gap-aware log returns, last 5 trading days",
    "rv_5d": "Std of log returns, last 5 trading days",
    "er_past_5d": "Efficiency ratio over the PAST 5 trading days (net move / path length)",
    "range_past_5d_atr": "Past 5-trading-day high-low range in atr_d units",
    "dow": "Day of week of close time (Mon=0)", "month": "Month of close time",
    "base_str_1d": "Base-currency strength: mean signed 1d log return across supplied pairs",
    "quote_str_1d": "Quote-currency strength, 1d",
    "base_str_5d": "Base strength, 5d", "quote_str_5d": "Quote strength, 5d",
    "pair_str_diff_1d": "base - quote strength, 1d",
    "pair_str_diff_5d": "base - quote strength, 5d",
    "base_str_delta": "Base strength 1d minus (5d / 5) (short vs long term)",
    "quote_str_delta": "Quote strength 1d minus (5d / 5)",
    "D": "LABEL INPUT (forward). |net move over (t,t+H]| / atr_d",
    "ER": "LABEL INPUT (forward). Efficiency ratio over (t,t+H]",
    "R": "LABEL INPUT (forward). High-low range over (t,t+H] / atr_d",
    "RV_percentile": "LABEL INPUT (forward). Percentile of forward realized vol vs trailing history (past-only)",
    "fwd_missing": "Missing bars inside the forward window",
    "label_valid": "True if label is usable (complete window, history available, few gaps)",
    "label_raw": "Regime before persistence filter (forward-looking, TARGET ONLY)",
    "label": "Regime after persistence filter (forward-looking, TARGET ONLY)",
    "event_in_window": "True if a calendar event falls in (t, t+H] (False if no events file given)",
}


def write_dictionary(columns, path: Path):
    lines = ["# Data dictionary", "",
             "Columns `D`, `ER`, `R`, `RV_percentile`, `fwd_missing`, `label_*`, `event_in_window` look "
             "FORWARD and must never be used as model inputs.", "", "| column | description |", "|---|---|"]
    for c in columns:
        if c in DICT:
            d = DICT[c]
        elif c.startswith("macro_"):
            d = ("Macro series relative change over the long window" if c.endswith("_chg")
                 else "Macro series value as available at close_time")
        else:
            d = ""
        lines.append(f"| {c} | {d} |")
    path.write_text("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--cadence", default=None, help='bar cadence, e.g. "1D" (default) or "1W"')
    ap.add_argument("--pairs", help="comma-separated; default = all files in data-dir")
    ap.add_argument("--macro-file", type=Path)
    ap.add_argument("--events-file", type=Path)
    ap.add_argument("--params-json", type=Path)
    ap.add_argument("--start"); ap.add_argument("--end")
    ap.add_argument("--macro-tolerance-hours", type=int, default=168)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    p = LabelParams.from_json(a.params_json) if a.params_json else LabelParams()
    if a.cadence:
        p = p.replace(cadence=a.cadence)
    files = {f.stem.upper(): f for f in sorted(a.data_dir.iterdir())
             if f.suffix in (".csv", ".parquet")}
    if a.pairs:
        want = [x.strip().upper() for x in a.pairs.split(",")]
        files = {k: files[k] for k in want if k in files}
        if len(files) != len(want):
            log.warning("pairs not found: %s", sorted(set(want) - set(files)))
    if not files:
        sys.exit("no input files found")

    raw = {}
    for pair, f in files.items():
        df = load_pair_file(f, p)
        if a.start:
            df = df[df["timestamp"] >= pd.Timestamp(a.start, tz="UTC")]
        if a.end:
            df = df[df["timestamp"] < pd.Timestamp(a.end, tz="UTC")]
        raw[pair] = df.reset_index(drop=True)
        log.info("%s: %d bars %s -> %s", pair, len(df), df["timestamp"].iloc[0], df["timestamp"].iloc[-1])

    macro = pd.read_csv(a.macro_file) if a.macro_file else None
    events = pd.read_csv(a.events_file) if a.events_file else None
    ds = build_dataset(raw, p, macro, events, a.macro_tolerance_hours)

    written = _write(ds, a.out)
    meta = {
        "params": p.to_dict(), "pairs": list(raw), "rows": int(len(ds)),
        "valid_label_rows": int(ds["label_valid"].sum()),
        "time_range": [str(ds["close_time"].min()), str(ds["close_time"].max())],
        "macro_file": str(a.macro_file) if a.macro_file else None,
        "events_file": str(a.events_file) if a.events_file else None,
        "created_utc": pd.Timestamp.now(tz="UTC").isoformat(),
    }
    written.with_suffix("").with_suffix(".meta.json").write_text(json.dumps(meta, indent=2))
    write_dictionary(ds.columns, written.parent / "data_dictionary.md")
    log.info("wrote %s (%d rows, %d with valid labels)", written, len(ds), meta["valid_label_rows"])


if __name__ == "__main__":
    main()
