"""Parity golden test.

断言共享核 ``currency_strength.strength`` 与**冻结**的遗留实现
``currency_strength/tests/parity/_legacy_strength28_frozen.py``（shim 前
``gemini_ai/utils/strength_matrix_28.py`` 的逐字节快照）在**同一输入**下产出
**逐字段一致**的结果；并进一步断言 ``gemini_ai`` shim 层输出亦与冻结基准一致。

这是"零行为变化收敛"的硬证据（方案 §8-1）：搬移代码阶段严禁改动数值逻辑。
"""
from __future__ import annotations

import importlib.util
import sys
import zlib
from pathlib import Path

import numpy as np
import pytest

# --- 让 src-layout 包可被导入（与遗留实现并存） ---
_HERE = Path(__file__).resolve()
_SRC = _HERE.parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from currency_strength import strength as new  # noqa: E402
from currency_strength.strength import matrix as new_m  # noqa: E402

_FALLBACK_CFG = {"primary": "H1", "confirm": ["H4"], "weights": {"H1": 0.4, "H4": 0.6}}


def _load_legacy():
    """加载**冻结**的遗留实现（golden 基准）。

    冻结副本 ``_legacy_strength28_frozen.py`` 是 shim 化之前
    ``gemini_ai/utils/strength_matrix_28.py`` 的逐字节快照；shim 之后 live 文件
    改为 re-export 共享核，故 parity 必须对**冻结副本**而非 live 文件比对，
    否则会退化为"共享核 vs 自己"的同义对比。
    """
    path = _HERE.parent / "_legacy_strength28_frozen.py"
    spec = importlib.util.spec_from_file_location("legacy_strength28", path)
    mod = importlib.util.module_from_spec(spec)
    # 必须先注册到 sys.modules，否则模块内 @dataclass 解析 cls.__module__ 失败。
    sys.modules["legacy_strength28"] = mod
    spec.loader.exec_module(mod)
    # 遗留实现默认走 router；固定为内置回退 config，保证与共享核默认一致。
    mod.pair_config = lambda inst: dict(_FALLBACK_CFG)
    return mod


# 15 个一致性对（6 货币 C(6,2)） + 13 个含 NZD/CAD 的对 = 28
UNIVERSE = [
    "EUR_USD", "EUR_GBP", "EUR_AUD", "EUR_JPY", "EUR_CHF",
    "USD_GBP", "USD_AUD", "USD_JPY", "USD_CHF",
    "GBP_AUD", "GBP_JPY", "GBP_CHF",
    "AUD_JPY", "AUD_CHF", "JPY_CHF",
    "NZD_USD", "USD_CAD", "EUR_NZD", "EUR_CAD", "GBP_NZD",
    "GBP_CAD", "AUD_NZD", "AUD_CAD", "NZD_JPY", "NZD_CHF",
    "NZD_CAD", "CAD_JPY", "CAD_CHF",
]

FIXED_NOW = 1_000_000.0


def _seed(inst: str, tf: str) -> int:
    return zlib.crc32(f"{inst}|{tf}".encode("utf-8"))


def provider(inst: str, tf: str):
    """确定性合成蜡烛（同 (inst, tf) → 同数据），两实现共用。"""
    rng = np.random.default_rng(_seed(inst, tf))
    n = 120
    c = 1.0 + rng.standard_normal(n).cumsum() * 0.001
    h = c + np.abs(rng.standard_normal(n)) * 0.0005
    l = c - np.abs(rng.standard_normal(n)) * 0.0005
    return {"h": h, "l": l, "c": c}


def test_build_report_parity(tmp_path):
    legacy = _load_legacy()
    e_old = legacy.TimeEma(state_path=tmp_path / "old_state.json")
    e_new = new_m.TimeEma(state_path=tmp_path / "new_state.json")

    r_old = legacy.build_report(provider=provider, universe=list(UNIVERSE), ema=e_old, now=FIXED_NOW)
    r_new = new.build_report(provider, list(UNIVERSE), pair_config=None, ema=e_new, now=FIXED_NOW)

    d_old = r_old.to_record()
    d_new = r_new.to_record()
    d_old.pop("ts")
    d_new.pop("ts")

    assert d_old == d_new
    # ranking_lines 亦需一致（字符串级）
    assert r_old.ranking_lines() == r_new.ranking_lines()


def test_basket_multiplier_parity(monkeypatch, tmp_path):
    legacy = _load_legacy()
    e_old = legacy.TimeEma(state_path=tmp_path / "old2.json")
    r_old = legacy.build_report(provider=provider, universe=list(UNIVERSE), ema=e_old, now=FIXED_NOW)

    e_new = new_m.TimeEma(state_path=tmp_path / "new2.json")
    r_new = new.build_report(provider, list(UNIVERSE), pair_config=None, ema=e_new, now=FIXED_NOW)

    monkeypatch.setenv("STRENGTH_28_BASKET_WEIGHT", "0.15")
    for inst, side in (("EUR_USD", "BUY"), ("USD_JPY", "SELL"), ("NZD_CAD", "BUY")):
        assert legacy.basket_multiplier(r_old, inst, side) == pytest.approx(
            new.basket_multiplier(r_new, inst, side, weight=0.15)
        )


def _load_shim():
    """按路径加载 ``gemini_ai/utils/strength_matrix_28.py``（§7-3 薄适配层）。"""
    path = _HERE.parents[3] / "utils" / "strength_matrix_28.py"
    spec = importlib.util.spec_from_file_location("shim_strength28", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["shim_strength28"] = mod
    spec.loader.exec_module(mod)
    # 冻结即时一致：固定为内置回退 config（避免依赖 router 返回值的环境差异）。
    mod.pair_config = lambda inst: dict(_FALLBACK_CFG)
    return mod


def test_shim_matches_frozen_golden(tmp_path, monkeypatch):
    """shim（项目注入层）输出 == 冻结 legacy 输出：证明 §7-3 零行为变化。

    注入隐藏的差异点（provider / universe / pair_config / state_path / 权重）
    在本测试里被显式固定为同一取值，从而只暴露"计算是否一致"。
    """
    legacy = _load_legacy()
    shim = _load_shim()

    e_old = legacy.TimeEma(state_path=tmp_path / "old3.json")
    e_shim = shim.TimeEma(state_path=tmp_path / "new3.json")
    r_old = legacy.build_report(provider=provider, universe=list(UNIVERSE), ema=e_old, now=FIXED_NOW)
    r_shim = shim.build_report(provider=provider, universe=list(UNIVERSE), ema=e_shim, now=FIXED_NOW)

    d_old = r_old.to_record()
    d_shim = r_shim.to_record()
    d_old.pop("ts")
    d_shim.pop("ts")
    assert d_old == d_shim
    assert r_old.ranking_lines() == r_shim.ranking_lines()

    monkeypatch.setenv("STRENGTH_28_BASKET_WEIGHT", "0.15")
    for inst, side in (("EUR_USD", "BUY"), ("USD_JPY", "SELL"), ("NZD_CAD", "BUY")):
        assert legacy.basket_multiplier(r_old, inst, side) == pytest.approx(
            shim.basket_multiplier(r_shim, inst, side)
        )
