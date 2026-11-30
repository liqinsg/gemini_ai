"""Regression tests for Task 5 (2026-11-30): relaxed DYNAMIC_LOT chase tiers.

Owner decision: direct live (no demo shadow week). Nominal lots and the
concurrency cap are unchanged; only chase-tier scales move:

  |ext| < 1.5 ATR            → 1.0
  1.5 ≤ |ext| < 2.5 ATR      → 0.75
  |ext| ≥ 2.5 ATR            → 0.50 (floor)

On the live cron nominal of 8 lots the deepest chase tier becomes 4 units
(was 2 under 0.25); on nominal 4 it becomes 2. Counter-trend entries keep
full scale; calc failures fail open to 1.0.

Run:
    python -m pytest tests/test_dynamic_lot_tiers.py -q
"""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import scheduled_runner_v3 as runner


def _flat_candles(n=30):
    return [
        {"complete": True, "mid": {"h": 1.10, "l": 1.098, "c": 1.099}}
        for _ in range(n)
    ]


class TestDlotScaleMapping(unittest.TestCase):
    def setUp(self):
        self._saved = (
            runner.DYNAMIC_LOT_TIER1_ATR,
            runner.DYNAMIC_LOT_TIER2_ATR,
            runner.DYNAMIC_LOT_TIER1_SCALE,
            runner.DYNAMIC_LOT_MIN_SCALE,
        )

    def tearDown(self):
        (
            runner.DYNAMIC_LOT_TIER1_ATR,
            runner.DYNAMIC_LOT_TIER2_ATR,
            runner.DYNAMIC_LOT_TIER1_SCALE,
            runner.DYNAMIC_LOT_MIN_SCALE,
        ) = self._saved

    def test_default_tiers(self):
        runner.DYNAMIC_LOT_TIER1_ATR = 1.5
        runner.DYNAMIC_LOT_TIER2_ATR = 2.5
        runner.DYNAMIC_LOT_TIER1_SCALE = 0.75
        runner.DYNAMIC_LOT_MIN_SCALE = 0.50

        self.assertEqual(runner._dlot_scale_for_extension(0.8), (1.0, "chase_below_tier1"))
        self.assertEqual(runner._dlot_scale_for_extension(1.5), (0.75, "chase_tier1_075"))
        self.assertEqual(runner._dlot_scale_for_extension(2.49), (0.75, "chase_tier1_075"))
        self.assertEqual(runner._dlot_scale_for_extension(2.5), (0.50, "chase_tier2_floor"))
        self.assertEqual(runner._dlot_scale_for_extension(4.2), (0.50, "chase_tier2_floor"))

    def test_deep_tier_units_at_nominal_4_and_8(self):
        runner.DYNAMIC_LOT_TIER2_ATR = 2.5
        runner.DYNAMIC_LOT_MIN_SCALE = 0.50
        scale, _ = runner._dlot_scale_for_extension(3.0)
        self.assertEqual(scale, 0.50)
        # cron 实盘名义 = --lots 8；旧档 0.25 → 2，新档 0.50 → 4。
        self.assertEqual(int(8 * scale + 0.5), 4)
        # 名义 4 对照：新档 → 2。
        self.assertEqual(int(4 * scale + 0.5), 2)

    def test_config_override_takes_effect(self):
        runner.DYNAMIC_LOT_TIER1_ATR = 2.0
        runner.DYNAMIC_LOT_TIER2_ATR = 3.0
        runner.DYNAMIC_LOT_TIER1_SCALE = 0.80
        runner.DYNAMIC_LOT_MIN_SCALE = 0.60
        self.assertEqual(runner._dlot_scale_for_extension(1.9), (1.0, "chase_below_tier1"))
        self.assertEqual(runner._dlot_scale_for_extension(2.2), (0.80, "chase_tier1_075"))
        self.assertEqual(runner._dlot_scale_for_extension(3.1), (0.60, "chase_tier2_floor"))


class TestComputeExtensionFailOpen(unittest.TestCase):
    def test_counter_trend_keeps_full_scale(self):
        with patch.object(runner, "_get_oanda_candles_raw", return_value=_flat_candles()):
            out = runner._compute_extension_lot_scale("EUR_USD", "BUY")
        self.assertEqual(out["scale"], 1.0)
        self.assertEqual(out["reason"], "counter_trend_no_scale")

    def test_candle_failure_fail_open(self):
        with patch.object(
            runner, "_get_oanda_candles_raw", side_effect=RuntimeError("api down")
        ):
            out = runner._compute_extension_lot_scale("EUR_USD", "BUY")
        self.assertEqual(out["scale"], 1.0)
        self.assertTrue(out["reason"].startswith("calc_error"))


if __name__ == "__main__":
    unittest.main()
