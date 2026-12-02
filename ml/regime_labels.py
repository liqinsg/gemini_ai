"""Reference implementation of regime_label_spec.md (v0.1).

Shared by build_features.py and label_distribution.py so that the labels in the
dataset and the labels recomputed for sensitivity analysis come from one code path.

Conventions
-----------
* All frames are indexed by bar CLOSE time (UTC), sorted ascending.
* Label at row t uses only the forward window (t, t+H] (H rows = H trading hours,
  weekends are absent from the data so they do not consume horizon).
* Baseline scale factors (daily ATR, trailing volatility distribution) use data <= t.
* The weekend gap (>= 40h between consecutive bars) is removed from price paths
  (gap-adjusted prices), so a Sunday-open gap is never measured as a trend.
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

REGIMES = ("STRONG_MOMENTUM", "NEUTRAL", "CONSOLIDATION", "HIGH_VOLATILITY")
WEEKEND_GAP_HOURS = 40.0


@dataclass(frozen=True)
class LabelParams:
    horizon: int = 24            # H, in trading-hour bars
    er_trend: float = 0.35       # STRONG_MOMENTUM: ER >=
    d_trend: float = 1.0         # STRONG_MOMENTUM: D >=   (daily-ATR units)
    vp_high: float = 90.0        # HIGH_VOLATILITY: VP >=  (percentile, 0-100)
    vp_low: float = 30.0         # CONSOLIDATION: VP <=
    d_consol: float = 0.5        # CONSOLIDATION: D <=
    r_consol: float = 1.0        # CONSOLIDATION: R <=
    min_dwell: int = 3           # persistence filter (bars)
    rv_hist_days: int = 250      # trailing distribution length for VP
    bars_per_day: int = 24
    max_missing_bars: int = 2    # window invalid if more bars missing

    def replace(self, **kw) -> "LabelParams":
        return dataclasses.replace(self, **kw)

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "LabelParams":
        names = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})

    @classmethod
    def from_json(cls, path: str | Path) -> "LabelParams":
        return cls.from_dict(json.loads(Path(path).read_text()))


# --------------------------------------------------------------------------- #
# Gap handling
# --------------------------------------------------------------------------- #
def gap_info(df: pd.DataFrame) -> pd.DataFrame:
    """df: index=close_time, columns open/high/low/close.

    Returns lr (gap-aware log return), missing (bars missing before each bar,
    weekend closures excluded), is_gap, and gap-adjusted OHLC (adj_*).
    """
    ct = pd.Series(df.index, index=df.index)
    gap_h = ct.diff().dt.total_seconds() / 3600.0
    is_gap = (gap_h >= WEEKEND_GAP_HOURS).fillna(False)
    missing = (gap_h - 1.0).clip(lower=0).round().where(~is_gap, 0.0).fillna(0.0)

    prev_close = df["close"].shift()
    jump = (df["open"] - prev_close).where(is_gap, 0.0).fillna(0.0)
    cum = jump.cumsum()

    lr = np.log(df["close"] / prev_close)
    lr = lr.where(~is_gap, np.log(df["close"] / df["open"]))

    out = pd.DataFrame(index=df.index)
    out["lr"] = lr
    out["missing"] = missing
    out["is_gap"] = is_gap
    for c in ("open", "high", "low", "close"):
        out[f"adj_{c}"] = df[c] - cum
    return out


# --------------------------------------------------------------------------- #
# Forward measurements
# --------------------------------------------------------------------------- #
def _trailing_rank(v: np.ndarray, hist: np.ndarray, n_hist: int,
                   chunk: int = 2048, min_frac: float = 0.8) -> np.ndarray:
    """Percentile rank (0-100) of v[i] within hist[i-n_hist+1 : i+1]. Past-only."""
    n = len(v)
    out = np.full(n, np.nan)
    if n < n_hist:
        return out
    win = np.lib.stride_tricks.sliding_window_view(hist, n_hist)
    for s in range(0, len(win), chunk):
        w = win[s:s + chunk]
        idx = np.arange(s, s + len(w)) + n_hist - 1
        vv = v[idx]
        with np.errstate(invalid="ignore"):
            lt = (w < vv[:, None]).sum(axis=1)
        valid_hist = (~np.isnan(w)).sum(axis=1)
        res = 100.0 * lt / np.maximum(valid_hist, 1)
        res[np.isnan(vv) | (valid_hist < min_frac * n_hist)] = np.nan
        out[idx] = res
    return out


def forward_measurements(df: pd.DataFrame, atr_d: pd.Series, p: LabelParams) -> pd.DataFrame:
    """D, ER, R, VP over (t, t+H] plus validity. df index = close_time."""
    H = p.horizon
    g = gap_info(df)
    c = g["adj_close"]

    net = (c.shift(-H) - c).abs()
    cum_path = c.diff().abs().fillna(0.0).cumsum()
    path = cum_path.shift(-H) - cum_path
    er = net / path.where(path > 0)

    fmax = g["adj_high"].rolling(H).max().shift(-H)
    fmin = g["adj_low"].rolling(H).min().shift(-H)

    atr = atr_d.where(atr_d > 0)
    D = net / atr
    R = (fmax - fmin) / atr

    trail_rv = g["lr"].rolling(H).std()
    fwd_rv = trail_rv.shift(-H)
    vp = _trailing_rank(fwd_rv.to_numpy(float), trail_rv.to_numpy(float),
                        p.rv_hist_days * p.bars_per_day)

    fwd_missing = g["missing"].rolling(H).sum().shift(-H)

    m = pd.DataFrame(index=df.index)
    m["D"] = D
    m["ER"] = er
    m["R"] = R
    m["VP"] = vp
    m["fwd_missing"] = fwd_missing
    m["label_valid"] = (
        m[["D", "ER", "R", "VP"]].notna().all(axis=1) & (fwd_missing <= p.max_missing_bars)
    )
    return m


# --------------------------------------------------------------------------- #
# Classification + persistence filter
# --------------------------------------------------------------------------- #
def classify(D, ER, R, VP, valid, p: LabelParams) -> pd.Series:
    """Spec section 3. Priority: STRONG_MOMENTUM > HIGH_VOLATILITY > CONSOLIDATION > NEUTRAL."""
    D, ER, R, VP = (np.asarray(x, float) for x in (D, ER, R, VP))
    valid = np.asarray(valid, bool)
    lab = np.full(len(D), "NEUTRAL", dtype=object)
    with np.errstate(invalid="ignore"):
        consol = (VP <= p.vp_low) & (D <= p.d_consol) & (R <= p.r_consol)
        hv = VP >= p.vp_high
        mom = (ER >= p.er_trend) & (D >= p.d_trend)
    lab[consol] = "CONSOLIDATION"     # applied in ascending priority,
    lab[hv] = "HIGH_VOLATILITY"       # highest priority written last
    lab[mom] = "STRONG_MOMENTUM"
    lab[~valid] = None
    return pd.Series(lab, dtype=object)


def runs_of(arr) -> list[tuple[int, int, object]]:
    """Run-length encode; consecutive NaN/None count as one run."""
    n = len(arr)
    runs = []
    if n == 0:
        return runs
    s = 0
    for i in range(1, n + 1):
        if i == n:
            runs.append((s, i, arr[s]))
            break
        a, b = arr[i], arr[s]
        na, nb = pd.isna(a), pd.isna(b)
        same = (na and nb) or (not na and not nb and a == b)
        if not same:
            runs.append((s, i, arr[s]))
            s = i
    return runs


def _persistence_pass(arr: np.ndarray, min_dwell: int, tie_neutral: bool) -> np.ndarray:
    out = arr.copy()
    runs = runs_of(arr)
    for k, (s, e, lab) in enumerate(runs):
        if pd.isna(lab) or (e - s) >= min_dwell:
            continue
        prev = ((runs[k - 1][1] - runs[k - 1][0], runs[k - 1][2])
                if k > 0 and not pd.isna(runs[k - 1][2]) else None)
        nxt = ((runs[k + 1][1] - runs[k + 1][0], runs[k + 1][2])
               if k < len(runs) - 1 and not pd.isna(runs[k + 1][2]) else None)
        if prev is None and nxt is None:
            new = "NEUTRAL"
        elif prev is None:
            new = nxt[1]
        elif nxt is None:
            new = prev[1]
        elif prev[0] != nxt[0]:
            new = prev[1] if prev[0] > nxt[0] else nxt[1]
        else:                                    # tie
            new = "NEUTRAL" if tie_neutral else prev[1]
        out[s:e] = new
    return out


def persistence_filter(labels: pd.Series, min_dwell: int, max_passes: int = 10) -> pd.Series:
    """Spec section 4. Runs shorter than min_dwell take the label of the longer neighbouring run;
    ties and runs with no valid neighbour become NEUTRAL. A tie-NEUTRAL run can itself be short, so
    the pass is repeated (from the 2nd pass ties go to the previous run, which guarantees
    convergence). Invalid rows stay NaN; valid stretches shorter than min_dwell may remain."""
    arr = labels.to_numpy(dtype=object)
    for i in range(max_passes):
        new = _persistence_pass(arr, min_dwell, tie_neutral=(i == 0))
        if all((a is b) or (pd.isna(a) and pd.isna(b)) or a == b for a, b in zip(arr, new)):
            break
        arr = new
    return pd.Series(arr, index=labels.index, dtype=object)


def label_from_measurements(m: pd.DataFrame, p: LabelParams) -> tuple[pd.Series, pd.Series]:
    """Returns (label_raw, label) for ONE pair (rows contiguous in time)."""
    raw = classify(m["D"], m["ER"], m["R"], m["VP"], m["label_valid"], p)
    raw.index = m.index
    return raw, persistence_filter(raw, p.min_dwell)
