"""Doc B — 统一出场仲裁（P3 T3.3，纯决策模块，不直接调用 broker）。

优先级（高 → 低；上层触发即终止下层评估）：
  L0 EMERGENCY     应急：API/风控异常、对冲锁定 → 全平；
  L1 BROKER_NATIVE broker 原生 SL/TP 有效 → HOLD（交给 broker，不重复平仓）；
  L2 RISK_MOMENTUM 强弱反转 + MA 共识 + MACD 共识 +（盈利或允许亏损退出）→ 全平；
  L3 WEAK_EXIT     弱势排名垫底 + 同上盈亏条件 → 全平；
  L4 SCALE_OUT     分批止盈目标触发 → 部分平仓；
  否则 HOLD。

统一 ``reason`` 枚举与幂等键 ``{trade_id}|{level}|{bar_id}``，供执行层做二次权属校验与归因。
本模块不读取订单、不发出平仓指令；执行层按决策落地并回写结果。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

# ---- 优先级与原因枚举 ----
L0_EMERGENCY = 0
L1_BROKER_NATIVE = 1
L2_RISK_MOMENTUM = 2
L3_WEAK_EXIT = 3
L4_SCALE_OUT = 4
HOLD = 99

REASON_EMERGENCY = "EMERGENCY"
REASON_BROKER_NATIVE = "BROKER_SL_TP_ACTIVE"
REASON_RISK_MOMENTUM = "RISK_MOMENTUM_REVERSAL"
REASON_WEAK_EXIT = "WEAK_STRENGTH_RANK"
REASON_SCALE_OUT = "SCALE_OUT_TARGET"
REASON_HOLD = "HOLD_NO_TRIGGER"

ACTION_HOLD = "HOLD"
ACTION_CLOSE_FULL = "CLOSE_FULL"
ACTION_CLOSE_PARTIAL = "CLOSE_PARTIAL"


@dataclass
class PositionState:
    trade_id: str
    pair: str
    side: str
    units: float
    entry: float
    current_price: float
    sl: Optional[float] = None
    tp: Optional[float] = None
    filled_targets: int = 0
    hold_bars: int = 0
    in_profit: bool = False


@dataclass
class MarketState:
    emergency: bool = False
    broker_sl_active: bool = True
    strength_reversed: bool = False
    ma_aligned: bool = False
    macd_aligned: bool = False
    weak_rank: bool = False
    scale_triggered: bool = False
    bar_id: str = ""


@dataclass
class Rules:
    min_hold_bars: int = 3
    allow_loss_exit: bool = False


@dataclass
class ExitDecision:
    level: int
    action: str
    reason: str
    key: str
    evidence: Dict[str, Any] = field(default_factory=dict)

    @property
    def should_close(self) -> bool:
        return self.action != ACTION_HOLD


def _key(trade_id: str, level: int, bar_id: str) -> str:
    return f"{trade_id}|L{level}|{bar_id or 'na'}"


def arbitrate(
    position: PositionState,
    market: MarketState,
    rules: Optional[Rules] = None,
) -> ExitDecision:
    rules = rules or Rules()
    ev: Dict[str, Any] = {
        "pair": position.pair,
        "side": position.side,
        "hold_bars": position.hold_bars,
        "in_profit": position.in_profit,
    }

    # L0 应急最高优先
    if market.emergency:
        return ExitDecision(L0_EMERGENCY, ACTION_CLOSE_FULL, REASON_EMERGENCY,
                            _key(position.trade_id, L0_EMERGENCY, market.bar_id), ev)

    # L1 broker 原生止损止盈有效：HOLD，避免重复平仓与权限冲突
    if market.broker_sl_active and position.sl:
        return ExitDecision(L1_BROKER_NATIVE, ACTION_HOLD, REASON_BROKER_NATIVE,
                            _key(position.trade_id, L1_BROKER_NATIVE, market.bar_id), ev)

    can_exit = position.in_profit or rules.allow_loss_exit
    warm = position.hold_bars >= rules.min_hold_bars

    # L4 分批止盈（先于主动全平：利润目标触发先锁部分）
    if market.scale_triggered:
        return ExitDecision(L4_SCALE_OUT, ACTION_CLOSE_PARTIAL, REASON_SCALE_OUT,
                            _key(position.trade_id, L4_SCALE_OUT, market.bar_id), ev)

    # L2 风险动量反转
    if (warm and can_exit and market.strength_reversed
            and market.ma_aligned and market.macd_aligned):
        ev.update(strength_reversed=True, ma_aligned=True, macd_aligned=True)
        return ExitDecision(L2_RISK_MOMENTUM, ACTION_CLOSE_FULL, REASON_RISK_MOMENTUM,
                            _key(position.trade_id, L2_RISK_MOMENTUM, market.bar_id), ev)

    # L3 弱势排名垫底
    if warm and can_exit and market.weak_rank:
        ev.update(weak_rank=True)
        return ExitDecision(L3_WEAK_EXIT, ACTION_CLOSE_FULL, REASON_WEAK_EXIT,
                            _key(position.trade_id, L3_WEAK_EXIT, market.bar_id), ev)

    return ExitDecision(HOLD, ACTION_HOLD, REASON_HOLD,
                        _key(position.trade_id, HOLD, market.bar_id), ev)
