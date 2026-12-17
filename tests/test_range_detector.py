"""
Unit tests for range_detector.py
Run with: `python -m pytest tests/test_range_detector.py -v`
"""
import pytest
from unittest.mock import patch
from utils.range_detector import is_sideways, efficiency_ratio, is_choppy_trend


class TestRangeDetector:
    def test_returns_false_for_trending(self):
        """Trending pair with large range should NOT be flagged sideways"""
        mock_candles = []
        # Steeper slope: last 5 days alone = ~0.8% range > 0.5%
        for i in range(45):
            price = 103.0 + (i * 0.12)  # Increased from 0.08 → 0.12
            mock_candles.append({"mid": {"h": price + 0.1, "l": price - 0.1, "c": price}})

        with patch("utils.range_detector.get_candles", return_value=mock_candles):
            sideways, reason, metrics = is_sideways("USD_JPY", max_range_pct=0.5)
            print(f"DEBUG TRENDING: {reason} | {metrics}")
            assert sideways is False

    def test_flags_narrow_range(self):
        """Very tight price range should be flagged sideways"""
        mock_candles = []
        for i in range(45):
            mock_candles.append({"mid": {"h": 105.10, "l": 105.00, "c": 105.05}})

        with patch("utils.range_detector.get_candles", return_value=mock_candles):
            sideways, reason, _ = is_sideways("USD_JPY", max_range_pct=0.15)
            assert sideways is True
            assert "range" in reason.lower()

    def test_insufficient_data_returns_false(self):
        """Should not flag when there's not enough candle data"""
        mock_candles = [{"mid": {"h": 105.5, "l": 103.0, "c": 105.0}}] * 10

        with patch("utils.range_detector.get_candles", return_value=mock_candles):
            sideways, reason, _ = is_sideways("USD_JPY", lookback_days=15)
            assert sideways is False
            assert "not enough" in reason.lower()  # Match actual message

    def test_ma_band_trigger(self):
        """Price stuck tight to MA20 should be flagged sideways"""
        mock_candles = []
        for i in range(45):
            close = 105.00 + (i * 0.0001)
            mock_candles.append({"mid": {"h": close + 0.01, "l": close - 0.01, "c": close}})

        with patch("utils.range_detector.get_candles", return_value=mock_candles):
            sideways, reason, metrics = is_sideways(
                "USD_JPY",
                max_range_pct=0.01,      # Your range = 0.02% > 0.01% → PASS range check
                min_volatility_ratio=0.3,  # 1.0 > 0.3 → PASS volatility check
                ma_band_threshold=0.2     # Loosen to ensure trigger
            )
            print(f"DEBUG: {reason} | {metrics}")
            assert sideways is True
            assert "MA20" in reason or "stuck" in reason.lower()


def _candles(closes):
    """Build minimal candle dicts (mid.c) from a close series."""
    return [{"mid": {"h": c + 0.1, "l": c - 0.1, "c": c}} for c in closes]


class TestEfficiencyRatio:
    def test_clean_trend_er_is_one(self):
        """Monotone move: net == path → ER == 1.0."""
        candles = _candles([100.0, 101.0, 102.0, 103.0, 104.0])
        with patch("utils.range_detector.get_candles", return_value=candles), patch(
            "utils.range_detector._atr_from_candles", return_value=1.0
        ):
            er, m = efficiency_ratio("EUR_USD", lookback_bars=4)
            assert er == pytest.approx(1.0, abs=1e-6)
            assert m["direction"] == "UP"
            assert m["d"] == pytest.approx(4.0, abs=1e-6)

    def test_choppy_move_er_is_low(self):
        """Zig-zag with a net drift → low ER, non-trivial D."""
        candles = _candles([100.0, 108.0, 103.0, 111.0, 106.0])
        with patch("utils.range_detector.get_candles", return_value=candles), patch(
            "utils.range_detector._atr_from_candles", return_value=3.0
        ):
            er, m = efficiency_ratio("EUR_USD", lookback_bars=4)
            assert er is not None and er < 0.35
            assert m["direction"] == "UP"
            assert m["d"] == pytest.approx(2.0, abs=1e-6)

    def test_insufficient_data_returns_none(self):
        candles = _candles([100.0, 101.0])
        with patch("utils.range_detector.get_candles", return_value=candles):
            er, _ = efficiency_ratio("EUR_USD", lookback_bars=20)
            assert er is None


class TestIsChoppyTrend:
    """is_choppy_trend = (ER < er_max) AND (D >= d_min)."""

    def test_hits_when_moved_but_inefficient(self):
        with patch(
            "utils.range_detector.efficiency_ratio",
            return_value=(0.10, {"d": 2.0, "direction": "UP"}),
        ):
            choppy, reason, _ = is_choppy_trend("EUR_USD")
            assert choppy is True
            assert "ChoppyTrend" in reason

    def test_rejects_consolidation_small_d(self):
        """Low ER but price barely moved (D < d_min) → not a choppy trend."""
        with patch(
            "utils.range_detector.efficiency_ratio",
            return_value=(0.10, {"d": 0.3, "direction": "FLAT"}),
        ):
            choppy, _, _ = is_choppy_trend("EUR_USD")
            assert choppy is False

    def test_rejects_clean_trend_high_er(self):
        with patch(
            "utils.range_detector.efficiency_ratio",
            return_value=(0.80, {"d": 3.0, "direction": "UP"}),
        ):
            choppy, _, _ = is_choppy_trend("EUR_USD")
            assert choppy is False

    def test_insufficient_data_is_not_choppy(self):
        with patch(
            "utils.range_detector.efficiency_ratio",
            return_value=(None, {"error": "boom"}),
        ):
            choppy, _, _ = is_choppy_trend("EUR_USD")
            assert choppy is False
