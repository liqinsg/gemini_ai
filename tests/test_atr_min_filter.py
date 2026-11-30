"""Regression tests for Task 4 (2026-11-30): ATR low-volatility entry gate.

Pure tests on ``BaseCurrencyTrendStrategy._atr_low_vol_gate`` (object built via
``object.__new__``; no broker / candles are touched):

  1. Missing ATR → rejected (fail-closed).
  2. Absolute floor breached → rejected; reason ``low_vol_atr``.
  3. Relative (% of entry price) floor breached → rejected.
  4. Healthy ATR but historically quiet (z_score ≤ floor) → SHADOW only, not
     rejected; reason recorded for observation.
  5. Healthy ATR + normal z-score → accepted.
  6. Override signal: bypass=False (default) still rejected; bypass=True
     restores the legacy override privilege.

Run:
    python -m pytest tests/test_atr_min_filter.py -q
"""

from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import custom_strategy_v3 as cs


def _strategy(bypass: bool = False, shadow: bool = True):
    s = object.__new__(cs.BaseCurrencyTrendStrategy)
    s.ATR_MIN_FILTER_BYPASS_OVERRIDE = bypass
    s.ATR_MIN_ABSOLUTE = 0.060      # JPY 对 6 pips
    s.ATR_MIN_RELATIVE_PCT = 0.045  # 0.045% of entry price
    s.ATR_REL_VOL_SHADOW = shadow
    s.ATR_REL_Z_FLOOR = -1.0
    return s


def _reasons():
    return {}


def test_missing_atr_rejected():
    s = _strategy()
    reasons = _reasons()
    assert s._atr_low_vol_gate(None, None, 150.0, "EUR_JPY", False, reasons) is True
    assert reasons.get("atr_unavailable", 0) >= 1


def test_absolute_floor_breached_rejected():
    s = _strategy()
    reasons = _reasons()
    # EUR_JPY price ~162; atr=0.030 = 3 pips < 6 pips floor.
    assert s._atr_low_vol_gate(0.030, 0.2, 162.0, "EUR_JPY", False, reasons) is True
    assert reasons.get("low_vol_atr") == 1


def test_relative_floor_breached_rejected():
    s = _strategy()
    reasons = _reasons()
    # EUR_USD price 1.10; atr=0.00040 → 0.036% < 0.045% (absolute 4 pips OK).
    assert s._atr_low_vol_gate(0.00040, 0.0, 1.10, "EUR_USD", False, reasons) is True
    assert reasons.get("low_vol_atr") == 1


def test_quiet_history_is_shadow_only_not_blocked():
    s = _strategy(shadow=True)
    reasons = _reasons()
    # Healthy absolute/relative, but z=-1.5 (unusually quiet vs own history).
    accepted = s._atr_low_vol_gate(0.090, -1.5, 162.0, "GBP_JPY", False, reasons)
    assert accepted is False
    assert reasons.get("low_vol_relative_shadow") == 1


def test_healthy_accepted_without_shadow_marker():
    s = _strategy()
    reasons = _reasons()
    accepted = s._atr_low_vol_gate(0.090, 0.4, 162.0, "AUD_JPY", False, reasons)
    assert accepted is False
    assert "low_vol_relative_shadow" not in reasons
    assert "low_vol_atr" not in reasons


def test_override_bypass_off_still_rejects_low_vol():
    s = _strategy(bypass=False)
    reasons = _reasons()
    assert s._atr_low_vol_gate(0.030, 0.2, 162.0, "EUR_JPY", True, reasons) is True


def test_override_bypass_on_passes_low_vol():
    s = _strategy(bypass=True)
    reasons = _reasons()
    accepted = s._atr_low_vol_gate(0.030, 0.2, 162.0, "EUR_JPY", True, reasons)
    assert accepted is False
    assert "low_vol_atr" not in reasons
