from utils.strategy_helpers import get_candles, _atr_from_candles, _ema
from typing import Tuple
import sys
from pathlib import Path
import config as _config
sys.path.insert(0, str(Path(__file__).parent.parent))

"""
Range / Sideways Market Detector
=================================
Standalone module to identify flat/sideways pairs.
Run directly: `python utils/range_detector.py` or `python -m utils.range_detector`
"""


def is_sideways(
    instrument: str,
    lookback_days: int = _config.RANGE_DETECT_LOOKBACK_DAYS,
    max_range_pct: float = _config.RANGE_DETECT_MAX_RANGE_PCT,
    min_volatility_ratio: float = _config.RANGE_DETECT_MIN_VOL_RATIO,
    ma_band_threshold: float = 0.5
) -> Tuple[bool, str, dict]:
    """
    Check if pair is in sideways/range-bound condition.
    Returns: (is_sideways: bool, reason: str, metrics: dict)
    """
    metrics = {}
    try:
        # Get enough daily candles for all checks
        candles = get_candles(instrument, "D", count=45)
        if len(candles) < lookback_days + 20:
            return False, "Not enough candle data", metrics

        # --- Extract price data ---
        highs = [float(c["mid"]["h"]) for c in candles[-lookback_days:]]
        lows = [float(c["mid"]["l"]) for c in candles[-lookback_days:]]
        closes = [float(c["mid"]["c"]) for c in candles]
        current_price = closes[-1]

        # --- 1. Total price range check ---
        period_high = max(highs)
        period_low = min(lows)
        range_pct = ((period_high - period_low) / period_low) * 100
        metrics["range_pct"] = round(range_pct, 2)
        metrics["period_high"] = round(period_high, 3)
        metrics["period_low"] = round(period_low, 3)

        if range_pct < max_range_pct:
            reason = f"Sideways: only {range_pct:.2f}% range in {lookback_days} days"
            return True, reason, metrics

        # --- 2. Volatility check (ATR vs historical) ---
        atr_current = _atr_from_candles(candles[-15:], period=14)
        atr_historical = _atr_from_candles(candles[-40:-15], period=14)
        if isinstance(atr_current, float) and isinstance(atr_historical, float) and atr_historical > 0:
            vol_ratio = atr_current / atr_historical
            metrics["volatility_ratio"] = round(vol_ratio, 2)
            if vol_ratio < min_volatility_ratio:
                reason = f"Sideways: low volatility ({vol_ratio:.2f}x average)"
                return True, reason, metrics

        # --- 3. MA band check ---
        try:
            ma20_series = _ema(closes, 20)
            if isinstance(ma20_series, list) and len(ma20_series) >= 20:
                ma20 = ma20_series[-1]
            else:
                ma20 = float(ma20_series)

            if ma20 == 0:
                ma20 = current_price

            ma_deviation_pct = abs(current_price - ma20) / ma20 * 100
            metrics["ma20_deviation_pct"] = round(ma_deviation_pct, 2)
            if ma_deviation_pct < ma_band_threshold:
                reason = f"Sideways: stuck within {ma_deviation_pct:.2f}% of MA20"
                return True, reason, metrics
        except Exception:
            pass  # Skip MA check if calculation fails

        return False, "Trending: sufficient movement", metrics

    except Exception as e:
        return False, f"Range check failed: {str(e)}", metrics


def efficiency_ratio(
    instrument: str,
    lookback_bars: int = 20,
    atr_period: int = 14,
) -> Tuple[float | None, dict]:
    """Kaufman 效率比 ER = |净位移| / 路径长度（0..1）。

    ER → 1：干净趋势（走直线）；ER → 0：来回震荡（震荡趋势 / 盘整）。
    另返回 D = |净位移| / ATR（价格是否真的走出距离）与方向。
    返回 (er, metrics)；数据不足时 er=None。
    """
    metrics: dict = {}
    try:
        candles = get_candles(instrument, "D", count=lookback_bars + atr_period + 10)
        if len(candles) < lookback_bars + 1:
            return None, metrics

        closes = [float(c["mid"]["c"]) for c in candles[-(lookback_bars + 1):]]
        net = closes[-1] - closes[0]
        path = sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes)))
        er = (abs(net) / path) if path > 0 else None
        atr = _atr_from_candles(candles, atr_period)
        d = (abs(net) / atr) if (atr and atr > 0) else None

        metrics.update(
            {
                "er": round(er, 3) if er is not None else None,
                "net": round(net, 6),
                "path": round(path, 6),
                "atr": round(atr, 6) if atr else None,
                "d": round(d, 3) if d is not None else None,
                "direction": ("UP" if net > 0 else "DOWN" if net < 0 else "FLAT"),
                "lookback_bars": lookback_bars,
            }
        )
        return er, metrics
    except Exception as e:
        return None, {"error": str(e)}


def is_choppy_trend(
    instrument: str,
    lookback_bars: int = 20,
    er_max: float = 0.35,
    d_min: float = 1.0,
    atr_period: int = 14,
) -> Tuple[bool, str, dict]:
    """震荡趋势（choppy trend）检测：价格确有方向性位移，但路径低效。

    = (ER < er_max) 且 (D >= d_min)：
      - 窄幅/宽幅盘整：D < d_min（没走出距离）→ 不算；
      - 干净趋势：ER >= er_max（路径高效）→ 不算；
      - 震荡上/下行：有方向位移但来回打 → 命中（最易两头扫 SL）。
    返回 (is_choppy, reason, metrics)。
    """
    er, m = efficiency_ratio(instrument, lookback_bars, atr_period)
    if er is None or m.get("d") is None:
        return False, f"ChoppyTrend: insufficient data ({m.get('error', 'n/a')})", m
    if er < er_max and m["d"] >= d_min:
        reason = (
            f"ChoppyTrend {m['direction']}: ER={er:.3f}<{er_max} "
            f"but D={m['d']:.2f}≥{d_min} (moved yet inefficient)"
        )
        return True, reason, m
    return False, f"Clean/none: ER={er:.3f} D={m['d']:.2f}", m


def main():
    """Quick test runner — run directly to check all JPY pairs"""
    test_pairs = ["USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY", "CAD_JPY", "NZD_JPY"]
    print("=== RANGE DETECTOR TEST ===\n")

    for pair in test_pairs:
        print(f"Testing {pair}...")
        sideways, reason, metrics = is_sideways(pair)
        status = "🔴 SIDEWAYS" if sideways else "🟢 TRENDING"
        print(f"  {status} | {reason}")
        if metrics:
            print(f"  Metrics: {metrics}")
        print()


if __name__ == "__main__":
    main()
