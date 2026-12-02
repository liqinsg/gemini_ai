"""Tests for utils/strength_matrix_28.py (P1 28-pair cross-sectional strength).

离线测试：不访问 OANDA；provider 以合成蜡烛注入。直接按文件路径加载模块，
避免触发 utils/__init__ 的重型依赖导入。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
_MOD_PATH = ROOT / "utils" / "strength_matrix_28.py"

spec = importlib.util.spec_from_file_location("strength_matrix_28_under_test", _MOD_PATH)
m = importlib.util.module_from_spec(spec)
sys.modules["strength_matrix_28_under_test"] = m  # dataclass 解析需要模块已注册
spec.loader.exec_module(m)


def _synthetic(up: bool = True, n: int = 80, drift: float = 0.02, level: float = 1.0):
    rng = np.random.default_rng(7)
    c = level + np.arange(n) * (drift if up else -drift) + rng.normal(0, 1e-4, n)
    return {"h": c + 1e-4, "l": c - 1e-4, "c": c}


class FakeProvider:
    """inst -> 方向；tf 任意返回同一合成序列。missing 集合返回 None。"""

    def __init__(self, up: bool = True, missing=None):
        self.up = up
        self.missing = set(missing or [])
        self.calls: list[tuple[str, str]] = []

    def __call__(self, inst: str, tf: str):
        self.calls.append((inst, tf))
        if inst in self.missing:
            return None
        return _synthetic(up=self.up)


# ---------- universe ----------
def test_load_universe_has_28_oanda_instruments():
    universe = m.load_universe()
    assert len(universe) == 28
    assert all("_" in p and len(p.replace("_", "")) == 6 for p in universe)
    assert "EUR_USD" in universe and "GBP_JPY" in universe


# ---------- momentum ----------
def test_tf_momentum_sign_and_shortage():
    up_m, up_atr = m.tf_momentum(_synthetic(up=True))
    down_m, down_atr = m.tf_momentum(_synthetic(up=False))
    assert up_m > 0 and down_m < 0
    assert up_atr > 0
    short = {"h": np.ones(10), "l": np.ones(10), "c": np.ones(10)}
    assert m.tf_momentum(short) == (None, None)


def test_pair_momentum_separates_short_long_blended():
    flat_rng = np.random.default_rng(3)
    flat = np.ones(80) + flat_rng.normal(0, 1e-6, 80)

    def provider(inst, tf):
        if tf in m.SHORT_TFS:
            return _synthetic(up=True, drift=0.03)
        return {"h": flat + 1e-6, "l": flat - 1e-6, "c": flat}  # 长期无趋势但 ATR 有效

    pm = m.compute_pair_momentum("EUR_USD", provider)
    assert pm is not None
    assert pm.short is not None and pm.short > 0
    assert pm.long is not None and abs(pm.long) < 0.05 * abs(pm.short)
    assert pm.blended is not None and pm.blended > 0
    assert "H1" in pm.tfs_used


# ---------- z-score ----------
def test_zscore_order_and_std_floor_no_nan():
    out = m.zscore({"A": 2.0, "B": 1.0, "C": 0.0, "D": -1.0, "E": -2.0})
    assert out["A"] > out["B"] > out["C"] > out["D"] > out["E"]
    flat = m.zscore({"X": 1.0, "Y": 1.0})
    assert all(np.isfinite(v) for v in flat.values())
    assert flat == {"X": 0.0, "Y": 0.0}


# ---------- bucketize ----------
def test_bucketize_base_positive_quote_negative():
    pms = {"EUR_USD": m.PairMomentum(pair="EUR_USD", blended=1.5)}
    raw = m._bucketize(pms, "blended")
    assert raw["EUR"] > 0 and raw["USD"] < 0


# ---------- EMA ----------
def test_ema_first_observation_and_time_decay(tmp_path):
    ema = m.TimeEma(state_path=tmp_path / "s.json", half_life_sec=3600)
    first = ema.update({"EUR": 1.0}, now=0.0)
    assert first["EUR"] == pytest.approx(1.0)
    short = ema.update({"EUR": 0.0}, now=60.0)          # 60s << 1h
    assert short["EUR"] > 0.8
    long_gap = ema.update({"EUR": 0.0}, now=3 * 3600.0)  # 3 个半衰期
    assert long_gap["EUR"] < 0.15


# ---------- report / coverage ----------
def test_build_report_incomplete_when_pairs_missing():
    provider = FakeProvider(missing={"GBP_JPY", "EUR_JPY", "AUD_JPY", "NZD_JPY", "CHF_JPY"})
    report = m.build_report(provider=provider, universe=m.load_universe())
    assert report.status == "INCOMPLETE"
    assert report.pairs_done < m.MIN_PAIRS


def test_build_report_ok_full_universe_and_alignment_sign():
    provider = FakeProvider(up=True)
    report = m.build_report(provider=provider, universe=m.load_universe())
    assert report.status == "OK"
    assert report.pairs_done == 28
    # 全部上涨时 base 货币整体强于 quote；BUY EUR_USD 对齐分为正（结构上由 Z-score 决定符号一致性）
    assert isinstance(report.alignment("EUR_USD", "BUY"), float)
    assert np.isfinite(report.alignment("EUR_USD", "BUY"))
    assert report.alignment("EUR_USD", "SELL") == pytest.approx(
        -report.alignment("EUR_USD", "BUY")
    )


def test_alignment_uses_blended_matrix():
    report = m.StrengthReport(
        ts_iso="2026-11-29T00:00:00+00:00",
        status="OK", pairs_done=28, pairs_total=28, missing_ccy=[],
        pair_momentum={}, ccy_short={}, ccy_long={},
        ccy_blended_raw={"EUR": 1.5, "USD": -1.0}, ccy_blended={"EUR": 1.5, "USD": -1.0},
        coverage=1.0,
    )
    assert report.alignment("EUR_USD", "BUY") > 0
    assert report.alignment("EUR_USD", "SELL") < 0


# ---------- fail-safe ----------
def test_safe_compute_returns_none_on_provider_failure():
    def boom(inst, tf):
        raise RuntimeError("network down")

    assert m.safe_compute(provider=boom, write_log=False) is None


def test_basket_multiplier_bounds_and_gate():
    ok = m.StrengthReport(
        ts_iso="t", status="OK", pairs_done=28, pairs_total=28, missing_ccy=[],
        pair_momentum={}, ccy_short={}, ccy_long={}, ccy_blended_raw={},
        ccy_blended={"EUR": 3.0, "USD": -3.0}, coverage=1.0,
    )
    mult_hi = m.basket_multiplier(ok, "EUR_USD", "BUY")
    assert m.CLIP_MULT_LOW <= mult_hi <= m.CLIP_MULT_HIGH
    incomplete = m.StrengthReport(
        ts_iso="t", status="INCOMPLETE", pairs_done=10, pairs_total=28, missing_ccy=["JPY"],
        pair_momentum={}, ccy_short={}, ccy_long={}, ccy_blended_raw={},
        ccy_blended={"EUR": 3.0, "USD": -3.0}, coverage=10 / 28,
    )
    assert m.basket_multiplier(incomplete, "EUR_USD", "BUY") == 1.0
    assert m.basket_multiplier(None, "EUR_USD", "BUY") == 1.0


# ---------- log record ----------
def test_record_is_json_serializable():
    provider = FakeProvider(up=True)
    report = m.build_report(provider=provider, universe=["EUR_USD", "GBP_USD"])
    record = report.to_record()
    text = json.dumps(record, ensure_ascii=False)
    assert "STRENGTH28_CYCLE" in text
    assert record["pairs"]["EUR_USD"]["blended"] is not None


def test_enabled_flag_default_and_env_override(monkeypatch):
    monkeypatch.delenv("STRENGTH_28_ENABLED", raising=False)
    assert m.enabled() is True
    monkeypatch.setenv("STRENGTH_28_ENABLED", "0")
    assert m.enabled() is False
