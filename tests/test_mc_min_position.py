"""Regression tests for the MC-regime minimum-position rule (2026-11-22).

新规则（run.env 软开关 MIN_LOT_STRONG_ENABLED，无条件生效）：
  1. 新开仓按 regime 分档作基：CONSOLIDATION=最小仓位 / NEUTRAL=最小×2 / STRONG=最大。
  2. 老仓逐轮扫描：regime=STRONG_MOMENTUM 且 MC 方向与持仓一致时补齐。
     **补仓规则 = 一次到位（regime 档 × prob-zone）+ 双时间门槛**（2026-12-01）：
       • 目标手数 = regime 档位经 prob-zone 缩仓（与新开仓 sizing 一致）；
       • 单笔补到目标（add = target − 当前）；已在/超过目标 → 不加（不再逐格）。
       • 该 pair 最早开仓起未满 MIN_POSITION_HOLD_MIN（默认 120min）→ 不加仓。
       • 距该 pair 上次补仓未满 MC_TOPUP_COOLDOWN_MIN（默认 120min）→ 不加仓。
     first_entry_units 仅用于日志（缺失 → 回退 LIVE_LOT_SIZE）。

Run:
    python -m unittest -v tests.test_mc_min_position
"""

import os
import sys
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import scheduled_runner_v3 as runner

ROOT_TAG = "GEMINIAIBOT_V3::"
_OLD_OPEN = "2026-01-01T00:00:00.000000Z"  # 远早于 now → 默认通过最小持仓门槛


def _trade(
    tid, instr, units, sl="1.00000", tp="2.00000", tag=None, comment=None,
    open_time=_OLD_OPEN,
):
    ce = {"tag": tag or f"{ROOT_TAG}JPY-STRENGTH_{instr}_BUY_20261120"}
    if comment is not None:
        ce["comment"] = comment
    t = {
        "id": str(tid),
        "instrument": instr,
        "currentUnits": str(units),
        "clientExtensions": ce,
        "stopLossOrder": {"price": sl},
        "takeProfitOrder": {"price": tp},
    }
    if open_time is not None:
        t["openTime"] = open_time
    return t


class _FakeCore:
    """Records execute_market_trade calls."""

    def __init__(self):
        self.orders = []

    def execute_market_trade(
        self, instrument, action, units, stop_loss, take_profit, *, dry_run=False,
        client_extensions=None,
    ):
        self.orders.append(
            {
                "instrument": instrument,
                "action": action,
                "units": units,
                "sl": stop_loss,
                "tp": take_profit,
                "ce": client_extensions,
            }
        )
        return {"trade_id": "9", "filled_price": "1.0"}


class TestRegimeTier(unittest.TestCase):
    def test_tier_mapping(self):
        self.assertEqual(runner._regime_tier_units("CONSOLIDATION", 1, 4), 1)
        self.assertEqual(runner._regime_tier_units("NEUTRAL", 1, 4), 2)
        self.assertEqual(runner._regime_tier_units("STRONG_MOMENTUM", 1, 4), 4)

    def test_tier_uses_min_lot_multiple(self):
        # demo: min_lot=1000 → NEUTRAL=2000，STRONG=最大
        self.assertEqual(runner._regime_tier_units("CONSOLIDATION", 1000, 5000), 1000)
        self.assertEqual(runner._regime_tier_units("NEUTRAL", 1000, 5000), 2000)
        self.assertEqual(runner._regime_tier_units("STRONG_MOMENTUM", 1000, 5000), 5000)

    def test_tier_neutral_clamped_to_max(self):
        self.assertEqual(runner._regime_tier_units("NEUTRAL", 4, 4), 4)


class TestLadderStep(unittest.TestCase):
    def test_one_level_at_a_time(self):
        self.assertEqual(runner._next_ladder_units(1, 1, 4), 2)
        self.assertEqual(runner._next_ladder_units(2, 1, 4), 4)
        self.assertIsNone(runner._next_ladder_units(4, 1, 4))

    def test_caps_at_target(self):
        # cur=2, ladder next=4 但目标 cap=3 → 3（不越过目标）
        self.assertEqual(runner._next_ladder_units(2, 1, 3), 3)

    def test_non_ladder_current_rounds_up_one_level(self):
        self.assertEqual(runner._next_ladder_units(3, 1, 8), 4)

    def test_demo_scale(self):
        self.assertEqual(runner._next_ladder_units(1000, 1000, 8000), 2000)
        self.assertEqual(runner._next_ladder_units(2000, 1000, 8000), 4000)


class TestGridHelper(unittest.TestCase):
    _R = (0.125, 0.25, 0.5, 1.0)

    def test_grid_for_lots_10(self):
        # 用户口径：1/2 lot=5, 1/4 lot=2.5→3（四舍五入）→ (1,3,5,10)
        self.assertEqual(runner._topup_grid_levels(10, self._R), [1, 3, 5, 10])

    def test_grid_for_lots_8_matches_legacy_ladder(self):
        self.assertEqual(runner._topup_grid_levels(8, self._R), [1, 2, 4, 8])

    def test_grid_for_lots_4(self):
        self.assertEqual(runner._topup_grid_levels(4, self._R), [1, 2, 4])

    def test_grid_for_lots_1(self):
        self.assertEqual(runner._topup_grid_levels(1, self._R), [1])

    def test_grid_dedupes_and_ascends(self):
        # 比例重复/乱序 → 去重升序
        self.assertEqual(runner._topup_grid_levels(10, (1.0, 0.5, 0.5, 0.25)), [3, 5, 10])

    def test_next_grid_units(self):
        self.assertEqual(runner._next_grid_units(1, 10, self._R), 3)
        self.assertEqual(runner._next_grid_units(3, 10, self._R), 5)
        self.assertEqual(runner._next_grid_units(5, 10, self._R), 10)
        self.assertIsNone(runner._next_grid_units(10, 10, self._R))

    def test_next_grid_units_off_grid_current(self):
        # cur 不在格子（如 4）→ 下一个更高格 5
        self.assertEqual(runner._next_grid_units(4, 10, self._R), 5)


class TestTopupScan(unittest.TestCase):
    def _drive(self, trades, regime, p_up, p_down, *, enabled=True, min_lot=1,
               max_lots=10, dry_run=False, min_hold=0, cooldown=120,
               ratios=(0.125, 0.25, 0.5, 1.0), fresh_signals=None,
               prob_plan=None):
        core = _FakeCore()
        if fresh_signals is None:
            fresh_signals = {}
            for trade in trades:
                instr = trade["instrument"]
                units = float(trade.get("currentUnits", 0) or 0)
                fresh_signals[instr] = {
                    "pair": instr,
                    "action": "BUY" if units > 0 else "SELL",
                    "entry": 1.1,
                    "stop_loss": 0.9 if units > 0 else 1.3,
                    "take_profit": 1.3 if units > 0 else 0.9,
                }
        if prob_plan is None:
            def prob_plan(rec, direction, cfg, base_lot, regime=None):
                # 默认 identity：目标 = regime 档（不缩仓）→ 一次到位到名义手数。
                return {"skip": False, "reason": "ok", "size_units": int(base_lot)}
        self._prob_calls = []
        _prob_impl = prob_plan

        def _prob_spy(*args, **kwargs):
            self._prob_calls.append((args, kwargs))
            return _prob_impl(*args, **kwargs)

        patches = [
            patch.object(runner, "_MC_MIN_POS_ENABLED", enabled),
            patch.object(runner, "_MC_MIN_LOT", min_lot),
            patch.object(runner, "_EFFECTIVE_LOTS", max_lots, create=True),
            patch.object(runner, "_MC_MIN_HOLD_MIN", min_hold, create=True),
            patch.object(runner, "_MC_TOPUP_COOLDOWN_MIN", cooldown, create=True),
            patch.object(runner, "_MC_TOPUP_SPLIT_RATIOS", ratios, create=True),
            patch.object(runner, "_compute_prob_plan", _prob_spy),
            patch.object(runner, "_log_sizing_shadow", lambda *a, **k: None),
            patch.object(runner, "_trading_core", core),
            patch.object(runner, "_all_open_trades_snapshot", lambda: list(trades)),
            patch.object(runner, "_get_mc_item", lambda pair: {"regime": regime}),
            patch.object(
                runner, "_fetch_mc_direction_prob",
                lambda pair: {"p_up": p_up, "p_down": p_down},
            ),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        buf = StringIO()
        with redirect_stdout(buf):
            runner._mc_min_position_topup_scan_v31(
                dry_run, fresh_signals_by_pair=fresh_signals
            )
        return core, buf.getvalue()

    def test_one_shot_to_target_from_one(self):
        # STRONG（档=满格 10）→ 一次到位：1 → 10，+9。
        core, out = self._drive([_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3)
        self.assertEqual(len(core.orders), 1)
        self.assertEqual(core.orders[0]["action"], "BUY")
        self.assertEqual(core.orders[0]["units"], 9)
        self.assertIn("[POSITION] Same-direction exists → one-shot to target +9", out)

    def test_one_shot_from_three(self):
        core, out = self._drive([_trade(1, "EUR_JPY", 3)], "STRONG_MOMENTUM", 0.7, 0.3)
        self.assertEqual(core.orders[0]["units"], 7)
        self.assertIn("3→10 手 (+7)", out)

    def test_one_shot_from_five(self):
        core, out = self._drive([_trade(1, "EUR_JPY", 5)], "STRONG_MOMENTUM", 0.7, 0.3)
        self.assertEqual(core.orders[0]["units"], 5)
        self.assertIn("5→10 手 (+5)", out)

    def test_at_target_no_increment(self):
        # 已在目标（10）→ 不下单并明确日志。
        core, out = self._drive([_trade(1, "EUR_JPY", 10)], "STRONG_MOMENTUM", 0.7, 0.3)
        self.assertEqual(core.orders, [])
        self.assertIn("At target — cannot increment", out)

    def test_prob_zone_shrinks_target(self):
        # prob-zone 缩仓到 4 手 → 1 → 4，+3（与新开仓 sizing 一致）。
        core, out = self._drive(
            [_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3,
            prob_plan=lambda rec, d, cfg, base_lot, regime=None: {
                "skip": False, "reason": "ok", "size_units": 4,
            },
        )
        self.assertEqual(core.orders[0]["units"], 3)
        self.assertIn("1→4 手 (+3)", out)

    def test_prob_zone_target_below_current_no_increment(self):
        # 已持仓超过 prob-zone 目标（5 > 4）→ 不加（不反向减仓）。
        core, out = self._drive(
            [_trade(1, "EUR_JPY", 5)], "STRONG_MOMENTUM", 0.7, 0.3,
            prob_plan=lambda rec, d, cfg, base_lot, regime=None: {
                "skip": False, "reason": "ok", "size_units": 4,
            },
        )
        self.assertEqual(core.orders, [])
        self.assertIn("At target — cannot increment", out)

    def test_prob_zone_skip_skips_topup(self):
        core, out = self._drive(
            [_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3,
            prob_plan=lambda rec, d, cfg, base_lot, regime=None: {
                "skip": True, "reason": "mc_direction_conflict", "size_units": 1,
            },
        )
        self.assertEqual(core.orders, [])
        self.assertIn("prob-zone SKIP", out)

    def test_prob_zone_receives_regime_tier_base(self):
        # 与新开仓一致：prob-zone 的 base_lot = regime 档，regime 透传。
        self._drive([_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3)
        args, kwargs = self._prob_calls[0]
        _rec, direction, _cfg, base_lot = args
        self.assertEqual(direction, "BUY")
        self.assertEqual(base_lot, 10)  # STRONG 档 = 满格
        self.assertEqual(kwargs.get("regime"), "STRONG_MOMENTUM")

    def test_target_clamped_to_effective_lots(self):
        core, _ = self._drive(
            [_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3,
            prob_plan=lambda rec, d, cfg, base_lot, regime=None: {
                "skip": False, "reason": "ok", "size_units": 999,
            },
        )
        self.assertEqual(core.orders[0]["units"], 9)  # 999 → 封顶 10

    def test_target_floored_to_min_lot(self):
        core, _ = self._drive(
            [_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3, min_lot=3,
            prob_plan=lambda rec, d, cfg, base_lot, regime=None: {
                "skip": False, "reason": "ok", "size_units": 0,
            },
        )
        self.assertEqual(core.orders[0]["units"], 2)  # 0 → 下限 3；3−1=2

    def test_uses_first_entry_units_from_comment(self):
        # comment 里的 feu=10 = 首仓基准（仅日志）。
        t = _trade(1, "EUR_JPY", 1, comment="feu=10|v3|entry=1.0|SL=0.9|TP=2.0")
        core, out = self._drive([t], "STRONG_MOMENTUM", 0.7, 0.3)
        self.assertEqual(core.orders[0]["units"], 9)
        self.assertIn("first=10", out)
        self.assertNotIn("fallback to LIVE_LOT_SIZE", out)

    def test_missing_first_entry_falls_back(self):
        # 无 comment → 读不到历史 → 回退 LIVE_LOT_SIZE，不报错。
        core, out = self._drive([_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3)
        self.assertEqual(core.orders[0]["units"], 9)
        self.assertIn("fallback to LIVE_LOT_SIZE=", out)

    def test_hold_gate_skips_recent(self):
        # 持仓 10min < 门槛 120min → 不加仓。
        recent = (
            datetime.now(timezone.utc) - timedelta(minutes=10)
        ).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
        core, out = self._drive(
            [_trade(1, "EUR_JPY", 1, open_time=recent)],
            "STRONG_MOMENTUM", 0.7, 0.3, min_hold=120,
        )
        self.assertEqual(core.orders, [])
        self.assertIn("Hold-time gate — SKIP", out)

    def test_hold_gate_passes_when_old(self):
        core, out = self._drive(
            [_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3, min_hold=120
        )
        self.assertEqual(core.orders[0]["units"], 9)
        self.assertNotIn("Hold-time gate — SKIP", out)

    def test_hold_gate_missing_open_time_skips(self):
        # openTime 缺失 + 门槛开启 → fail-safe 不加仓。
        t = _trade(1, "EUR_JPY", 1, open_time=None)
        core, out = self._drive([t], "STRONG_MOMENTUM", 0.7, 0.3, min_hold=120)
        self.assertEqual(core.orders, [])
        self.assertIn("openTime-missing", out)

    def test_cooldown_skips_recent_topup(self):
        # 该 pair 有补仓单 comment `tu=`（10min 前）< 冷却 120min → 不加仓。
        ts = int((datetime.now(timezone.utc) - timedelta(minutes=10)).timestamp())
        t = _trade(
            1, "EUR_JPY", 3,
            comment=f"MC-TOPUP prev=1 add=2 regime=STRONG tu={ts}",
        )
        core, out = self._drive([t], "STRONG_MOMENTUM", 0.7, 0.3, cooldown=120)
        self.assertEqual(core.orders, [])
        self.assertIn("Cooldown gate — SKIP", out)

    def test_cooldown_passes_when_old_topup(self):
        ts = int((datetime.now(timezone.utc) - timedelta(minutes=200)).timestamp())
        t = _trade(
            1, "EUR_JPY", 3,
            comment=f"MC-TOPUP prev=1 add=2 regime=STRONG tu={ts}",
        )
        core, _ = self._drive([t], "STRONG_MOMENTUM", 0.7, 0.3, cooldown=120)
        self.assertEqual(len(core.orders), 1)
        self.assertEqual(core.orders[0]["units"], 7)  # 3 → 10

    def test_cooldown_off_when_zero(self):
        ts = int(datetime.now(timezone.utc).timestamp())
        t = _trade(1, "EUR_JPY", 1, comment=f"MC-TOPUP prev=0 regime=STRONG tu={ts}")
        core, _ = self._drive([t], "STRONG_MOMENTUM", 0.7, 0.3, cooldown=0)
        self.assertEqual(len(core.orders), 1)

    def test_topup_stamps_tu_in_comment(self):
        # 补仓下单的 clientExtensions 必须带 `tu=<epoch>`（供下轮冷却判定）。
        core, _ = self._drive([_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3)
        self.assertIn("tu=", str(core.orders[0]["ce"]))

    def test_direction_mismatch_no_action(self):
        core, out = self._drive([_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.3, 0.7)
        self.assertEqual(core.orders, [])
        self.assertIn("不符", out)

    def test_non_strong_regime_no_action(self):
        core, _ = self._drive([_trade(1, "EUR_JPY", 1)], "NEUTRAL", 0.7, 0.3)
        self.assertEqual(core.orders, [])
        core2, _ = self._drive([_trade(1, "EUR_JPY", 1)], "CONSOLIDATION", 0.7, 0.3)
        self.assertEqual(core2.orders, [])

    def test_sell_side_aligned(self):
        core, _ = self._drive([_trade(1, "EUR_JPY", -1)], "STRONG_MOMENTUM", 0.3, 0.7)
        self.assertEqual(core.orders[0]["action"], "SELL")
        self.assertEqual(core.orders[0]["units"], 9)

    def test_switch_off_dormant(self):
        core, _ = self._drive(
            [_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3, enabled=False
        )
        self.assertEqual(core.orders, [])

    def test_missing_sl_tp_skips(self):
        t = _trade(1, "EUR_JPY", 1)
        t["stopLossOrder"] = {}
        t["takeProfitOrder"] = {}
        core, out = self._drive([t], "STRONG_MOMENTUM", 0.7, 0.3)
        self.assertEqual(core.orders[0]["sl"], 0.9)
        self.assertEqual(core.orders[0]["tp"], 1.3)
        self.assertNotIn("缺 SL/TP", out)

    def test_topup_uses_fresh_signal_sltp_not_existing_trade_prices(self):
        trades = [
            _trade(1, "EUR_JPY", 1, sl="174.800", tp="173.000"),
            _trade(2, "EUR_JPY", 2, sl="174.300", tp="173.600"),
        ]
        signal = {
            "pair": "EUR_JPY",
            "action": "BUY",
            "entry": 174.1,
            "stop_loss": 173.7,
            "take_profit": 174.9,
        }
        core, _ = self._drive(
            trades,
            "STRONG_MOMENTUM",
            0.7,
            0.3,
            fresh_signals={"EUR_JPY": signal},
        )
        self.assertEqual(len(core.orders), 1)
        self.assertEqual(core.orders[0]["sl"], 173.7)
        self.assertEqual(core.orders[0]["tp"], 174.9)

    def test_topup_skips_without_fresh_same_direction_signal(self):
        core, out = self._drive(
            [_trade(1, "EUR_JPY", 1)],
            "STRONG_MOMENTUM",
            0.7,
            0.3,
            fresh_signals={},
        )
        self.assertEqual(core.orders, [])
        self.assertIn("fresh strategy signal", out)

    def test_dry_run_no_order(self):
        core, out = self._drive(
            [_trade(1, "EUR_JPY", 1)], "STRONG_MOMENTUM", 0.7, 0.3, dry_run=True
        )
        self.assertEqual(core.orders, [])
        self.assertIn("DRY", out)

    def test_manual_trade_ignored(self):
        t = _trade(1, "EUR_JPY", 1, tag="MANUAL_TAG")
        core, _ = self._drive([t], "STRONG_MOMENTUM", 0.7, 0.3)
        self.assertEqual(core.orders, [])


class TestWiring(unittest.TestCase):
    def test_run_env_declares_keys(self):
        text = (Path(PROJECT_ROOT) / "run.env").read_text(encoding="utf-8")
        self.assertIn("MIN_LOT_STRONG_ENABLED=", text)
        self.assertIn("MIN_LOT_LIVE=", text)
        self.assertIn("MIN_LOT_DEMO=", text)
        self.assertIn("MIN_POSITION_HOLD_MIN=", text)
        self.assertIn("MC_TOPUP_COOLDOWN_MIN=", text)
        self.assertIn("MC_TOPUP_SPLIT_RATIOS=", text)

    def test_v3_reads_switch(self):
        text = (Path(PROJECT_ROOT) / "scheduled_runner_v3.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('_env_or_config("MIN_LOT_STRONG_ENABLED"', text)
        self.assertIn("_mc_min_position_topup_scan_v31", text)
        self.assertIn("_resolve_topup_split_ratios", text)
        self.assertIn("_resolve_min_hold_min", text)
        self.assertIn("_resolve_topup_cooldown_min", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
