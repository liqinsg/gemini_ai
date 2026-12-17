"""Unit tests for the unified 28-pair universe (2026-12-17).

Covers ``utils/unified_universe.py`` — the module that lets the runner stop
being bounded by the static 12-pair whitelist and instead treat the full
``mc_data.yml`` 28-pair universe uniformly.

Offline: ``load_universe`` only reads ``mc_data.yml`` (no broker/network), so
these tests are pure and deterministic.

Run:
    python -m pytest tests/test_unified_universe.py -q
"""
from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from utils import unified_universe as uu

# The pre-existing static baseline (config_bot.STRENGTH_PAIRS before expansion).
_BASELINE_12 = [
    "EUR_USD", "GBP_USD", "AUD_USD", "USD_JPY", "USD_CHF", "EUR_GBP",
    "EUR_JPY", "EUR_AUD", "GBP_JPY", "GBP_AUD", "AUD_JPY", "NZD_USD",
]
_BASELINE_GROUPS = {
    "JPY": {"quote_ccy": "JPY", "tag_prefix": "JPY-STRENGTH"},
    "USD": {"quote_ccy": "USD", "tag_prefix": "USD-STRENGTH"},
    "CHF": {"quote_ccy": "CHF", "tag_prefix": "CHF-STRENGTH"},
}


def test_universe_28_is_loaded() -> None:
    u = uu.universe_28()
    assert len(u) == 28, f"expected 28 pairs, got {len(u)}: {u}"
    assert all(p.count("_") == 1 for p in u)


def test_extra_pairs_excludes_existing_and_keeps_order() -> None:
    extra = uu.extra_pairs(_BASELINE_12)
    # 16 crosses are added on top of the 12 direct pairs.
    assert len(extra) == 16
    # GBPCHF (the user's example) must now be tradeable.
    assert "GBP_CHF" in extra
    assert "AUD_CAD" in extra
    # Nothing already present may be duplicated.
    assert not (set(extra) & set(_BASELINE_12))


def test_extra_pairs_idempotent_on_full_universe() -> None:
    assert uu.extra_pairs(uu.universe_28()) == []


def test_quote_currencies_dedupes_in_order() -> None:
    pairs = ["GBP_CHF", "EUR_USD", "AUD_CHF", "GBP_JPY", "bad", "EUR_GBP"]
    assert uu.quote_currencies(pairs) == ["CHF", "USD", "JPY", "GBP"]


def test_missing_quote_groups() -> None:
    pairs = _BASELINE_12 + uu.extra_pairs(_BASELINE_12)
    missing = uu.missing_quote_groups(pairs, _BASELINE_GROUPS)
    # EUR never appears as a quote in the 28-pair universe → no EUR group.
    assert sorted(g for g, _ in missing) == ["AUD", "CAD", "GBP", "NZD"]


def test_expand_universe_baseline() -> None:
    added_pairs, added_groups = uu.expand_universe(_BASELINE_12, _BASELINE_GROUPS)
    assert len(added_pairs) == 16
    assert set(added_groups) == {"AUD", "CAD", "GBP", "NZD"}
    for g, q in (("AUD", "AUD"), ("CAD", "CAD"), ("GBP", "GBP"), ("NZD", "NZD")):
        assert added_groups[g]["quote_ccy"] == q
        assert added_groups[g]["tag_prefix"] == f"{q}-STRENGTH"
    # Existing groups must NOT be re-created.
    assert not (set(added_groups) & set(_BASELINE_GROUPS))


def test_expand_universe_is_idempotent() -> None:
    full = uu.universe_28()
    groups = dict(_BASELINE_GROUPS)
    _, added_groups = uu.expand_universe(_BASELINE_12, _BASELINE_GROUPS)
    groups.update(added_groups)
    added_pairs2, added_groups2 = uu.expand_universe(full, groups)
    assert added_pairs2 == []
    assert added_groups2 == {}


def test_expand_universe_does_not_mutate_inputs() -> None:
    pairs = list(_BASELINE_12)
    groups = {k: dict(v) for k, v in _BASELINE_GROUPS.items()}
    uu.expand_universe(pairs, groups)
    assert pairs == _BASELINE_12
    assert groups == _BASELINE_GROUPS


def test_fail_safe_when_universe_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(uu, "_s28", None)
    assert uu.universe_28() == []
    assert uu.extra_pairs(_BASELINE_12) == []
    # expand_universe still reports genuinely-missing groups among the *given*
    # pairs (the baseline's EUR_GBP/EUR_AUD/GBP_AUD had no GBP/AUD group), but
    # it must never invent pairs when the 28-pair universe is unavailable.
    added_pairs, added_groups = uu.expand_universe(_BASELINE_12, _BASELINE_GROUPS)
    assert added_pairs == []
    assert set(added_groups) <= {"AUD", "GBP"}


def test_baseline_pairs_include_ungrouped_crosses() -> None:
    """Documented pre-existing gap: EUR_GBP/EUR_AUD/GBP_AUD were in
    STRENGTH_PAIRS but had no GBP/AUD group → never entered any instruments
    list → never tradeable. The unified expansion closes this gap."""
    _, added_groups = uu.expand_universe(_BASELINE_12, _BASELINE_GROUPS)
    assert "GBP" in added_groups
    assert "AUD" in added_groups


# ── UNIFIED_28: 跳过全局动态白名单（2026-12-17）─────────────────────────────
# 根因：generate_signals 原本用全局「top-3 强 × bottom-3 弱」白名单把每组可交易对
# 压缩到少数直盘组合 → GBP/AUD/CAD/NZD 等报价货币不在白名单内，新分组永不产生信号。
# UNIFIED_28 开启后改为「本组全部 trade_pairs」，组间择优交给 _pick_global_basket。
def test_strategy_unified_universe_flag_plumbing() -> None:
    import custom_strategy_v3 as cs

    off = cs.BaseCurrencyTrendStrategy(quote_ccy="GBP", trade_pairs=["EUR_GBP"])
    assert off.UNIFIED_UNIVERSE is False
    on = cs.BaseCurrencyTrendStrategy(
        quote_ccy="GBP", trade_pairs=["EUR_GBP"], unified_universe=True
    )
    assert on.UNIFIED_UNIVERSE is True


def test_dynamic_whitelist_bypasses_global_filter_when_unified(monkeypatch) -> None:
    import custom_strategy_v3 as cs

    pairs = ["EUR_GBP", "GBP_AUD", "AUD_CAD"]
    on = cs.BaseCurrencyTrendStrategy(
        quote_ccy="GBP", trade_pairs=pairs, unified_universe=True
    )
    assert set(on._dynamic_whitelist()) == set(pairs)

    # 非统一模式仍走旧的全局动态白名单（monkeypatch 以隔离市场数据）
    sentinel = frozenset({"EUR_USD", "USD_JPY"})
    monkeypatch.setattr(cs, "generate_dynamic_whitelist", lambda **kw: sentinel)
    off = cs.BaseCurrencyTrendStrategy(quote_ccy="GBP", trade_pairs=pairs)
    assert off._dynamic_whitelist() == sentinel
