#!/usr/bin/env python
"""P0-2 / P0-4: point-in-time feature pipeline + regime labels (see regime_label_spec.md).

Input  : one hourly OHLC file per pair in --data-dir (EUR_USD.csv / .parquet ...)
         columns: timestamp (bar OPEN time, UTC), open, high, low, close [, volume]
Output : long-format dataset (parquet, csv.gz fallback) + <stem>.meta.json + data_dictionary.md

Point-in-time rule: every feature at row t uses only bars that have CLOSED at or before t
(row index = bar close time = open time + 1h). Higher-timeframe ATRs are joined only after
their bar has completed. Labels are the only columns that look forward.

Usage:
  python build_features.py --data-dir data/hourly --out out/dataset.parquet \
      [--pairs EUR_USD,GBP_USD] [--macro-file macro.csv] [--events-file events.csv] \
      [--params-json params.json] [--start 2021-01-01] [--end 2026-12-01]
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
HOUR = pd.Timedelta(hours=1)
LABEL_COLS = ["atr_d", "D", "ER", "R", "VP", "fwd_missing", "label_valid",
              "label_raw", "label", "event_in_window"]

# --------------------------------------------------------------------------- #
# IO
# --------------------------------------------------------------------------- #
_ALIASES = {"time": "timestamp", "datetime": "timestamp", "date": "timestamp",
            "o": "open", "h": "high", "l": "low", "c": "close"}


def load_pair_file(path: Path) -> pd.DataFrame:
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
    if step != HOUR:
        raise ValueError(f"{path.name}: expected hourly bars, median step is {step}")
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


def htf_atr(ohlc_open: pd.DataFrame, rule: str, offset: str, min_bars: int, n: int = 14) -> pd.Series:
    """ATR on resampled bars, indexed by bar COMPLETION time. Thin bars are dropped."""
    r = ohlc_open.resample(rule, offset=offset)
    agg = r.agg({"open": "first", "high": "max", "low": "min", "close": "last"})
    cnt = r["close"].count()
    agg = agg[cnt >= min_bars].dropna()
    a = atr(agg["high"], agg["low"], agg["close"], n)
    return pd.Series(a.to_numpy(), index=a.index + pd.Timedelta(rule))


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


def pair_price_features(raw: pd.DataFrame, daily_offset_h: int):
    """Returns (frame indexed by close_time, gap-aware log returns)."""
    ohlc_open = raw.set_index("timestamp")[["open", "high", "low", "close"]]
    base = ohlc_open.copy()
    base.index = base.index + HOUR
    base.index.name = "close_time"
    gi = gap_info(base)
    times = base.index

    ac, ah, al = gi["adj_close"], gi["adj_high"], gi["adj_low"]
    a1 = atr(ah, al, ac, 14)
    a4 = htf_atr(ohlc_open, "4h", "0h", min_bars=3)
    ad = htf_atr(ohlc_open, "24h", f"{daily_offset_h}h", min_bars=12)  # "24h" not "1D": pandas>=3 ignores offset for "1D"

    out = pd.DataFrame(index=times)
    out["close"] = base["close"]
    a4v, adv = asof(a4, times), asof(ad, times)
    out["atr_d"] = adv  # price units; also the scale for D/R in the labels
    out["atr_1h_pct"] = 100 * a1 / base["close"]
    out["atr_4h_pct"] = 100 * a4v / base["close"].to_numpy()
    out["atr_1d_pct"] = 100 * adv / base["close"].to_numpy()
    out["atr_1h_chg_24h"] = a1 / asof(a1, times - 24 * HOUR) - 1
    out["atr_4h_chg_24h"] = a4v / asof(a4, times - 24 * HOUR) - 1
    out["atr_1d_chg_5d"] = adv / asof(ad, times - 120 * HOUR) - 1

    out["rsi_14"] = rsi(ac, 14)
    out["macd_hist_pct"] = 100 * macd_hist(ac) / base["close"]

    lr = gi["lr"]
    out["ret_24h"] = lr.rolling(24, min_periods=20).sum()
    out["ret_120h"] = lr.rolling(120, min_periods=96).sum()
    out["rv_24h"] = lr.rolling(24).std()
    net24 = (ac - ac.shift(24)).abs()
    path24 = ac.diff().abs().rolling(24).sum()
    out["er_past_24h"] = net24 / path24.where(path24 > 0)
    out["range_past_24h_atrd"] = (ah.rolling(24).max() - al.rolling(24).min()) / out["atr_d"].where(out["atr_d"] > 0)

    h = times.hour
    out["hour_utc"] = h
    out["dow"] = times.dayofweek
    out["sess_asia"] = ((h >= 0) & (h < 8)).astype(int)
    out["sess_london"] = ((h >= 7) & (h < 16)).astype(int)
    out["sess_ny"] = ((h >= 12) & (h < 21)).astype(int)
    return out, lr, base


# --------------------------------------------------------------------------- #
# Currency strength (cross-sectional, from the pairs supplied)
# --------------------------------------------------------------------------- #
def currency_strength(lr_panel: pd.DataFrame, windows=(24, 120)) -> dict[int, pd.DataFrame]:
    res = {}
    for w in windows:
        roll = lr_panel.rolling(w, min_periods=int(0.8 * w)).sum()
        parts: dict[str, list[pd.Series]] = {}
        for pair in roll.columns:
            b, q = split_pair(pair)
            parts.setdefault(b, []).append(roll[pair])
            parts.setdefault(q, []).append(-roll[pair])
        res[w] = pd.DataFrame({c: pd.concat(v, axis=1).mean(axis=1) for c, v in parts.items()})
    return res


def strength_features(pair: str, strengths: dict[int, pd.DataFrame], times) -> pd.DataFrame:
    b, q = split_pair(pair)
    s24, s120 = strengths[24].reindex(times), strengths[120].reindex(times)
    out = pd.DataFrame(index=times)
    out["base_str_24h"], out["quote_str_24h"] = s24[b], s24[q]
    out["base_str_120h"], out["quote_str_120h"] = s120[b], s120[q]
    out["pair_str_diff_24h"] = s24[b] - s24[q]
    out["pair_str_diff_120h"] = s120[b] - s120[q]
    out["base_str_delta"] = s24[b] - s120[b] / 5.0   # short-term vs long-term (per-24h)
    out["quote_str_delta"] = s24[q] - s120[q] / 5.0
    return out


# --------------------------------------------------------------------------- #
# Optional external inputs
# --------------------------------------------------------------------------- #
def macro_features(macro: pd.DataFrame, times, tolerance_h: int) -> pd.DataFrame:
    """macro: 'timestamp' = time the value became AVAILABLE (UTC); other columns numeric
    (e.g. vix, dxy, spx). Joined backward only; values older than tolerance -> NaN."""
    tol = pd.Timedelta(hours=tolerance_h)
    m = macro.copy()
    m["timestamp"] = pd.to_datetime(m["timestamp"], utc=True)
    m = m.sort_values("timestamp").set_index("timestamp")
    out = pd.DataFrame(index=times)
    for col in m.columns:
        s = pd.to_numeric(m[col], errors="coerce")
        now = asof(s, times, tol)
        lag = asof(s, times - 24 * HOUR, tol)
        out[f"macro_{col}"] = now
        out[f"macro_{col}_chg24h"] = now / lag - 1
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
                  daily_offset_h: int = 22, macro_tolerance_h: int = 72) -> pd.DataFrame:
    stage1 = {}
    for pair, raw in raw_by_pair.items():
        stage1[pair] = pair_price_features(raw, daily_offset_h)
    if len(stage1) < 4:
        log.warning("only %d pair(s): currency-strength features are weak/degenerate", len(stage1))

    lr_panel = pd.concat({k: v[1] for k, v in stage1.items()}, axis=1)
    strengths = currency_strength(lr_panel)

    frames = []
    for pair, (feat, _lr, base) in stage1.items():
        times = feat.index
        f = feat.join(strength_features(pair, strengths, times))
        if macro is not None:
            f = f.join(macro_features(macro, times, macro_tolerance_h))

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
    "close_time": "Bar close time, UTC. All features are known at this time.",
    "close": "Hourly close price (raw)",
    "atr_d": "Daily ATR(14), price units, completed daily bars only (22:00 UTC roll). Label scale factor.",
    "atr_1h_pct": "ATR(14) on 1h bars (gap-adjusted) as % of close",
    "atr_4h_pct": "ATR(14) on completed 4h bars as % of close",
    "atr_1d_pct": "Daily ATR(14) as % of close",
    "atr_1h_chg_24h": "atr_1h / value 24h earlier - 1",
    "atr_4h_chg_24h": "4h ATR / value 24h earlier - 1",
    "atr_1d_chg_5d": "Daily ATR / value 5 days earlier - 1",
    "rsi_14": "RSI(14), Wilder, gap-adjusted closes",
    "macd_hist_pct": "MACD(12,26,9) histogram as % of close",
    "ret_24h": "Sum of gap-aware hourly log returns, last 24 bars",
    "ret_120h": "Sum of gap-aware hourly log returns, last 120 bars",
    "rv_24h": "Std of hourly log returns, last 24 bars",
    "er_past_24h": "Efficiency ratio over the PAST 24 bars (net move / path length)",
    "range_past_24h_atrd": "Past 24-bar high-low range in daily-ATR units",
    "hour_utc": "Hour of bar close (UTC)", "dow": "Day of week (Mon=0)",
    "sess_asia": "1 if close hour in 00-08 UTC", "sess_london": "1 if in 07-16 UTC",
    "sess_ny": "1 if in 12-21 UTC",
    "base_str_24h": "Base-currency strength: mean signed 24h log return across supplied pairs",
    "quote_str_24h": "Quote-currency strength, 24h", "base_str_120h": "Base strength, 120h",
    "quote_str_120h": "Quote strength, 120h", "pair_str_diff_24h": "base - quote strength, 24h",
    "pair_str_diff_120h": "base - quote strength, 120h",
    "base_str_delta": "Base strength 24h minus 120h strength / 5 (short vs long term)",
    "quote_str_delta": "Quote strength 24h minus 120h strength / 5",
    "D": "LABEL INPUT (forward). |net move over (t,t+H]| / atr_d",
    "ER": "LABEL INPUT (forward). Efficiency ratio over (t,t+H]",
    "R": "LABEL INPUT (forward). High-low range over (t,t+H] / atr_d",
    "VP": "LABEL INPUT (forward). Percentile of forward realized vol vs trailing history (past-only)",
    "fwd_missing": "Missing bars inside the forward window",
    "label_valid": "True if label is usable (complete window, history available, few gaps)",
    "label_raw": "Regime before persistence filter (forward-looking, TARGET ONLY)",
    "label": "Regime after persistence filter (forward-looking, TARGET ONLY)",
    "event_in_window": "True if a calendar event falls in (t, t+H] (False if no events file given)",
}


def write_dictionary(columns, path: Path):
    lines = ["# Data dictionary", "",
             "Columns `D`, `ER`, `R`, `VP`, `fwd_missing`, `label_*`, `event_in_window` look FORWARD and "
             "must never be used as model inputs.", "", "| column | description |", "|---|---|"]
    for c in columns:
        if c in DICT:
            d = DICT[c]
        elif c.startswith("macro_"):
            d = ("Macro series value as available at close_time" if not c.endswith("_chg24h")
                 else "Macro series relative change vs 24h earlier")
        else:
            d = ""
        lines.append(f"| {c} | {d} |")
    path.write_text("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--pairs", help="comma-separated; default = all files in data-dir")
    ap.add_argument("--macro-file", type=Path)
    ap.add_argument("--events-file", type=Path)
    ap.add_argument("--params-json", type=Path)
    ap.add_argument("--start"); ap.add_argument("--end")
    ap.add_argument("--daily-offset-hours", type=int, default=22,
                    help="UTC hour at which the FX 'day' rolls (default 22 ~ NY 17:00)")
    ap.add_argument("--macro-tolerance-hours", type=int, default=72)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    p = LabelParams.from_json(a.params_json) if a.params_json else LabelParams()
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
        df = load_pair_file(f)
        if a.start:
            df = df[df["timestamp"] >= pd.Timestamp(a.start, tz="UTC")]
        if a.end:
            df = df[df["timestamp"] < pd.Timestamp(a.end, tz="UTC")]
        raw[pair] = df.reset_index(drop=True)
        log.info("%s: %d bars %s -> %s", pair, len(df), df["timestamp"].iloc[0], df["timestamp"].iloc[-1])

    macro = pd.read_csv(a.macro_file) if a.macro_file else None
    events = pd.read_csv(a.events_file) if a.events_file else None
    ds = build_dataset(raw, p, macro, events, a.daily_offset_hours, a.macro_tolerance_hours)

    written = _write(ds, a.out)
    meta = {
        "params": p.to_dict(), "pairs": list(raw), "rows": int(len(ds)),
        "valid_label_rows": int(ds["label_valid"].sum()),
        "time_range": [str(ds["close_time"].min()), str(ds["close_time"].max())],
        "daily_offset_hours": a.daily_offset_hours,
        "macro_file": str(a.macro_file) if a.macro_file else None,
        "events_file": str(a.events_file) if a.events_file else None,
        "created_utc": pd.Timestamp.now(tz="UTC").isoformat(),
    }
    written.with_suffix("").with_suffix(".meta.json").write_text(json.dumps(meta, indent=2))
    write_dictionary(ds.columns, written.parent / "data_dictionary.md")
    log.info("wrote %s (%d rows, %d with valid labels)", written, len(ds), meta["valid_label_rows"])


if __name__ == "__main__":
    main()
