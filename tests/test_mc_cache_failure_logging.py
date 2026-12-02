"""Regression tests for MC regime-cache observability (2026-11-30, Task 1).

Requirements (plan: docs/plans/2026-11-30-volatility-gate-mc-pipeline-fixes.md):
  1. get_mc_data raises RuntimeError (network failed AND no local file) →
     runner still returns None (fail-closed unchanged) but logs a reason line.
  2. Empty / non-conforming payload → None + "empty MC payload" reason.
  3. Valid payload → cached; a second call does NOT re-invoke the loader.
  4. Import failure of get_mc_data → None + import-failure reason.
  5. Loader receives an ABSOLUTE local_dir under <repo>/mc_results (cwd-independent).

No broker and no network are touched; the loader is patched in every test.

Run:
    python -m unittest -v tests.test_mc_cache_failure_logging
"""

import os
import sys
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import scheduled_runner_v3 as runner


class TestMCCacheFailureLogging(unittest.TestCase):
    def setUp(self):
        runner._MC_CACHE.clear()
        self._buf = StringIO()

    def tearDown(self):
        runner._MC_CACHE.clear()

    def test_runtime_error_logged_but_fail_closed(self):
        with patch("get_mc_data.get_mc_data",
                   side_effect=RuntimeError("network failed and no local file")), \
             patch("sys.stdout", self._buf):
            result = runner._get_mc_item("USD_JPY")
        self.assertIsNone(result)
        out = self._buf.getvalue()
        self.assertIn("[MC] USD_JPY unavailable: RuntimeError", out)
        self.assertNotIn("USD_JPY", runner._MC_CACHE)

    def test_empty_payload_logged(self):
        for payload in ({}, [], None):
            runner._MC_CACHE.clear()
            with patch("get_mc_data.get_mc_data", return_value=payload), \
                 patch("sys.stdout", self._buf):
                result = runner._get_mc_item("EUR_JPY")
            self.assertIsNone(result)
            self.assertIn("empty MC payload", self._buf.getvalue())
            self._buf.truncate(0)
            self._buf.seek(0)

    def test_valid_payload_cached_single_fetch(self):
        payload = {"pairs": [{"pair": "GBP_JPY", "p_up": 62.0, "p_down": 38.0}]}
        with patch("get_mc_data.get_mc_data", return_value=payload) as mocked:
            first = runner._get_mc_item("GBP_JPY")
            second = runner._get_mc_item("GBP_JPY")
        self.assertEqual(first, payload["pairs"][0])
        self.assertEqual(second, payload["pairs"][0])
        self.assertEqual(mocked.call_count, 1)

    def test_loader_receives_absolute_cache_dir(self):
        captured = {}

        def fake_get_mc_data(**kwargs):
            captured.update(kwargs)
            return [{"pair": "AUD_JPY", "p_up": 55.0, "p_down": 45.0}]

        with patch("get_mc_data.get_mc_data", side_effect=fake_get_mc_data):
            runner._get_mc_item("AUD_JPY")

        self.assertTrue(os.path.isabs(captured["local_dir"]))
        expected = (Path(PROJECT_ROOT) / "mc_results").resolve()
        self.assertEqual(Path(captured["local_dir"]).resolve(), expected)
        self.assertTrue(captured.get("debug") is True)

    def test_import_failure_logged(self):
        real = sys.modules.get("get_mc_data")
        sys.modules["get_mc_data"] = None  # forces ImportError on `from ... import`
        try:
            with patch("sys.stdout", self._buf):
                result = runner._get_mc_item("USD_CHF")
        finally:
            if real is None:
                sys.modules.pop("get_mc_data", None)
            else:
                sys.modules["get_mc_data"] = real
        self.assertIsNone(result)
        self.assertIn("import failed", self._buf.getvalue())


if __name__ == "__main__":
    unittest.main()
