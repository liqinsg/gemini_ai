"""Tests for utils/exposure_budget.py (P3 T3.2)."""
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


eb = _load("exposure_budget", "utils/exposure_budget.py")


def _pos(pair, side, units=1.0, returns=None):
    return eb.PositionView(pair=pair, side=side, risk_units=units, returns=returns)


def test_net_map_long_short_signs():
    net = eb.net_map([_pos("EUR/USD", "LONG"), _pos("USD/JPY", "SHORT")])
    assert net["EUR"] == pytest.approx(1.0)
    # EUR/USD LONG 使 USD −1；USD/JPY SHORT 使 USD 再 −1 → 合计 −2
    assert net["USD"] == pytest.approx(-2.0)
    assert net["JPY"] == pytest.approx(1.0)


def test_gross_map_side_separated():
    gross = eb.gross_map([_pos("EUR/USD", "LONG"), _pos("EUR/GBP", "SHORT")])
    assert gross["LONG"]["EUR"] == pytest.approx(1.0)
    assert gross["SHORT"]["EUR"] == pytest.approx(1.0)


def test_net_cap_blocks_new_candidate():
    positions = [_pos("EUR/USD", "LONG", 1.0), _pos("EUR/GBP", "LONG", 1.0)]
    ok, reasons, _ = eb.check_caps(positions, "EUR/AUD", "LONG", cand_units=1.0)
    assert not ok and any(r.startswith("NET_EUR") for r in reasons)


def test_gross_cap_blocks_same_direction():
    positions = [_pos("EUR/USD", "LONG", 1.0) for _ in range(3)]
    ok, reasons, _ = eb.check_caps(positions, "EUR/GBP", "LONG", cand_units=1.0)
    assert not ok and any(r.startswith("GROSS_LONG_EUR") for r in reasons)


def test_correlation_missing_data_blocks():
    ok, reason = eb.correlation_gate([], np.ones(5))
    assert not ok and reason == "CORR_DATA_MISSING"


def test_correlation_high_same_side_blocks_opposite_allows():
    base = np.sin(np.arange(30) / 3.0)
    pos = _pos("EUR/USD", "LONG", returns=base)
    ok, reason = eb.correlation_gate([pos], base + 0.001, cand_side="LONG")
    assert not ok and reason.startswith("CORR_HIGH")
    ok2, _ = eb.correlation_gate([pos], base, cand_side="SHORT")
    assert ok2


def test_portfolio_risk_units_sum_abs():
    net = {"EUR": 1.5, "USD": -0.5, "JPY": 2.0}
    assert eb.portfolio_risk_units(net) == pytest.approx(4.0)


def test_append_shadow(tmp_path, monkeypatch):
    monkeypatch.setattr(eb, "LOG_DIR", tmp_path)
    path = eb.append_shadow({
        "net": {"EUR": 1.0, "USD": -1.0},
        "gross": {"LONG": {"EUR": 1.0}, "SHORT": {"USD": 1.0}},
        "basket_verdicts": [{"pair": "EUR/AUD", "side": "LONG", "ok": True,
                             "reasons": []}],
        "applied": False,
    })
    assert path is not None and path.exists()
    text = path.read_text()
    assert "EXPOSURE_BUDGET_SHADOW" in text
    assert "basket_verdicts" in text


def test_shadow_flag_defaults_on():
    assert eb.shadow_enabled() is True
