"""P3 T3.4 — MC 缩仓层契约测试：只改 size_units，永不产出订单参数。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location(
    "prob_zone_sizing_contract", ROOT / "utils" / "prob_zone_sizing.py"
)
pzs = importlib.util.module_from_spec(spec)
sys.modules["prob_zone_sizing_contract"] = pzs
spec.loader.exec_module(pzs)

FORBIDDEN_KEYS = {
    "entry", "stop_loss", "take_profit", "sl", "tp", "direction",
    "side", "order_type", "price", "units",
}


def test_plan_never_emits_order_fields():
    plan = pzs.compute_prob_plan({}, "BUY", None, base_lot=4)
    assert not (FORBIDDEN_KEYS & set(plan.keys())), plan.keys()


def test_shrink_only_size_units_not_above_base_lot():
    plan = pzs.compute_prob_plan({}, "BUY", None, base_lot=4)
    assert plan["size_units"] <= 4
    assert 0.0 <= plan["size_scale"] <= 1.0
    assert isinstance(plan["skip"], bool)


def test_disabled_cfg_returns_neutral_unscaled():
    plan = pzs.compute_prob_plan(
        {}, "SELL", {"ENABLED": False}, base_lot=4
    )
    assert plan["reason"] == "disabled"
    assert plan["size_scale"] == 1.0
    assert plan["size_units"] == 4


def test_invalid_direction_fails_closed_not_full():
    plan = pzs.compute_prob_plan({}, "FLAT", None, base_lot=4)
    assert plan["size_units"] <= 4
    assert plan["size_scale"] < 1.0 or plan["reason"].startswith("prob_")
