"""Tests for utils/router_adapter.py and utils/router_counterfactual.py (P2)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(mod_name: str, rel: str):
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


ad = _load("router_adapter", "utils/router_adapter.py")
cf = _load("router_counterfactual", "utils/router_counterfactual.py")


# ---------- adapter ----------
def test_buy_maps_long_sell_maps_short():
    b = ad.from_signal({"pair": "EUR_USD", "action": "BUY", "strength_score": 1.0})
    s = ad.from_signal({"pair": "USD_JPY", "action": "SELL"})
    assert b.side == "LONG" and b.pair == "EUR/USD"
    assert s.side == "SHORT" and s.pair == "USD/JPY"


def test_missing_pair_returns_none():
    assert ad.from_signal({"action": "BUY"}) is None


def test_normalize_raw_bounds():
    assert ad.normalize_raw(0.0) == pytest.approx(0.5)
    assert ad.normalize_raw(4.0) == pytest.approx(1.0)
    assert ad.normalize_raw(-4.0) == pytest.approx(0.0)
    assert ad.normalize_raw(None) == 0.5


def test_defaults_for_missing_fields():
    c = ad.from_signal({"pair": "GBP_USD", "action": "BUY"})
    assert c.space_score == 0.5 and c.cost_score == 0.5
    assert c.timeframe == "H1" and c.atr == 0.0
    assert isinstance(c.returns_series, np.ndarray)


def test_signals_to_candidates_filters_empty():
    out = ad.signals_to_candidates(
        [{"pair": "EUR_USD", "action": "BUY"}, {"action": "SELL"}]
    )
    assert len(out) == 1


def test_decision_row_schema():
    c = ad.from_signal({"pair": "EUR_USD", "action": "BUY"})
    row = ad.decision_row(c, "REJECTED_BASKET", reason="no_slot", chosen=False)
    assert row["decision"] == "REJECTED_BASKET" and row["chosen"] is False


# ---------- counterfactual ----------
def _candles(highs, lows=None, closes=None):
    h = np.asarray(highs, dtype=float)
    n = len(h)
    return {
        "h": h,
        "l": np.asarray(lows if lows is not None else h - 0.001, dtype=float),
        "c": np.asarray(closes if closes is not None else h, dtype=float),
    }


def test_long_tp_hit_positive_r():
    rec = {"pair": "EUR/USD", "side": "LONG", "entry": 1.0, "sl": 0.98, "tp": 1.04}
    out = cf.settle(rec, _candles([1.001, 1.045], [0.999, 1.02], [1.0, 1.04]), n_bars=12)
    assert out["status"] == "TP" and out["r_multiple"] > 0


def test_long_sl_hit_negative_r():
    rec = {"pair": "EUR/USD", "side": "LONG", "entry": 1.0, "sl": 0.98, "tp": 1.04}
    out = cf.settle(rec, _candles([1.001, 0.975], [0.97, 0.96], [0.98, 0.97]), n_bars=12)
    assert out["status"] == "SL" and out["r_multiple"] == pytest.approx(-1.0)


def test_short_sl_hit():
    rec = {"pair": "USD/JPY", "side": "SHORT", "entry": 150.0, "sl": 150.4, "tp": 149.0}
    out = cf.settle(rec, _candles([150.1, 150.5], [150.0, 150.3], [150.1, 150.4]), n_bars=12)
    assert out["status"] == "SL" and out["r_multiple"] == pytest.approx(-1.0)


def test_timeout_without_tp_uses_close():
    rec = {"pair": "EUR/USD", "side": "LONG", "entry": 1.0, "sl": 0.98, "tp": None}
    out = cf.settle(rec, _candles([1.001, 1.002], [0.999, 1.0], [1.0, 1.002]), n_bars=12)
    assert out["status"] == "TIMEOUT" and np.isfinite(out["r_multiple"])


def test_invalid_risk_rejected():
    rec = {"pair": "EUR/USD", "side": "LONG", "entry": 1.0, "sl": 1.0}
    out = cf.settle(rec, _candles([1.0]), n_bars=12)
    assert out["status"] == "INVALID_RISK"


def test_record_and_summarize(tmp_path, monkeypatch):
    monkeypatch.setattr(cf, "LOG_DIR", tmp_path)
    p = cf.record_candidate({"pair": "EUR/USD", "side": "LONG", "entry": 1.0, "sl": 0.98},
                            prefix="router_cf_test")
    lines = p.read_text().strip().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["pair"] == "EUR/USD"

    summary = cf.summarize([
        {"status": "TP", "r_multiple": 2.0},
        {"status": "SL", "r_multiple": -1.0},
        {"status": "TIMEOUT", "r_multiple": 0.2},
    ])
    assert summary["n"] == 3 and summary["avg_r"] > 0
    assert "TP" in summary["by_status"]
