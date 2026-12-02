"""Regression tests for Task 3 (2026-11-30): prob-index remote fallback + TTL filter.

Covers ``utils/prob_zone_sizing.load_prob_index``:
  1. Local snapshot present → used; remote fallback not invoked.
  2. Local absent → remote ``get_mc_data`` fallback; ``pairs`` list normalized
     to MC keys (``USDJPY=X``).
  3. Records with an expired ``belief.expires_utc`` (hard TTL, closed-left) are
     dropped; legacy records without ``belief`` keep the lenient path.
  4. Backend failure → ``{}`` (fail-closed), never raises.
  5. Unsupported timeframe → ``{}`` without touching backends.

Run:
    python -m pytest tests/test_prob_zone_fallback.py -q
"""

from __future__ import annotations

import importlib.util
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location(
    "prob_zone_fallback_under_test", ROOT / "utils" / "prob_zone_sizing.py"
)
pzs = importlib.util.module_from_spec(spec)
sys.modules["prob_zone_fallback_under_test"] = pzs
spec.loader.exec_module(pzs)


_FUTURE = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
_PAST = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()


class _FakeIface:
    def __init__(self, bundle):
        self.bundle = bundle
        self.calls = []

    def get_latest_fib_mc_data(self, day, timeframe, results_dir=None):
        self.calls.append((day, timeframe))
        return self.bundle

    def is_pair_advisory_fresh(self, rec, now_utc=None):
        belief = (rec or {}).get("belief")
        if not isinstance(belief, dict) or not belief.get("expires_utc"):
            return True  # legacy record without belief → lenient
        return datetime.fromisoformat(belief["expires_utc"]) > datetime.now(timezone.utc)


class _FakeMcData:
    def __init__(self, payload, raise_exc=None):
        self.payload = payload
        self.raise_exc = raise_exc
        self.calls = []

    def get_mc_data(self, **kwargs):
        self.calls.append(kwargs)
        if self.raise_exc:
            raise self.raise_exc
        return self.payload


def _install(fake_iface, fake_mc):
    sys.modules["interface"] = types.SimpleNamespace(
        get_latest_fib_mc_data=fake_iface.get_latest_fib_mc_data,
        is_pair_advisory_fresh=fake_iface.is_pair_advisory_fresh,
    )
    sys.modules["get_mc_data"] = types.SimpleNamespace(get_mc_data=fake_mc.get_mc_data)


def _cleanup():
    sys.modules.pop("interface", None)
    sys.modules.pop("get_mc_data", None)


def test_local_bundle_used_without_remote_call():
    local = {"results": {"USDJPY=X": {"belief": {"expires_utc": _FUTURE}}}}
    fake_iface = _FakeIface(local)
    fake_mc = _FakeMcData({"results": {}})
    _install(fake_iface, fake_mc)
    try:
        out = pzs.load_prob_index("20261130", "D")
    finally:
        _cleanup()
    assert "USDJPY=X" in out
    assert fake_mc.calls == []


def test_remote_fallback_normalizes_pairs_list():
    fake_iface = _FakeIface(None)
    payload = {
        "pairs": [
            {"pair": "USD_JPY", "belief": {"expires_utc": _FUTURE}},
            {"pair": "eurjpy", "belief": {"expires_utc": _FUTURE}},
        ]
    }
    fake_mc = _FakeMcData(payload)
    _install(fake_iface, fake_mc)
    try:
        out = pzs.load_prob_index("20261130", "D")
    finally:
        _cleanup()
    assert set(out) == {"USDJPY=X", "EURJPY=X"}
    assert len(fake_mc.calls) == 1
    assert fake_mc.calls[0]["timeframe"] == "D"


def test_expired_belief_record_dropped_legacy_kept():
    local = {
        "results": {
            "GBPJPY=X": {"belief": {"expires_utc": _PAST}},
            "AUDJPY=X": {"belief": {"expires_utc": _FUTURE}},
            "EURUSD=X": {"p_up": 0.6, "p_down": 0.4},  # no belief block
        }
    }
    fake_iface = _FakeIface(local)
    fake_mc = _FakeMcData({})
    _install(fake_iface, fake_mc)
    try:
        out = pzs.load_prob_index("20261130", "D")
    finally:
        _cleanup()
    assert "GBPJPY=X" not in out
    assert "AUDJPY=X" in out
    assert "EURUSD=X" in out


def test_remote_failure_returns_empty_no_raise():
    fake_iface = _FakeIface(None)
    fake_mc = _FakeMcData(None, raise_exc=RuntimeError("network down"))
    _install(fake_iface, fake_mc)
    try:
        out = pzs.load_prob_index("20261130", "D")
    finally:
        _cleanup()
    assert out == {}


def test_unsupported_timeframe_returns_empty():
    fake_iface = _FakeIface({"results": {"X": {}}})
    fake_mc = _FakeMcData({})
    _install(fake_iface, fake_mc)
    try:
        out = pzs.load_prob_index("20261130", "H1")
    finally:
        _cleanup()
    assert out == {}
    assert fake_iface.calls == []
    assert fake_mc.calls == []
