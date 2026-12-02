"""Global Portfolio Router v1.1.5 — P2 gap closures over the v1.1.4 prototype.

设计依据：``docs/Global_Portfolio_Router_v1_1_5.md`` §8 待实现项。

定位：**影子/仲裁层**。本模块只产出排序与拒绝理由记录，不直接下单；
真实订单仍由 ``scheduled_runner_v3.py`` 既有 practice/demo 路径提交。

相对 v1.1.4 的补齐：
  1. gross（毛）暴露帽：同一货币同方向累计风险单位封顶（v1.1.4 只有 net）；
  2. 通用覆盖闸：pair 数量 + 主要货币覆盖双重校验，顺序/并行路径统一生效；
  3. 相关性保守兜底：收益序列不足 20 根 → ``CORR_DATA_MISSING`` 阻断候选（不再 fail-open）；
  4. 成本分统一使用 H1 ATR（``cost_score_h1``）；
  5. Z-score 标准差下限 ``max(std, 1e-6)``；时间基 EMA 默认开启；
  6. ``size_units_fx`` 预留账户币 → 报价币换算接口（换算公式在 P3 Doc A 落地）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import numpy as np

try:  # v1.1.5 主干（上游提交，clean checkout 可解析）
    import global_portfolio_router_v1_1_5 as base
    from global_portfolio_router_v1_1_5 import (
        SW,
        RouterParams,
        SignalCandidate,
        Position,
        Snapshot,
        get_pair_config,
        HALF_LIFE_SEC,
        live_cost_score,
    )
except Exception:  # pragma: no cover — 本地旧原型 v1.1.4 回退
    import global_portfolio_router_v1_1_4 as base
    from global_portfolio_router_v1_1_4 import (
        SW,
        RouterParams,
        SignalCandidate,
        Position,
        Snapshot,
        get_pair_config,
        HALF_LIFE_SEC,
        live_cost_score,
    )

# ---- v1.1.5 默认开关（设计文档目标值） ----
SW.TIME_BASED_EMA = True  # 缺口 5：时间基 EMA 默认开

REQUIRED_COVER_CCY = ("USD", "EUR", "GBP", "JPY", "AUD", "CHF")
STRICT_CORR_MIN_BARS = 20
GROSS_MAX_PER_CCY = 3.0


# ---------- 覆盖闸（缺口 2） ----------
@dataclass
class CoverageResult:
    ok: bool
    n_done: int
    n_total: int
    missing_ccy: List[str]
    reasons: List[str]


def coverage_gate(
    present_pairs: List[str],
    universe: Optional[List[str]] = None,
    min_pairs: int = 24,
) -> CoverageResult:
    """pair 覆盖数 + 主要货币覆盖双重校验；供顺序/并行两条快照路径统一调用。

    ``present_pairs`` 使用 ``EUR/USD`` 或 ``EUR_USD`` 均可。
    """
    total = len(universe) if universe else 28
    present_ccy: set = set()
    normalized: List[str] = []
    for p in present_pairs:
        inst = str(p).replace("_", "/")
        parts = inst.split("/")
        if len(parts) != 2:
            continue
        normalized.append(inst)
        present_ccy.update(parts)
    missing = [c for c in REQUIRED_COVER_CCY if c not in present_ccy]
    reasons: List[str] = []
    if len(normalized) < min_pairs:
        reasons.append(f"LOW_PAIR_COVERAGE {len(normalized)}<{min_pairs}")
    if missing:
        reasons.append(f"MISSING_CCY {','.join(missing)}")
    return CoverageResult(
        ok=not reasons,
        n_done=len(normalized),
        n_total=total,
        missing_ccy=missing,
        reasons=reasons,
    )


# ---------- 相关性严格版（缺口 3：fail-closed） ----------
def correlation_strict(
    cand: SignalCandidate,
    positions: List[Position],
    max_corr: float = 0.70,
    min_bars: int = STRICT_CORR_MIN_BARS,
) -> Tuple[bool, str]:
    """数据不足或相关性缺失 → 阻断候选（保守口径），不再静默跳过。"""
    for pos in positions:
        a = np.asarray(cand.returns_series if cand.returns_series is not None else [])
        b = np.asarray(pos.returns_series if pos.returns_series is not None else [])
        if len(a) < min_bars or len(b) < min_bars:
            return False, "CORR_DATA_MISSING"
        n = min(len(a), len(b))
        a, b = a[-n:], b[-n:]
        if float(a.std()) == 0.0 or float(b.std()) == 0.0:
            return False, "CORR_DATA_MISSING"
        corr = float(np.corrcoef(a, b)[0, 1])
        if np.isnan(corr):
            return False, "CORR_DATA_MISSING"
        dc = 1 if cand.side == "LONG" else -1
        dp = 1 if pos.side == "LONG" else -1
        if corr * dc * dp > max_corr:
            return False, f"CORR_HIGH({corr:.2f})"
    return True, "OK"


# ---------- 成本分统一 H1 ATR（缺口 4） ----------
def cost_score_h1(spread: float, atr_h1: float) -> float:
    """成本分使用统一 H1 ATR；``c.atr``（多周期混用）不再作为分母。"""
    return live_cost_score(spread, atr_h1)


# ---------- 定仓换算接口（缺口 6；真正换算公式属 P3 Doc A） ----------
def size_units_fx(risk_amount: float, sl_distance: float, fx_to_account: float = 1.0) -> int:
    """v1.1.4 ``size_units`` 的币别换算预留：先按报价币风险计单位，再乘换算系数。"""
    units = base.size_units(risk_amount, sl_distance)
    if fx_to_account and fx_to_account > 0:
        return max(1, int(units * fx_to_account))
    return units


# ---------- v1.1.5 Router ----------
class RouterV115(base.GlobalPortfolioRouter):
    """补齐 gross 帽、严格相关性、标准差下限与时间 EMA 的仲裁器。"""

    def compute_currency_strength(self, pair_momentums: Dict[str, float]) -> Dict[str, float]:
        buckets: Dict[str, List[float]] = {}
        for pair, mom in pair_momentums.items():
            base_ccy, quote_ccy = pair.split("/")
            buckets.setdefault(base_ccy, []).append(mom)
            buckets.setdefault(quote_ccy, []).append(-mom)
        raw = {ccy: float(np.mean(v)) for ccy, v in buckets.items()}
        if not raw:
            return {}
        vals = np.array(list(raw.values()), dtype=float)
        std = max(float(vals.std()), 1e-6)  # 缺口 5：floor，避免小样本除零
        mu = float(vals.mean())
        z = {k: (v - mu) / std for k, v in raw.items()}

        now = time.time()
        if self._last_ts is None:
            alpha = 1.0
        elif SW.TIME_BASED_EMA:
            alpha = 1.0 - 0.5 ** (max(now - self._last_ts, 0.0) / HALF_LIFE_SEC)
        else:
            alpha = self.alpha
        self._last_ts = now

        out = {}
        for ccy, v in z.items():
            prev = self.prev_strength.get(ccy, v)
            out[ccy] = alpha * v + (1 - alpha) * prev
        self.prev_strength = out
        return out

    @staticmethod
    def _gross_map(positions: List[Position]) -> Dict[str, Dict[str, float]]:
        # gross 帽以风险单位计（设计文档 max_ccy_gross_units=3.0），不随 SW 开关切换
        gross = {"LONG": {}, "SHORT": {}}
        for pos in positions:
            side = "LONG" if pos.side == "LONG" else "SHORT"
            for ccy in pos.pair.split("/"):
                gross[side][ccy] = gross[side].get(ccy, 0.0) + pos.risk_units
        return gross

    def check_gross(self, positions: List[Position], cand: SignalCandidate,
                    units: float = 1.0) -> Tuple[bool, str]:
        gross = self._gross_map(positions)
        side = "LONG" if cand.side == "LONG" else "SHORT"
        for ccy in cand.pair.split("/"):
            if gross[side].get(ccy, 0.0) + units > GROSS_MAX_PER_CCY:
                return False, f"GROSS_{ccy}>{GROSS_MAX_PER_CCY}"
        return True, "OK"

    def select_best_trade(self, candidates, pair_momentums, open_positions):
        ccy_strength = self.compute_currency_strength(pair_momentums)
        net = self._get_weighted_exposure(open_positions)
        ranked, rejected = [], []

        for c in candidates:
            base_ccy, quote_ccy = c.pair.split("/")
            d = 1 if c.side == "LONG" else -1
            alignment = d * (ccy_strength.get(base_ccy, 0) - ccy_strength.get(quote_ccy, 0))
            if alignment < self.p.min_alignment:
                rejected.append((c.pair, c.side, f"align={alignment:.2f}"))
                continue
            adj_space = c.space_score * self._timeframe_penalty(c)
            final = (
                self.p.w_raw * c.raw_score
                + self.p.w_align * np.tanh(alignment)
                + self.p.w_space * adj_space
                + self.p.w_cost * c.cost_score
            )
            ranked.append((final, alignment, c))

        ranked.sort(key=lambda x: x[0], reverse=True)
        net_cap = self.p.max_ccy_units if SW.RISK_UNIT_EXPOSURE else self.p.max_ccy_exposure

        for final, alignment, c in ranked:
            base_ccy, quote_ccy = c.pair.split("/")
            d = 1 if c.side == "LONG" else -1
            w = 1.0 if SW.RISK_UNIT_EXPOSURE else float(np.std(c.returns_series)) if len(c.returns_series) else 1.0
            if abs(net.get(base_ccy, 0) + d * w) > net_cap or abs(
                net.get(quote_ccy, 0) - d * w
            ) > net_cap:
                rejected.append((c.pair, c.side, "ccy_exposure_net"))
                continue
            gross_ok, gross_reason = self.check_gross(open_positions, c)
            if not gross_ok:
                rejected.append((c.pair, c.side, gross_reason))
                continue
            corr_ok, corr_reason = correlation_strict(c, open_positions, self.p.max_corr)
            if not corr_ok:
                rejected.append((c.pair, c.side, corr_reason))
                continue
            return {
                "pair": c.pair,
                "side": c.side,
                "final_score": round(float(final), 4),
                "alignment": round(float(alignment), 4),
                "timeframe": c.timeframe,
                "primary_tf": get_pair_config(c.pair)["primary"],
                "strength": {
                    base_ccy: round(ccy_strength.get(base_ccy, 0), 3),
                    quote_ccy: round(ccy_strength.get(quote_ccy, 0), 3),
                },
                "rejected": rejected,
            }
        return {"pair": None, "rejected": rejected}


# ---------- 影子仲裁记录（不发单） ----------
def shadow_arbitration(
    candidates: List[SignalCandidate],
    router: Optional[RouterV115] = None,
    positions: Optional[List[Position]] = None,
    pair_momentums: Optional[Dict[str, float]] = None,
    chosen_pairs: Optional[List[str]] = None,
) -> Tuple[dict, dict]:
    """跑一次仲裁并产出对照记录；``chosen_pairs`` 为 runner 实际篮子选择（"/" 格式）。"""
    router = router or RouterV115(RouterParams())
    best = router.select_best_trade(candidates, pair_momentums or {}, positions or [])
    chosen = {p.replace("_", "/") for p in (chosen_pairs or [])}
    record = {
        "event": "ROUTER_SHADOW_TICK",
        "ts": datetime.now(timezone.utc).isoformat(),
        "best_pair": best.get("pair"),
        "best_side": best.get("side"),
        "best_score": best.get("final_score"),
        "rejected": [
            {"pair": p, "side": s, "reason": r} for p, s, r in best.get("rejected", [])
        ],
        "chosen": sorted(chosen),
        "match": best.get("pair") in chosen,
        "n_candidates": len(candidates),
    }
    return best, record
