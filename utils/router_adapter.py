"""v3 信号 dict ↔ Router v1.1.5 ``SignalCandidate`` 适配层（P2 T2.1）。

职责：
  - 只做字段映射与常量归一，不引入新的调参自由度；
  - ``raw_score`` 由 ``strength_score`` 线性映射到 [0,1]；``risk_reward`` 不并入 raw
    （避免与强弱分双重计量，RR 已在信号门槛 MIN_RR 中约束）；
  - 缺失字段给中性默认值，保证离线测试与影子记录稳定。

边界：本模块不生成订单参数、不修改信号；仅服务影子仲裁与反事实记录。
"""
from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np

try:  # v1.1.5 主干优先；旧 v1.1.4 仅本地回退
    from global_portfolio_router_v1_1_5 import SignalCandidate
except Exception:  # pragma: no cover
    try:
        from global_portfolio_router_v1_1_4 import SignalCandidate
    except Exception:
        SignalCandidate = None  # type: ignore


def _clip01(value, default: float = 0.5) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return min(1.0, max(0.0, v))


def normalize_raw(strength_score: Optional[float]) -> float:
    """strength_score（约 -3..3）→ [0,1] 常量映射；0 映射为中性 0.5。"""
    try:
        s = float(strength_score or 0.0)
    except (TypeError, ValueError):
        return 0.5
    return _clip01(0.5 + s / 4.0, 0.5)


def from_signal(sig: Dict, default_tf: str = "H1") -> Optional[SignalCandidate]:
    pair_raw = str(sig.get("pair", "")).strip()
    if not pair_raw:
        return None
    pair = pair_raw.replace("_", "/")
    action = str(sig.get("action", "BUY")).upper()
    side = "LONG" if action in ("BUY", "LONG", "BUY_") else "SHORT"

    returns = sig.get("returns_series") or sig.get("recent_returns") or []
    if not isinstance(returns, np.ndarray):
        returns = np.asarray(returns, dtype=float)

    atr = 0.0
    for key in ("atr", "sl_atr", "atr_value", "sl_distance_atr"):
        if sig.get(key):
            try:
                atr = float(sig[key])
                break
            except (TypeError, ValueError):
                continue

    return SignalCandidate(
        pair=pair,
        side=side,
        raw_score=normalize_raw(sig.get("strength_score")),
        space_score=_clip01(sig.get("space_score"), 0.5),
        cost_score=_clip01(sig.get("cost_score"), 0.5),
        timeframe=str(sig.get("timeframe") or default_tf),
        returns_series=returns,
        atr=atr,
    )


def signals_to_candidates(signals: List[Dict]) -> List[SignalCandidate]:
    out: List[SignalCandidate] = []
    for sig in signals:
        cand = from_signal(sig)
        if cand is not None:
            out.append(cand)
    return out


def decision_row(candidate: SignalCandidate, decision: str, reason: str = "",
                 chosen: bool = False, extra: Optional[Dict] = None) -> Dict:
    """影子决策行（仲裁结果 / 反事实记录共用 schema）。"""
    row = {
        "pair": candidate.pair,
        "side": candidate.side,
        "raw_score": round(float(candidate.raw_score), 4),
        "timeframe": candidate.timeframe,
        "decision": decision,  # ACCEPT / REJECT / SHADOW_CHOSEN / REJECTED_BASKET
        "reason": reason,
        "chosen": chosen,
        "n_returns": int(len(candidate.returns_series)),
    }
    if extra:
        row.update(extra)
    return row
