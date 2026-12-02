"""Tests for utils/risk_budget.py (Doc A, P3 T3.1)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


rb = _load("risk_budget", "utils/risk_budget.py")


def test_pass_units_math():
    p = rb.plan_units(equity=10_000.0, sl_distance=0.0010, risk_pct=0.01)
    assert p.status == "PASS"
    assert p.risk_amount == pytest.approx(100.0)
    assert p.units == int(100.0 / 0.0010 + 0.5)


def test_reject_no_nav():
    p = rb.plan_units(equity=None, sl_distance=0.0010)
    assert p.status == "REJECT" and p.reason == "NO_NAV"


def test_reject_bad_sl_and_fx():
    assert rb.plan_units(equity=10_000.0, sl_distance=0.0).status == "REJECT"
    bad_fx = rb.plan_units(equity=10_000.0, sl_distance=0.0010, fx_rate=0.0)
    assert bad_fx.status == "REJECT"


def test_degraded_when_headroom_capped():
    p = rb.plan_units(equity=10_000.0, sl_distance=0.0010,
                      existing_risk_amount=290.0)
    assert p.status == "DEGRADED"
    assert "TRIMMED_TO_HEADROOM" in p.reason


def test_reject_zero_headroom():
    p = rb.plan_units(equity=10_000.0, sl_distance=0.0010,
                      existing_risk_amount=300.0)
    assert p.status == "REJECT" and p.reason == "PORTFOLIO_RISK_CAP"


def test_below_min_units_degraded():
    p = rb.plan_units(equity=1_000.0, sl_distance=10.0, risk_pct=0.005)
    assert p.status == "DEGRADED"
    assert "BELOW_MIN_UNITS" in p.reason
    assert p.units >= 1


def test_fetch_nav_provider_ok_and_fail():
    assert rb.fetch_nav(lambda: 12_345.0) == (12_345.0, "OK")
    nav, reason = rb.fetch_nav(lambda: (_ for _ in ()).throw(RuntimeError("no net")))
    assert nav is None and reason


def test_append_shadow(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "LOG_DIR", tmp_path)
    path = rb.append_shadow({"pair": "EUR_USD", "status": "PASS",
                              "event": "RISK_BUDGET_PLAN"})
    assert path is not None and path.exists()
    assert "RISK_BUDGET_PLAN" in path.read_text()


def test_apply_units_flag_defaults_off():
    assert rb.apply_units_enabled() is False
