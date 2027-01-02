#!/usr/bin/env python
"""Read-only: whipsaw rate by state label (v0.2, labels only, no matrix).

    python ml/whipsaw_by_state.py [--data-dir ml/data/daily_oanda] [--as-of YYYY-MM-DD]

v0.2 definition: after an entry at a daily close, price first moves >= 0.5 ATR in
favour, then hits a 1.0 ATR stop within 10 bars.

No trade candidates are logged, so these readings were fixed BEFORE the first run:
  W1  One hypothetical entry per pair per tagged bar, at that close, in the direction
      of the 20-bar net move (dir). dir = 0 is skipped. This is NOT the bot's signals.
  W2  ATR14 at the entry bar (same as the tagger). Bars t+1..t+10; entries without
      10 later bars are skipped.
  W3  Daily bars hide intrabar order. The favourable move must come on an EARLIER bar
      than the stop. A first bar touching both counts as "stopped first"; the other
      reading is reported as a sensitivity.
  W4  Primary comparison: rate in EXHAUST+BREAK minus rate in TREND+ACCEL.
  W5  Worth pursuing only if that difference is > 0, its 95% date-block bootstrap
      interval (60 bars, all pairs together) excludes 0, and it is > 0 in both halves.
      W5 is not in v0.2 and does not promote anything: promotion needs A/B/C.
"""
from __future__ import annotations

import argparse
import math
import sys
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from state_replay import ATR_N, LOOKBACK, ROOT, STATES, load, pct, table, tag  # noqa: E402

HORIZON, FAV, STOP, BLOCK = 10, 0.5, 1.0, 60
NEITHER, WHIPSAW, STOPPED_FIRST, AMBIGUOUS = 0, 1, 2, 3


def outcome(entry, atr, side, highs, lows) -> int:
    """highs/lows are the bars after entry, oldest first."""
    seen_fav = False
    for h, l in zip(highs, lows):
        fav = (h - entry if side > 0 else entry - l) >= FAV * atr
        stop = (entry - l if side > 0 else h - entry) >= STOP * atr
        if stop:
            if seen_fav:
                return WHIPSAW
            return AMBIGUOUS if fav else STOPPED_FIRST
        seen_fav = seen_fav or fav
    return NEITHER


def atr14(h, l, c):
    pc = np.concatenate([[np.nan], c[:-1]])
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    out = np.full(len(c), np.nan)
    for t in range(ATR_N, len(c)):
        out[t] = tr[t - ATR_N + 1: t + 1].mean()
    return out


def collect(data: dict):
    """(date index, state, outcome) per entry."""
    rows = []
    for df in data.values():
        h, l, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
        g, atr = tag(h, l, c), atr14(h, l, c)
        for t in range(LOOKBACK, len(c) - HORIZON):
            side = g["dir"][t]
            if side == 0 or math.isnan(atr[t]) or atr[t] <= 0:
                continue
            nxt = slice(t + 1, t + 1 + HORIZON)
            rows.append((t - LOOKBACK, int(g["state"][t]), outcome(c[t], atr[t], side, h[nxt], l[nxt])))
    return np.array(rows)


def counts(rows, T, states, codes):
    """Per-date numerator and denominator."""
    m = np.isin(rows[:, 1], states)
    den = np.bincount(rows[m, 0], minlength=T).astype(float)
    num = np.bincount(rows[m & np.isin(rows[:, 2], codes), 0], minlength=T).astype(float)
    return num, den


def block_sums(x, picks):
    cum = np.concatenate([[0.0], np.cumsum(x)])
    return (cum[BLOCK:] - cum[:-BLOCK])[picks].sum(axis=1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, default=ROOT / "ml" / "data" / "daily_oanda")
    ap.add_argument("--as-of", default=str(date.today()))
    args = ap.parse_args()
    src = args.data_dir.resolve()
    data, _ = load(date.fromisoformat(args.as_of), src)
    if not data:
        raise SystemExit(f"no CSV files in {src}")
    if len({tuple(df.timestamp) for df in data.values()}) != 1:
        raise SystemExit("pairs do not share one calendar")
    rows = collect(data)
    T = int(rows[:, 0].max()) + 1
    half = T // 2
    rng = np.random.default_rng(20270102)
    picks = rng.integers(0, T - BLOCK + 1, size=(10000, math.ceil(T / BLOCK)))

    def rate(states, codes, lo=0, hi=T):
        n, d = counts(rows, T, states, codes)
        return n[lo:hi].sum() / d[lo:hi].sum()

    def boot(states, codes):
        n, d = counts(rows, T, states, codes)
        return block_sums(n, picks) / block_sums(d, picks)

    everything = list(range(5))
    source = src.relative_to(ROOT) if src.is_relative_to(ROOT) else src
    out = ["# Whipsaw rate by state (v0.2, labels only)", "",
           f"Data: `{source}`, {len(data)} pairs, {len(rows)} hypothetical entries. "
           "Entries follow the 20-bar direction; they are not the bot's signals.", ""]
    body = []
    base = boot(everything, [WHIPSAW])
    for name, s in [(STATES[i], [i]) for i in range(5)] + [("all", everything)]:
        diff = boot(s, [WHIPSAW]) - base
        body.append([name, int(np.isin(rows[:, 1], s).sum()), pct(rate(s, [WHIPSAW])),
                     "-" if name == "all" else f"{pct(np.percentile(diff, 2.5))} to {pct(np.percentile(diff, 97.5))}",
                     pct(rate(s, [STOPPED_FIRST, AMBIGUOUS])),
                     pct(rate(s, [WHIPSAW, STOPPED_FIRST, AMBIGUOUS]))])
    out.append(table(["state", "entries", "whipsaw rate", "95% CI vs all", "stopped first", "stopped in total"], body))
    late, trend = [3, 4], [1, 2]
    out += ["", "## Primary comparison: EXHAUST+BREAK minus TREND+ACCEL", ""]
    body, verdicts = [], {}
    for label, codes in (("whipsaw (primary)", [WHIPSAW]), ("whipsaw (same-bar counted)", [WHIPSAW, AMBIGUOUS]),
                         ("stopped in total (context)", [WHIPSAW, STOPPED_FIRST, AMBIGUOUS])):
        diff = rate(late, codes) - rate(trend, codes)
        lo, hi = np.percentile(boot(late, codes) - boot(trend, codes), [2.5, 97.5])
        h1 = rate(late, codes, 0, half) - rate(trend, codes, 0, half)
        h2 = rate(late, codes, half, T) - rate(trend, codes, half, T)
        verdicts[label] = diff > 0 and lo > 0 and h1 > 0 and h2 > 0
        body.append([label, pct(rate(late, codes)), pct(rate(trend, codes)), pct(diff),
                     f"{pct(lo)} to {pct(hi)}", pct(h1), pct(h2)])
    out.append(table(["measure", "EXHAUST+BREAK", "TREND+ACCEL", "difference", "95% CI", "1st half", "2nd half"], body))
    out += ["", f"# W5: {'WORTH PURSUING' if verdicts['whipsaw (primary)'] else 'NOT SUPPORTED'}", ""]
    out_dir = ROOT / "ml" / "out" / f"state_gate_{src.name}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "whipsaw_by_state.md").write_text("\n".join(out))
    print("\n".join(out))


if __name__ == "__main__":
    main()
