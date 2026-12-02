"""Tests for router_v115_overlay.py (P2 gap closures).

离线测试：合成候选与持仓；不访问 OANDA、不产生订单。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


r4 = _load("router_v115base", "global_portfolio_router_v1_1_5.py")
r5 = _load("router_v115overlay", "router_v115_overlay.py")


def _cand(pair="EUR/USD", side="LONG", raw=0.8, aligned=30):
    return r4.SignalCandidate(
        pair=pair,
        side=side,
        raw_score=raw,
        space_score=0.7,
        cost_score=0.6,
        timeframe="H1",
        returns_series=np.random.default_rng(1).normal(0, 1, aligned),
        atr=0.001,
    )


def _pos(pair="EUR/USD", side="LONG", n=30):
    return r4.Position(
        pair=pair, side=side, size=1.0, atr=0.001,
        returns_series=np.random.default_rng(2).normal(0, 1, n), risk_units=1.0,
    )


# ---------- 覆盖闸 ----------
def test_coverage_gate_ok_for_full_universe():
    pairs = [p.replace("_", "/") for p in r4.load_universe()]
    res = r5.coverage_gate(pairs)
    assert res.ok and res.n_done == 28 and res.missing_ccy == []


def test_coverage_gate_blocks_low_count_and_missing_ccy():
    low = ["EUR/USD", "GBP/USD", "AUD/USD", "USD/CHF"]
    res = r5.coverage_gate(low)
    assert not res.ok
    assert any("LOW_PAIR_COVERAGE" in r for r in res.reasons)
    assert any("MISSING_CCY" in r for r in res.reasons)


# ---------- 相关性严格版 ----------
def test_corr_strict_no_positions_ok():
    ok, reason = r5.correlation_strict(_cand(), [])
    assert ok and reason == "OK"


def test_corr_strict_blocks_on_short_series():
    pos = _pos(n=5)
    cand = _cand(aligned=5)
    ok, reason = r5.correlation_strict(cand, [pos])
    assert not ok and reason == "CORR_DATA_MISSING"


def test_corr_strict_blocks_same_direction_high_corr():
    base = np.sin(np.arange(30) / 3.0)
    pos = r4.Position(pair="EUR/USD", side="LONG", size=1.0, atr=0.001,
                      returns_series=base, risk_units=1.0)
    cand = r4.SignalCandidate(pair="GBP/USD", side="LONG", raw_score=0.8,
                              space_score=0.6, cost_score=0.6, timeframe="H1",
                              returns_series=base + np.random.default_rng(3).normal(0, 0.01, 30),
                              atr=0.001)
    ok, reason = r5.correlation_strict(cand, [pos], max_corr=0.70)
    assert not ok and reason.startswith("CORR_HIGH")


def test_corr_strict_allows_opposite_direction_high_corr():
    base = np.sin(np.arange(30) / 3.0)
    pos = _pos()
    pos.returns_series = base
    cand = _cand(pair="USD/CHF", side="SHORT")
    cand.returns_series = base
    ok, _ = r5.correlation_strict(cand, [pos], max_corr=0.70)
    assert ok


# ---------- 成本分 ----------
def test_cost_score_h1_bounds():
    assert r5.cost_score_h1(spread=0.00001, atr_h1=0.001) > 0.9
    assert r5.cost_score_h1(spread=0.5, atr_h1=0.001) == 0.0


# ---------- 定仓换算接口 ----------
def test_size_units_fx_scales_and_raises():
    assert r5.size_units_fx(risk_amount=100.0, sl_distance=10.0, fx_to_account=2.0) == 20
    with pytest.raises(ValueError):
        r5.size_units_fx(100.0, 0.0)


# ---------- 强弱计算 ----------
def test_strength_zscore_floor_finite():
    router = r5.RouterV115(r4.RouterParams())
    out = router.compute_currency_strength({"EUR/USD": 1.0, "GBP/USD": 1.0})
    assert np.isfinite(list(out.values())).all()


def test_strength_first_obs_equals_raw_then_smoothes():
    router = r5.RouterV115(r4.RouterParams())
    first = router.compute_currency_strength({"EUR/USD": 2.0})
    assert first["EUR"] == pytest.approx(1.0)  # [+1, -1] 的 Z-score
    router._last_ts = router._last_ts - 3 * r5.HALF_LIFE_SEC  # 模拟 3 个半衰期前
    second = router.compute_currency_strength({"EUR/USD": -2.0})
    assert abs(second["EUR"]) < abs(first["EUR"])  # EMA 平滑反向原始值


# ---------- 仲裁选择 ----------
def _router():
    return r5.RouterV115(r4.RouterParams(min_alignment=0.05))


def test_select_prefers_high_alignment_candidate():
    router = _router()
    pm = {"EUR/USD": 1.5, "USD/JPY": -1.5}
    c_eur = _cand("EUR/USD", "LONG", raw=0.6)
    c_jpy = _cand("USD/JPY", "LONG", raw=0.9)  # 方向与强弱相反，对齐低
    best, _ = None, None
    best = router.select_best_trade([c_eur, c_jpy], pm, [])
    assert best["pair"] == "EUR/USD"


def test_gross_cap_blocks_same_side_currency():
    # 放开 net 帽以隔离验证 gross 帽
    router = r5.RouterV115(r4.RouterParams(max_ccy_units=10.0, min_alignment=0.05))
    positions = [_pos("EUR/USD", "LONG") for _ in range(3)]
    cand = _cand("EUR/GBP", "LONG")  # 含 EUR，且与持仓同向
    best = router.select_best_trade([cand], {"EUR/GBP": 1.0}, positions)
    assert best["pair"] is None
    assert any(r.startswith("GROSS_") for _, _, r in best["rejected"])


def test_corr_missing_blocks_when_positions_exist():
    router = _router()
    pos = _pos("EUR/USD", "LONG", n=5)
    cand = _cand("EUR/GBP", "LONG", aligned=5)
    best = router.select_best_trade([cand], {"EUR/GBP": 1.0}, [pos])
    assert best["pair"] is None
    assert any(r == "CORR_DATA_MISSING" for _, _, r in best["rejected"])


def test_shadow_arbitration_record_structure():
    best, record = r5.shadow_arbitration(
        [_cand()], router=_router(), chosen_pairs=["EUR_USD"]
    )
    assert record["event"] == "ROUTER_SHADOW_TICK"
    assert record["n_candidates"] == 1
    assert "rejected" in record
