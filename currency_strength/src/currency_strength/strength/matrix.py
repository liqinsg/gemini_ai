"""28-pair cross-sectional strength core (project-agnostic).

Ported **verbatim in behaviour** from ``gemini_ai/utils/strength_matrix_28.py``
with all project coupling removed:

  - candle fetch, universe loading, timeframe-config lookup,
  - log/state file paths, env switches (``STRENGTH_28_*``)

are replaced by explicit injection (``CandleProvider`` / ``universe`` /
``PairConfigProvider`` / ``state_path`` / ``weight``). This module performs
**pure computation only** — no I/O, no ``import utils.*``, no ``os.environ``.

Numerics (z-score, EMA decay, momentum) are intentionally left unchanged so a
parity test can assert byte-for-byte agreement with the legacy implementation.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

# ---------- defaults (values match the legacy module) ----------
SHORT_TFS = ("M30", "H1")
LONG_TFS = ("H4", "D1")
# OANDA granularity 别名（get_candles 使用 OANDA 粒度名）
TF_GRANULARITY = {"M15": "M15", "M30": "M30", "H1": "H1", "H4": "H4", "D1": "D", "D": "D"}
MIN_PAIRS = 24
REQUIRED_CCY = ("USD", "EUR", "GBP", "JPY", "AUD", "CHF")
# 6 货币两两去自乘/去重 = C(6,2) = 15 对；仅用于计算每货币方向一致性。
CONSISTENCY_CCY = ("EUR", "USD", "GBP", "AUD", "JPY", "CHF")
CONSISTENCY_PAIR_COUNT = 5  # 每个货币出现在另外 5 个交叉对
DEFAULT_CONSISTENCY = 1.0  # 缺失/未覆盖 → fail-open，不惩罚
HALF_LIFE_SEC = 6 * 3600
CLIP_MULT_LOW, CLIP_MULT_HIGH = 0.5, 1.5
CANDLE_COUNT = 101
MIN_CANDLES = 50

# Provider 签名: (inst, tf) -> {"h","l","c"} ndarray 字典；失败返回 None。
CandleProvider = Callable[[str, str], Optional[Dict[str, np.ndarray]]]
# 时间框架权重来源: (inst) -> {"weights": {tf: w, ...}}
PairConfigProvider = Callable[[str], Dict[str, Any]]

DEFAULT_PAIR_CONFIG: Dict[str, Any] = {
    "primary": "H1",
    "confirm": ["H4"],
    "weights": {"H1": 0.4, "H4": 0.6},
}


# ---------- 指标 ----------
def _true_range_atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 14) -> Optional[float]:
    if len(c) < n + 1:
        return None
    tr = np.maximum.reduce(
        [h[1:] - l[1:], np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])]
    )
    val = float(tr[-n:].mean())
    return val + 1e-12 if val > 0 else None


def tf_momentum(data: Dict[str, np.ndarray]) -> Tuple[Optional[float], Optional[float]]:
    """返回 (slope/ATR, ATR)；数据不足或 ATR 无效时返回 (None, None)。"""
    c = np.asarray(data.get("c"), dtype=float)
    h = np.asarray(data.get("h"), dtype=float)
    l = np.asarray(data.get("l"), dtype=float)
    if len(c) < MIN_CANDLES:
        return None, None
    slope = float(np.polyfit(np.arange(len(c)), c, 1)[0])
    atr = _true_range_atr(h, l, c)
    if atr is None or atr <= 0:
        return None, None
    return slope / atr, float(atr)


def _weighted_mean(items: List[Tuple[float, float]]) -> Optional[float]:
    if not items:
        return None
    total_w = sum(w for w, _ in items)
    if total_w <= 0:
        return None
    return sum(w * m for w, m in items) / total_w


@dataclass
class PairMomentum:
    pair: str
    short: Optional[float] = None
    long: Optional[float] = None
    blended: Optional[float] = None
    atrs: Dict[str, float] = field(default_factory=dict)
    tfs_used: List[str] = field(default_factory=list)


def compute_pair_momentum(
    inst: str,
    provider: CandleProvider,
    pair_config: Optional[PairConfigProvider] = None,
) -> Optional[PairMomentum]:
    cfg = pair_config(inst) if pair_config is not None else DEFAULT_PAIR_CONFIG
    weights: Dict[str, float] = cfg.get("weights", {"H1": 1.0})
    short_items: List[Tuple[float, float]] = []
    long_items: List[Tuple[float, float]] = []
    all_items: List[Tuple[float, float]] = []
    atrs: Dict[str, float] = {}
    used: List[str] = []
    for tf, w in weights.items():
        gran = TF_GRANULARITY.get(tf, tf)
        data = provider(inst, gran)
        if not data:
            continue
        m, atr = tf_momentum(data)
        if m is None:
            continue
        atrs[tf] = atr
        used.append(tf)
        bucket = short_items if tf in SHORT_TFS else long_items
        bucket.append((float(w), m))
        all_items.append((float(w), m))
    blended = _weighted_mean(all_items)
    if blended is None:
        return None
    return PairMomentum(
        pair=inst,
        short=_weighted_mean(short_items),
        long=_weighted_mean(long_items),
        blended=blended,
        atrs=atrs,
        tfs_used=used,
    )


# ---------- 横截面聚合 ----------
def zscore(raw: Dict[str, float]) -> Dict[str, float]:
    if not raw:
        return {}
    vals = np.array(list(raw.values()), dtype=float)
    std = max(float(vals.std()), 1e-6)
    mu = float(vals.mean())
    return {k: float((v - mu) / std) for k, v in raw.items()}


def _bucketize(pairs: Dict[str, PairMomentum], attr: str) -> Dict[str, float]:
    buckets: Dict[str, List[float]] = {}
    for inst, pm in pairs.items():
        val = getattr(pm, attr, None)
        if val is None:
            continue
        base, quote = inst.split("_")
        buckets.setdefault(base, []).append(val)
        buckets.setdefault(quote, []).append(-val)
    return {k: float(np.mean(v)) for k, v in buckets.items() if v}


# ---------- 货币方向一致性（T1） ----------
def consistency_pairs(universe: List[str]) -> List[str]:
    """6 货币两两去重的 15 对，按 28 对 universe 的规范朝向归一。"""
    univ = set(universe)
    out: List[str] = []
    for a, b in combinations(CONSISTENCY_CCY, 2):
        ab, ba = f"{a}_{b}", f"{b}_{a}"
        if ab in univ:
            out.append(ab)
        elif ba in univ:
            out.append(ba)
        else:
            out.append(ab)
    return out


def assert_consistency_subset(universe: List[str]) -> bool:
    """硬前置断言：15 对必须全部落在 28 对 universe 内。违反即抛 AssertionError。"""
    univ = set(universe)
    pairs = consistency_pairs(univ)
    missing = [p for p in pairs if p not in univ]
    assert not missing, f"consistency pairs not in 28-pair universe: {missing}"
    assert len(pairs) == 15, f"expected 15 consistency pairs, got {len(pairs)}"
    return True


def _pair_trend(pm: Optional[PairMomentum]) -> Optional[str]:
    """单对 K 线趋势方向：blended>0 → 基准货币强 → 'UP'；否则 'DOWN'；无数据 → None。"""
    if pm is None or pm.blended is None:
        return None
    return "UP" if pm.blended > 0 else "DOWN"


def compute_ccy_consistency(
    pair_momentum: Dict[str, PairMomentum],
    universe: List[str],
) -> Tuple[Dict[str, float], Dict[str, Dict[str, int]]]:
    """每货币在其 5 个交叉对中的方向一致性。返回 ``(consistency, counts)``。"""
    counts: Dict[str, Dict[str, int]] = {
        c: {"up": 0, "down": 0, "missing": 0} for c in CONSISTENCY_CCY
    }
    for inst in consistency_pairs(universe):
        base, quote = inst.split("_")
        if base not in counts or quote not in counts:
            continue
        trend = _pair_trend(pair_momentum.get(inst))
        for ccy, is_base in ((base, True), (quote, False)):
            entry = counts[ccy]
            if trend is None:
                entry["missing"] += 1
            elif (trend == "UP") == is_base:
                entry["up"] += 1
            else:
                entry["down"] += 1
    consistency: Dict[str, float] = {}
    for ccy, e in counts.items():
        consistency[ccy] = (
            DEFAULT_CONSISTENCY
            if e["missing"] > 0
            else max(e["up"], e["down"]) / CONSISTENCY_PAIR_COUNT
        )
    return consistency, counts


# ---------- 时间基 EMA ----------
class TimeEma:
    """按经过秒数调整 alpha 的强弱衰减；状态持久化到 JSON（仅观察层）。

    ``state_path=None`` → 纯内存（不读不写文件），便于测试与解耦。
    """

    def __init__(self, state_path: Optional[Path] = None, half_life_sec: float = HALF_LIFE_SEC):
        self.state_path = Path(state_path) if state_path is not None else None
        self.half_life_sec = half_life_sec
        self._state: Dict[str, Dict[str, float]] = {}
        self._load()

    def _load(self) -> None:
        if self.state_path is None:
            return
        try:
            if self.state_path.exists():
                self._state = json.loads(self.state_path.read_text())
        except Exception:
            self._state = {}

    def _save(self) -> None:
        if self.state_path is None:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, indent=1))
            tmp.replace(self.state_path)
        except Exception:
            pass

    def update(self, scores: Dict[str, float], now: Optional[float] = None) -> Dict[str, float]:
        ts = float(now if now is not None else time.time())
        out: Dict[str, float] = {}
        for ccy, val in scores.items():
            prev = self._state.get(ccy)
            if prev is None:
                alpha = 1.0
                smoothed = float(val)
            else:
                dt = max(ts - float(prev.get("ts", ts)), 0.0)
                alpha = 1.0 - 0.5 ** (dt / self.half_life_sec)
                smoothed = alpha * float(val) + (1.0 - alpha) * float(prev.get("v", val))
            out[ccy] = smoothed
            self._state[ccy] = {"v": smoothed, "ts": ts}
        self._save()
        return out


# ---------- 报告 ----------
@dataclass
class StrengthReport:
    ts_iso: str
    status: str  # "OK" / "INCOMPLETE"
    pairs_done: int
    pairs_total: int
    missing_ccy: List[str]
    pair_momentum: Dict[str, PairMomentum]
    ccy_short: Dict[str, float]
    ccy_long: Dict[str, float]
    ccy_blended_raw: Dict[str, float]
    ccy_blended: Dict[str, float]
    coverage: float
    errors: List[str] = field(default_factory=list)
    ccy_consistency: Dict[str, float] = field(default_factory=dict)
    ccy_trend: Dict[str, Dict[str, int]] = field(default_factory=dict)

    def alignment(self, inst: str, side: str) -> float:
        """候选对齐分：BUY 正 = base 强于 quote；SELL 取反。"""
        base, quote = inst.replace("/", "_").split("_")
        s = float(self.ccy_blended.get(base, 0.0)) - float(self.ccy_blended.get(quote, 0.0))
        return s if str(side).upper() in ("BUY", "LONG") else -s

    def ccy_trend_lines(self) -> str:
        """每货币方向一致性审计行（强→弱排序）。"""
        ranked = sorted(self.ccy_consistency.items(), key=lambda kv: kv[1], reverse=True)
        return "\n".join(
            f"[CCY-TREND] {ccy}: UP={self.ccy_trend.get(ccy, {}).get('up', 0)} "
            f"DOWN={self.ccy_trend.get(ccy, {}).get('down', 0)} "
            f"→ consistency={cons:.2f}"
            for ccy, cons in ranked
        )

    def ranking_lines(self, top: int = 4) -> str:
        ranked = sorted(self.ccy_blended.items(), key=lambda kv: kv[1], reverse=True)
        strong = ", ".join(f"{c}:{v:+.2f}" for c, v in ranked[:top])
        weak = ", ".join(f"{c}:{v:+.2f}" for c, v in ranked[-top:])
        head = (
            f"[STRENGTH28] status={self.status} coverage={self.pairs_done}/{self.pairs_total} "
            f"({self.coverage:.0%}) missing_ccy={self.missing_ccy or 'none'}\n"
            f"[STRENGTH28] strong: {strong}\n[STRENGTH28] weak:   {weak}"
        )
        trend = self.ccy_trend_lines()
        return f"{head}\n{trend}" if trend else head

    def to_record(self) -> Dict[str, Any]:
        return {
            "event": "STRENGTH28_CYCLE",
            "ts": self.ts_iso,
            "status": self.status,
            "pairs_done": self.pairs_done,
            "pairs_total": self.pairs_total,
            "coverage": round(self.coverage, 4),
            "missing_ccy": self.missing_ccy,
            "pairs": {
                pm.pair: {
                    "short": (None if pm.short is None else round(pm.short, 6)),
                    "long": (None if pm.long is None else round(pm.long, 6)),
                    "blended": round(pm.blended, 6),
                    "tfs_used": pm.tfs_used,
                    "atrs": {k: round(v, 8) for k, v in pm.atrs.items()},
                }
                for pm in self.pair_momentum.values()
            },
            "ccy_short": {k: round(v, 6) for k, v in self.ccy_short.items()},
            "ccy_long": {k: round(v, 6) for k, v in self.ccy_long.items()},
            "ccy_blended": {k: round(v, 6) for k, v in self.ccy_blended.items()},
            "ccy_consistency": {k: round(v, 4) for k, v in self.ccy_consistency.items()},
            "ccy_trend": {k: dict(v) for k, v in self.ccy_trend.items()},
            "errors": self.errors,
        }


def build_report(
    provider: CandleProvider,
    universe: List[str],
    pair_config: Optional[PairConfigProvider] = None,
    ema: Optional[TimeEma] = None,
    now: Optional[float] = None,
    min_pairs: int = MIN_PAIRS,
    required_ccy: Tuple[str, ...] = REQUIRED_CCY,
) -> StrengthReport:
    """核心计算入口（纯函数，除 ``ema`` 的 state_path 外无 I/O）。"""
    errors: List[str] = []
    pairs: Dict[str, PairMomentum] = {}
    for inst in universe:
        try:
            pm = compute_pair_momentum(inst, provider, pair_config)
            if pm is not None:
                pairs[inst] = pm
        except Exception as e:  # 单对失败不影响全局
            errors.append(f"{inst}: {type(e).__name__}: {e}")

    ccy_short = zscore(_bucketize(pairs, "short"))
    ccy_long = zscore(_bucketize(pairs, "long"))
    ccy_blended_raw = zscore(_bucketize(pairs, "blended"))

    smoother = ema if ema is not None else TimeEma(state_path=None)
    ccy_blended = smoother.update(ccy_blended_raw, now=now)

    present_ccy = set()
    for inst in pairs:
        present_ccy.update(inst.split("_"))
    missing_ccy = [c for c in required_ccy if c not in present_ccy]
    coverage = len(pairs) / len(universe) if universe else 0.0
    status = "OK" if (len(pairs) >= min_pairs and not missing_ccy) else "INCOMPLETE"

    # T1 硬前置：15 对必须 ⊆ 28 对 universe；违反仅告警 + fail-open，不中断主链路。
    try:
        assert_consistency_subset(universe)
    except AssertionError as _cov_exc:
        errors.append(str(_cov_exc))

    ccy_consistency, ccy_trend = compute_ccy_consistency(pairs, universe)

    return StrengthReport(
        ts_iso=datetime.now(timezone.utc).isoformat(),
        status=status,
        pairs_done=len(pairs),
        pairs_total=len(universe),
        missing_ccy=missing_ccy,
        pair_momentum=pairs,
        ccy_short=ccy_short,
        ccy_long=ccy_long,
        ccy_blended_raw=ccy_blended_raw,
        ccy_blended=ccy_blended,
        coverage=coverage,
        errors=errors,
        ccy_consistency=ccy_consistency,
        ccy_trend=ccy_trend,
    )


def basket_multiplier(report: Optional[StrengthReport], inst: str, side: str, weight: float) -> float:
    """供篮子排序使用：0.5–1.5 截断的排序乘子；无报告/覆盖不全/weight<=0 → 1.0。"""
    if report is None or report.status != "OK":
        return 1.0
    if weight <= 0:
        return 1.0
    mult = 1.0 + float(weight) * report.alignment(inst, side)
    return float(min(CLIP_MULT_HIGH, max(CLIP_MULT_LOW, mult)))
