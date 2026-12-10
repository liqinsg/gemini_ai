from datetime import datetime, timedelta, timezone
import numpy as np, pandas as pd
from utils.risk_control_v1_2 import *

NOW = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)
IDX = pd.date_range(end=NOW - timedelta(hours=1), periods=80, freq="h")

def prices(link=0):
    r = np.random.default_rng(1).normal(0, .001, (80, len(STANDARD_28)))
    df = pd.DataFrame(r, index=IDX, columns=sorted(STANDARD_28))
    if link:
        df["GBP_USD"] = link * df["EUR_USD"]
    return (1 + df).cumprod()

def gate(inst="EUR_USD", d="long", units=1000, pos=None, **kw):
    a = dict(closes=prices(), nav=10000, day_start_nav=10000, peak_nav=10000,
             calendar=[], now=NOW, dry_run=False)
    a.update(kw)
    return pre_entry_gate(inst, d, units, positions=pos or {}, **a)

USD5 = {"EUR_USD": 1, "GBP_USD": 1, "AUD_USD": 1, "NZD_USD": 1, "USD_CAD": -1}

def test_whitelist_and_formats():
    assert len(STANDARD_28) == 28
    assert gate("eur/usd")["allowed"]
    assert not gate("USD_CNH")["allowed"]

def test_sixth_usd_leg_rejected_offset_allowed():
    assert not gate("USD_CHF", "short", pos=USD5)["allowed"]
    assert gate("USD_CHF", "long", pos=USD5)["allowed"]

def test_correlation_sign():
    p = {"EUR_USD": 1}
    assert not gate("GBP_USD", "long", pos=p, closes=prices(1))["allowed"]
    assert gate("GBP_USD", "short", pos=p, closes=prices(1))["allowed"]
    assert not gate("GBP_USD", "short", pos=p, closes=prices(-1))["allowed"]

def test_stale_or_missing_data_rejects():
    p = {"EUR_USD": 1}
    assert not gate("AUD_JPY", pos=p, closes=None)["allowed"]
    assert not gate("AUD_JPY", pos=p, now=NOW + timedelta(hours=5))["allowed"]
    assert not gate(nav=None)["allowed"]
    assert not gate(calendar=None)["allowed"]

def test_drawdown():
    assert gate(nav=9400, day_start_nav=9400)["multiplier"] == 0.5
    assert gate(nav=9100, day_start_nav=9100)["multiplier"] == 0.25
    assert not gate(nav=9700)["allowed"]

def test_event():
    cal = [{"time": NOW, "impact": "high"}]
    assert gate(calendar=cal)["multiplier"] == 0.5
    assert not gate("AUD_NZD", pos={"EUR_GBP": 1, "CAD_CHF": 1}, calendar=cal)["allowed"]

def test_reduce_allowed_when_halted_but_not_flip():
    p = {"EUR_USD": 1000}
    assert gate(d="short", units=500, pos=p, nav=9000)["allowed"]
    assert not gate(d="short", units=1500, pos=p, nav=9000)["allowed"]

def test_dry_run_never_blocks():
    r = gate("USD_CNH", dry_run=True)
    assert r["allowed"] and r["multiplier"] == 1.0 and not r["would_allow"]

import pytest
import utils.risk_control_v1_2 as _rc

@pytest.fixture(autouse=True)
def _all_checks_on(monkeypatch):
    for name in ("_CHECK_DRAWDOWN", "_CHECK_EXPOSURE", "_CHECK_CORRELATION", "_CHECK_EVENTS"):
        monkeypatch.setattr(_rc, name, True)

import pytest
import utils.risk_control_v1_2 as _rc

@pytest.fixture(autouse=True)
def _all_checks_on(monkeypatch):
    for name in ("_CHECK_DRAWDOWN", "_CHECK_EXPOSURE", "_CHECK_CORRELATION", "_CHECK_EVENTS"):
        monkeypatch.setattr(_rc, name, True)
