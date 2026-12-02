"""Unit tests for the W-structure SL/TP (2026-12-01).

Pure tests — object built via ``object.__new__``; no broker / candles touched:

  1. BUY anchor (近 N 周最低) dominates floor → SL = anchor − buffer.
  2. BUY price hugging the W low → min-distance floor pins the SL.
  3. buffer = max(MIN_SL_BUFFER_PIPS, ATR_BUFFER_FRAC × W-ATR).
  4. SELL is the mirror image (anchor = 近 N 周最高).
  5. R:R below MIN_RR → None (skipped by caller).
  6. TP on the wrong side of entry → None.
  7. W_ENFORCE_MIN_RR=False lets a sub-MIN_RR plan through.
  8. ``get_weekly_extremes`` returns the window min/max (monkeypatched candles).

Run:
    python -m pytest tests/test_weekly_structure_sltp.py -q
"""
from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import custom_strategy_v3 as cs
from utils import find_support_resistence as fsr


def _strategy(**over):
    s = object.__new__(cs.BaseCurrencyTrendStrategy)
    s.pip = 0.01                 # JPY pair → 3 decimals
    s.W_ANCHOR_LOOKBACK_WEEKS = 13
    s.ATR_BUFFER_FRAC = 0.25
    s.MIN_SL_BUFFER_PIPS = 20    # 20 pips = 0.20
    s.FLOOR_ATR_MULT = 1.0
    s.FRONT_RUN_PIPS = 15
    s.MIN_RR = 1.2
    s.W_ENFORCE_MIN_RR = True
    for k, v in over.items():
        setattr(s, k, v)
    return s


def test_buy_anchor_dominates_floor():
    s = _strategy()
    plan = s._compute_weekly_structure_sltp(
        direction="BUY",
        entry=150.0,
        w_low=148.0,
        w_high=156.0,
        w_atr=0.50,
        weekly_support=149.0,
        weekly_resistance=155.0,
    )
    assert plan is not None
    # buffer = max(0.20, 0.25×0.50=0.125) = 0.20 ; raw = 2.00 + 0.20 = 2.20
    assert plan["anchor"] == 148.0
    assert plan["buffer"] == 0.20
    assert round(plan["sl"], 3) == round(150.0 - 2.20, 3)
    assert round(plan["tp"], 3) == round(155.0 - 15 * 0.01, 3)
    assert plan["sl_reference"] == "W13wLow +buf"
    assert plan["target_type"] == "Weekly Resistance"


def test_buy_floor_pins_when_price_hugs_low():
    s = _strategy()
    plan = s._compute_weekly_structure_sltp(
        direction="BUY",
        entry=150.0,
        w_low=149.95,   # price right on top of the N-week low
        w_high=156.0,
        w_atr=0.60,
        weekly_support=149.0,
        weekly_resistance=152.0,
    )
    assert plan is not None
    # raw = |150-149.95| + 0.20 = 0.25 < floor 1.0×0.60 → clamped to 0.60
    assert round(plan["sl_distance"], 3) == 0.60
    assert round(plan["sl"], 3) == round(150.0 - 0.60, 3)


def test_buffer_uses_atr_when_larger_than_pip_floor():
    s = _strategy()
    plan = s._compute_weekly_structure_sltp(
        direction="BUY",
        entry=150.0,
        w_low=140.0,
        w_high=160.0,
        w_atr=2.0,      # 0.25×2.0 = 0.50 > 0.20 pip floor
        weekly_support=145.0,
        weekly_resistance=200.0,
    )
    assert plan is not None
    assert plan["buffer"] == 0.50
    assert round(plan["sl"], 3) == round(150.0 - (10.0 + 0.50), 3)


def test_sell_is_mirror_image():
    s = _strategy()
    plan = s._compute_weekly_structure_sltp(
        direction="SELL",
        entry=150.0,
        w_low=144.0,
        w_high=152.0,
        w_atr=0.50,
        weekly_support=145.0,
        weekly_resistance=156.0,
    )
    assert plan is not None
    assert plan["anchor"] == 152.0
    assert round(plan["sl"], 3) == round(150.0 + 2.20, 3)
    assert round(plan["tp"], 3) == round(145.0 + 15 * 0.01, 3)
    assert plan["sl_reference"] == "W13wHigh +buf"
    assert plan["target_type"] == "Weekly Support"


def test_rr_below_min_returns_none():
    s = _strategy()
    # risk 2.20 ; reward = 151.35 - 150 = 1.35 → R:R ≈ 0.61 < 1.2
    plan = s._compute_weekly_structure_sltp(
        direction="BUY",
        entry=150.0,
        w_low=148.0,
        w_high=156.0,
        w_atr=0.50,
        weekly_support=149.0,
        weekly_resistance=151.5,
    )
    assert plan is None


def test_tp_on_wrong_side_returns_none():
    s = _strategy()
    # weekly resistance barely above entry → after front-run TP < entry
    plan = s._compute_weekly_structure_sltp(
        direction="BUY",
        entry=150.0,
        w_low=148.0,
        w_high=151.0,
        w_atr=0.50,
        weekly_support=149.0,
        weekly_resistance=150.05,
    )
    assert plan is None


def test_rr_gate_can_be_disabled():
    s = _strategy(W_ENFORCE_MIN_RR=False)
    plan = s._compute_weekly_structure_sltp(
        direction="BUY",
        entry=150.0,
        w_low=148.0,
        w_high=156.0,
        w_atr=0.50,
        weekly_support=149.0,
        weekly_resistance=151.5,
    )
    assert plan is not None
    assert plan["rr"] < s.MIN_RR


def test_invalid_direction_returns_none():
    s = _strategy()
    assert s._compute_weekly_structure_sltp(
        direction="HOLD", entry=150.0, w_low=148.0, w_high=156.0,
        w_atr=0.50, weekly_support=149.0, weekly_resistance=155.0,
    ) is None


def _candle(low, high):
    return {"mid": {"l": str(low), "h": str(high), "c": str((low + high) / 2)}}


def test_get_weekly_extremes_uses_window_min_max(monkeypatch):
    candles = [_candle(148.0, 151.0), _candle(146.0, 152.0), _candle(149.0, 155.0)]
    monkeypatch.setattr(fsr, "get_candles", lambda instrument, gran, count: candles)

    out = fsr.get_weekly_extremes("USD_JPY", weeks=3)
    assert out["low"] == 146.0
    assert out["high"] == 155.0
    assert out["weeks"] == 3
    assert out["bars"] == 3


def test_get_weekly_extremes_empty_candles(monkeypatch):
    monkeypatch.setattr(fsr, "get_candles", lambda instrument, gran, count: [])
    out = fsr.get_weekly_extremes("USD_JPY", weeks=13)
    assert out["low"] is None and out["high"] is None and out["bars"] == 0
