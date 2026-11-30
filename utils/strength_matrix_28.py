"""28-pair cross-sectional strength matrix (P1, demo/practice 主链路观察层).

定位（Owner 口径：实盘为主，影子日志只是后续分析副产品，不本末倒置）：
  - 每个交易周期计算 28 对横截面强弱：短周期(M30/H1)、长周期(H4/D1)、融合分；
  - 货币层面 = base +momentum / quote -momentum → 横截面 Z-score → 时间基 EMA 衰减；
  - ``alignment(pair, side)`` 供篮子排序做轻量加权；``to_record()`` 落 JSONL 供复盘。

边界（安全约束）：
  - 本模块**不直接下单**；订单仍由 ``scheduled_runner_v3.py`` 既有路径在 practice/demo
    环境提交；本模块只提供强弱分数与排序权重。
  - 任何异常由 :func:`safe_compute` 吞掉并返回 ``None``，主交易流程行为不变。
  - 开关 ``STRENGTH_28_ENABLED``（默认开）；篮子融合权重 ``STRENGTH_28_BASKET_WEIGHT``
    （默认 0.15；设 0 表示只记录不参与排序）。

数据口径：
  - 动量 ``M_tf = slope(close, OLS) / ATR(true-range, 14)``；
  - 短/长子分 = 该周期族内按 pair 配置权重的加权平均；融合分 = 全部可用周期加权平均；
  - Z-score 分母 ``max(std, 1e-6)``；EMA 半衰期 ``HALF_LIFE_SEC``（默认 6 小时）。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

try:  # PyYAML 仅在 universe 加载时需要
    import yaml
except ImportError:  # pragma: no cover - 环境依赖
    yaml = None

# Router 主干提供 pair 时间框架模板与 28 对校验过的 universe 加载器；
# 导入失败时使用内置轻量 yml 解析兜底，保证本模块可独立测试/运行。
try:  # v1.1.5 主干优先（clean checkout 可解析）；旧 v1.1.4 仅本地回退
    from global_portfolio_router_v1_1_5 import get_pair_config as _router_pair_config

    _ROUTER_CONFIG_AVAILABLE = True
except Exception:  # pragma: no cover
    try:
        from global_portfolio_router_v1_1_4 import get_pair_config as _router_pair_config

        _ROUTER_CONFIG_AVAILABLE = True
    except Exception:
        _router_pair_config = None
        _ROUTER_CONFIG_AVAILABLE = False

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
STATE_PATH = LOG_DIR / "strength_28_state.json"
UNIVERSE_PATH = Path(os.environ.get("PAIRS_DATA_PATH", str(ROOT / "trading_data.yml")))

# ---------- 可调常量（env 覆盖） ----------
SHORT_TFS = ("M30", "H1")
LONG_TFS = ("H4", "D1")
# OANDA granularity 别名（trading_core.get_candles 使用 OANDA 粒度名）
TF_GRANULARITY = {"M15": "M15", "M30": "M30", "H1": "H1", "H4": "H4", "D1": "D", "D": "D"}
MIN_PAIRS = 24
REQUIRED_CCY = ("USD", "EUR", "GBP", "JPY", "AUD", "CHF")
# ---------- 货币方向一致性（T1） ----------
# 6 货币两两去自乘/去重 = C(6,2) = 15 对；仅用于计算每货币方向一致性，
# 不扩候选池（候选池仍由 STRENGTH_PAIRS 决定）。
CONSISTENCY_CCY = ("EUR", "USD", "GBP", "AUD", "JPY", "CHF")
CONSISTENCY_PAIR_COUNT = 5  # 每个货币出现在另外 5 个交叉对
DEFAULT_CONSISTENCY = 1.0  # 缺失/未覆盖 → fail-open，不惩罚
HALF_LIFE_SEC = 6 * 3600
DEFAULT_BASKET_WEIGHT = 0.15
CLIP_MULT_LOW, CLIP_MULT_HIGH = 0.5, 1.5
CANDLE_COUNT = 101
MIN_CANDLES = 50

# Provider 签名: (inst, tf) -> {"h","l","c"} ndarray 字典；失败返回 None。
CandleProvider = Callable[[str, str], Optional[Dict[str, np.ndarray]]]


def _truthy(raw: Optional[str], default: bool) -> bool:
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "t", "yes", "y", "on")


def enabled() -> bool:
    """影子/观察层总开关：env 优先，默认开。"""
    return _truthy(os.environ.get("STRENGTH_28_ENABLED"), True)


def basket_weight() -> float:
    """篮子排序融合权重；0 = 只记录不参与排序。"""
    raw = os.environ.get("STRENGTH_28_BASKET_WEIGHT")
    try:
        w = float(raw) if raw not in (None, "") else DEFAULT_BASKET_WEIGHT
    except ValueError:
        w = DEFAULT_BASKET_WEIGHT
    return max(0.0, min(1.0, w))


# ---------- universe ----------
def _normalize(inst: str) -> Optional[str]:
    s = str(inst).strip().upper().replace("/", "").replace("_", "")
    if len(s) == 6 and s.isalpha():
        return f"{s[:3]}_{s[3:]}"
    return None


def _fallback_universe(path: Path) -> List[str]:
    if yaml is None or not path.exists():
        return []
    try:
        cfg = yaml.safe_load(path.read_text()) or {}
        raw = cfg.get("pairs") or []
    except Exception:
        return []
    out: List[str] = []
    for item in raw:
        inst = _normalize(item)
        if inst and inst not in out:
            out.append(inst)
    return out


def load_universe(path: Optional[str] = None) -> List[str]:
    """28 对 OANDA instrument 列表（EUR_USD 形式）。优先 Router 校验加载器。

    Router 主干默认读取 ``mc_data.yml``；本地显式 path 仅作用于 yml 兜底解析。
    """
    path = path or str(UNIVERSE_PATH)
    for _mod in ("global_portfolio_router_v1_1_5", "global_portfolio_router_v1_1_4"):
        try:
            mod = __import__(_mod, fromlist=["load_universe"])
            loaded = mod.load_universe()
            if loaded:
                return loaded
        except Exception:
            continue
    return _fallback_universe(Path(path))


# ---------- 模板配置 ----------
def pair_config(inst: str) -> Dict[str, Any]:
    slash = inst.replace("_", "/")
    if _ROUTER_CONFIG_AVAILABLE:
        try:
            return _router_pair_config(slash)
        except Exception:
            pass
    return {"primary": "H1", "confirm": ["H4"], "weights": {"H1": 0.4, "H4": 0.6}}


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


def compute_pair_momentum(inst: str, provider: CandleProvider) -> Optional[PairMomentum]:
    cfg = pair_config(inst)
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
def consistency_pairs(universe: Optional[List[str]] = None) -> List[str]:
    """6 货币两两去重的 15 对，按 28 对 universe 的规范朝向归一。

    例：universe 用 ``GBP_USD`` / ``AUD_USD`` / ``CHF_JPY``，则组合 (USD,GBP) 归一到
    ``GBP_USD``、(JPY,CHF) 归一到 ``CHF_JPY``，从而保证输出是 28 对的子集。
    未在 universe 覆盖的组合保留字典序朝向，交由覆盖校验标记缺失。
    """
    univ = set(universe) if universe is not None else set(load_universe())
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


def assert_consistency_subset(universe: Optional[List[str]] = None) -> bool:
    """硬前置断言：15 对必须全部落在 28 对 universe 内。违反即抛 AssertionError。"""
    univ = set(universe) if universe is not None else set(load_universe())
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
    universe: Optional[List[str]] = None,
) -> Tuple[Dict[str, float], Dict[str, Dict[str, int]]]:
    """每货币在其 5 个交叉对中的方向一致性。

    返回 ``(consistency, counts)``：
      - ``consistency[ccy] = max(up_count, down_count) / 5``；
      - 该货币任一交叉对缺失数据或不在 28 对覆盖 → ``consistency = 1.0``（fail-open，不惩罚）；
      - ``counts[ccy] = {"up": x, "down": y, "missing": z}``。
    """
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
    """按经过秒数调整 alpha 的强弱衰减；状态持久化到 JSON（仅观察层，不读写 risk_state）。"""

    def __init__(self, state_path: Path = STATE_PATH, half_life_sec: float = HALF_LIFE_SEC):
        self.state_path = Path(state_path)
        self.half_life_sec = half_life_sec
        self._state: Dict[str, Dict[str, float]] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self.state_path.exists():
                self._state = json.loads(self.state_path.read_text())
        except Exception:
            self._state = {}

    def _save(self) -> None:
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
        """每货币方向一致性审计行（强→弱排序）。

        格式：``[CCY-TREND] GBP: UP=3 DOWN=2 → consistency=0.60``
        """
        ranked = sorted(
            self.ccy_consistency.items(), key=lambda kv: kv[1], reverse=True
        )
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


# ---------- 默认 provider（接入 runner 已验证的 OANDA 客户端） ----------
def default_provider(inst: str, tf: str) -> Optional[Dict[str, np.ndarray]]:
    """经 utils.trading_core.get_candles（complete bars，带重试）取数。"""
    try:
        from utils.trading_core import get_candles

        candles = get_candles(inst, tf, CANDLE_COUNT)
    except Exception as e:  # pragma: no cover - 网络/凭据环境相关
        print(f"[STRENGTH28] provider {inst} {tf} failed: {e}")
        return None
    if not candles:
        return None
    try:
        return {
            "h": np.array([float(c["mid"]["h"]) for c in candles]),
            "l": np.array([float(c["mid"]["l"]) for c in candles]),
            "c": np.array([float(c["mid"]["c"]) for c in candles]),
        }
    except Exception:
        return None


def build_report(
    provider: Optional[CandleProvider] = None,
    universe: Optional[List[str]] = None,
    ema: Optional[TimeEma] = None,
    now: Optional[float] = None,
) -> StrengthReport:
    provider = provider or default_provider
    universe = universe if universe is not None else load_universe()
    errors: List[str] = []
    pairs: Dict[str, PairMomentum] = {}
    for inst in universe:
        try:
            pm = compute_pair_momentum(inst, provider)
            if pm is not None:
                pairs[inst] = pm
        except Exception as e:  # 单对失败不影响全局
            errors.append(f"{inst}: {type(e).__name__}: {e}")

    ccy_short = zscore(_bucketize(pairs, "short"))
    ccy_long = zscore(_bucketize(pairs, "long"))
    ccy_blended_raw = zscore(_bucketize(pairs, "blended"))

    smoother = ema or TimeEma()
    ccy_blended = smoother.update(ccy_blended_raw, now=now)

    present_ccy = set()
    for inst in pairs:
        present_ccy.update(inst.split("_"))
    missing_ccy = [c for c in REQUIRED_CCY if c not in present_ccy]
    coverage = len(pairs) / len(universe) if universe else 0.0
    status = "OK" if (len(pairs) >= MIN_PAIRS and not missing_ccy) else "INCOMPLETE"

    # T1 硬前置：15 对必须 ⊆ 28 对 universe；违反仅告警 + fail-open，不中断主链路。
    try:
        assert_consistency_subset(universe)
    except AssertionError as _cov_exc:
        errors.append(str(_cov_exc))
        print(f"[STRENGTH28] {_cov_exc}")
    ccy_consistency, ccy_trend = compute_ccy_consistency(pairs, universe)

    from datetime import datetime, timezone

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


def append_record(record: Dict[str, Any]) -> Optional[Path]:
    """影子日志：按日期追加 JSONL（分析副产品，不参与交易决策）。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        day = record.get("ts", "")[:10].replace("-", "") or "unknown"
        path = LOG_DIR / f"strength_28_{day}.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return path
    except Exception as e:
        print(f"[STRENGTH28] append_record failed: {e}")
        return None


def safe_compute(
    provider: Optional[CandleProvider] = None,
    write_log: bool = True,
) -> Optional[StrengthReport]:
    """fail-safe 入口：异常或零可用数据返回 ``None``，调用方保持原行为。"""
    try:
        report = build_report(provider=provider)
        if report.pairs_done == 0:
            print("[STRENGTH28] no usable pair data this cycle → skipped (no change)")
            return None
        if write_log:
            append_record(report.to_record())
        return report
    except Exception as e:
        print(f"[STRENGTH28] safe_compute disabled this cycle: {type(e).__name__}: {e}")
        return None


def basket_multiplier(report: Optional[StrengthReport], inst: str, side: str) -> float:
    """供 _pick_global_basket 使用：0.5–1.5 截断的排序乘子；无报告/覆盖不全 → 1.0。"""
    if report is None or report.status != "OK":
        return 1.0
    w = basket_weight()
    if w <= 0:
        return 1.0
    mult = 1.0 + w * report.alignment(inst, side)
    return float(min(CLIP_MULT_HIGH, max(CLIP_MULT_LOW, mult)))


def main() -> int:  # pragma: no cover - CLI 手动验证入口
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except Exception:
        pass
    report = safe_compute()
    if report is None:
        print("[STRENGTH28] no report (provider/credentials unavailable)")
        return 1
    print(report.ranking_lines())
    print(f"[STRENGTH28] pairs={report.pairs_done}/{report.pairs_total} "
          f"errors={len(report.errors)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
