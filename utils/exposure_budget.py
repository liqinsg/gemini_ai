"""组合暴露预算层（P3 T3.2）：net/gross 风险单位帽 + 相关性保守闸。

- ``net``：同一货币多空抵消后的净额（风险单位）；
- ``gross``：同一货币同方向累计（风险单位），捕捉 EUR_USD 多 + USD_CHF 空对 USD 的叠加；
- 相关性：候选与现有持仓收益序列同向高相关 → 阻断；序列不足 20 根 → 保守阻断。

本模块纯计算；不读 broker、不产生订单。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"

DEFAULT_NET_CAP = 2.0
DEFAULT_GROSS_CAP = 3.0
MIN_CORR_BARS = 20
DEFAULT_MAX_CORR = 0.70


@dataclass
class PositionView:
    pair: str            # "EUR/USD"
    side: str           # LONG / SHORT
    risk_units: float = 1.0
    returns: Optional[np.ndarray] = None


def _ccys(pair: str) -> Tuple[str, str]:
    parts = pair.replace("_", "/").split("/")
    return parts[0], parts[1]


def net_map(positions: List[PositionView]) -> Dict[str, float]:
    net: Dict[str, float] = {}
    for p in positions:
        d = 1.0 if p.side == "LONG" else -1.0
        base, quote = _ccys(p.pair)
        net[base] = net.get(base, 0.0) + d * p.risk_units
        net[quote] = net.get(quote, 0.0) - d * p.risk_units
    return net


def gross_map(positions: List[PositionView]) -> Dict[str, Dict[str, float]]:
    gross: Dict[str, Dict[str, float]] = {"LONG": {}, "SHORT": {}}
    for p in positions:
        bucket = "LONG" if p.side == "LONG" else "SHORT"
        for ccy in _ccys(p.pair):
            gross[bucket][ccy] = gross[bucket].get(ccy, 0.0) + p.risk_units
    return gross


def check_caps(
    positions: List[PositionView],
    cand_pair: str,
    cand_side: str,
    cand_units: float = 1.0,
    net_cap: float = DEFAULT_NET_CAP,
    gross_cap: float = DEFAULT_GROSS_CAP,
) -> Tuple[bool, List[str], Dict[str, float]]:
    """返回 (ok, reasons, after_net)；gross 与 net 双重校验。"""
    reasons: List[str] = []
    net = net_map(positions)
    gross = gross_map(positions)
    d = 1.0 if cand_side == "LONG" else -1.0
    base, quote = _ccys(cand_pair)

    after_net = dict(net)
    after_net[base] = net.get(base, 0.0) + d * cand_units
    after_net[quote] = net.get(quote, 0.0) - d * cand_units
    for ccy, val in after_net.items():
        if abs(val) > net_cap:
            reasons.append(f"NET_{ccy}>{net_cap}")

    bucket = "LONG" if cand_side == "LONG" else "SHORT"
    for ccy in (base, quote):
        if gross[bucket].get(ccy, 0.0) + cand_units > gross_cap:
            reasons.append(f"GROSS_{bucket}_{ccy}>{gross_cap}")

    return (not reasons), reasons, after_net


def correlation_gate(
    positions: List[PositionView],
    cand_returns: Optional[np.ndarray],
    cand_side: str = "LONG",
    max_corr: float = DEFAULT_MAX_CORR,
    min_bars: int = MIN_CORR_BARS,
) -> Tuple[bool, str]:
    """保守口径：缺数据/零方差/NaN → 阻断；同向高相关 → 阻断。"""
    a = np.asarray(cand_returns if cand_returns is not None else [], dtype=float)
    if len(a) < min_bars:
        return False, "CORR_DATA_MISSING"
    dc = 1.0 if cand_side == "LONG" else -1.0
    for p in positions:
        b = np.asarray(p.returns if p.returns is not None else [], dtype=float)
        if len(b) < min_bars:
            return False, "CORR_DATA_MISSING"
        n = min(len(a), len(b))
        a2, b2 = a[-n:], b[-n:]
        if float(a2.std()) == 0.0 or float(b2.std()) == 0.0:
            return False, "CORR_DATA_MISSING"
        corr = float(np.corrcoef(a2, b2)[0, 1])
        if np.isnan(corr):
            return False, "CORR_DATA_MISSING"
        dp = 1.0 if p.side == "LONG" else -1.0
        if corr * dc * dp > max_corr:
            return False, f"CORR_HIGH({corr:.2f})"
    return True, "OK"


def portfolio_risk_units(net: Dict[str, float]) -> float:
    """组合风险单位绝对值之和（粗口径预算指标，非净额敞口）。"""
    return float(sum(abs(v) for v in net.values()))


def shadow_enabled() -> bool:
    """影子摘要默认开；仅控制 jsonl 记录，不影响任何下单决策。"""
    raw = os.environ.get("EXPOSURE_BUDGET_SHADOW")
    if raw is None or str(raw).strip() == "":
        return True
    return str(raw).strip().lower() in ("1", "true", "t", "yes", "on")


def append_shadow(row: Dict[str, Any]) -> Optional[Path]:
    """影子对照记录（log-only；net/gross 映射与候选帽检查 verdict 摘要）。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        path = LOG_DIR / f"exposure_budget_shadow_{day}.jsonl"
        row = dict(row)
        row.setdefault("event", "EXPOSURE_BUDGET_SHADOW_RECORD")
        row["record_ts"] = datetime.now(timezone.utc).isoformat()
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return path
    except Exception as e:  # noqa: BLE001
        print(f"[EXPOSURE_BUDGET] shadow write failed: {e}")
        return None
