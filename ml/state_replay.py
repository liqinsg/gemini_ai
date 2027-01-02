#!/usr/bin/env python
"""Read-only replay of FX State Machine v0.2, up to the Gate 0 report.

Reads ml/data/daily/*.csv only. No broker calls, no runner imports, no q_i estimator.

    python ml/state_replay.py [--shuffles 1000] [--as-of YYYY-MM-DD] [--data-dir DIR]

A non-default --data-dir is a data-correction rerun: same rules, separate output folder.

Readings of points v0.2 leaves open, fixed BEFORE the first scored run:
  R1  ATR14 = simple mean of the last 14 true ranges (same as the live _atr_from_candles).
  R2  break = close below the lowest low (up trend) / above the highest high (down
      trend) of the prior 10 bars; direction = that of the committed trend state.
  R3  A change commits when the same (state, dir) is raw on 2 consecutive bars.
      (CHOP ignores dir). BREAK commits at once.
  R4  p_stay at horizon h = P(state[t+h] == state[t] | state[t] = i), committed states.
  R5  Deterioration = any EXHAUST/BREAK in t+1..t+5, starting from TREND/ACCEL.
  R6  Random-walk rule: the SAME state must beat the shuffled 95th percentile at
      BOTH h=1 and h=5 (strict reading of "horizons of 1 and 5").
  R7  Decisive control permutes bar dates in common across pairs (keeps cross-pair
      correlation). Independent per-pair permutation is reported alongside.
  R8  Non-overlapping sample = every 20th bar from the first tagged bar (offset 0).
      Other offsets are reported as sensitivity only.
  R9  Share = share of all tagged bars. Halves are split at the middle tagged date.
A Gate 0 PASS needs one state in {TREND, ACCEL} to meet R6, excess >= 10 points,
and a positive excess in both halves.
"""
from __future__ import annotations

import argparse
import ast
import json
import math
from datetime import date
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "ml" / "data" / "daily"
OUT_DIR = ROOT / "ml" / "out" / "state_gate"
VERSION = "v0.2.0"

STATES = ["CHOP", "TREND", "ACCEL", "EXHAUST", "BREAK"]
CHOP, TREND, ACCEL, EXHAUST, BREAK = range(5)
IN_TREND = (TREND, ACCEL, EXHAUST)
LOOKBACK, ATR_N, BREAK_N, CONFIRM, STRIDE = 20, 14, 10, 2, 20
ER_TREND, ER_ACCEL, D_TREND, D_ACCEL = 0.35, 0.50, 1.0, 2.0
MIN_EXCESS = 0.10


# ---------------------------------------------------------------- data
def load(as_of: date, data_dir: Path) -> tuple[dict, dict]:
    """Closed bars only: drop bars dated on/after as_of and the final bar of each file.

    The final bar of every file has only 0.2-0.5x the median range, so it is treated
    as possibly unfinished.
    """
    data, info = {}, {}
    for f in sorted(data_dir.glob("*.csv")):
        df = pd.read_csv(f, parse_dates=["timestamp"])
        df = df.sort_values("timestamp").drop_duplicates("timestamp")
        df = df[df.timestamp.dt.date < as_of]
        rng = df.high - df.low
        dropped = df.timestamp.iloc[-1].date()
        last_ratio = float(rng.iloc[-1] / rng.median())
        df = df.iloc[:-1].reset_index(drop=True)
        data[f.stem] = df
        rng = (df.high - df.low).replace(0, np.nan)
        info[f.stem] = {
            "bars": len(df),
            "last_closed": str(df.timestamp.iloc[-1].date()),
            "dropped": str(dropped),
            "dropped_range_vs_median": round(last_ratio, 2),
            "median_abs_close_open_over_range": round(float(((df.close - df.open).abs() / rng).median()), 4),
            "bars_ohlc_inconsistent": int(((df.high < df[["open", "close"]].max(axis=1) - 1e-9)
                                           | (df.low > df[["open", "close"]].min(axis=1) + 1e-9)).sum()),
        }
    return data, info


# ---------------------------------------------------------------- tagger
def features(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> dict:
    """Past-only inputs for every bar."""
    s = pd.Series(c)
    net = s - s.shift(LOOKBACK)
    path = s.diff().abs().rolling(LOOKBACK).sum()
    pc = s.shift(1).to_numpy()
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    atr = pd.Series(tr).rolling(ATR_N).mean()
    return {
        "er": (net.abs() / path.where(path > 0)).to_numpy(),
        "d": (net.abs() / atr.where(atr > 0)).to_numpy(),
        "dir": np.sign(net).to_numpy(),
        "prior_lo": pd.Series(l).rolling(BREAK_N).min().shift(1).to_numpy(),
        "prior_hi": pd.Series(h).rolling(BREAK_N).max().shift(1).to_numpy(),
    }


def tag(h, l, c) -> dict:
    f = features(np.asarray(h, float), np.asarray(l, float), np.asarray(c, float))
    er, d, dr = f["er"].tolist(), f["d"].tolist(), f["dir"].tolist()
    lo, hi, close = f["prior_lo"].tolist(), f["prior_hi"].tolist(), np.asarray(c, float).tolist()
    n = len(close)
    state, raw, brk = [-1] * n, [-1] * n, [False] * n
    cur, cur_dir, pend, count = CHOP, 0, None, 0
    for t in range(n):
        if math.isnan(er[t]) or math.isnan(d[t]):
            continue
        direction = int(dr[t])
        trending = cur in IN_TREND
        if trending:
            brk[t] = (cur_dir > 0 and close[t] < lo[t]) or (cur_dir < 0 and close[t] > hi[t])
        if trending and (brk[t] or (direction == -cur_dir and d[t] >= D_TREND)):
            r = BREAK
        elif er[t] >= ER_ACCEL and d[t] >= D_ACCEL:
            r = ACCEL
        elif er[t] >= ER_TREND and d[t] >= D_TREND:
            r = TREND
        elif trending and er[t] < ER_TREND and d[t] >= D_TREND:
            r = EXHAUST
        else:
            r = CHOP
        raw[t] = r
        if r == BREAK:
            cur, cur_dir, pend, count = BREAK, direction, None, 0
        elif r == cur and (not trending or direction == cur_dir or r == CHOP):
            pend, count = None, 0
            if not trending:
                cur_dir = direction
        else:
            key = (r, 0 if r == CHOP else direction)
            count = count + 1 if key == pend else 1
            pend = key
            if count >= CONFIRM:
                cur, cur_dir, pend, count = r, direction, None, 0
        state[t] = cur
    return {**f, "state": np.array(state), "raw": np.array(raw), "break": np.array(brk)}


def tag_all(data: dict) -> tuple[np.ndarray, dict]:
    tags = {p: tag(df.high.values, df.low.values, df.close.values) for p, df in data.items()}
    mat = np.array([tags[p]["state"][LOOKBACK:] for p in data])  # pairs x dates
    return mat, tags


# ---------------------------------------------------------------- statistics
def ratio(num: np.ndarray, den: np.ndarray) -> np.ndarray:
    return np.divide(num, den, out=np.full(len(num), np.nan), where=den > 0)


def p_stay(mat: np.ndarray, h: int) -> np.ndarray:
    a, b = mat[:, :-h].ravel(), mat[:, h:].ravel()
    return ratio(np.bincount(a[a == b], minlength=5).astype(float), np.bincount(a, minlength=5).astype(float))


def deterioration(mat: np.ndarray, h: int = 5) -> np.ndarray:
    bad = (mat == EXHAUST) | (mat == BREAK)
    ahead = np.zeros(mat[:, :-h].shape, bool)
    for k in range(1, h + 1):
        ahead |= bad[:, k:k + ahead.shape[1]]
    start = mat[:, :-h]
    return np.array([ahead[start == i].mean() if (start == i).any() else np.nan for i in range(5)])


def control_stats(mat):
    return {"stay1": p_stay(mat, 1), "stay5": p_stay(mat, 5), "det5": deterioration(mat),
            "share": np.bincount(mat.ravel(), minlength=5) / mat.size}


def vol_stats(data: dict) -> dict:
    """Volatility clustering measures, averaged over pairs."""
    ac1, ac5, vov = [], [], []
    for df in data.values():
        a = np.log(df.close / df.close.shift()).abs().dropna()
        ac1.append(a.autocorr(1))
        ac5.append(a.autocorr(5))
        rv = np.log(df.close / df.close.shift()).rolling(20).std().dropna()
        vov.append(rv.std() / rv.mean())
    return {"abs_ret_acf1": float(np.mean(ac1)), "abs_ret_acf5": float(np.mean(ac5)),
            "cv_rolling20_vol": float(np.mean(vov))}


def shapes(df: pd.DataFrame) -> np.ndarray:
    prev = df.close.shift().to_numpy()[1:, None]
    return np.log(df[["open", "high", "low", "close"]].to_numpy()[1:] / prev)


def rebuild(df: pd.DataFrame, sh: np.ndarray, order: np.ndarray) -> pd.DataFrame:
    s = sh[order]
    level = np.log(df.close.iloc[0]) + np.concatenate([[0.0], np.cumsum(s[:, 3])])
    ohlc = np.exp(level[:-1, None] + s)
    first = df[["open", "high", "low", "close"]].to_numpy()[:1]
    return pd.DataFrame(np.vstack([first, ohlc]), columns=["open", "high", "low", "close"])


def shuffle_test(data: dict, n: int, common: bool, seed: int):
    rng = np.random.default_rng(seed)
    sh = {p: shapes(df) for p, df in data.items()}
    length = len(next(iter(sh.values())))
    out = {k: [] for k in ("stay1", "stay5", "det5", "share")}
    vols = []
    for _ in range(n):
        order = rng.permutation(length)
        fake = {}
        for p, df in data.items():
            fake[p] = rebuild(df, sh[p], order if common else rng.permutation(length))
        mat, _ = tag_all(fake)
        for k, v in control_stats(mat).items():
            out[k].append(v)
        vols.append(vol_stats(fake))
    return {k: np.array(v) for k, v in out.items()}, pd.DataFrame(vols)


def strided(mat: np.ndarray, offset: int = 0):
    """Start indices and from/to states for non-overlapping transitions."""
    idx = np.arange(offset, mat.shape[1], STRIDE)
    return idx[:-1], mat[:, idx[:-1]], mat[:, idx[1:]]


def excess(mat, offset=0, keep=None):
    idx, a, b = strided(mat, offset)
    share_mat = mat
    if keep is not None:
        lo, hi = keep
        m = (idx >= lo) & (idx < hi)
        a, b, share_mat = a[:, m], b[:, m], mat[:, lo:hi]
    n = np.bincount(a.ravel(), minlength=5).astype(float)
    stay = ratio(np.bincount(a[a == b], minlength=5).astype(float), n)
    share = np.bincount(share_mat.ravel(), minlength=5) / share_mat.size
    return {"n": n.astype(int), "stay": stay, "share": share, "excess": stay - share}


def bootstrap(mat, reps=10000, block=60, seed=7):
    """Moving-block bootstrap over dates; all pairs move together."""
    rng = np.random.default_rng(seed)
    T = mat.shape[1]
    idx, a, b = strided(mat)
    bars = np.zeros((T, 5))
    n_from, n_stay = np.zeros((T, 5)), np.zeros((T, 5))
    for i in range(5):
        bars[:, i] = (mat == i).sum(axis=0)
        n_from[idx, i] = (a == i).sum(axis=0)
        n_stay[idx, i] = ((a == i) & (b == i)).sum(axis=0)
    cum = [np.vstack([np.zeros(5), np.cumsum(x, axis=0)]) for x in (bars, n_from, n_stay)]
    sums = [x[block:] - x[:-block] for x in cum]  # one row per block start
    picks = rng.integers(0, len(sums[0]), size=(reps, math.ceil(T / block)))
    B, F, S = (s[picks].sum(axis=1) for s in sums)
    share = B / B.sum(axis=1, keepdims=True)
    stay = np.divide(S, F, out=np.full(S.shape, np.nan), where=F > 0)
    return np.nanpercentile(stay - share, [2.5, 97.5], axis=0)


# ---------------------------------------------------------------- parity
def live_functions(data_slot: dict):
    """Execute the repo's own efficiency_ratio/_atr_from_candles without importing
    their modules (which would pull in the broker client)."""
    ns = {"List": List, "Optional": Optional, "Tuple": Tuple,
          "get_candles": lambda inst, gran, count=0: data_slot["candles"][-count:]}
    for path, name in ((ROOT / "utils" / "strategy_helpers.py", "_atr_from_candles"),
                       (ROOT / "utils" / "range_detector.py", "efficiency_ratio")):
        tree = ast.parse(path.read_text())
        node = next(x for x in tree.body if isinstance(x, ast.FunctionDef) and x.name == name)
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), ns)
    return ns["efficiency_ratio"]


def parity(data: dict, tags: dict) -> dict:
    slot: dict = {}
    live = live_functions(slot)
    checked, bad, er_max, d_max = 0, [], 0.0, 0.0
    for p, df in data.items():
        candles = [{"mid": {"h": r.high, "l": r.low, "c": r.close}} for r in df.itertuples()]
        for t in range(LOOKBACK, len(df)):
            slot["candles"] = candles[max(0, t - 60): t + 1]
            er, m = live(p, LOOKBACK, ATR_N)
            mine_er, mine_d = tags[p]["er"][t], tags[p]["d"][t]
            checked += 1
            if er is None or m.get("d") is None:
                bad.append((p, str(df.timestamp.iloc[t].date()), "live returned None", m.get("error")))
                continue
            de, dd = abs(er - mine_er), abs(m["d"] - mine_d)
            er_max, d_max = max(er_max, de), max(d_max, dd)
            if de > 1e-9 or dd > 5.01e-4:  # live D is rounded to 3 dp
                bad.append((p, str(df.timestamp.iloc[t].date()), de, dd))
    return {"checked": checked, "mismatches": len(bad), "examples": bad[:10],
            "max_abs_er_diff": er_max, "max_abs_d_diff": d_max}


# ---------------------------------------------------------------- output
def write_jsonl(data, tags, path: Path, source: str) -> int:
    rows = 0
    with path.open("w") as fh:
        for p, df in data.items():
            g = tags[p]
            prev, dwell = None, 0
            for t in range(LOOKBACK, len(df)):
                cur = STATES[g["state"][t]]
                dwell = dwell + 1 if cur == prev else 1
                fh.write(json.dumps({
                    "bar_date": str(df.timestamp.iloc[t].date()), "pair": p, "timeframe": "D",
                    "er20": round(float(g["er"][t]), 6), "d_atr": round(float(g["d"][t]), 6),
                    "dir": int(g["dir"][t]), "break_flag": bool(g["break"][t]),
                    "state_raw": STATES[g["raw"][t]], "state_prev": prev, "state_curr": cur,
                    "dwell_bars": dwell, "n_i": None, "q_i": None, "matrix_status": "OFF",
                    "data_source": source, "tagger_version": VERSION}) + "\n")
                prev = cur
                rows += 1
    return rows


def pct(x):
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{100 * x:.1f}%"


def table(header, rows):
    return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
                     + ["| " + " | ".join(map(str, r)) + " |" for r in rows])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shuffles", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=20270102)
    ap.add_argument("--as-of", default=str(date.today()))
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    args = ap.parse_args()
    if args.shuffles < 500:
        ap.error("v0.2 requires at least 500 shuffles")
    as_of = date.fromisoformat(args.as_of)

    src = args.data_dir.resolve()
    rerun = src != DATA_DIR.resolve()
    out_dir = OUT_DIR.with_name(f"state_gate_{src.name}") if rerun else OUT_DIR
    source = str(src.relative_to(ROOT)) if src.is_relative_to(ROOT) else str(src)
    data, info = load(as_of, src)
    if not data:
        raise SystemExit(f"no CSV files in {src}")
    if len({tuple(df.timestamp) for df in data.values()}) != 1:
        raise SystemExit("pairs do not share one calendar; date-block tests need it")
    dates = next(iter(data.values())).timestamp.iloc[LOOKBACK:]
    mat, tags = tag_all(data)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = ["# Gate 0 report: FX state machine " + VERSION + (" (DATA CORRECTION RERUN)" if rerun else ""),
           "", f"Data source: `{source}`", ""]
    say = out.append

    last = max(v["last_closed"] for v in info.values())
    age = (as_of - date.fromisoformat(last)).days
    say(f"## Data\n\n{len(data)} pairs, {dates.iloc[0].date()} to {dates.iloc[-1].date()} tagged. "
        f"Latest closed bar: **{last}**, {age} days before {as_of}."
        + (" **DATA NEEDS REFRESHING.**" if age > 4 else "") + "\n")
    say(table(["pair", *next(iter(info.values())).keys()], [[p, *v.values()] for p, v in info.items()]))

    par = parity(data, tags)
    say("\n## Parity with CHOPPY_TREND code (same CSV bars; no broker data)\n")
    say(f"Checked {par['checked']} pair-dates. Mismatches: **{par['mismatches']}**. "
        f"Max |ER diff| {par['max_abs_er_diff']:.2e}, max |D diff| {par['max_abs_d_diff']:.2e} (live D is rounded).")
    for e in par["examples"]:
        say(f"- MISMATCH {e}")

    flat = mat.ravel()
    d_all = np.concatenate([tags[p]["d"][LOOKBACK:] for p in data])
    er_all = np.concatenate([tags[p]["er"][LOOKBACK:] for p in data])
    say("\n## State summary\n")
    say(f"D < 1.0 on {pct((d_all < 1).mean())} of bars; D >= 2.0 on {pct((d_all >= 2).mean())}. "
        f"D quartiles {np.round(np.quantile(d_all, [.25, .5, .75]), 2).tolist()}. "
        f"ER >= 0.35 on {pct((er_all >= .35).mean())}; ER >= 0.50 on {pct((er_all >= .5).mean())}.\n")
    runs = {i: [] for i in range(5)}
    for row in mat:
        cut = np.flatnonzero(np.diff(row)) + 1
        for seg in np.split(row, cut):
            runs[seg[0]].append(len(seg))
    say(table(["state", "bars", "share", "runs", "mean dwell", "median", "p90", "max"],
              [[STATES[i], int((flat == i).sum()), pct((flat == i).mean()), len(runs[i]),
                round(float(np.mean(runs[i])), 1), float(np.median(runs[i])),
                float(np.quantile(runs[i], .9)), max(runs[i])] if runs[i] else [STATES[i], 0, "0.0%", 0, "-", "-", "-", "-"]
               for i in range(5)]))
    trans = np.zeros((5, 5), int)
    np.add.at(trans, (mat[:, :-1].ravel(), mat[:, 1:].ravel()), 1)
    say("\n1-bar transition counts (row = from):\n")
    say(table(["from \\ to", *STATES], [[STATES[i], *trans[i]] for i in range(5)]))

    real = control_stats(mat)
    real_vol = vol_stats(data)
    controls = {}
    for name, common in (("common-date shuffle (decisive)", True), ("independent per-pair shuffle", False)):
        controls[name] = shuffle_test(data, args.shuffles, common, args.seed + (0 if common else 1))

    rw_pass, det_differs = {}, {}
    say(f"\n## Test 1: random-walk control ({args.shuffles} shuffles each)\n")
    say("p = (1 + shuffles >= real) / (1 + shuffles), one-sided. Metrics for deterioration are two-sided.\n")
    for name, (sim, vols) in controls.items():
        rows = []
        for k, label in (("stay1", "p_stay h=1"), ("stay5", "p_stay h=5"), ("det5", "deterioration 5 bars"),
                         ("share", "share")):
            for i in (range(5) if k != "det5" else (TREND, ACCEL)):
                s = sim[k][:, i]
                s = s[~np.isnan(s)]
                r = real[k][i]
                lo, med, p95, hi = np.percentile(s, [2.5, 50, 95, 97.5])
                up = (1 + (s >= r).sum()) / (1 + len(s))
                p = min(1.0, 2 * min(up, (1 + (s <= r).sum()) / (1 + len(s)))) if k == "det5" else up
                rows.append([label, STATES[i], pct(r), pct(med), f"{pct(lo)} to {pct(hi)}", pct(p95), f"{p:.3f}"])
                if k == "det5" and "decisive" in name:
                    det_differs[i] = bool(r < lo or r > hi)
        say(f"### {name}\n")
        say(table(["metric", "state", "real", "shuffled median", "shuffled 95% range", "shuffled p95", "p"], rows))
        say("\n" + table(["volatility measure", "real", "shuffled mean", "shuffled 95% range"],
                         [[k, f"{v:.3f}", f"{vols[k].mean():.3f}",
                           f"{vols[k].quantile(.025):.3f} to {vols[k].quantile(.975):.3f}"]
                          for k, v in real_vol.items()]) + "\n")
        rw_pass[name] = {i: {h: bool(real[f"stay{h}"][i] > np.percentile(sim[f"stay{h}"][:, i], 95))
                             for h in (1, 5)} for i in (TREND, ACCEL)}

    full = excess(mat)
    half = mat.shape[1] // 2
    h1, h2 = excess(mat, keep=(0, half)), excess(mat, keep=(half, mat.shape[1]))
    ci = bootstrap(mat)
    say("## Test 2: non-overlapping sample (stride 20, offset 0)\n")
    say(f"Halves split at {dates.iloc[half].date()}. CI: 60-bar moving-block bootstrap of excess, 10,000 reps.\n")
    say(table(["state", "n", "p_stay", "share", "excess", "95% CI", "1st half n / excess", "2nd half n / excess"],
              [[STATES[i], full["n"][i], pct(full["stay"][i]), pct(full["share"][i]), pct(full["excess"][i]),
                f"{pct(ci[0][i])} to {pct(ci[1][i])}", f"{h1['n'][i]} / {pct(h1['excess'][i])}",
                f"{h2['n'][i]} / {pct(h2['excess'][i])}"] for i in range(5)]))
    offs = np.array([excess(mat, o)["excess"] for o in range(STRIDE)])
    say("\nSensitivity across all 20 offsets (not part of the rule):\n")
    say(table(["state", "min excess", "median", "max", "offsets >= 10 points"],
              [[STATES[i], pct(np.nanmin(offs[:, i])), pct(np.nanmedian(offs[:, i])), pct(np.nanmax(offs[:, i])),
                int((offs[:, i] >= MIN_EXCESS).sum())] for i in (TREND, ACCEL)]))

    say("\n## Verdict\n")
    decisive = "common-date shuffle (decisive)"
    rows, passed = [], []
    for i in (TREND, ACCEL):
        a = rw_pass[decisive][i]
        c1 = a[1] and a[5]
        c2 = bool(full["excess"][i] >= MIN_EXCESS)
        c3 = bool(h1["excess"][i] > 0 and h2["excess"][i] > 0)
        yn = lambda v: "yes" if v else "no"
        rows.append([STATES[i], yn(a[1]), yn(a[5]), yn(c2), yn(c3), "PASS" if c1 and c2 and c3 else "FAIL"])
        if c1 and c2 and c3:
            passed.append(STATES[i])
    say(table(["state", "beats p95 h=1", "beats p95 h=5", "excess >= 10", "positive in both halves", "result"], rows))
    say(f"\n# GATE 0: {'PASS (' + ', '.join(passed) + ')' if passed else 'FAIL'}\n")
    other = rw_pass["independent per-pair shuffle"]
    loose = any((rw_pass[decisive][i][1] or rw_pass[decisive][i][5]) and full["excess"][i] >= MIN_EXCESS
                and h1["excess"][i] > 0 and h2["excess"][i] > 0 for i in (TREND, ACCEL))
    say(f"- If either horizon were enough (instead of both): {'PASS' if loose else 'FAIL'}.")
    say(f"- Independent per-pair shuffle, beats p95 (h=1, h=5): "
        + "; ".join(f"{STATES[i]} {other[i][1]}, {other[i][5]}" for i in other))
    say("- Deterioration rate outside the shuffled 95% range: "
        + "; ".join(f"{STATES[i]} {'yes' if v else 'no'}" for i, v in det_differs.items()))

    say("\n## Caveats\n")
    stale = [p for p, v in info.items() if v["median_abs_close_open_over_range"] < 0.05]
    if stale:
        say(f"- In {len(stale)} of {len(info)} files the close is almost always equal to the same bar's open, "
            "so `close` is a start-of-bar price, not a daily close. This affects ATR14 and `break`.")
    say("- Live OANDA CHOPPY_TREND values were not compared; parity is against the repo's ER code on these CSVs.")
    say("- The shuffled controls remove volatility clustering (see the volatility tables), so they are an "
        "imperfect null. Test 2 does not use them.")
    n = write_jsonl(data, tags, out_dir / "state_telemetry.jsonl", source)
    say(f"- Telemetry: {n} rows in {out_dir.name}/state_telemetry.jsonl")
    (out_dir / "gate0_report.md").write_text("\n".join(out) + "\n")
    print("\n".join(out))


if __name__ == "__main__":
    main()
