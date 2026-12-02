"""Tests for utils/exit_arbitration.py (Doc B, P3 T3.3)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ea = _load("exit_arbitration", "utils/exit_arbitration.py")


def _pos(**kw):
    defaults = dict(trade_id="T1", pair="EUR/USD", side="LONG", units=1.0,
                    entry=1.0, current_price=1.01, sl=0.99, hold_bars=10,
                    in_profit=True)
    defaults.update(kw)
    return ea.PositionState(**defaults)


def test_emergency_outranks_broker_native():
    m = ea.MarketState(emergency=True, broker_sl_active=True)
    d = ea.arbitrate(_pos(), m)
    assert d.level == ea.L0_EMERGENCY and d.action == ea.ACTION_CLOSE_FULL


def test_broker_sl_active_defers_to_broker():
    m = ea.MarketState(broker_sl_active=True, weak_rank=True, strength_reversed=True)
    d = ea.arbitrate(_pos(), m)
    assert d.level == ea.L1_BROKER_NATIVE and d.action == ea.ACTION_HOLD


def test_scale_out_triggers_partial_close():
    m = ea.MarketState(broker_sl_active=False, scale_triggered=True)
    d = ea.arbitrate(_pos(), m)
    assert d.level == ea.L4_SCALE_OUT and d.action == ea.ACTION_CLOSE_PARTIAL


def test_risk_momentum_full_close_when_all_conditions():
    m = ea.MarketState(
        broker_sl_active=False, strength_reversed=True,
        ma_aligned=True, macd_aligned=True,
    )
    d = ea.arbitrate(_pos(), m)
    assert d.level == ea.L2_RISK_MOMENTUM and d.action == ea.ACTION_CLOSE_FULL


def test_missing_ma_holds_despite_reversal():
    m = ea.MarketState(broker_sl_active=False, strength_reversed=True,
                       ma_aligned=False, macd_aligned=True)
    d = ea.arbitrate(_pos(), m)
    assert d.action == ea.ACTION_HOLD


def test_loss_position_not_closed_without_allow_rule():
    m = ea.MarketState(broker_sl_active=False, weak_rank=True)
    p = _pos(in_profit=False)
    d = ea.arbitrate(p, m, ea.Rules(allow_loss_exit=False))
    assert d.action == ea.ACTION_HOLD


def test_weak_exit_with_allow_loss_rule():
    m = ea.MarketState(broker_sl_active=False, weak_rank=True)
    p = _pos(in_profit=False)
    d = ea.arbitrate(p, m, ea.Rules(allow_loss_exit=True, min_hold_bars=1))
    assert d.level == ea.L3_WEAK_EXIT and d.action == ea.ACTION_CLOSE_FULL


def test_idempotency_key_deterministic():
    m = ea.MarketState(emergency=True, bar_id="2026-11-29T08:00")
    d = ea.arbitrate(_pos(trade_id="T9"), m)
    assert d.key == "T9|L0|2026-11-29T08:00"
