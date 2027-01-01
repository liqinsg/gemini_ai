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
    s.ATR_SL_MULTIPLIER_NORMAL = 2.2
    s.FRONT_RUN_PIPS = 15
    s.MIN_RR = 1.2
    s.W_ENFORCE_MIN_RR = True
    # Weekly-breakout branch defaults (2026-12-17)
    s.W_BREAKOUT_ENABLED = False
    s.W_BREAKOUT_SL_ATR_MULT = 2.2
    s.W_BREAKOUT_TP_RANGE_MULT = 1.0
    s.W_BREAKOUT_TP_MIN_R = 6.0
    s.W_BREAKOUT_SL_SOURCE = "period"
    s.W_BREAKOUT_TP_MODE = "weekly_extension"
    s.W_BREAKOUT_TP_ATR_R = 6.0
    # Entry MA-direction relax (2026-12-17)
    s.ENTRY_RELAX_MA_DIRECTION = False
    s.ENTRY_RELAX_MA_REQUIRE_ALIGNED = 1.0
    s.ENTRY_RELAX_MIN_STRENGTH = 0.04
    s.ENTRY_RELAX_MA_OVERRIDE_CONFLICT = False
    s.ENTRY_RELAX_MA_CONFLICT_MIN_STRENGTH = 1.5
    s.mc_regime = None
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


def test_sl_stays_fixed_when_weekly_structure_dominates_atr_guardrails():
    s = _strategy()
    plans = [
        s._compute_weekly_structure_sltp(
            direction="BUY",
            entry=150.0,
            w_low=148.0,
            w_high=156.0,
            w_atr=w_atr,
            weekly_support=149.0,
            weekly_resistance=155.0,
        )
        for w_atr in (0.30, 0.50, 0.70)
    ]
    assert all(plan is not None for plan in plans)
    # With the same weekly anchor and guardrails below the structural distance,
    # changing ATR must not drag the SL around as the old ATR-anchored mode did.
    assert [plan["sl"] for plan in plans] == [147.8, 147.8, 147.8]
    assert [plan["tp"] for plan in plans] == [154.85, 154.85, 154.85]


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


def test_invalid_or_nonpositive_weekly_atr_returns_none():
    s = _strategy()
    base = {
        "direction": "BUY",
        "entry": 150.0,
        "w_low": 148.0,
        "w_high": 156.0,
        "weekly_support": 149.0,
        "weekly_resistance": 155.0,
    }
    for w_atr in (None, 0, -0.1, "not-an-atr"):
        assert s._compute_weekly_structure_sltp(**base, w_atr=w_atr) is None


def test_structure_anchor_must_be_on_protective_side_of_entry():
    s = _strategy()
    # BUY entry below the N-week low means that low cannot protect a long.
    assert s._compute_weekly_structure_sltp(
        direction="BUY", entry=147.9, w_low=148.0, w_high=156.0,
        w_atr=0.5, weekly_support=147.0, weekly_resistance=155.0,
    ) is None
    # SELL entry above the N-week high means that high cannot protect a short.
    assert s._compute_weekly_structure_sltp(
        direction="SELL", entry=156.1, w_low=148.0, w_high=156.0,
        w_atr=0.5, weekly_support=149.0, weekly_resistance=157.0,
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


# ---------------------------------------------------------------------------
# Weekly-breakout branch (2026-12-17) — _compute_weekly_breakout_sltp
# ---------------------------------------------------------------------------


def test_breakout_buy_sl_from_atr_tp_from_extension():
    s = _strategy()
    # entry 已在周高之上（突破）；risk = 2.2×0.5 = 1.1
    plan = s._compute_weekly_breakout_sltp(
        direction="BUY", entry=156.5, w_low=148.0, w_high=156.0, atr=0.5,
    )
    assert plan is not None
    assert round(plan["sl"], 3) == round(156.5 - 1.1, 3)
    # struct_tp = 156 + 8×1.0 = 164 ; min_tp = 156.5 + 1.1×6 = 163.1 → 取 164
    assert round(plan["tp"], 3) == round(164.0, 3)
    assert plan["sl_reference"].startswith("Breakout")
    assert "Weekly-extension" in plan["target_type"]


def test_breakout_buy_min_r_floor_when_range_small():
    s = _strategy()
    # 周区间极窄（0.1）→ 结构延伸目标反而更近，由 min-R 下限接管
    plan = s._compute_weekly_breakout_sltp(
        direction="BUY", entry=156.1, w_low=155.9, w_high=156.0, atr=0.5,
    )
    assert plan is not None
    assert round(plan["sl_distance"], 3) == 1.1
    # min_tp = 156.1 + 1.1×6 = 162.7 高于 struct_tp 156.1 → tp = 162.7, rr = 6.0
    assert round(plan["tp"], 3) == round(162.7, 3)
    assert round(plan["rr"], 2) == 6.0


def test_breakout_sell_is_mirror_image():
    s = _strategy()
    # entry 已在周低之下（向下突破）
    plan = s._compute_weekly_breakout_sltp(
        direction="SELL", entry=147.5, w_low=148.0, w_high=156.0, atr=0.5,
    )
    assert plan is not None
    assert round(plan["sl"], 3) == round(147.5 + 1.1, 3)
    # struct_tp = 148 - 8×1.0 = 140 ; min_tp = 147.5 - 6.6 = 140.9 → 取 140
    assert round(plan["tp"], 3) == round(140.0, 3)
    assert "Weekly-extension" in plan["target_type"]


def test_breakout_atr_missing_returns_none():
    s = _strategy()
    assert s._compute_weekly_breakout_sltp(
        direction="BUY", entry=156.5, w_low=148.0, w_high=156.0, atr=None,
    ) is None
    assert s._compute_weekly_breakout_sltp(
        direction="BUY", entry=156.5, w_low=148.0, w_high=156.0, atr=0.0,
    ) is None


def test_breakout_invalid_direction_returns_none():
    s = _strategy()
    assert s._compute_weekly_breakout_sltp(
        direction="HOLD", entry=156.5, w_low=148.0, w_high=156.0, atr=0.5,
    ) is None


def test_breakout_default_off_flag():
    # 6f61cbb 起 config.py 显式启用周线突破分支（runner 代码默认值仍为 False，
    # 保持「不改代码即零行为变化」的基线；此处只校验配置层当前为启用状态）。
    import config as _cfg
    assert getattr(_cfg, "W_BREAKOUT_ENABLED", None) is True


def test_breakout_sl_source_weekly_uses_w_atr():
    s = _strategy(W_BREAKOUT_SL_SOURCE="weekly")
    # w_atr 缺失 → None；有 w_atr → risk = max(0.5×2.2, 0.5×1.0) = 1.1
    assert s._compute_weekly_breakout_sltp(
        direction="BUY", entry=156.5, w_low=148.0, w_high=156.0,
        atr=0.5, w_atr=None,
    ) is None
    plan = s._compute_weekly_breakout_sltp(
        direction="BUY", entry=156.5, w_low=148.0, w_high=156.0,
        atr=0.5, w_atr=0.5,
    )
    assert plan is not None
    assert round(plan["sl"], 3) == round(156.5 - 1.1, 3)
    assert plan["sl_reference"].startswith("W-ATR")


def test_breakout_tp_mode_atr_multiple():
    s = _strategy(W_BREAKOUT_TP_MODE="atr_multiple")
    plan = s._compute_weekly_breakout_sltp(
        direction="BUY", entry=156.5, w_low=148.0, w_high=156.0, atr=0.5,
    )
    assert plan is not None
    # tp = entry + risk×6 = 156.5 + 1.1×6 = 163.1
    assert round(plan["tp"], 3) == round(163.1, 3)
    assert "ATR extension" in plan["target_type"]


def test_breakout_tp_mode_atr_multiple_sell():
    s = _strategy(W_BREAKOUT_TP_MODE="atr_multiple")
    plan = s._compute_weekly_breakout_sltp(
        direction="SELL", entry=147.5, w_low=148.0, w_high=156.0, atr=0.5,
    )
    assert plan is not None
    assert round(plan["tp"], 3) == round(147.5 - 6.6, 3)
    assert "ATR extension" in plan["target_type"]


# ---------------------------------------------------------------------------
# Q1 entry relax (2026-12-17) — _relax_ma_direction
# ---------------------------------------------------------------------------


def test_relax_disabled_keeps_none():
    s = _strategy(ENTRY_RELAX_MA_DIRECTION=False)
    assert s._relax_ma_direction(None, 0.50) == (None, False)


def test_relax_keeps_explicit_direction_untouched():
    # MA 明确给出方向时，无论开关如何都不改动
    s = _strategy(ENTRY_RELAX_MA_DIRECTION=True)
    assert s._relax_ma_direction("BUY", 0.50) == ("BUY", False)
    assert s._relax_ma_direction("SELL", -0.50) == ("SELL", False)


def test_relax_none_uses_strength_direction_when_strong():
    s = _strategy(ENTRY_RELAX_MA_DIRECTION=True, ENTRY_RELAX_MIN_STRENGTH=0.05)
    assert s._relax_ma_direction(None, 0.20) == ("BUY", True)
    assert s._relax_ma_direction(None, -0.20) == ("SELL", True)
    # 边界：恰好等于门槛 → 通过
    assert s._relax_ma_direction(None, 0.05) == ("BUY", True)


def test_relax_none_blocked_when_strength_too_weak():
    s = _strategy(ENTRY_RELAX_MA_DIRECTION=True, ENTRY_RELAX_MIN_STRENGTH=0.05)
    assert s._relax_ma_direction(None, 0.04) == (None, False)
    assert s._relax_ma_direction(None, -0.049) == (None, False)


def test_relax_default_off_in_config():
    import config as _cfg
    assert getattr(_cfg, "ENTRY_RELAX_MA_DIRECTION", None) is False


# ---------------------------------------------------------------------------
# Q1 追加 (2026-12-17) — MA 明确反向时的强度覆盖 (ENTRY_RELAX_MA_OVERRIDE_CONFLICT)
# ---------------------------------------------------------------------------


def test_conflict_override_disabled_keeps_ma():
    s = _strategy(
        ENTRY_RELAX_MA_OVERRIDE_CONFLICT=False, mc_regime="STRONG_MOMENTUM"
    )
    assert s._relax_ma_direction("BUY", -2.0) == ("BUY", False)


def test_conflict_override_applies_when_strong_momentum_and_strong():
    s = _strategy(
        ENTRY_RELAX_MA_OVERRIDE_CONFLICT=True,
        ENTRY_RELAX_MA_CONFLICT_MIN_STRENGTH=1.5,
        mc_regime="STRONG_MOMENTUM",
    )
    assert s._relax_ma_direction("BUY", -2.0) == ("SELL", True)
    assert s._relax_ma_direction("SELL", 2.0) == ("BUY", True)


def test_conflict_override_blocked_when_not_strong_momentum():
    s = _strategy(ENTRY_RELAX_MA_OVERRIDE_CONFLICT=True, mc_regime="NEUTRAL")
    assert s._relax_ma_direction("BUY", -2.0) == ("BUY", False)


def test_conflict_override_blocked_when_strength_below_threshold():
    s = _strategy(
        ENTRY_RELAX_MA_OVERRIDE_CONFLICT=True,
        ENTRY_RELAX_MA_CONFLICT_MIN_STRENGTH=1.5,
        mc_regime="STRONG_MOMENTUM",
    )
    assert s._relax_ma_direction("BUY", -1.4) == ("BUY", False)
    # 边界：恰好等于门槛 → 覆盖
    assert s._relax_ma_direction("BUY", -1.5) == ("SELL", True)


def test_conflict_override_agreement_untouched():
    s = _strategy(
        ENTRY_RELAX_MA_OVERRIDE_CONFLICT=True, mc_regime="STRONG_MOMENTUM"
    )
    # MA 与强度同向 → 不改动
    assert s._relax_ma_direction("BUY", 2.0) == ("BUY", False)


def test_min_strength_passing_pairs_lowered_to_one_in_config():
    import config as _cfg
    assert getattr(_cfg, "MIN_STRENGTH_PASSING_PAIRS", None) == 1
