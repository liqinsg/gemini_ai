"""Doc A — 风险金额化定仓（P3 T3.1，纯计算模块，不直接下单）。

契约口径（对应 ``docs/RISK_SIZING_CONTRACT_DRAFT.md`` 的可执行核心）：

    risk_amount = equity × risk_pct × dispersion
    units       = risk_amount ÷ (sl_distance × fx_to_account)

三态：
  - ``PASS``      输入有效、预算在上限内、units ≥ min_units；
  - ``DEGRADED``  可交易但需收缩/提示（组合预算不足、低于最小单位、NAV 来源为估算）；
  - ``REJECT``    输入无效或零预算 → 不开仓。

组合层：``existing_risk_amount + new_risk_amount ≤ equity × risk_pct × max_total_risk_mult``
（默认总风险 ≤ 3 笔单笔风险）。NAV 拉取失败时不臆造数值：状态降级并显式标注。

边界：本模块不调用下单 API；``RISK_BUDGET_APPLY_UNITS`` 未开时 runner 只做对照记录。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"

DEFAULT_RISK_PCT = 0.01
MAX_TOTAL_RISK_MULT = 3.0
DEFAULT_MIN_UNITS = 1
EPS = 1e-12


@dataclass
class RiskPlan:
    status: str  # PASS / DEGRADED / REJECT
    reason: str
    equity: Optional[float]
    risk_pct: float
    dispersion: float
    risk_amount: float
    sl_distance: float
    fx_rate: float
    units: int
    headroom_amount: Optional[float] = None
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_row(self, **extra) -> Dict[str, Any]:
        row = {
            "event": "RISK_BUDGET_PLAN",
            "ts": datetime.now(timezone.utc).isoformat(),
            "status": self.status,
            "reason": self.reason,
            "equity": self.equity,
            "risk_pct": self.risk_pct,
            "dispersion": self.dispersion,
            "risk_amount": round(self.risk_amount, 4),
            "sl_distance": self.sl_distance,
            "fx_rate": self.fx_rate,
            "units": self.units,
            "headroom_amount": self.headroom_amount,
            "detail": self.detail,
        }
        row.update(extra)
        return row


def fetch_nav(provider: Optional[Callable[[], float]] = None) -> Tuple[Optional[float], str]:
    """返回 (NAV, reason)；任何失败返回 (None, 错误描述)，绝不返回臆造净值。"""
    if provider is not None:
        try:
            return float(provider()), "OK"
        except Exception as e:  # noqa: BLE001
            return None, f"provider:{type(e).__name__}:{e}"
    try:
        from utils.trading_core import oanda_client
        from config_oanda import OANDA_ACCOUNT_ID
        import oandapyV20.endpoints.accounts as accounts_ep

        resp = oanda_client.request(accounts_ep.AccountSummary(OANDA_ACCOUNT_ID))["account"]
        nav = resp.get("nav") or resp.get("balance")
        if nav is None:
            return None, "AccountSummary missing nav/balance"
        return float(nav), "OK"
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}:{str(e)[:120]}"


def plan_units(
    *,
    equity: Optional[float],
    sl_distance: Optional[float],
    risk_pct: float = DEFAULT_RISK_PCT,
    dispersion: float = 1.0,
    fx_rate: float = 1.0,
    existing_risk_amount: float = 0.0,
    max_total_risk_mult: float = MAX_TOTAL_RISK_MULT,
    min_units: int = DEFAULT_MIN_UNITS,
) -> RiskPlan:
    """核心定仓计算。``fx_rate`` = 报价币 → 账户币换算（1.0 表示同币对）。"""
    if equity is None or equity <= EPS:
        return RiskPlan("REJECT", "NO_NAV", equity, risk_pct, dispersion, 0.0,
                        float(sl_distance or 0.0), fx_rate, 0,
                        detail={"hint": "NAV 不可用 → 按契约不开新仓（shadow 记录除外）"})
    if sl_distance is None or sl_distance <= EPS:
        return RiskPlan("REJECT", "BAD_SL_DISTANCE", equity, risk_pct, dispersion, 0.0,
                        float(sl_distance or 0.0), fx_rate, 0, detail={})
    if fx_rate <= EPS:
        return RiskPlan("REJECT", "BAD_FX_RATE", equity, risk_pct, dispersion, 0.0,
                        float(sl_distance), fx_rate, 0, detail={})

    risk_pct = min(max(risk_pct, 0.0), 0.05)  # 硬上限 5%，防配置错误放大风险
    dispersion = min(max(dispersion, 0.0), 1.5)
    gross_budget = equity * risk_pct * dispersion
    total_cap = equity * risk_pct * max_total_risk_mult
    headroom = max(0.0, total_cap - max(existing_risk_amount, 0.0))

    reasons: list = []
    if gross_budget > headroom and headroom <= EPS:
        return RiskPlan("REJECT", "PORTFOLIO_RISK_CAP", equity, risk_pct, dispersion, 0.0,
                        float(sl_distance), fx_rate, 0, headroom_amount=0.0,
                        detail={"total_cap": total_cap,
                                "existing_risk": existing_risk_amount})

    budget = min(gross_budget, headroom) if gross_budget > headroom else gross_budget
    if gross_budget > headroom:
        reasons.append("TRIMMED_TO_HEADROOM")

    denom = sl_distance * fx_rate
    raw_units = budget / denom if denom > EPS else 0.0
    units = max(min_units, int(raw_units + 0.5))
    if raw_units < min_units:
        reasons.append("BELOW_MIN_UNITS")

    status = "PASS" if not reasons else "DEGRADED"
    return RiskPlan(
        status=status,
        reason=";".join(reasons) or "OK",
        equity=equity,
        risk_pct=risk_pct,
        dispersion=dispersion,
        risk_amount=round(budget, 6),
        sl_distance=float(sl_distance),
        fx_rate=fx_rate,
        units=units,
        headroom_amount=round(headroom, 6),
        detail={
            "gross_budget": round(gross_budget, 6),
            "total_cap": round(total_cap, 6),
            "existing_risk": existing_risk_amount,
            "raw_units": round(raw_units, 6),
        },
    )


def append_shadow(row: Dict[str, Any]) -> Optional[Path]:
    """影子对照记录（log-only；默认开启，不影响下单）。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        path = LOG_DIR / f"risk_budget_shadow_{day}.jsonl"
        row = dict(row)
        row.setdefault("event", "RISK_BUDGET_SHADOW_RECORD")
        row["record_ts"] = datetime.now(timezone.utc).isoformat()
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return path
    except Exception as e:  # noqa: BLE001
        print(f"[RISK_BUDGET] shadow write failed: {e}")
        return None


def shadow_enabled() -> bool:
    raw = os.environ.get("RISK_BUDGET_SHADOW")
    if raw is None or str(raw).strip() == "":
        return True
    return str(raw).strip().lower() in ("1", "true", "t", "yes", "on")


def apply_units_enabled() -> bool:
    """默认 False：影子对照；显式置 1 才允许用风险单位覆盖名义手数（需 Owner 批准）。"""
    raw = os.environ.get("RISK_BUDGET_APPLY_UNITS")
    return str(raw or "").strip().lower() in ("1", "true", "t", "yes", "on")
