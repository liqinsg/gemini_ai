"""Regression tests for NETCAP boost eligibility (2026-11-30, Task 2).

Pin the semantics of `runner._netcap_should_boost`:
  - NO_MC_DATA must NOT lift CROSS_MAX_NET_PER_CCY even with a wide gap
    (observed 2026-11-27: gap=2.946 MC=NO_MC_DATA → 2→3 boost on missing data).
  - NEUTRAL boosts only when the cross-sectional gap >= 1.8.
  - STRONG_MOMENTUM boosts regardless of gap.
  - CONSOLIDATION and unknown labels never boost.

Run:
    python -m unittest -v tests.test_netcap_boost_gate
"""

import os
import sys
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import scheduled_runner_v3 as runner


class TestNetcapShouldBoost(unittest.TestCase):
    def test_no_mc_data_never_boosts_even_with_wide_gap(self):
        self.assertFalse(runner._netcap_should_boost("NO_MC_DATA", 2.946))
        self.assertFalse(runner._netcap_should_boost("NO_MC_DATA", 9.9))

    def test_neutral_boosts_only_above_gap_threshold(self):
        self.assertTrue(runner._netcap_should_boost("NEUTRAL", 2.946))
        self.assertTrue(runner._netcap_should_boost("NEUTRAL", 1.80))
        self.assertFalse(runner._netcap_should_boost("NEUTRAL", 1.79))
        self.assertFalse(runner._netcap_should_boost("NEUTRAL", 0.0))

    def test_strong_momentum_boosts_at_any_gap(self):
        self.assertTrue(runner._netcap_should_boost("STRONG_MOMENTUM", 0.0))
        self.assertTrue(runner._netcap_should_boost("STRONG_MOMENTUM", 3.0))

    def test_consolidation_and_unknown_never_boost(self):
        self.assertFalse(runner._netcap_should_boost("CONSOLIDATION", 9.9))
        self.assertFalse(runner._netcap_should_boost("", 9.9))
        self.assertFalse(runner._netcap_should_boost(None, 9.9))

    def test_malformed_gap_does_not_raise(self):
        self.assertFalse(runner._netcap_should_boost("NEUTRAL", "n/a"))
        self.assertFalse(runner._netcap_should_boost("NEUTRAL", None))


if __name__ == "__main__":
    unittest.main()
