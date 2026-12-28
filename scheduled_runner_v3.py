"""
Scheduled Runner v3 optimized — Multi-Group Base-Currency Strength Strategy
=================================================================
Architecture:
    • Global ONE build_strength_matrix() → ensures consistent currency strength baseline
    • Each group (JPY, USD, ...) gets its own subset → independent dominance filter → independent signals
    • Cross-group NET-EXPOSURE cap (CROSS_MAX_NET_PER_CCY) — supersedes the old
      CROSS_GROUP_MUTEX_* pair-level mutex, which is DEPRECATED and has no effect here
    • Strategy params ALL come from config_bot.STRATEGY_GROUPS + generic v4 constants

Tag format: {GROUP_TAG_PREFIX}_{PAIR}_{SIDE}_{YYYYMMDD}
  e.g. JPY-STRENGTH_EUR_JPY_BUY_20250115
     USD-STRENGTH_EUR_USD_SELL_20250115
"""

import sys
import traceback
import argparse
import os
import json
import math
import fcntl
import pickle
import re
import time
import uuid

import config_oanda as _oanda_config
from datetime import datetime, timezone, timedelta
from pathlib import Path
from dotenv import load_dotenv
from typing import Any, Dict, List, Tuple

from risk_engine_v22 import (
    RiskManagementRunner,
    ReconcileStatus,
    TradeState,
)
from utils.risk_control_v1_2 import pre_entry_gate
from utils.trading_core import get_candles as _get_oanda_candles_raw
from utils.trading_core import pop_candle_fetch_exhausted_count as _pop_candle_exhausted
from utils.trading_core import short_oanda_error as _short_oanda_error
from utils.trading_core_v2 import TradingCore
from config_oanda import is_market_open as _oanda_is_market_open
import config as _config
import config_bot as _config_bot
import custom_strategy_v3 as _strategy
from custom_strategy_v3 import BaseCurrencyTrendStrategy
from utils.strategy_helpers import (
    build_strength_matrix,
    format_strength_ranking,
    check_ma5_alignment,
    check_ma5_cross,
    check_macd_histogram,
    generate_dynamic_whitelist,
    CURRENCIES as _SCORING_CURRENCIES,
)

try:
    from utils.composite_strength import CompositeConfig, compute_composite
    from utils.composite_report import print_report, print_all_report, to_bot_dict

    _COMPOSITE_AVAILABLE = True
except Exception as _composite_import_err:
    _COMPOSITE_AVAILABLE = False
    print(f"[COMPOSITE] import failed (non-fatal): {_composite_import_err}")
from utils.oanda_state import build_client_extensions
from utils.utils import (
    acquire_profile_lock,
    check_pair_level_strategy_position,
    is_strategy_trade,
    make_strategy_tag,
    make_strategy_comment,
    is_bot_owned_trade,
    parse_strategy_comment,
    _extract_raw_tag,
)

from utils.jpy_index_live import print_live_jpy_index
from utils.event_collector import emit as emit_event

# ---- LOTS MANAGEMENT overlays (Item 1 sizing + Item 2 scale-out) ----------
from utils.prob_zone_sizing import (
    compute_prob_plan as _compute_prob_plan,
    format_prob_audit as _format_prob_audit,
    load_prob_index as _load_prob_index,
    log_sizing_shadow as _log_sizing_shadow,
    to_mc_key as _to_mc_key,
)
from utils import scale_out as _scale_out
from utils import weak_strength_exit as _weak_exit

# ---- Stage C 入场影子日志（log-only，独立影子存储）-----------------------
# 仅追加日志 + 写独立影子状态文件；不改下单逻辑、不碰生产 risk_state.json。
try:
    from utils import shadow_entry_log as _shadow_entry
except Exception as _shadow_import_err:  # noqa: BLE001
    _shadow_entry = None
    print(f"[SHADOW] import failed (non-fatal): {_shadow_import_err}")

# Left defined for compatibility; the risk-gate shadow is called inline at the order sites.
_risk_gate_shadow = None
_RISK_GATE_SHADOW_ENABLED = False

# ---- P1: 28 对横截面强弱观察层（默认开；只提供强弱分与排序乘子，不直接下单）----
try:
    from utils import strength_matrix_28 as _s28

    _S28_AVAILABLE = True
except Exception as _s28_import_err:  # noqa: BLE001
    _s28 = None
    _S28_AVAILABLE = False
    print(f"[STRENGTH28] import failed (non-fatal): {_s28_import_err}")

# 本周期 28 对报告；None = 未启用/不可用，排序乘子回退 1.0（原行为）
_GLOBAL_REPORT_28 = None


def _safe_emit(event_type: str, **kwargs) -> None:
    try:
        emit_event(event_type, **kwargs)
    except Exception:
        pass

PROJECT_ROOT = Path(__file__).resolve().parent


def _parse_bool_env(val: str | bool) -> bool:
    if isinstance(val, bool):
        return val
    v = str(val).strip().lower()
    return v in ("1", "true", "t", "yes", "y", "on")


def _parse_gate_exclude_currencies(raw: str | None, valid_universe) -> set:
    """Parse AND validate the ``JPY_GATE_EXCLUDE_CURRENCIES`` CSV value.

    Returns the set of currency codes to skip when the JPY global-extreme gate
    builds its ranking.  Empty / unset → empty set (no exclusion, historical
    behaviour).

    ``valid_universe`` must be the SAME list ``build_strength_matrix()`` scores
    from — i.e. the keys that can actually appear in the ranking.  Note that
    this is ``utils.strategy_helpers.CURRENCIES`` (6 ccy), which is deliberately
    NOT ``config_bot.CURRENCIES`` (7 ccy incl. NZD): NZD never reaches the
    matrix, so accepting it here would let the operator configure a silent no-op.

    Raises ``ValueError`` for every value that would corrupt the gate silently:

    * a code outside the scoring universe (typo → configured-but-inactive),
    * ``JPY`` itself — excluding the gated currency removes it from its own
      ranking, so the gate could never pass and every new JPY entry would be
      blocked with no obvious cause,
    * an exclusion that leaves fewer than 2 ranked currencies, where
      "top or bottom" stops being a meaningful distinction.
    """
    _raw = str(raw or "").strip()
    if not _raw:
        return set()

    _universe = [str(c).strip().upper() for c in (valid_universe or [])]
    _codes = {c.strip().upper() for c in _raw.split(",") if c.strip()}
    if not _codes:
        return set()

    _unknown = sorted(_codes - set(_universe))
    if _unknown:
        raise ValueError(
            f"unknown currency code(s) {_unknown}; acceptable = {sorted(_universe)}"
        )
    if "JPY" in _codes:
        raise ValueError(
            "'JPY' cannot be excluded — the JPY gate ranks JPY against the "
            "remaining currencies, so excluding it would silently block every "
            "new JPY entry"
        )

    _remaining = [c for c in _universe if c not in _codes]
    if len(_remaining) < 2:
        raise ValueError(
            f"excluding {sorted(_codes)} leaves only {len(_remaining)} ranked "
            f"currencies {sorted(_remaining)}; at least 2 are required for "
            "'strongest vs weakest' to mean anything"
        )
    return _codes


def _parse_macd_arg(val: str) -> bool | None:
    """Parse --use-macd VALUE → strict true/false; empty means None (let run.env/defaults win)."""
    if val is None:
        return None
    s = str(val).strip().lower()
    if s == "":
        return None
    if s in ("1", "true", "t", "yes", "y", "on"):
        return True
    if s in ("0", "false", "f", "no", "n", "off"):
        return False
    raise argparse.ArgumentTypeError(
        f"--use-macd expects one of: true/false/1/0/yes/no/on/off (case-insensitive); got '{val}'"
    )


def _parse_trade_jpy_arg(val: str) -> bool | None:
    """Parse --trade-jpy VALUE → strict true/false; empty means None (let run.env/defaults win)."""
    if val is None:
        return None
    s = str(val).strip().lower()
    if s == "":
        return None
    if s in ("1", "true", "t", "yes", "y", "on"):
        return True
    if s in ("0", "false", "f", "no", "n", "off"):
        return False
    raise argparse.ArgumentTypeError(
        f"--trade-jpy expects one of: true/false/1/0/yes/no/on/off (case-insensitive); got '{val}'"
    )


_parser = argparse.ArgumentParser(
    description="Base-Currency Strength Strategy — Multi-Group v4"
)
_parser.add_argument(
    "--profile", "-p", "--account", "-a", dest="profile", type=int, default=1
)
_parser.add_argument("--live", action="store_true")
_parser.add_argument("--debug", type=int, choices=[1, 2, 3])
_parser.add_argument("--dry-run", action="store_true")
_parser.add_argument("--lots", type=int, default=None)
_parser.add_argument(
    "--max-entries",
    "-n",
    type=int,
    default=1,
    help="Max signals to enter per cycle; 1=top only (default), 2+=basket",
)
_parser.add_argument(
    "--trade-jpy",
    dest="trade_jpy",
    type=_parse_trade_jpy_arg,
    nargs="?",
    const=True,
    default=None,
    metavar="true|false",
    help="Enable/disable JPY group execution.  Priority: CLI > run.env TRADE_JPY > true (default).  "
    "Example: --trade-jpy false disables both MAINTAIN and STRATEGY for the JPY group.",
)
_parser.add_argument(
    "--no-trade-jpy",
    dest="trade_jpy_force_disable",
    action="store_true",
    default=False,
    help="[Shorthand, prefer --trade-jpy false] Force-disable JPY group (overrides run.env TRADE_JPY=true).",
)
_parser.add_argument(
    "--trade-jpy-only",
    dest="trade_jpy_only",
    action="store_true",
    default=False,
    help="Only run the JPY group this cycle — all other groups (USD, CHF, ...) are SKIPPED.",
)
_parser.add_argument(
    "--no-trade-chf",
    dest="trade_chf_force_disable",
    action="store_true",
    default=False,
    help="Force-disable CHF group this cycle.",
)
_parser.add_argument(
    "--trade-chf-only",
    dest="trade_chf_only",
    action="store_true",
    default=False,
    help="Only run the CHF group this cycle — all other groups (JPY, USD, ...) are SKIPPED.",
)
_parser.add_argument(
    "--use-macd",
    dest="use_macd",
    type=_parse_macd_arg,
    nargs="?",
    const=True,
    default=None,
    metavar="true|false",
    help="Explicit MACD filter value: --use-macd true  or  --use-macd false  (highest priority; plain --use-macd defaults to true).",
)
_parser.add_argument(
    "--no-use-macd",
    "--no-macd",
    dest="use_macd_force_disable",
    action="store_true",
    default=False,
    help="[Deprecated, prefer --use-macd false] Explicitly disable MACD filter (overrides run.env USE_MACD=true).",
)

_args, _ = _parser.parse_known_args()

if _args.max_entries < 1:
    print(f"[CONFIG] ERROR: --max-entries must be >= 1, got {_args.max_entries}")
    sys.exit(2)

if _args.live:
    os.environ["OANDA_ENV"] = "live"

_oanda_profile = _oanda_config.get_oanda_profile("live" if _args.live else "practice")
_profile_name = f"profile{_args.profile}"
_account_suffix = "_LIVE" if _oanda_profile["env"] == "live" else ""
_account_key = f"OANDA_ACCOUNT_ID_{_args.profile}{_account_suffix}"
_account_id = getattr(_oanda_config, _account_key, "")
if not _account_id:
    print(f"[PROFILE] ERROR: {_profile_name} has no account configured in config_oanda")
    sys.exit(1)

_oanda_client = _oanda_profile["oanda_client"]
if _oanda_client is None:
    print("[PROFILE] ERROR: OANDA client construction failed — token may be missing")
    sys.exit(1)

_dry_run_val = bool(_args.dry_run)
print(f"[CONFIG] dry_run = {_dry_run_val}")
try:
    _market_open_val = _oanda_is_market_open("EUR_USD")
    _market_closed_val = not _market_open_val
except Exception as _mc_exc:
    print(
        f"[CONFIG] WARNING: failed to determine market status via is_market_open(): {_mc_exc} — defaulting market_closed=False"
    )
    _market_closed_val = False
print(f"[CONFIG] market_closed = {_market_closed_val}")

_trading_core = TradingCore(
    oanda_client=_oanda_client,
    oanda_account_id=_account_id,
    dry_run=_dry_run_val,
    market_closed=_market_closed_val,
)

# --- NAV & Risk Management ---
_account_summary = _trading_core.get_account_summary()
_account_nav = float(_account_summary.get("NAV", 0.0))
print(f"[RISK] Account NAV: {_account_nav}")

# --- Shadow Telemetry for Risk-Based Position Sizing ---
from utils.risk_control_v1_2 import calculate_position_size_from_risk

# TODO: These values should be configurable
RISK_PER_TRADE_PERCENTAGE = 1.0  # 1% of NAV
PIP_VALUE_IN_ACCOUNT_CURRENCY = 10.0  # Example for USD-based account

# Example usage within the trading loop (replace with actual SL)
# This is a placeholder for where you'd calculate SL
stop_loss_pips_example = 50.0 

calculated_units = calculate_position_size_from_risk(
    _account_nav,
    RISK_PER_TRADE_PERCENTAGE,
    stop_loss_pips_example,
    PIP_VALUE_IN_ACCOUNT_CURRENCY
)

print(f"[SHADOW_RISK] Calculated Units: {calculated_units}")
print(f"[SHADOW_RISK] Fixed Lots: {_config_bot.DEMO_LOT_SIZE}")
# --- END Shadow Telemetry ---



def _get_bot_trades_for_instrument(instrument: str) -> List[Dict[str, Any]]:
    """
    Return only the BOT-OWNED open trades for an instrument.
    SAFETY: Manual trades on the same instrument are NEVER included.
    """
    # READ-ONLY discovery path → served from the cycle snapshot.  This does
    # NOT authorize any mutation; see the ownership gates below.
    try:
        return _bot_trades_snapshot_for_instrument(instrument)
    except Exception as exc:
        print(f"  [BOT-FILTER] Cannot fetch open trades for {instrument}: {exc}")
        return []


def _parse_oanda_openTime(ot) -> datetime | None:
    """
    Parse OANDA RFC3339-like openTime strings ("2026-09-21T21:18:05.464991501Z").
    Accepts str OR a v20 Trade object; returns timezone-aware UTC datetime or None.
    """
    if ot is None:
        return None
    s = ot if isinstance(ot, str) else getattr(ot, "openTime", None)
    if not isinstance(s, str) or not s:
        return None
    try:
        head = s.replace("Z", "+00:00")
        return datetime.fromisoformat(head)
    except Exception:
        try:
            m = re.match(
                r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$",
                s,
            )
            if m:
                base = m.group(1)
                frac = (m.group(2) or "")[:6].ljust(6, "0")
                tz = m.group(3).replace("Z", "+00:00")
                return datetime.fromisoformat(f"{base}.{frac}{tz}")
        except Exception:
            return None
    return None


def _find_open_trade_by_id(trade_id: str) -> Dict[str, Any] | None:
    """Return the raw open-trade dict for a given trade_id, or None.

    AUTHORIZATION PATH — deliberately NEVER cached.  Every _gated_* helper
    calls this immediately before a broker mutation so that the ownership
    decision is made against live broker state, not an earlier snapshot.
    """
    try:
        _raw = _raw_open_trades(
            _trading_core.get_all_open_trades, "authorization:get_all_open_trades"
        )
        for t in _raw:
            t_id = str(t.get("id", "") or t.get("tradeID", ""))
            if t_id == str(trade_id):
                return t
    except Exception:
        pass
    return None


# =====================================================================
# CYCLE-SCOPED SNAPSHOT CACHE
# ---------------------------------------------------------------------
# Cheap, low-risk API reductions.  These caches serve READ-ONLY paths:
#
#   • _all_open_trades_cached()       → exposure / discovery scans
#   • _bot_trades_for_instrument_cached() → per-instrument discovery
#
# EXPLICITLY NOT INCLUDED: the ownership gates.  `_find_open_trade_by_id()`
# and every `_gated_*` helper ALWAYS hit the broker live, because they are
# the AUTHORIZATION source immediately before a mutation.  A cached
# ownership verdict could authorize a close on a trade that was already
# closed / re-opened as a manual position between fetches.
#
# FAIL-CLOSED: a fetch error is NEVER cached as "no trades".  Callers receive
# [] for that one call, and the next call retries the broker.
#
# NOTE ON STALENESS: `market_closed` is checked at RUNNER STARTUP only (see
# the module-level block) and never re-evaluated mid-cycle, so "post-close"
# here means post-startup.  It exists purely so a single dry-run / diagnostic
# invocation does not serve stale reads for the life of the process; the
# scheduled runner exits after each cycle, so the cache lifetime IS the cycle.
# =====================================================================

_MARKET_CLOSED_AT_STARTUP: bool = bool(_market_closed_val)
_ALL_OPEN_TRADES_CACHE: List[Dict[str, Any]] | None = None
# Stage C 影子日志：本周期最近一次 broker 开放交易快照（只读引用，供影子记录持仓/止损
# 用；不新增任何 broker 调用，也不参与任何交易判定）。每周期由 _cycle_cache_reset()
# 置回 None —— None 表示「本周期尚未取到快照」，避免把上一周期持仓带入本周日志。
_LAST_OPEN_TRADES_SNAPSHOT: List[Dict[str, Any]] | None = None
_BOT_TRADES_BY_INSTRUMENT_CACHE: Dict[str, List[Dict[str, Any]]] = {}
# (instrument, granularity, count) -> pickled converted candle list
_CYCLE_CANDLES: Dict[Tuple[str, str, int], bytes] = {}
# symbol -> (tick_size, min_stop_distance); cleared per cycle
_INSTRUMENT_SPEC_CACHE: Dict[str, Tuple[float, float]] = {}


class _ApiCallCounter:
    """Counts broker/data fetches so the end-of-cycle summary is auditable."""

    __slots__ = ("open_trades", "candles", "candles_exhausted", "mc", "api_calls")

    def __init__(self) -> None:
        self.open_trades = 0
        self.candles = 0
        self.candles_exhausted = 0
        self.mc = 0
        self.api_calls = 0


_API = _ApiCallCounter()

# ---- Stage C 影子日志：周期上下文（log-only；不影响任何交易行为）------------
# 只用于把一次入场决策 / 拦截 / 周期汇总串成可复盘的影子基线；不参与任何交易判定。
_SHADOW_CYCLE_ID: str = ""
_SHADOW_SEQ: int = 0
# 本进程唯一实例标识（用于 cycle_id 去重；多账号/多实例并发不互相覆盖）。
_SHADOW_RUN_UUID: str = uuid.uuid4().hex[:8]


def _shadow_cycle_new() -> str:
    """生成本周期影子 cycle_id 并重置信号序号（log-only）。

    形如 ``YYYYMMDD_HHMMSS_{account}_{run_uuid}`` —— 含账号与实例标识，
    避免多账号/多实例并发时 cycle_id 互相覆盖。
    """
    global _SHADOW_CYCLE_ID, _SHADOW_SEQ
    _SHADOW_SEQ = 0
    try:
        _stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        _acct = _account_id or "noacct"
        _SHADOW_CYCLE_ID = f"{_stamp}_{_acct}_{_SHADOW_RUN_UUID}"
    except Exception:
        _SHADOW_CYCLE_ID = f"cyc-unknown_{_SHADOW_RUN_UUID}"
    return _SHADOW_CYCLE_ID


def _shadow_record_decision(
    pair, action, entry, stop_loss, take_profit, **kwargs
) -> None:
    """记录一次放行到下单前的完整入场决策链（log-only，永不抛异常）。"""
    if _shadow_entry is not None:
        try:
            _shadow_entry.record_entry_decision(
                cycle_id=_SHADOW_CYCLE_ID,
                seq=_SHADOW_SEQ,
                pair=pair,
                action=action,
                entry=entry,
                stop_loss=stop_loss,
                take_profit=take_profit,
                account_id=_account_id,
                **kwargs,
            )
        except Exception:
            pass


def _shadow_record_block(
    pair, action, reason, *, is_override: bool = False, extra=None
) -> None:
    """记录一次入场被拦截 / 执行前校验未通过（log-only，永不抛异常）。"""
    if _shadow_entry is None:
        return
    try:
        _shadow_entry.record_entry_blocked(
            cycle_id=_SHADOW_CYCLE_ID,
            seq=_SHADOW_SEQ,
            pair=pair,
            action=action,
            block_reason=reason,
            is_override=is_override,
            account_id=_account_id,
            extra=extra,
        )
    except Exception:
        pass


def _cycle_cache_reset() -> None:
    """Invalidate every cycle-scoped cache.  Called at cycle start."""
    global _ALL_OPEN_TRADES_CACHE, _LAST_OPEN_TRADES_SNAPSHOT
    global _MARKET_CLOSED_AT_STARTUP, _API, _MC_CACHE, _PROB_INDEX, _MC_HISTORY_CACHE
    _ALL_OPEN_TRADES_CACHE = None
    # Stage C 影子日志：清空上一周期快照，避免把旧持仓带入本周期日志。
    _LAST_OPEN_TRADES_SNAPSHOT = None
    _BOT_TRADES_BY_INSTRUMENT_CACHE.clear()
    _CYCLE_CANDLES.clear()
    _INSTRUMENT_SPEC_CACHE.clear()
    if _risk_adapter is not None:
        _risk_adapter._spec_cache.clear()
    _MC_CACHE.clear()
    _MC_HISTORY_CACHE.clear()
    _PROB_INDEX.clear()
    _MARKET_CLOSED_AT_STARTUP = bool(_market_closed_val)
    _API = _ApiCallCounter()


def _raw_open_trades(fetch_fn, what: str) -> List[Dict[str, Any]]:
    """Fetch open trades, count the call, and PROPAGATE errors.

    Callers must not swallow the exception into an empty list when the
    empty list has trading consequences (e.g. "no exposure" would drop the
    net-exposure guard).  Fail-closed behavior is therefore preserved at
    the call sites, which keep their original try/except semantics.
    """
    _API.open_trades += 1
    return fetch_fn()


def _all_open_trades_snapshot() -> List[Dict[str, Any]]:
    """ONE broker call per cycle.  Raises on fetch failure (fail-closed)."""
    global _ALL_OPEN_TRADES_CACHE, _LAST_OPEN_TRADES_SNAPSHOT
    if _MARKET_CLOSED_AT_STARTUP:
        if _ALL_OPEN_TRADES_CACHE is None:
            _ALL_OPEN_TRADES_CACHE = list(
                _raw_open_trades(
                    _trading_core.get_all_open_trades, "get_all_open_trades"
                )
            )
        _LAST_OPEN_TRADES_SNAPSHOT = _ALL_OPEN_TRADES_CACHE
        return _ALL_OPEN_TRADES_CACHE
    _snap = list(
        _raw_open_trades(_trading_core.get_all_open_trades, "get_all_open_trades")
    )
    _LAST_OPEN_TRADES_SNAPSHOT = _snap
    return _snap


def _bot_trades_snapshot_for_instrument(instrument: str) -> List[Dict[str, Any]]:
    """Bot-owned open trades for one instrument, from the cycle snapshot."""
    if _MARKET_CLOSED_AT_STARTUP:
        cached = _BOT_TRADES_BY_INSTRUMENT_CACHE.get(instrument)
        if cached is not None:
            return cached
        filtered = [
            t
            for t in _all_open_trades_snapshot()
            if t.get("instrument") == instrument and is_bot_owned_trade(t)
        ]
        _BOT_TRADES_BY_INSTRUMENT_CACHE[instrument] = filtered
        return filtered
    return [
        t
        for t in _all_open_trades_snapshot()
        if t.get("instrument") == instrument and is_bot_owned_trade(t)
    ]


# =====================================================================
# HARD-INVARIANT OWNERSHIP GATES
# ---------------------------------------------------------------------
# Every caller that intends to MUTATE broker state (close / modify SL)
# MUST route through one of these gates BEFORE touching TradingCore.
#
# Instrument is ONLY for DISCOVERY; the AUTHORIZATION identity is
# always `is_bot_owned_trade` + concrete `trade_id`.
#
# If any gate detects a non-bot-owned trade_id, it:
#   1. prints a loud warning,
#   2. returns False / skips the mutation (fail-CLOSED),
#   3. NEVER proceeds to the underlying broker API call.
#
# Each gate performs a FRESH broker read via _find_open_trade_by_id()
# immediately before mutating.  That call is deliberately NOT routed
# through the cycle cache — see CYCLE-SCOPED SNAPSHOT CACHE above.
# =====================================================================


def _gated_close_trade_by_id(
    trade_id: str,
    *,
    client_request_id: str,
    gate_name: str = "GATE",
) -> tuple[bool, dict[str, Any]]:
    """
    Ownership-gated close. REFUSES to close any trade not bot-owned.

    Returns: (success: bool, info: dict)
        info may include realizedPL / instrument / units etc. on success.
    """
    trade = _find_open_trade_by_id(trade_id)
    if trade is None:
        print(
            f"  [{gate_name}] SKIP close T{trade_id}: "
            f"trade not in OpenTrades (already closed?)"
        )
        return False, {"skipped": "not in open trades"}
    if not is_bot_owned_trade(trade):
        tag = trade.get("clientExtensions", {}).get("tag", "<no-tag>")
        inst = trade.get("instrument", "?")
        print(
            f"  ⚠️  [{gate_name}] OWNERSHIP MISMATCH → REFUSE close T{trade_id} "
            f"{inst}. tag={tag!r}. This trade is NOT bot-owned — hard invariant."
        )
        return False, {"refused": "not bot-owned"}
    ok, info = _trading_core.close_trade_by_id(
        str(trade_id), client_request_id=client_request_id
    )
    if ok and isinstance(info, dict):
        pl = info.get("realizedPL")
        parts = [f"T{trade_id}"]
        if pl not in (None, ""):
            parts.append(f"realizedPL={pl}")
        if "units" in info:
            parts.append(f"units={info['units']}")
        if "price" in info:
            parts.append(f"closePx={info['price']}")
        print(f"  [{gate_name}] CLOSE OK: " + " | ".join(parts))
    elif not ok:
        err = info.get("error") if isinstance(info, dict) else ""
        print(f"  [{gate_name}] CLOSE FAIL: T{trade_id} err={err}")
    return bool(ok), (info if isinstance(info, dict) else {})


def _gated_update_sl_by_id(
    trade_id: str,
    new_sl: float,
    *,
    client_request_id: str,
    gate_name: str = "GATE",
) -> bool:
    """Ownership-gated SL update. REFUSES to modify SL on non-bot trades."""
    trade = _find_open_trade_by_id(trade_id)
    if trade is None:
        print(
            f"  [{gate_name}] SKIP SL-update T{trade_id}: "
            f"trade not in OpenTrades (already closed?)"
        )
        return False
    if not is_bot_owned_trade(trade):
        tag = trade.get("clientExtensions", {}).get("tag", "<no-tag>")
        inst = trade.get("instrument", "?")
        print(
            f"  ⚠️  [{gate_name}] OWNERSHIP MISMATCH → REFUSE SL-update T{trade_id} "
            f"{inst} SL→{new_sl}. tag={tag!r}. Hard invariant."
        )
        return False
    return _trading_core.update_trade_sl_only(
        str(trade_id), float(new_sl), client_request_id=client_request_id
    )


def _gated_attach_sltp_by_id(
    trade_id: str,
    instrument: str,
    stop_loss: float,
    take_profit: float,
    *,
    client_request_id: str | None = None,
    gate_name: str = "GATE",
    dry_run: bool = False,
) -> bool:
    """Ownership-gated SL/TP attach. REFUSES non-bot trades."""
    trade = _find_open_trade_by_id(trade_id)
    if trade is None:
        print(
            f"  [{gate_name}] SKIP attach-SLTP T{trade_id}: "
            f"trade not in OpenTrades (already closed?)"
        )
        return False
    if not is_bot_owned_trade(trade):
        tag = trade.get("clientExtensions", {}).get("tag", "<no-tag>")
        inst = trade.get("instrument", "?")
        print(
            f"  ⚠️  [{gate_name}] OWNERSHIP MISMATCH → REFUSE attach-SLTP "
            f"T{trade_id} {inst}. tag={tag!r}. Hard invariant."
        )
        return False
    return _trading_core.attach_sl_tp_to_trade_id(
        trade_id=str(trade_id),
        instrument=instrument,
        stop_loss=float(stop_loss),
        take_profit=float(take_profit),
        dry_run=dry_run,
        client_request_id=client_request_id,
    )


# ---------------------------------------------------------------------
# Convenience: close ALL bot-owned trades on one instrument via gated calls
# ---------------------------------------------------------------------
def _close_bot_trades_for_instrument(
    instrument: str,
    req_id_prefix: str = "CLOSE_BOT",
) -> tuple[bool, dict]:
    """
    SAFETY-FIRST close. Closes ONLY bot-owned trades on `instrument`,
    one by one via the ownership-gated wrapper. Manual positions on the
    same instrument are NEVER enumerated, NEVER authorized, NEVER touched.

    Replaces the former `close_pair_position()` which did a DANGEROUS
    position-level (instrument-level) flat-close.

    Returns: (ok, detail_dict)
    """
    try:
        bot_trades = _get_bot_trades_for_instrument(instrument)
    except Exception as exc:
        print(f"  [BOT-CLOSE] Cannot enumerate bot trades for {instrument}: {exc}")
        return False, {"status": "error", "error": str(exc)}
    if not bot_trades:
        return True, {"status": "already_flat", "closed_count": 0}

    closed = 0
    failed = 0
    last_err = ""
    for t in bot_trades:
        trade_id = str(t.get("id", "") or t.get("tradeID", ""))
        if not trade_id:
            failed += 1
            last_err = "missing_trade_id"
            continue
        try:
            ok, _c_info = _gated_close_trade_by_id(
                trade_id,
                client_request_id=f"{req_id_prefix}_{instrument}_T{trade_id}",
                gate_name="CLOSE-BY-INSTR",
            )
            if ok:
                closed += 1
                _pl = _c_info.get("realizedPL") if isinstance(_c_info, dict) else None
                _pl_str = f" pl={_pl}" if _pl is not None else ""
                print(f"  [BOT-CLOSE] ✅ T{trade_id} {instrument} closed OK{_pl_str}")
            else:
                failed += 1
                last_err = f"gated_close refused or failed for T{trade_id}"
        except Exception as exc:
            failed += 1
            last_err = f"T{trade_id}: {exc}"
            print(f"  [BOT-CLOSE] ❌ T{trade_id} {instrument} exception: {exc}")

    detail = {
        "status": "closed" if failed == 0 else "partial",
        "closed_count": closed,
        "failed_count": failed,
        "last_error": last_err,
    }
    ok = (failed == 0) and (closed > 0)
    return ok, detail


class _TradingCoreRiskAdapter:
    """
    Adapter that wraps TradingCore to match the Broker interface contract
    required by RiskManagementRunner (risk_engine_v22.py).
    Converts raw TradingCore return values → risk engine enum types.

    HARD-INVARIANT: Every MUTATING call (close / update SL) is routed through
    the ownership gate BEFORE touching TradingCore. The risk engine hands us
    a `trade_id` but we re-verify `is_bot_owned_trade` on the live OpenTrades
    snapshot — the risk engine's memory is NOT the authorization source.
    """

    def __init__(self, tc: TradingCore):
        self._tc = tc
        self._spec_cache: Dict[str, Tuple[float, float]] = {}

    def query_trade_state(self, trade_id: str) -> Tuple[TradeState, float]:
        state_raw, units = self._tc.query_trade_raw(trade_id)
        if state_raw == "EXISTS":
            return TradeState.EXISTS, float(units)
        if state_raw == "CLOSED":
            return TradeState.CLOSED, 0.0
        return TradeState.UNKNOWN, float(units)

    def send_close_order(self, trade_id: str, client_request_id: str) -> bool:
        ok, _ = _gated_close_trade_by_id(
            str(trade_id),
            client_request_id=client_request_id,
            gate_name="RISK-ENGINE",
        )
        return bool(ok)

    def update_trade_sl(
        self, trade_id: str, new_sl: float, client_request_id: str
    ) -> bool:
        return _gated_update_sl_by_id(
            str(trade_id),
            float(new_sl),
            client_request_id=client_request_id,
            gate_name="RISK-ENGINE",
        )

    def get_instrument_spec(self, symbol: str) -> Tuple[float, float]:
        """Spec cache is scoped to the CYCLE (not the process).

        Writing through the module-level `_INSTRUMENT_SPEC_CACHE` and
        clearing it in _cycle_cache_reset() keeps the existing
        "cache successful lookups" benefit while preventing a scheduling
        artifact from CLOSING the position: a spec cached before a
        long outage would otherwise resurface with a stale
        min_stop_distance, and apply_stop_loss() silently skips the update
        when stop_dist < min_stop_distance.
        """
        if symbol in _INSTRUMENT_SPEC_CACHE:
            return _INSTRUMENT_SPEC_CACHE[symbol]
        raw = self._tc.get_instrument_spec_raw(symbol)
        result = (float(raw["tick_size"]), float(raw["min_stop_distance"]))
        _INSTRUMENT_SPEC_CACHE[symbol] = result
        self._spec_cache[symbol] = result
        return result

    def send_close_trade_order(self, trade_id, req_id):
        return self.send_close_order(trade_id, req_id)


_risk_adapter = _TradingCoreRiskAdapter(_trading_core)
_risk_state_path = str(PROJECT_ROOT / "risk_state.json")
_risk_runner = RiskManagementRunner(
    broker_adapter=_risk_adapter, state_path=_risk_state_path
)


def _convert_oanda_candles(candles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Convert OANDA native candle format (mid.c / mid.h / mid.l / mid.o)
    to the flat format required by risk_engine_v22 (close/high/low + complete + time).
    """
    out: List[Dict[str, Any]] = []
    for c in candles:
        mid = c.get("mid", {})
        entry = {
            "complete": bool(c.get("complete", False)),
            "time": str(c.get("time", "")),
            "close": float(mid.get("c", 0.0)),
            "high": float(mid.get("h", 0.0)),
            "low": float(mid.get("l", 0.0)),
            "open": float(mid.get("o", 0.0)),
        }
        out.append(entry)
    return out


def _fetch_candles_converted(
    instrument: str, granularity: str, count: int
) -> List[Dict[str, Any]]:
    """Fetch candles and convert ONCE, memoized per cycle.

    Cache key includes instrument + granularity + count, so a request for
    (EUR_USD, H1, 21) never collides with (EUR_USD, H1, 40).  The converted
    list is proto-encoded on return so callers physically cannot mutate the
    cached copy (risk-engine / strategy code truncates and rewrites lists).
    """
    _key = (instrument, granularity, int(count))
    cached = _CYCLE_CANDLES.get(_key)
    if cached is not None:
        return pickle.loads(cached)
    _API.candles += 1
    raw = _get_oanda_candles_raw(instrument, granularity, count=count)
    _API.candles_exhausted += _pop_candle_exhausted()
    converted = _convert_oanda_candles(raw)
    encoded = pickle.dumps(converted, protocol=pickle.HIGHEST_PROTOCOL)
    _CYCLE_CANDLES[_key] = encoded

    # Return an independent copy because callers may mutate the result.
    return pickle.loads(encoded)


def _fetch_h1_candles_risk(instrument: str, count: int = 40) -> List[Dict[str, Any]]:
    """Fetch H1 candles and convert to risk-engine flat format (cached/cycle)."""
    return _fetch_candles_converted(instrument, "H1", count)


def _fetch_daily_candles_risk(
    instrument: str, count: int = 120
) -> List[Dict[str, Any]]:
    """Fetch Daily candles and convert to risk-engine flat format (cached/cycle)."""
    return _fetch_candles_converted(instrument, "D", count)


if _profile_name not in _config_bot.PROFILE_CFG:
    print(
        f"[PROFILE] WARN: {_profile_name} is not defined in config_bot — "
        f"falling back to 'profile2' template via load_profile()"
    )

_PROFILE_CFG = _config_bot.load_profile(_profile_name)
_PROFILE_CFG["OANDA_ACCOUNT_ID"] = _account_id
for _key, _value in _PROFILE_CFG.items():
    setattr(_config, _key, _value)

# ========== Load run.env (silently skip if missing) ==========
_ENV_LOADED_KEYS: Dict[str, str] = {}
_run_env_path = PROJECT_ROOT / "run.env"
if _run_env_path.exists():
    # RUNENV_OVERRIDE_SHELL=1 (must be exported in shell; read BEFORE
    # load_dotenv): run.env overrides shell vars.  Default "0" = shell wins
    # (identical to historical behaviour).
    _runenv_override_shell = _parse_bool_env(
        os.environ.get("RUNENV_OVERRIDE_SHELL", "0")
    )
    print(
        f"[CONFIG] run.env precedence: "
        f"{'runenv-wins' if _runenv_override_shell else 'shell-wins'}"
    )
    load_dotenv(_run_env_path, override=_runenv_override_shell)
    # --- v3 run.env PARAMETER WHITELIST ---
    # Priority rule (per user spec): run.env value wins; if missing fall back
    # to getattr(_config_bot, key); if that's also missing, use a hardcoded
    # fallback.  Important parameters with an EXISTING CLI flag intentionally
    # do NOT change behaviour (CLI still wins via its own argparse logic).
    _candidates = {
        "USE_MACD",
        "LIVE_LOT_SIZE",
        "DEMO_LOT_SIZE",
        "CROSS_MAX_NET_PER_CCY",  # Per-ccy net exposure cap
        "WEAK_EXIT_ENABLED",  # weak-exit 软开关（无条件生效）
        "ROUTER_SHADOW",  # Step 3a: 只读 Router 影子的 run.env 软开关（默认 off）
        "MIN_POSITION_HOLD_MIN",  # MC-TOPUP 最小持仓时长（分钟，未满不加仓）
        "MC_TOPUP_COOLDOWN_MIN",  # MC-TOPUP 补仓冷却（分钟，距上次补仓未满不加仓）
        "MC_TOPUP_SPLIT_RATIOS",  # MC-TOPUP 网格分割比例（逗号分隔，相对 _EFFECTIVE_LOTS）
    }
    _candidates |= {
        "TRADE_JPY",
        "TRADE_CHF",
        "TRADE_JPY_ONLY",
        "ALIGNMENT_REQUIRE_MAJORITY",  # majority↔strict 对齐模式（策略侧 getattr 默认 True）
        "ALIGNMENT_THRESHOLD_MIN",     # majority 模式所需最少对齐周期数（默认 2）
        "GUARDIAN_REPAIR_DRIFT",
        "STRICT_ARGS",
        "OVERRIDE_MAX_OPEN",
        "JPY_REQUIRE_GLOBAL_EXTREME",
        "JPY_REQUIRE_EXTREME_RANK",
        "JPY_GATE_EXCLUDE_CURRENCIES",
        "JPY_SKIP_PAIRS",
        "JPY_ONLY_USE_WEIGHTED_GATE",
        "JPY_WEIGHTED_PASS_THRESHOLD",
        "JPY_WEIGHTED_STRONG_MIN_COUNT",
        "JPY_WEIGHTED_CCY_MIN_ABS_SCORE",
        "JPY_WEIGHTED_WEIGHT_EUR",
        "JPY_WEIGHTED_WEIGHT_USD",
        "JPY_WEIGHTED_WEIGHT_GBP",
        "JPY_WEIGHTED_WEIGHT_AUD",
        "JPY_WEIGHTED_WEIGHT_JPY",
        "JPY_WEIGHTED_WEIGHT_CHF",
        "JPY_WEIGHT_ALPHA",
        "JPY_WEIGHT_DELTA_CAP",
        "JPY_WEIGHT_SHADOW_ONLY",
    }
    _candidates |= {
        "EARLY_EXIT_MIN_HOLD_MINUTES",
        "EARLY_EXIT_OVERRIDE_MIN_HOLD_MINUTES",
        "EARLY_EXIT_OVERRIDE_DISABLE_RUNNER_CLOSE",
        "EARLY_EXIT_REQUIRE_MA_ALIGNED_NORMAL",
        "EARLY_EXIT_REQUIRE_MA_ALIGNED_OVERRIDE",
        "EARLY_EXIT_REQUIRE_MACD_AGREE_TF_COUNT",
        "EARLY_EXIT_STRENGTH_REVERSAL_MIN_ABS",
        "EARLY_EXIT_STRENGTH_REVERSAL_MIN_RANK_DROP",
        "EARLY_EXIT_ALLOW_AT_LOSS",
        "EARLY_EXIT_TF_LIST_MA",
        "EARLY_EXIT_TF_LIST_MACD",
        "EARLY_EXIT_REQUIRE_H4_CONFIRM",
    }
    _candidates |= {
        # 周线突破/动量分支（2026-12-17）——默认全关；仅击穿 13 周区间时生效。
        "W_BREAKOUT_ENABLED",        # 突破分支总开关（默认 False）
        "W_BREAKOUT_SL_ATR_MULT",    # SL = N × 周期ATR（"period" 源）
        "W_BREAKOUT_SL_SOURCE",      # SL 源："period"(默认) / "weekly"
        "W_BREAKOUT_TP_MODE",        # TP 模式："weekly_extension"(默认) / "atr_multiple"
        "W_BREAKOUT_TP_RANGE_MULT",  # 周区间延伸倍数（weekly_extension）
        "W_BREAKOUT_TP_MIN_R",       # weekly_extension 的 min-R 下限
        "W_BREAKOUT_TP_ATR_R",       # atr_multiple 的 R 倍数
    }
    _candidates |= {
        # 入场 MA 方向放宽（2026-12-17）——默认全关；见 config.py 注释。
        "ENTRY_RELAX_MA_DIRECTION",      # 总开关（默认 False）
        "ENTRY_RELAX_MA_REQUIRE_ALIGNED",  # 下调后的 MA 多周期投票门槛
        "ENTRY_RELAX_MIN_STRENGTH",      # 按强度方向入场所需的最小 |strength|
        "ENTRY_RELAX_MA_OVERRIDE_CONFLICT",       # MA 明确反向时按强度覆盖（默认 False）
        "ENTRY_RELAX_MA_CONFLICT_MIN_STRENGTH",   # 覆盖反向 MA 所需的最小 |strength|
    }
    _candidates |= {
        # 统一 28 对 universe（2026-12-17）——默认关；见 utils/unified_universe.py。
        "UNIFIED_28_ENABLED",            # 总开关（默认 False）
    }
    _candidates |= {
        # 震荡趋势（实时 ER）识别与处置（2026-12-17）——默认关；见 config.py 注释。
        "CHOPPY_TREND_ENABLED",           # 总开关（默认 False）
        "CHOPPY_TREND_LOOKBACK_BARS",     # 算 ER 的日线回看根数（默认 20）
        "CHOPPY_TREND_ER_MAX",            # ER < 该值 = 路径低效（默认 0.35）
        "CHOPPY_TREND_D_MIN",             # |net|/ATR ≥ 该值 = 确有位移（默认 1.0）
        "CHOPPY_TREND_STRENGTH_HURDLE",   # 强度门槛（默认 0.50，严于 CONSOLIDATION）
        "CHOPPY_TREND_SL_WIDEN_FACTOR",   # SL 放宽系数（默认 1.4）
        "CHOPPY_TREND_DISABLE_OVERRIDE",  # 是否丢弃 override 信号（默认 True）
    }
    # Also recognise MACD_TF_PARAMS env overrides: MACD_<TF>_<KEY>
    _macd_tf_keys = ("H4", "H1", "M30", "M15", "M5")
    _macd_param_keys = ("FAST", "SLOW", "SIGNAL")
    for _tf in _macd_tf_keys:
        for _k in _macd_param_keys:
            _candidates.add(f"MACD_{_tf}_{_k}")
    for _k in sorted(_candidates):
        _v = os.environ.get(_k)
        if _v is not None and str(_v).strip() != "":
            _ENV_LOADED_KEYS[_k] = str(_v).strip()
            if not _k.startswith("MACD_"):
                print(f"[CONFIG] loaded from run.env: {_k}={_ENV_LOADED_KEYS[_k]}")
    _newly_active = []
    for k in sorted(_ENV_LOADED_KEYS):
        if k.startswith("EARLY_EXIT_"):
            _newly_active.append(k)
            continue
        if k in {"TRADE_JPY", "TRADE_CHF"}:
            _raw = _ENV_LOADED_KEYS[k].strip().lower()
            _is_true = _raw in ("true", "1", "yes", "on", "y", "t")
            if not _is_true:
                _newly_active.append(k)
        elif k == "TRADE_JPY_ONLY":
            # Note: "active" state is the OPPOSITE of TRADE_JPY/TRADE_CHF here —
            # TRADE_JPY_ONLY=true is the meaningful value (JPY-only mode ON).
            _raw = _ENV_LOADED_KEYS[k].strip().lower()
            if _raw in ("true", "1", "yes", "on", "y", "t"):
                _newly_active.append(k)
        elif k in {"GUARDIAN_REPAIR_DRIFT", "STRICT_ARGS"}:
            _newly_active.append(k)
    if _newly_active:
        print(
            "[CONFIG] WARNING: run.env keys previously IGNORED, now ACTIVE: "
            + ", ".join(_newly_active)
        )
else:
    print(
        f"[CONFIG] run.env not found at {_run_env_path} — skipping (using defaults/CLI)"
    )


def _env_or_config(key: str, fallback, *, cfg_module=None, value_type=None):
    """Resolve a parameter respecting the run.env-first priority rule.

    Lookup order:
      1. run.env (via os.environ.get / _ENV_LOADED_KEYS)
      2. getattr on cfg_module (default: _config_bot from enclosing scope)
      3. hardcoded fallback

    value_type: if supplied, the run.env string value is coerced via
      value_type(raw) with graceful fallback on failure (falls through to
      layers 2 / 3 instead of raising).
    """
    mod = cfg_module if cfg_module is not None else _config_bot
    # Layer 1: run.env
    raw = _ENV_LOADED_KEYS.get(key)
    if raw is None:
        # fallback: direct os.environ (in case caller exported externally)
        raw = os.environ.get(key)
    if raw is not None and str(raw).strip() != "":
        if value_type is None:
            return str(raw).strip()
        try:
            if value_type is bool:
                s = str(raw).strip().lower()
                if s in ("1", "true", "yes", "on", "y", "t"):
                    return True
                if s in ("0", "false", "no", "off", "n", "f"):
                    return False
                raise ValueError(f"not a boolean: {raw}")
            return value_type(raw)
        except (TypeError, ValueError):
            print(
                f"[CONFIG] WARNING: run.env {key}={raw!r} is not a valid "
                f"{value_type.__name__ if value_type else 'string'} — ignoring"
            )
    # Layer 2: config module attribute
    if hasattr(mod, key):
        return getattr(mod, key)
    # Layer 3: caller-supplied fallback
    return fallback


# ========== Resolve MACD_TF_PARAMS: run.env MACD_<TF>_<KEY> > config default (12/26/9 fallback)
#            CLI NOT involved — as requested (per user requirement "不设命令行参数")
_MACD_TF_PARAMS_DEFAULT: Dict[str, Dict[str, int]] = {
    "H4": {"fast": 12, "slow": 26, "signal": 9},
    "H1": {"fast": 12, "slow": 26, "signal": 9},
    "M30": {"fast": 12, "slow": 26, "signal": 9},
    "M15": {"fast": 12, "slow": 26, "signal": 9},
    "M5": {"fast": 12, "slow": 26, "signal": 9},
}
_MACD_TF_PARAMS_EFFECTIVE: Dict[str, Dict[str, int]]
# Start by cloning config-level default if present
_cfg_macd = getattr(_config_bot, "MACD_TF_PARAMS", None)
if isinstance(_cfg_macd, dict):
    _MACD_TF_PARAMS_EFFECTIVE = {
        tf: dict(_MACD_TF_PARAMS_DEFAULT[tf]) for tf in _MACD_TF_PARAMS_DEFAULT
    }
    for _tf, _vals in _cfg_macd.items():
        if _tf in _MACD_TF_PARAMS_EFFECTIVE and isinstance(_vals, dict):
            for _k in ("fast", "slow", "signal"):
                if _k in _vals:
                    try:
                        v = int(_vals[_k])
                        if v > 0:
                            _MACD_TF_PARAMS_EFFECTIVE[_tf][_k] = v
                    except (TypeError, ValueError):
                        pass
else:
    _MACD_TF_PARAMS_EFFECTIVE = {
        tf: dict(v) for tf, v in _MACD_TF_PARAMS_DEFAULT.items()
    }

# Overlay run.env overrides (highest priority: MACD_<TF>_<FAST|SLOW|SIGNAL>)
_MACD_ENV_APPLIED: Dict[str, Dict[str, int]] = {}
for _tf in list(_MACD_TF_PARAMS_EFFECTIVE.keys()):
    for _env_key_name, _param_key in (
        ("FAST", "fast"),
        ("SLOW", "slow"),
        ("SIGNAL", "signal"),
    ):
        _env_var = f"MACD_{_tf}_{_env_key_name}"
        if _env_var in _ENV_LOADED_KEYS:
            try:
                v = int(_ENV_LOADED_KEYS[_env_var])
                if v > 0:
                    _MACD_TF_PARAMS_EFFECTIVE[_tf][_param_key] = v
                    _MACD_ENV_APPLIED.setdefault(_tf, {})[_param_key] = v
                else:
                    print(
                        f"[CONFIG] WARNING: {_env_var}={_ENV_LOADED_KEYS[_env_var]} ignored (must be >= 1)"
                    )
            except (TypeError, ValueError):
                print(
                    f"[CONFIG] WARNING: {_env_var}={_ENV_LOADED_KEYS[_env_var]} ignored (not a positive int)"
                )
if _MACD_ENV_APPLIED:
    parts = []
    for _tf, _vals in _MACD_ENV_APPLIED.items():
        parts.append(_tf + "(" + ",".join(f"{k}={v}" for k, v in _vals.items()) + ")")
    print("[CONFIG] MACD params overridden from run.env: " + " | ".join(parts))
else:
    print("[CONFIG] MACD params: using config defaults (per-TF via MACD_TF_PARAMS)")
# Print final MACD effective
print("[CONFIG] MACD effective params:")
for _tf in ("H4", "H1", "M30", "M15", "M5"):
    p = _MACD_TF_PARAMS_EFFECTIVE.get(_tf, _MACD_TF_PARAMS_DEFAULT[_tf])
    print(
        f"           {_tf}: " f"fast={p['fast']} slow={p['slow']} signal={p['signal']}"
    )
# Publish resolved params to strategy_helpers global override so that even
# callers in custom_strategy_v3.py (and any future module) pick them up
# WITHOUT needing to thread parameters through every function.
# NOTE: set_macd_tf_params lives in utils.strategy_helpers and is imported
# later in the file (after the profile-dependent imports).  We resolve it
# dynamically here so that the MACD-resolution block can remain near the
# top of the file alongside other run.env-driven config.
try:
    import importlib as _importlib

    _sh = _importlib.import_module("utils.strategy_helpers")
    getattr(_sh, "set_macd_tf_params")(_MACD_TF_PARAMS_EFFECTIVE)
    del _importlib, _sh
except Exception as _exc:
    print(f"[CONFIG] WARNING: set_macd_tf_params failed: {_exc}")
# End MACD_TF_PARAMS resolution block ===============


# ========== Resolve EARLY-EXIT (runner-initiated close) parameters ==========
# Priority: run.env > config_bot_v3 defaults.  No CLI (per user rule).
# Philosophy: NEVER exit on noise — ALL gates must fire simultaneously.
def _ee_int(k: str, default: int) -> int:
    if k in _ENV_LOADED_KEYS:
        try:
            return int(_ENV_LOADED_KEYS[k])
        except Exception:
            print(
                f"[CONFIG] WARNING: bad env {k}={_ENV_LOADED_KEYS[k]!r} → use default {default}"
            )
    return getattr(_config_bot, k, default)


def _ee_float(k: str, default: float) -> float:
    if k in _ENV_LOADED_KEYS:
        try:
            return float(_ENV_LOADED_KEYS[k])
        except Exception:
            print(
                f"[CONFIG] WARNING: bad env {k}={_ENV_LOADED_KEYS[k]!r} → use default {default}"
            )
    return getattr(_config_bot, k, default)


def _ee_bool(k: str, default: bool) -> bool:
    if k in _ENV_LOADED_KEYS:
        return _parse_bool_env(_ENV_LOADED_KEYS[k])
    return bool(getattr(_config_bot, k, default))


def _ee_list(k: str, default: list) -> list:
    if k in _ENV_LOADED_KEYS:
        raw = _ENV_LOADED_KEYS[k]
        try:
            parts = [
                p.strip().upper() for p in raw.replace(";", ",").split(",") if p.strip()
            ]
            if parts:
                return parts
        except Exception:
            print(f"[CONFIG] WARNING: bad env {k}={raw!r} → use default {default}")
    return list(getattr(_config_bot, k, default))


_EARLY_EXIT_CFG = {
    "MIN_HOLD_MIN": _ee_int("EARLY_EXIT_MIN_HOLD_MINUTES", 180),
    "OVERRIDE_MIN_HOLD_MIN": _ee_int("EARLY_EXIT_OVERRIDE_MIN_HOLD_MINUTES", 10080),
    "OVERRIDE_DISABLE_RUNNER": _ee_bool(
        "EARLY_EXIT_OVERRIDE_DISABLE_RUNNER_CLOSE", True
    ),
    "MA_REQ_NORMAL": _ee_float("EARLY_EXIT_REQUIRE_MA_ALIGNED_NORMAL", 2.4),
    "MA_REQ_OVERRIDE": _ee_float("EARLY_EXIT_REQUIRE_MA_ALIGNED_OVERRIDE", 3.5),
    "MACD_AGREE_TF": _ee_int("EARLY_EXIT_REQUIRE_MACD_AGREE_TF_COUNT", 2),
    "STRENGTH_REV_ABS": _ee_float("EARLY_EXIT_STRENGTH_REVERSAL_MIN_ABS", 0.5),
    "STRENGTH_REV_RANK_DROP": _ee_int("EARLY_EXIT_STRENGTH_REVERSAL_MIN_RANK_DROP", 2),
    "ALLOW_AT_LOSS": _ee_bool("EARLY_EXIT_ALLOW_AT_LOSS", False),
    "TF_MA": _ee_list("EARLY_EXIT_TF_LIST_MA", ["H4", "H1", "M30"]),
    "TF_MACD": _ee_list("EARLY_EXIT_TF_LIST_MACD", ["H4", "H1", "M30"]),
    "REQUIRE_H4": _ee_bool("EARLY_EXIT_REQUIRE_H4_CONFIRM", True),
}
print("[CONFIG] EARLY-EXIT effective (philosophy: ALL gates must fire):")
print(
    f"           MIN_HOLD (normal/override): {_EARLY_EXIT_CFG['MIN_HOLD_MIN']} / {_EARLY_EXIT_CFG['OVERRIDE_MIN_HOLD_MIN']} min"
)
print(
    f"           OVERRIDE runner-close: {'DISABLED (broker SL/TP only)' if _EARLY_EXIT_CFG['OVERRIDE_DISABLE_RUNNER'] else 'ENABLED (very strict gate)'}"
)
print(
    f"           MA req aligned (normal/override): {_EARLY_EXIT_CFG['MA_REQ_NORMAL']} / {_EARLY_EXIT_CFG['MA_REQ_OVERRIDE']}"
)
print(
    f"           MACD agree TFs (min): {_EARLY_EXIT_CFG['MACD_AGREE_TF']}  TF_MA={_EARLY_EXIT_CFG['TF_MA']}  TF_MACD={_EARLY_EXIT_CFG['TF_MACD']}"
)
print(
    f"           STRENGTH_REV: abs≥{_EARLY_EXIT_CFG['STRENGTH_REV_ABS']} OR rank-drop≥{_EARLY_EXIT_CFG['STRENGTH_REV_RANK_DROP']}"
)
print(
    f"           ALLOW_AT_LOSS: {_EARLY_EXIT_CFG['ALLOW_AT_LOSS']} | REQUIRE_H4_CONFIRM: {_EARLY_EXIT_CFG['REQUIRE_H4']}"
)
# ========== End EARLY-EXIT resolution ==========

# ========== Resolve USE_MACD: CLI --use-macd true|false > run.env USE_MACD > config default ==========
_cli_macd_explicit: bool | None = None
if _args.use_macd is not None:
    _cli_macd_explicit = _parse_bool_env(_args.use_macd)
    _USE_MACD_SOURCE = (
        "cli (--use-macd " + ("true" if _cli_macd_explicit else "false") + ")"
    )
if _args.use_macd_force_disable:
    if _cli_macd_explicit is None:
        _cli_macd_explicit = False
        _USE_MACD_SOURCE = "cli (--no-macd, deprecated; prefer --use-macd false)"
    elif _cli_macd_explicit:
        print(
            "[CONFIG] WARNING: both --use-macd true AND --no-macd passed; --no-macd takes precedence (deprecated flag)."
        )
        _cli_macd_explicit = False
        _USE_MACD_SOURCE = "cli (--no-macd overrides --use-macd true; deprecated; prefer --use-macd false)"

if _cli_macd_explicit is not None:
    _USE_MACD_EFFECTIVE = _cli_macd_explicit
elif "USE_MACD" in _ENV_LOADED_KEYS:
    _USE_MACD_EFFECTIVE = _parse_bool_env(_ENV_LOADED_KEYS["USE_MACD"])
    _USE_MACD_SOURCE = f"run.env USE_MACD={_ENV_LOADED_KEYS['USE_MACD']}"
else:
    _USE_MACD_EFFECTIVE = getattr(_config_bot, "USE_MACD", True)
    _USE_MACD_SOURCE = "defaults"
print(f"[CONFIG] USE_MACD = {_USE_MACD_EFFECTIVE}  (source: {_USE_MACD_SOURCE})")

setattr(_config_bot, "USE_MACD", _USE_MACD_EFFECTIVE)
setattr(_config, "USE_MACD", _USE_MACD_EFFECTIVE)

# ========== Resolve ALIGNMENT_REQUIRE_MAJORITY / ALIGNMENT_THRESHOLD_MIN ==========
# Priority: run.env > strategy-side default (ALIGNMENT_REQUIRE_MAJORITY=True /
# ALIGNMENT_THRESHOLD_MIN=2).  custom_strategy_v3 reads these via
# getattr(_config_bot, key, default) at __init__, so they MUST be written onto
# _config_bot BEFORE the strategy is instantiated (see BaseCurrencyTrendStrategy
# call site below).  Without this, the run.env line was a silent no-op.
_ALIGN_MAJ_EFFECTIVE = _env_or_config(
    "ALIGNMENT_REQUIRE_MAJORITY",
    getattr(_config_bot, "ALIGNMENT_REQUIRE_MAJORITY", True),
    value_type=bool,
)
_ALIGN_MIN_EFFECTIVE = _env_or_config(
    "ALIGNMENT_THRESHOLD_MIN",
    getattr(_config_bot, "ALIGNMENT_THRESHOLD_MIN", 2),
    value_type=int,
)
setattr(_config_bot, "ALIGNMENT_REQUIRE_MAJORITY", _ALIGN_MAJ_EFFECTIVE)
setattr(_config_bot, "ALIGNMENT_THRESHOLD_MIN", _ALIGN_MIN_EFFECTIVE)
_ALIGN_MAJ_SOURCE = (
    f"run.env ALIGNMENT_REQUIRE_MAJORITY={_ENV_LOADED_KEYS['ALIGNMENT_REQUIRE_MAJORITY']}"
    if "ALIGNMENT_REQUIRE_MAJORITY" in _ENV_LOADED_KEYS
    else "defaults"
)
_ALIGN_MIN_SOURCE = (
    f"run.env ALIGNMENT_THRESHOLD_MIN={_ENV_LOADED_KEYS['ALIGNMENT_THRESHOLD_MIN']}"
    if "ALIGNMENT_THRESHOLD_MIN" in _ENV_LOADED_KEYS
    else "defaults"
)
print(
    f"[CONFIG] ALIGNMENT_REQUIRE_MAJORITY = {_ALIGN_MAJ_EFFECTIVE}  "
    f"(source: {_ALIGN_MAJ_SOURCE})"
)
print(
    f"[CONFIG] ALIGNMENT_THRESHOLD_MIN = {_ALIGN_MIN_EFFECTIVE}  "
    f"(source: {_ALIGN_MIN_SOURCE})"
)

# ========== Resolve W_BREAKOUT_* : run.env > config default ==========
# 周线突破/动量分支开关（2026-12-17）。custom_strategy_v3 在 __init__ 通过
# getattr(_config_bot, key, getattr(_config, key, default)) 读取，故必须在策略
# 实例化之前写入 _config_bot（与 ALIGNMENT_* 同理）。run.env 缺省即零行为变化。
_W_BREAKOUT_SPEC = (
    ("W_BREAKOUT_ENABLED", False, bool),
    ("W_BREAKOUT_SL_ATR_MULT", 2.2, float),
    ("W_BREAKOUT_SL_SOURCE", "period", None),
    ("W_BREAKOUT_TP_MODE", "weekly_extension", None),
    ("W_BREAKOUT_TP_RANGE_MULT", 1.0, float),
    ("W_BREAKOUT_TP_MIN_R", 6.0, float),
    ("W_BREAKOUT_TP_ATR_R", 6.0, float),
)
for _key, _default, _vtype in _W_BREAKOUT_SPEC:
    _eff = _env_or_config(
        _key,
        getattr(_config_bot, _key, getattr(_config, _key, _default)),
        value_type=_vtype,
    )
    setattr(_config_bot, _key, _eff)
    setattr(_config, _key, _eff)
    _wb_src = (
        f"run.env {_key}={_ENV_LOADED_KEYS[_key]}"
        if _key in _ENV_LOADED_KEYS
        else "defaults"
    )
    print(f"[CONFIG] {_key} = {_eff}  (source: {_wb_src})")

# ========== Resolve ENTRY_RELAX_* : run.env > config default ==========
# 入场 MA 方向放宽开关（2026-12-17）。策略 __init__ 通过 getattr 三级回退读取，
# 故必须在策略实例化之前写入 _config_bot（与 W_BREAKOUT_* 同理）。
_ENTRY_RELAX_SPEC = (
    ("ENTRY_RELAX_MA_DIRECTION", False, bool),
    ("ENTRY_RELAX_MA_REQUIRE_ALIGNED", 1.0, float),
    ("ENTRY_RELAX_MIN_STRENGTH", 0.04, float),
    ("ENTRY_RELAX_MA_OVERRIDE_CONFLICT", False, bool),
    ("ENTRY_RELAX_MA_CONFLICT_MIN_STRENGTH", 1.5, float),
)
for _key, _default, _vtype in _ENTRY_RELAX_SPEC:
    _eff = _env_or_config(
        _key,
        getattr(_config_bot, _key, getattr(_config, _key, _default)),
        value_type=_vtype,
    )
    setattr(_config_bot, _key, _eff)
    setattr(_config, _key, _eff)
    _er_src = (
        f"run.env {_key}={_ENV_LOADED_KEYS[_key]}"
        if _key in _ENV_LOADED_KEYS
        else "defaults"
    )
    print(f"[CONFIG] {_key} = {_eff}  (source: {_er_src})")

# ========== Resolve CHOPPY_TREND_* : run.env > config default ==========
# 震荡趋势（实时 ER）识别与处置（2026-12-17）。默认关闭 = 零行为变化；
# run.env 缺省即不改变任何入场/风控行为。
_CHOPPY_TREND_SPEC = (
    ("CHOPPY_TREND_ENABLED", False, bool),
    ("CHOPPY_TREND_LOOKBACK_BARS", 20, int),
    ("CHOPPY_TREND_ER_MAX", 0.35, float),
    ("CHOPPY_TREND_D_MIN", 1.0, float),
    ("CHOPPY_TREND_STRENGTH_HURDLE", 0.50, float),
    ("CHOPPY_TREND_SL_WIDEN_FACTOR", 1.4, float),
    ("CHOPPY_TREND_DISABLE_OVERRIDE", True, bool),
)
for _key, _default, _vtype in _CHOPPY_TREND_SPEC:
    _eff = _env_or_config(
        _key,
        getattr(_config_bot, _key, getattr(_config, _key, _default)),
        value_type=_vtype,
    )
    setattr(_config_bot, _key, _eff)
    setattr(_config, _key, _eff)
    _ct_src = (
        f"run.env {_key}={_ENV_LOADED_KEYS[_key]}"
        if _key in _ENV_LOADED_KEYS
        else "defaults"
    )
    print(f"[CONFIG] {_key} = {_eff}  (source: {_ct_src})")

# ========== Resolve TRADE_JPY: CLI --trade-jpy true|false > run.env TRADE_JPY > true (default) ==========
# When false: MAINTAIN JPY + STRATEGY JPY stages are SKIPPED entirely with a banner.
_cli_jpy_explicit: bool | None = None
_TRADE_JPY_SOURCE = "defaults (true)"
if _args.trade_jpy is not None:
    _cli_jpy_explicit = _parse_bool_env(_args.trade_jpy)
    _TRADE_JPY_SOURCE = (
        "cli (--trade-jpy " + ("true" if _cli_jpy_explicit else "false") + ")"
    )
if _args.trade_jpy_force_disable:
    if _cli_jpy_explicit is None:
        _cli_jpy_explicit = False
        _TRADE_JPY_SOURCE = "cli (--no-trade-jpy; prefer --trade-jpy false)"
    elif _cli_jpy_explicit:
        print(
            "[CONFIG] WARNING: both --trade-jpy true AND --no-trade-jpy passed; "
            "--no-trade-jpy takes precedence."
        )
        _cli_jpy_explicit = False
        _TRADE_JPY_SOURCE = "cli (--no-trade-jpy overrides --trade-jpy true)"

if _cli_jpy_explicit is not None:
    _TRADE_JPY_EFFECTIVE = _cli_jpy_explicit
elif "TRADE_JPY" in _ENV_LOADED_KEYS:
    _TRADE_JPY_EFFECTIVE = _parse_bool_env(_ENV_LOADED_KEYS["TRADE_JPY"])
    _TRADE_JPY_SOURCE = f"run.env TRADE_JPY={_ENV_LOADED_KEYS['TRADE_JPY']}"
else:
    _TRADE_JPY_EFFECTIVE = getattr(_config_bot, "TRADE_JPY", True)
    _TRADE_JPY_SOURCE = "defaults (true)"
if not _TRADE_JPY_EFFECTIVE:
    print(
        f"[CONFIG] TRADE_JPY = DISABLED  (source: {_TRADE_JPY_SOURCE}) → "
        "JPY group MAINTAIN and STRATEGY steps will be SKIPPED this cycle."
    )
else:
    print(f"[CONFIG] TRADE_JPY = ENABLED  (source: {_TRADE_JPY_SOURCE})")

setattr(_config_bot, "TRADE_JPY", _TRADE_JPY_EFFECTIVE)
setattr(_config, "TRADE_JPY", _TRADE_JPY_EFFECTIVE)

# ========== Resolve TRADE_CHF: CLI --no-trade-chf > run.env TRADE_CHF > true (default) ==========
_cli_chf_explicit: bool | None = None
_TRADE_CHF_SOURCE = "defaults (true)"
if _args.trade_chf_force_disable:
    _cli_chf_explicit = False
    _TRADE_CHF_SOURCE = "cli (--no-trade-chf)"
elif "TRADE_CHF" in _ENV_LOADED_KEYS:
    _cli_chf_explicit = _parse_bool_env(_ENV_LOADED_KEYS["TRADE_CHF"])
    _TRADE_CHF_SOURCE = f"run.env TRADE_CHF={_ENV_LOADED_KEYS['TRADE_CHF']}"
_TRADE_CHF_EFFECTIVE = (
    _cli_chf_explicit
    if _cli_chf_explicit is not None
    else getattr(_config_bot, "TRADE_CHF", True)
)
if not _TRADE_CHF_EFFECTIVE:
    print(
        f"[CONFIG] TRADE_CHF = DISABLED  (source: {_TRADE_CHF_SOURCE}) → "
        "CHF group MAINTAIN and STRATEGY steps will be SKIPPED this cycle."
    )
else:
    print(f"[CONFIG] TRADE_CHF = ENABLED  (source: {_TRADE_CHF_SOURCE})")

setattr(_config_bot, "TRADE_CHF", _TRADE_CHF_EFFECTIVE)
setattr(_config, "TRADE_CHF", _TRADE_CHF_EFFECTIVE)

# ========== *-only mode: exactly one group runs, everything else skipped ==========
# CLI wins; when no CLI flag is given, run.env TRADE_JPY_ONLY=true is accepted as
# an equivalent of --trade-jpy-only, so run.env alone can express "JPY ONLY".
_TRADE_JPY_ONLY_ENV = bool(_env_or_config("TRADE_JPY_ONLY", False, value_type=bool))

if _args.trade_jpy_only and _args.trade_chf_only:
    print(
        "[CONFIG] ERROR: --trade-jpy-only and --trade-chf-only are mutually exclusive. Pick one."
    )
    sys.exit(2)

_GROUP_ONLY_NAME: str | None = None
if _args.trade_jpy_only:
    _GROUP_ONLY_NAME = "JPY"
    print("[CONFIG] GROUP-ONLY mode: ONLY JPY group runs this cycle (--trade-jpy-only)")
elif _args.trade_chf_only:
    _GROUP_ONLY_NAME = "CHF"
    print("[CONFIG] GROUP-ONLY mode: ONLY CHF group runs this cycle (--trade-chf-only)")
elif _TRADE_JPY_ONLY_ENV:
    _GROUP_ONLY_NAME = "JPY"
    print(
        "[CONFIG] GROUP-ONLY mode: ONLY JPY group runs this cycle "
        "(run.env TRADE_JPY_ONLY=true)"
    )
else:
    _GROUP_ONLY_NAME = None

# ========== JPY: only trade when JPY is at a GLOBAL extreme ==========
# User rule: the JPY group may open NEW entries only while the JPY itself is
# either the STRONGEST or the WEAKEST currency in the global strength ranking.
# Rationale: a mid-rank JPY is a "no edge" reading — USD_JPY/GBP_JPY longs taken
# while JPY sat 4th of 6 were neither a strength nor a weakness trade.
# Scope: suppresses NEW signal generation only.  Guardian / risk / early-exit
# run in _maintain_group_positions() BEFORE this, so exits are never blocked.
#
# NOTE on the two JPY gates (dual-layer defence, DO NOT merge into one switch):
#   Layer 1 (runner-level, this flag)    : JPY_REQUIRE_GLOBAL_EXTREME
#     → boolean pass/fail at _run_single_group head.  On fail the whole group
#       (incl. MC/candle fetch) is skipped → zero cost.  NO direction check;
#       relies on schedule_runner already having a valid global_scores dict.
#       Designed to short-circuit early AND as a cheap "is JPY in top or
#       bottom at all" pre-filter that will always catch obvious mistakes.
#       Default TRUE since 2026-09 v3 release; already proven live on profile2.
#
#   Layer 2 (strategy-internal, direction-aware): JPY_REQUIRE_EXTREME_RANK
#     → runs INSIDE custom_strategy_v3.generate_signals(), AFTER pair-level
#       EXTREMES-ONLY but BEFORE JPY→OVERRIDE UPGRADE (so OVERRIDE cannot
#       bypass direction).  It enforces: JPY TOP ⇒ SELL XXX_JPY only;
#       JPY BOTTOM ⇒ BUY only; else nothing.  Default FALSE for phase-in
#       (observe Layer 1 for a few cycles first) and to preserve the exact
#       behaviour of older deployments that only ship the runner switch.
#       Advisor/shadow → Live 晋升路径见 project_memory Phase 0-3 guideline.
_GE_SOURCE = "defaults"
if "JPY_REQUIRE_GLOBAL_EXTREME" in _ENV_LOADED_KEYS:
    JPY_REQUIRE_GLOBAL_EXTREME = _parse_bool_env(
        _ENV_LOADED_KEYS["JPY_REQUIRE_GLOBAL_EXTREME"]
    )
    _GE_SOURCE = f"run.env JPY_REQUIRE_GLOBAL_EXTREME={_ENV_LOADED_KEYS['JPY_REQUIRE_GLOBAL_EXTREME']}"
elif "JPY_REQUIRE_GLOBAL_EXTREME" in os.environ:
    JPY_REQUIRE_GLOBAL_EXTREME = _parse_bool_env(
        os.environ["JPY_REQUIRE_GLOBAL_EXTREME"]
    )
    _GE_SOURCE = (
        f"env JPY_REQUIRE_GLOBAL_EXTREME={os.environ['JPY_REQUIRE_GLOBAL_EXTREME']}"
    )
elif hasattr(_config_bot, "JPY_REQUIRE_GLOBAL_EXTREME"):
    JPY_REQUIRE_GLOBAL_EXTREME = bool(
        getattr(_config_bot, "JPY_REQUIRE_GLOBAL_EXTREME", True)
    )
    _GE_SOURCE = "config_bot"
else:
    JPY_REQUIRE_GLOBAL_EXTREME = True
print(
    f"[CONFIG] JPY_REQUIRE_GLOBAL_EXTREME = {JPY_REQUIRE_GLOBAL_EXTREME}  "
    f"(source: {_GE_SOURCE})"
)

# ========== JPY group gate: exclude currencies from ranking (NOT from scoring) ====
# When set, these currency codes are SKIPPED when the global-extreme gate
# builds its ranking — JPY's rank is computed against a SMALLER set.  The
# original 6-currency normalisation is NEVER touched (USD/EUR/etc. scores are
# preserved exactly).  Use this to sideline highly correlated "rival" currencies
# (e.g. CHF, which tracks JPY very closely in risk-off environments) so they
# don't steal "top / bottom" extreme slots that would otherwise belong to JPY.
# Scope: EXCLUDES FROM GATE RANKING ONLY — does NOT affect trade_pairs,
# Guardian, risk-engine, or the shared _global_scores dict used by other groups.
# CSV string.  Empty / unset → no exclusion (default).
_JPY_GATE_EXCLUDE_RAW: str = ""
_JPY_GATE_EXCLUDE_SOURCE = "defaults (empty → no exclusion)"
if "JPY_GATE_EXCLUDE_CURRENCIES" in _ENV_LOADED_KEYS:
    _JPY_GATE_EXCLUDE_RAW = str(_ENV_LOADED_KEYS["JPY_GATE_EXCLUDE_CURRENCIES"]).strip()
    _JPY_GATE_EXCLUDE_SOURCE = (
        f"run.env JPY_GATE_EXCLUDE_CURRENCIES={_JPY_GATE_EXCLUDE_RAW!r}"
    )
elif "JPY_GATE_EXCLUDE_CURRENCIES" in os.environ:
    _JPY_GATE_EXCLUDE_RAW = str(os.environ["JPY_GATE_EXCLUDE_CURRENCIES"]).strip()
    _JPY_GATE_EXCLUDE_SOURCE = (
        f"env JPY_GATE_EXCLUDE_CURRENCIES={_JPY_GATE_EXCLUDE_RAW!r}"
    )
_JPY_GATE_EXCLUDE_SET: set[str] = set()
# Fail LOUD rather than run with a silently wrong ranking.  The two footguns
# this guards against are both invisible at runtime:
#   * `...=JPY`  → JPY is removed from its own ranking → rank 0 → every new
#                  JPY entry is blocked forever with no obvious cause.
#   * a typo     → silently ignored, so the operator believes an exclusion is
#                  live when the gate is still ranking all 6 currencies.
try:
    _JPY_GATE_EXCLUDE_SET = _parse_gate_exclude_currencies(
        _JPY_GATE_EXCLUDE_RAW, _SCORING_CURRENCIES
    )
except ValueError as _exclude_err:
    print(
        f"[CONFIG] ERROR: JPY_GATE_EXCLUDE_CURRENCIES is invalid "
        f"(source: {_JPY_GATE_EXCLUDE_SOURCE}): {_exclude_err}"
    )
    print(
        "[CONFIG] ERROR: refusing to start — the JPY global-extreme gate would "
        "otherwise rank against a silently wrong currency set. Fix the value "
        "or unset it."
    )
    sys.exit(2)

if _JPY_GATE_EXCLUDE_SET:
    _gate_ranked_left = [
        c for c in _SCORING_CURRENCIES if c not in _JPY_GATE_EXCLUDE_SET
    ]
    if len(_gate_ranked_left) < 4:
        print(
            f"[CONFIG] WARNING: the JPY gate ranking will contain only "
            f"{len(_gate_ranked_left)} currencies {sorted(_gate_ranked_left)} — "
            "the 'JPY must be top or bottom' gate becomes substantially easier "
            "to pass. Intended?"
        )
print(
    f"[CONFIG] JPY_GATE_EXCLUDE_CURRENCIES = "
    f"{sorted(_JPY_GATE_EXCLUDE_SET) or '(none)'}  (source: {_JPY_GATE_EXCLUDE_SOURCE})"
)

# ========== JPY extreme-rank side gate (strategy-internal, direction-aware) =====
# Second-layer gate that runs INSIDE custom_strategy_v3.generate_signals(),
# AFTER pair-level EXTREMES-ONLY but BEFORE the JPY→OVERRIDE UPGRADE step.
# It enforces:
#   JPY rank 1 (strongest) → only SELL XXX_JPY allowed
#   JPY rank N (weakest)   → only BUY  XXX_JPY allowed
#   JPY rank 2..N-1        → NO new JPY entries (fail closed)
# Default OFF to preserve existing behavior.  Distinct from JPY_REQUIRE_GLOBAL_EXTREME
# which skips the entire group at runner-level (doesn't pass score/direction context).
_JPY_EXTREME_RANK_SOURCE = "defaults (false)"
if "JPY_REQUIRE_EXTREME_RANK" in _ENV_LOADED_KEYS:
    JPY_REQUIRE_EXTREME_RANK = _parse_bool_env(
        _ENV_LOADED_KEYS["JPY_REQUIRE_EXTREME_RANK"]
    )
    _JPY_EXTREME_RANK_SOURCE = f"run.env JPY_REQUIRE_EXTREME_RANK={_ENV_LOADED_KEYS['JPY_REQUIRE_EXTREME_RANK']}"
elif "JPY_REQUIRE_EXTREME_RANK" in os.environ:
    JPY_REQUIRE_EXTREME_RANK = _parse_bool_env(os.environ["JPY_REQUIRE_EXTREME_RANK"])
    _JPY_EXTREME_RANK_SOURCE = (
        f"env JPY_REQUIRE_EXTREME_RANK={os.environ['JPY_REQUIRE_EXTREME_RANK']}"
    )
elif hasattr(_config_bot, "JPY_REQUIRE_EXTREME_RANK"):
    JPY_REQUIRE_EXTREME_RANK = bool(
        getattr(_config_bot, "JPY_REQUIRE_EXTREME_RANK", False)
    )
    _JPY_EXTREME_RANK_SOURCE = "config_bot"
else:
    JPY_REQUIRE_EXTREME_RANK = False
print(
    f"[CONFIG] JPY_REQUIRE_EXTREME_RANK = {'ON' if JPY_REQUIRE_EXTREME_RANK else 'OFF'}  "
    f"(source: {_JPY_EXTREME_RANK_SOURCE})"
)

# ========== JPY-ONLY Weighted Gate (replaces extreme-rank when --trade-jpy-only) ===
# 仅在 --trade-jpy-only 模式下激活。使用加权 score 替代"必须TOP 1 或 BOTTOM 1"的
# 简单排名判断，并要求阵营内"强货币"数量达到最小门槛。
#
# 数学定义（global_scores 本身完全不动，只用于计算相对差值）：
#   B_c        = 基础权重（EUR 2.0 > USD 1.5 > GBP 1.0 > AUD 0.5 > JPY 0.3 > CHF 0.1）
#   delta_c    = S_JPY - S_c                       （有符号相对差值，c ≠ JPY）
#   有效(c)    = 1 iff |delta_c| >= MIN_ABS_SCORE
#   BULL_set   = { c ≠ JPY | 有效(c) and delta_c > 0 }   （JPY 强于该货币）
#   BEAR_set   = { c ≠ JPY | 有效(c) and delta_c < 0 }   （JPY 弱于该货币）
#
# 静态（旧）路径：
#   BULL_sum   = Σ delta_c * B_c   for c ∈ BULL_set
#   BEAR_sum   = Σ delta_c * B_c   for c ∈ BEAR_set   （逐项为负）
#
# 动态路径（alpha>0 时实际起作用；alpha=0 退化为基础权重归一化）：
#   R_c = B_c × (1 + alpha × min(|delta_c|, DELTA_CAP))
#   W_c = R_c / Σ_j∈A R_j         归一化区间 A = 合格集合，Σ W_c = 1
#   A   = { c ≠ JPY | c ∉ EXCLUDE | S_c 有限 | B_c > 0 }
#         （归一化分母固定在 A 上，不随 MIN_ABS_SCORE 筛选而漂移）
#   SHADOW_ONLY=true  → W_c 仅用于 shadow 记录/对比，实际 gate 仍用静态 B_c
#   SHADOW_ONLY=false → 实际 gate 判定改用归一化 W_c
#
# Gate通过（任一即可）：
#   BULL_sum ≥ PASS_THRESHOLD   AND |BULL_set| ≥ STRONG_MIN_COUNT
#       → 允许 SELL XXX_JPY（JPY 强 ⇒ 做空交叉盘/做多JPY）
#   BEAR_sum ≤ -PASS_THRESHOLD  AND |BEAR_set| ≥ STRONG_MIN_COUNT
#       → 允许 BUY  XXX_JPY（JPY 弱 ⇒ 做多交叉盘/做空JPY）
#
# 单边达标方可放行；双阵营同时达标视为矛盾 → 拒绝放行。
# 阵营方向偏置仅作为诊断信息输出；实际入场方向仍由后续 strategy 层决定。
_JPY_WGATE_SOURCE = "defaults"
JPY_ONLY_USE_WEIGHTED_GATE: bool = True
if "JPY_ONLY_USE_WEIGHTED_GATE" in _ENV_LOADED_KEYS:
    JPY_ONLY_USE_WEIGHTED_GATE = _parse_bool_env(
        _ENV_LOADED_KEYS["JPY_ONLY_USE_WEIGHTED_GATE"]
    )
    _JPY_WGATE_SOURCE = f"run.env JPY_ONLY_USE_WEIGHTED_GATE={_ENV_LOADED_KEYS['JPY_ONLY_USE_WEIGHTED_GATE']}"
elif "JPY_ONLY_USE_WEIGHTED_GATE" in os.environ:
    JPY_ONLY_USE_WEIGHTED_GATE = _parse_bool_env(
        os.environ["JPY_ONLY_USE_WEIGHTED_GATE"]
    )
    _JPY_WGATE_SOURCE = (
        f"env JPY_ONLY_USE_WEIGHTED_GATE={os.environ['JPY_ONLY_USE_WEIGHTED_GATE']}"
    )
elif hasattr(_config_bot, "JPY_ONLY_USE_WEIGHTED_GATE"):
    JPY_ONLY_USE_WEIGHTED_GATE = bool(
        getattr(_config_bot, "JPY_ONLY_USE_WEIGHTED_GATE", True)
    )
    _JPY_WGATE_SOURCE = "config_bot"

_JPY_WGATE_PASS_SRC = "defaults (1.0)"
JPY_WEIGHTED_PASS_THRESHOLD: float = 1.0
_raw_t = _env_or_config("JPY_WEIGHTED_PASS_THRESHOLD", None, value_type=float)
if _raw_t is not None and _raw_t > 0:
    JPY_WEIGHTED_PASS_THRESHOLD = float(_raw_t)
    _JPY_WGATE_PASS_SRC = (
        f"run.env/config JPY_WEIGHTED_PASS_THRESHOLD={JPY_WEIGHTED_PASS_THRESHOLD}"
    )

_JPY_WGATE_CNT_SRC = "defaults (2)"
JPY_WEIGHTED_STRONG_MIN_COUNT: int = 2
_raw_c = _env_or_config("JPY_WEIGHTED_STRONG_MIN_COUNT", None, value_type=int)
if _raw_c is not None and int(_raw_c) >= 1:
    JPY_WEIGHTED_STRONG_MIN_COUNT = int(_raw_c)
    _JPY_WGATE_CNT_SRC = (
        f"run.env/config JPY_WEIGHTED_STRONG_MIN_COUNT={JPY_WEIGHTED_STRONG_MIN_COUNT}"
    )

_JPY_WGATE_ABS_SRC = "defaults (0.1)"
JPY_WEIGHTED_CCY_MIN_ABS_SCORE: float = 0.1
_raw_a = _env_or_config("JPY_WEIGHTED_CCY_MIN_ABS_SCORE", None, value_type=float)
if _raw_a is not None and float(_raw_a) >= 0:
    JPY_WEIGHTED_CCY_MIN_ABS_SCORE = float(_raw_a)
    _JPY_WGATE_ABS_SRC = f"run.env/config JPY_WEIGHTED_CCY_MIN_ABS_SCORE={JPY_WEIGHTED_CCY_MIN_ABS_SCORE}"

# 权重字典（每货币独立配置，支持 run.env 单变量覆盖）
_JPY_WEIGHTED_WEIGHTS_DEFAULT: Dict[str, float] = {
    "EUR": 2.0,
    "USD": 1.5,
    "GBP": 1.0,
    "AUD": 0.5,
    "JPY": 0.3,
    "CHF": 0.1,
}
JPY_WEIGHTED_WEIGHTS: Dict[str, float] = dict(_JPY_WEIGHTED_WEIGHTS_DEFAULT)
_WEIGHT_ENV_MAP: Dict[str, str] = {
    "EUR": "JPY_WEIGHTED_WEIGHT_EUR",
    "USD": "JPY_WEIGHTED_WEIGHT_USD",
    "GBP": "JPY_WEIGHTED_WEIGHT_GBP",
    "AUD": "JPY_WEIGHTED_WEIGHT_AUD",
    "JPY": "JPY_WEIGHTED_WEIGHT_JPY",
    "CHF": "JPY_WEIGHTED_WEIGHT_CHF",
}
_JPY_WEIGHTS_OVERRIDE_LOG: List[str] = []
for _ccy, _env_key in _WEIGHT_ENV_MAP.items():
    _w_raw = _env_or_config(_env_key, None, value_type=float)
    if _w_raw is not None and float(_w_raw) >= 0:
        _w = float(_w_raw)
        if _w != _JPY_WEIGHTED_WEIGHTS_DEFAULT.get(_ccy):
            JPY_WEIGHTED_WEIGHTS[_ccy] = _w
            _JPY_WEIGHTS_OVERRIDE_LOG.append(f"{_ccy}={_w}")
# 如果 config_bot_v3 中定义了整字典属性 JPY_WEIGHTED_WEIGHTS（dict），则以其为底
if hasattr(_config_bot, "JPY_WEIGHTED_WEIGHTS"):
    _cfg_w = getattr(_config_bot, "JPY_WEIGHTED_WEIGHTS")
    if isinstance(_cfg_w, dict):
        for _k, _v in _cfg_w.items():
            if _k not in _JPY_WEIGHTS_OVERRIDE_LOG:
                try:
                    JPY_WEIGHTED_WEIGHTS[_k] = float(_v)
                except (TypeError, ValueError):
                    pass

# ---- Dynamic weight (R_c = B_c × (1 + alpha × min(|delta_c|, cap))) ----------
# 默认 alpha=0 → W_c 退化为基础权重归一化（与静态权重等价），零风险。
# JPY_WEIGHT_SHADOW_ONLY=true（默认）→ 只记录动态权重与 shadow 决策，不改实际 gate。
_JPY_WGATE_ALPHA_SRC = "defaults (0.0)"
JPY_WEIGHT_ALPHA: float = 0.0
_raw_walpha = _env_or_config("JPY_WEIGHT_ALPHA", None, value_type=float)
if _raw_walpha is not None:
    try:
        _wa = float(_raw_walpha)
    except (TypeError, ValueError):
        _wa = None
    if _wa is not None and math.isfinite(_wa) and _wa >= 0:
        JPY_WEIGHT_ALPHA = _wa
        _JPY_WGATE_ALPHA_SRC = f"run.env/config JPY_WEIGHT_ALPHA={JPY_WEIGHT_ALPHA}"
    else:
        print(
            f"[CONFIG] WARNING: JPY_WEIGHT_ALPHA={_raw_walpha!r} invalid "
            f"(需有限且 ≥0) — 保持默认 {JPY_WEIGHT_ALPHA}"
        )

_JPY_WGATE_CAP_SRC = "defaults (999.0)"
JPY_WEIGHT_DELTA_CAP: float = 999.0
_raw_wcap = _env_or_config("JPY_WEIGHT_DELTA_CAP", None, value_type=float)
if _raw_wcap is not None:
    try:
        _wc = float(_raw_wcap)
    except (TypeError, ValueError):
        _wc = None
    if _wc is not None and math.isfinite(_wc) and _wc > 0:
        JPY_WEIGHT_DELTA_CAP = _wc
        _JPY_WGATE_CAP_SRC = f"run.env/config JPY_WEIGHT_DELTA_CAP={JPY_WEIGHT_DELTA_CAP}"
    else:
        print(
            f"[CONFIG] WARNING: JPY_WEIGHT_DELTA_CAP={_raw_wcap!r} invalid "
            f"(需有限且 >0) — 保持默认 {JPY_WEIGHT_DELTA_CAP}"
        )

_JPY_WGATE_SHADOW_SRC = "defaults (True)"
JPY_WEIGHT_SHADOW_ONLY: bool = True
_raw_wshadow = _env_or_config("JPY_WEIGHT_SHADOW_ONLY", None, value_type=bool)
if _raw_wshadow is not None:
    JPY_WEIGHT_SHADOW_ONLY = bool(_raw_wshadow)
    _JPY_WGATE_SHADOW_SRC = (
        f"run.env/config JPY_WEIGHT_SHADOW_ONLY={JPY_WEIGHT_SHADOW_ONLY}"
    )

# ---- Dynamic weight v2 (分阵营独立归一化 + 信号强度驱动) ---------------------
# v1 缺陷：全篮子归一化 + |delta| 加权 → 多空两阵营头部货币同时吸走权重份额，
#          双边 sum 同时升高 → 矛盾率上升、通过率下降；alpha=0.15 太弱名存实亡。
# v2 改进：
#   1. bull / bear 阵营各自独立归一化（ΣW=1），阵营间不抢权重份额。
#   2. FLATTEN_BASE=true → 基础权重拉平（非CHF=1.0, CHF=0.5），去除 EUR 静态
#      高权重先验，让信号强度 delta 真正主导权重。
#   3. V2_ALPHA 默认 0.4（v1 是 0.15），最大放大 1+0.4×1.84≈1.74，强信号货币
#      权重可拉开差距。
#   4. V2_PASS_THRESHOLD 含义 = 阵营内加权平均 delta（ΣW=1 时 sum 即均值），
#      默认 0.35。与 v1/静态的 0.8 量纲不同，不可直接比较。
#   5. V2_ENABLED=true（默认）→ v2 决策直接生效；v1 与静态仅作记录对比。
#      v2 计算异常 → 退化 v1 → 再退化静态（fail-closed）。
_JPY_WGATE_V2_EN_SRC = "defaults (True)"
JPY_WEIGHT_V2_ENABLED: bool = True
_raw_v2en = _env_or_config("JPY_WEIGHT_V2_ENABLED", None, value_type=bool)
if _raw_v2en is not None:
    JPY_WEIGHT_V2_ENABLED = bool(_raw_v2en)
    _JPY_WGATE_V2_EN_SRC = f"run.env/config JPY_WEIGHT_V2_ENABLED={JPY_WEIGHT_V2_ENABLED}"

_JPY_WGATE_V2_ALPHA_SRC = "defaults (0.4)"
JPY_WEIGHT_V2_ALPHA: float = 0.4
_raw_v2a = _env_or_config("JPY_WEIGHT_V2_ALPHA", None, value_type=float)
if _raw_v2a is not None:
    try:
        _v2a = float(_raw_v2a)
    except (TypeError, ValueError):
        _v2a = None
    if _v2a is not None and math.isfinite(_v2a) and _v2a >= 0:
        JPY_WEIGHT_V2_ALPHA = _v2a
        _JPY_WGATE_V2_ALPHA_SRC = f"run.env/config JPY_WEIGHT_V2_ALPHA={JPY_WEIGHT_V2_ALPHA}"
    else:
        print(
            f"[CONFIG] WARNING: JPY_WEIGHT_V2_ALPHA={_raw_v2a!r} invalid "
            f"(需有限且 ≥0) — 保持默认 {JPY_WEIGHT_V2_ALPHA}"
        )

_JPY_WGATE_V2_PASS_SRC = "defaults (0.35)"
JPY_WEIGHT_V2_PASS_THRESHOLD: float = 0.35
_raw_v2p = _env_or_config("JPY_WEIGHT_V2_PASS_THRESHOLD", None, value_type=float)
if _raw_v2p is not None:
    try:
        _v2p = float(_raw_v2p)
    except (TypeError, ValueError):
        _v2p = None
    if _v2p is not None and math.isfinite(_v2p) and _v2p > 0:
        JPY_WEIGHT_V2_PASS_THRESHOLD = _v2p
        _JPY_WGATE_V2_PASS_SRC = f"run.env/config JPY_WEIGHT_V2_PASS_THRESHOLD={JPY_WEIGHT_V2_PASS_THRESHOLD}"
    else:
        print(
            f"[CONFIG] WARNING: JPY_WEIGHT_V2_PASS_THRESHOLD={_raw_v2p!r} invalid "
            f"(需有限且 >0) — 保持默认 {JPY_WEIGHT_V2_PASS_THRESHOLD}"
        )

_JPY_WGATE_V2_FLAT_SRC = "defaults (True)"
JPY_WEIGHT_V2_FLATTEN_BASE: bool = True
_raw_v2f = _env_or_config("JPY_WEIGHT_V2_FLATTEN_BASE", None, value_type=bool)
if _raw_v2f is not None:
    JPY_WEIGHT_V2_FLATTEN_BASE = bool(_raw_v2f)
    _JPY_WGATE_V2_FLAT_SRC = f"run.env/config JPY_WEIGHT_V2_FLATTEN_BASE={JPY_WEIGHT_V2_FLATTEN_BASE}"

print(
    f"[CONFIG] JPY_ONLY_USE_WEIGHTED_GATE = {'ON' if JPY_ONLY_USE_WEIGHTED_GATE else 'OFF'}  "
    f"(source: {_JPY_WGATE_SOURCE})"
)
if JPY_ONLY_USE_WEIGHTED_GATE:
    print(
        f"[CONFIG]   ├─ PASS_THRESHOLD       = {JPY_WEIGHTED_PASS_THRESHOLD}  "
        f"(source: {_JPY_WGATE_PASS_SRC})"
    )
    print(
        f"[CONFIG]   ├─ STRONG_MIN_COUNT     = {JPY_WEIGHTED_STRONG_MIN_COUNT}  "
        f"(source: {_JPY_WGATE_CNT_SRC})"
    )
    print(
        f"[CONFIG]   ├─ CCY_MIN_ABS_SCORE    = {JPY_WEIGHTED_CCY_MIN_ABS_SCORE}  "
        f"(source: {_JPY_WGATE_ABS_SRC})"
    )
    _weights_str = ", ".join(
        f"{c}={w}" for c, w in sorted(JPY_WEIGHTED_WEIGHTS.items())
    )
    print(
        f"[CONFIG]   ├─ WEIGHTS              = {{{_weights_str}}}"
        + (
            f"  (overrides: {', '.join(_JPY_WEIGHTS_OVERRIDE_LOG)})"
            if _JPY_WEIGHTS_OVERRIDE_LOG
            else "  (defaults)"
        )
    )
    print(
        f"[CONFIG]   ├─ WEIGHT_ALPHA         = {JPY_WEIGHT_ALPHA}  "
        f"(source: {_JPY_WGATE_ALPHA_SRC})"
    )
    print(
        f"[CONFIG]   ├─ WEIGHT_DELTA_CAP     = {JPY_WEIGHT_DELTA_CAP}  "
        f"(source: {_JPY_WGATE_CAP_SRC})"
    )
    print(
        f"[CONFIG]   ├─ WEIGHT_SHADOW_ONLY   = {JPY_WEIGHT_SHADOW_ONLY}  "
        f"(source: {_JPY_WGATE_SHADOW_SRC})"
    )
    print(
        f"[CONFIG]   ├─ V2_ENABLED           = {JPY_WEIGHT_V2_ENABLED}  "
        f"(source: {_JPY_WGATE_V2_EN_SRC})"
    )
    print(
        f"[CONFIG]   ├─ V2_ALPHA             = {JPY_WEIGHT_V2_ALPHA}  "
        f"(source: {_JPY_WGATE_V2_ALPHA_SRC})"
    )
    print(
        f"[CONFIG]   ├─ V2_PASS_THRESHOLD    = {JPY_WEIGHT_V2_PASS_THRESHOLD}  "
        f"(source: {_JPY_WGATE_V2_PASS_SRC})"
    )
    print(
        f"[CONFIG]   └─ V2_FLATTEN_BASE      = {JPY_WEIGHT_V2_FLATTEN_BASE}  "
        f"(source: {_JPY_WGATE_V2_FLAT_SRC})"
    )

# ---- Dynamic position sizing by trend extension (追势减仓) ------------------
# 核心：信号方向与价格延伸方向一致时（追涨/追跌），按延伸度阶梯减仓。
#   extension = (close - SMA_N) / ATR_N   （H4 时间框架，单位：ATR 倍数）
#   SELL 且 extension<0（价格在均线下方，已下跌）→ 追跌 → 减仓
#   BUY  且 extension>0（价格在均线上方，已上涨）→ 追涨 → 减仓
#   反向（回调入场）→ 不减（scale=1.0）
# 阶梯（仅追势；2026-11-30 Task 5 放松：强趋势不砍到 1 手）：
#   |ext|<TIER1 → 1.0；TIER1≤|ext|<TIER2 → TIER1_SCALE(0.75)；
#   |ext|≥TIER2 → MIN_SCALE(0.50)。名义 4 手时最深档 = 2 手（旧 0.25 = 1 手）。
# 计算失败（拿不到K线等）→ scale=1.0（fail-open，不阻断信号）。
_DLOT_ENABLED_SRC = "defaults (True)"
DYNAMIC_LOT_ENABLED: bool = True
_raw_dlot_en = _env_or_config("DYNAMIC_LOT_ENABLED", None, value_type=bool)
if _raw_dlot_en is not None:
    DYNAMIC_LOT_ENABLED = bool(_raw_dlot_en)
    _DLOT_ENABLED_SRC = f"run.env/config DYNAMIC_LOT_ENABLED={DYNAMIC_LOT_ENABLED}"

_DLOT_TIER1_SRC = "defaults (1.5)"
DYNAMIC_LOT_TIER1_ATR: float = 1.5
_raw_dlot_t1 = _env_or_config("DYNAMIC_LOT_TIER1_ATR", None, value_type=float)
if _raw_dlot_t1 is not None:
    try:
        _t1 = float(_raw_dlot_t1)
    except (TypeError, ValueError):
        _t1 = None
    if _t1 is not None and math.isfinite(_t1) and _t1 > 0:
        DYNAMIC_LOT_TIER1_ATR = _t1
        _DLOT_TIER1_SRC = f"run.env/config DYNAMIC_LOT_TIER1_ATR={DYNAMIC_LOT_TIER1_ATR}"

_DLOT_TIER2_SRC = "defaults (2.5)"
DYNAMIC_LOT_TIER2_ATR: float = 2.5
_raw_dlot_t2 = _env_or_config("DYNAMIC_LOT_TIER2_ATR", None, value_type=float)
if _raw_dlot_t2 is not None:
    try:
        _t2 = float(_raw_dlot_t2)
    except (TypeError, ValueError):
        _t2 = None
    if _t2 is not None and math.isfinite(_t2) and _t2 > 0:
        DYNAMIC_LOT_TIER2_ATR = _t2
        _DLOT_TIER2_SRC = f"run.env/config DYNAMIC_LOT_TIER2_ATR={DYNAMIC_LOT_TIER2_ATR}"

_DLOT_T1SCALE_SRC = "defaults (0.75)"
DYNAMIC_LOT_TIER1_SCALE: float = 0.75
_raw_dlot_t1s = _env_or_config("DYNAMIC_LOT_TIER1_SCALE", None, value_type=float)
if _raw_dlot_t1s is not None:
    try:
        _t1s = float(_raw_dlot_t1s)
    except (TypeError, ValueError):
        _t1s = None
    if _t1s is not None and math.isfinite(_t1s) and 0 < _t1s <= 1:
        DYNAMIC_LOT_TIER1_SCALE = _t1s
        _DLOT_T1SCALE_SRC = (
            f"run.env/config DYNAMIC_LOT_TIER1_SCALE={DYNAMIC_LOT_TIER1_SCALE}"
        )

_DLOT_MIN_SRC = "defaults (0.50)"
DYNAMIC_LOT_MIN_SCALE: float = 0.50
_raw_dlot_min = _env_or_config("DYNAMIC_LOT_MIN_SCALE", None, value_type=float)
if _raw_dlot_min is not None:
    try:
        _smin = float(_raw_dlot_min)
    except (TypeError, ValueError):
        _smin = None
    if _smin is not None and math.isfinite(_smin) and 0 < _smin <= 1:
        DYNAMIC_LOT_MIN_SCALE = _smin
        _DLOT_MIN_SRC = f"run.env/config DYNAMIC_LOT_MIN_SCALE={DYNAMIC_LOT_MIN_SCALE}"

print(
    f"[CONFIG] DYNAMIC_LOT (追势减仓) = {'ON' if DYNAMIC_LOT_ENABLED else 'OFF'}  "
    f"tier1={DYNAMIC_LOT_TIER1_ATR}ATR→{DYNAMIC_LOT_TIER1_SCALE}  "
    f"tier2={DYNAMIC_LOT_TIER2_ATR}ATR→{DYNAMIC_LOT_MIN_SCALE}  "
    f"(en={_DLOT_ENABLED_SRC})"
)

# ========== Live single-host guard (account-level, entries only) =================
# When two hosts (e.g. laptop + Oracle VM) both run --live on the SAME OANDA
# account, the /tmp runner locks don't collide (lock name encodes hostname) so
# both can submit entries concurrently → double-fills / race-on-SL-updates.
#
# This guard uses the broker itself as the shared "single-writer" witness:
# before placing any ENTRY, scan bot-owned open trades and look for one that
# was opened in the last `SINGLE_HOST_WINDOW_MIN` minutes.  If found, we assume
# another runner on a different host already fired this cycle → fail-closed
# skip ENTRY.  Guardian / SL updates / early-exits are NOT blocked (different
# hosts disagreeing on SL drift is a NOP via idempotency).
#
# Fails closed: API/parse errors → skip entries + log.
#
# Default OFF (preserves current behaviour where two hosts with different
# accounts do not interfere).
_SINGLE_HOST_SOURCE = "defaults (false)"
SINGLE_HOST_GUARD_ENABLED: bool = False
SINGLE_HOST_WINDOW_MIN: int = 2
if "LIVE_ACCOUNT_SINGLE_HOST" in _ENV_LOADED_KEYS:
    SINGLE_HOST_GUARD_ENABLED = _parse_bool_env(
        _ENV_LOADED_KEYS["LIVE_ACCOUNT_SINGLE_HOST"]
    )
    _SINGLE_HOST_SOURCE = f"run.env LIVE_ACCOUNT_SINGLE_HOST={_ENV_LOADED_KEYS['LIVE_ACCOUNT_SINGLE_HOST']}"
elif "LIVE_ACCOUNT_SINGLE_HOST" in os.environ:
    SINGLE_HOST_GUARD_ENABLED = _parse_bool_env(os.environ["LIVE_ACCOUNT_SINGLE_HOST"])
    _SINGLE_HOST_SOURCE = (
        f"env LIVE_ACCOUNT_SINGLE_HOST={os.environ['LIVE_ACCOUNT_SINGLE_HOST']}"
    )
elif hasattr(_config_bot, "LIVE_ACCOUNT_SINGLE_HOST"):
    SINGLE_HOST_GUARD_ENABLED = bool(
        getattr(_config_bot, "LIVE_ACCOUNT_SINGLE_HOST", False)
    )
    _SINGLE_HOST_SOURCE = "config_bot"
if "SINGLE_HOST_WINDOW_MIN" in _ENV_LOADED_KEYS:
    try:
        SINGLE_HOST_WINDOW_MIN = max(1, int(_ENV_LOADED_KEYS["SINGLE_HOST_WINDOW_MIN"]))
    except (TypeError, ValueError):
        print(
            f"[CONFIG] WARNING: run.env SINGLE_HOST_WINDOW_MIN="
            f"{_ENV_LOADED_KEYS['SINGLE_HOST_WINDOW_MIN']!r} invalid int → using 2 min"
        )
        SINGLE_HOST_WINDOW_MIN = 2
elif hasattr(_config_bot, "SINGLE_HOST_WINDOW_MIN"):
    _v = getattr(_config_bot, "SINGLE_HOST_WINDOW_MIN", 2)
    try:
        SINGLE_HOST_WINDOW_MIN = max(1, int(_v))
    except (TypeError, ValueError):
        SINGLE_HOST_WINDOW_MIN = 2
print(
    f"[CONFIG] LIVE_ACCOUNT_SINGLE_HOST = {'ON' if SINGLE_HOST_GUARD_ENABLED else 'OFF'}  "
    f"(source: {_SINGLE_HOST_SOURCE})"
    + (f" | window={SINGLE_HOST_WINDOW_MIN}min" if SINGLE_HOST_GUARD_ENABLED else "")
)

# ========== JPY group pair subset (run.env-only, no config file edit) =========
# Blacklist-style subsetting for the auto-derived JPY-group TRADE_PAIRS set
# (USD_JPY / EUR_JPY / GBP_JPY / AUD_JPY).
# Rationale (user): do NOT touch config_bot.STRATEGY_GROUPS or STRENGTH_PAIRS
# in code — keep the pair tweak as a pure run.env string-valued "threshold".
# Syntax: comma- or space-separated OANDA pair names (case-insensitive).
#   JPY_SKIP_PAIRS="EUR_JPY AUD_JPY"   → keep only USD_JPY, GBP_JPY
#   JPY_SKIP_PAIRS="" or unset         → keep the auto-derived 4 (default)
# Unknown pairs in the list are logged as WARN and ignored (fail-open because
# an invalid pair name should never silently collapse the entire group).
# NOTE: this only filters NEW signal generation; Guardian / risk / early-exit
# processing remains bound to `is_bot_owned_trade` (legacy trades stay managed).
_JPY_SKIP_RAW: str = ""
_JPY_SKIP_SOURCE = "defaults (unset → keep all auto-derived JPY pairs)"
if "JPY_SKIP_PAIRS" in _ENV_LOADED_KEYS:
    _JPY_SKIP_RAW = str(_ENV_LOADED_KEYS["JPY_SKIP_PAIRS"])
    _JPY_SKIP_SOURCE = f"run.env JPY_SKIP_PAIRS={_JPY_SKIP_RAW!r}"
elif "JPY_SKIP_PAIRS" in os.environ:
    _JPY_SKIP_RAW = str(os.environ["JPY_SKIP_PAIRS"])
    _JPY_SKIP_SOURCE = f"env JPY_SKIP_PAIRS={_JPY_SKIP_RAW!r}"
elif hasattr(_config_bot, "JPY_SKIP_PAIRS"):
    _JPY_SKIP_RAW = str(getattr(_config_bot, "JPY_SKIP_PAIRS", "") or "")
    _JPY_SKIP_SOURCE = "config_bot"
_JPY_SKIP_SET: set[str] = {
    s.strip().upper().replace("-", "_")
    for s in re.split(r"[,\s]+", _JPY_SKIP_RAW or "")
    if s and s.strip()
}
print(
    f"[CONFIG] JPY_SKIP_PAIRS = {sorted(_JPY_SKIP_SET) if _JPY_SKIP_SET else '(none)'}  "
    f"(source: {_JPY_SKIP_SOURCE})"
)

# Expose to the instruments-derivation block below (L≈2040) via a module-level
# sentinel.  Keeping it module-globals avoids threading state through
# _build_group_* helpers that don't exist.
_JPY_SKIP_PAIRS_APPLY = _JPY_SKIP_SET  # consumed once, see for-loop below


def _single_host_recent_entry_detected(
    window_min: int = 2,
) -> tuple[bool, str | None]:
    """Return (True, debug_info) if any bot-owned open trade was opened
    ``window_min`` minutes ago or less.  Uses ``_all_open_trades_snapshot`` so
    only counts trades that survived the first bar (i.e. a real fill happened
    on this account).

    Any exception → fail-closed True (assume another host is active; better
    skip a valid entry than double-fill the same account).
    """
    try:
        trades = _all_open_trades_snapshot()
    except Exception as _e:
        return True, f"snapshot-failed {type(_e).__name__}: {_e}"
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=max(1, int(window_min)))
    except Exception as _e:
        return True, f"cutoff-failed {type(_e).__name__}: {_e}"
    recent: list[str] = []
    for t in trades:
        try:
            if not is_bot_owned_trade(t):
                continue
            ot_raw = None
            if hasattr(t, "openTime"):
                ot_raw = t.openTime
            elif isinstance(t, dict):
                ot_raw = t.get("openTime")
            ot = _parse_oanda_openTime(ot_raw)
            if ot is None:
                continue
            if ot >= cutoff:
                inst = getattr(t, "instrument", None) or (
                    t.get("instrument") if isinstance(t, dict) else None
                )
                tid = getattr(t, "id", None) or (
                    t.get("id") if isinstance(t, dict) else None
                )
                age_sec = (datetime.now(timezone.utc) - ot).total_seconds()
                recent.append(f"T{tid} {inst} age={age_sec:+.0f}s")
        except Exception:
            continue
    return (bool(recent), "; ".join(recent[:3]) if recent else None)


RUNNER_VERSION = "3.0.0"
PRICE_PRECISION_TOL = 0.001
STRATEGY_UPDATE_THRESHOLD = 0.005
EMERGENCY_LOCK_FILE = Path(__file__).resolve().parent / ".emergency_close_lock_v3"


def _acquire_profile_lock(profile: int, account_id: str = ""):
    """Acquire a per-ACCOUNT per-HOSTNAME exclusive lock for runner v3.

    Why the lock name encodes account_id + hostname (not just profile number):

      1. Same profile number can point to DIFFERENT accounts (demo vs live,
         e.g. profile3 demo account 002 vs profile3 live account 003);
         using just `profile`` would erroneously block a demo run while a
         live run was holding lock on the same/different host.
      2. Same account running on MULTIPLE hosts (e.g. NBK laptop + oraclevm
         cloud server) should EACH get their own lock file (otherwise
         the first one holding /tmp/runner_v3_3.lock blocks the second
         host even though the two hosts manage completely different
         processes and accounts).
    """
    try:
        import socket as _socket

        _host = _socket.gethostname().strip().lower() or "unknownhost"
    except Exception:
        _host = "unknownhost"
    # Replace any path-unsafe characters in account_id/host so we never
    # accidentally create a lock file with '/' or whitespace in its name.
    import re as _re

    _safe_host = _re.sub(r"[^a-zA-Z0-9_.-]+", "_", _host)
    _safe_acc = _re.sub(r"[^a-zA-Z0-9_.-]+", "_", (account_id or "").strip())
    if _safe_acc:
        _acc_part = f"_acc_{_safe_acc}"
    else:
        _acc_part = ""
    # Lock path pattern:
    #   /tmp/runner_v3_h_{HOSTNAME}_acc_{ACCT}_p{PROFILE}.lock
    lock_path = Path(f"/tmp/runner_v3_h_{_safe_host}{_acc_part}_p{int(profile)}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = open(lock_path, "a+")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(
            f"pid:{os.getpid()} host:{_host} account:{account_id or 'N/A'} "
            f"profile:p{profile} start:{datetime.now(timezone.utc).isoformat()}\n"
        )
        lock_file.flush()
        print(f"[LOCK] Acquired runner lock: {lock_path}")
        return lock_file
    except BlockingIOError:
        # Read the holder info for operator visibility
        try:
            lock_file.seek(0)
            _holder = lock_file.read().strip() or "<holder info missing>"
        except Exception:
            _holder = "<unable to read holder info>"
        print(
            f"[LOCK] Another v3 runner is already running on this host+account "
            f"(profile p{profile}, account={account_id or 'N/A'}, host={_host}). "
            f"Lock file: {lock_path}. Current holder:\n  {_holder}\n→ exiting."
        )
        try:
            lock_file.close()
        except Exception:
            pass
        sys.exit(0)


def _check_emergency_lock() -> bool:
    return EMERGENCY_LOCK_FILE.exists()


def _set_emergency_lock(info: str = "") -> None:
    EMERGENCY_LOCK_FILE.write_text(
        f"time:{datetime.now(timezone.utc).isoformat()} pid:{os.getpid()} info:{info}\n"
    )


def _clear_emergency_lock() -> None:
    if EMERGENCY_LOCK_FILE.exists():
        EMERGENCY_LOCK_FILE.unlink()


def _emergency_close_all(account_id: str = None) -> dict:
    """Close ALL bot-owned trades (SAFE: never touches manual positions).

    HARD-INVARIANT: Even in emergency we route through the ownership gate.
    "Emergency" is NEVER a license to bypass the ownership filter.
    """
    result = {"closed": 0, "errors": [], "skipped_manual": 0}
    try:
        all_trades = _trading_core.get_all_open_trades()
    except Exception as exc:
        result["errors"].append(f"fetch_failed: {exc}")
        return result

    _strategy_prefixes = {cfg["tag_prefix"] for cfg in _strategy_groups.values()}

    for trade in all_trades:
        inst = trade.get("instrument", "")
        trade_id = str(trade.get("id", "") or trade.get("tradeID", ""))
        tags = trade.get("clientExtensions", {}).get("tag", "")

        if not is_bot_owned_trade(trade):
            result["skipped_manual"] += 1
            continue
        raw_tag = tags.split("::")[-1] if "::" in tags else tags
        if not any(pfx in raw_tag for pfx in _strategy_prefixes):
            continue
        if not trade_id:
            result["errors"].append(f"{inst}: missing trade_id")
            continue
        try:
            ok, _emg_info = _gated_close_trade_by_id(
                trade_id,
                client_request_id=f"EMG_BOT_{inst}_T{trade_id}",
                gate_name="EMERGENCY",
            )
            if ok:
                result["closed"] += 1
                _pl = (
                    _emg_info.get("realizedPL") if isinstance(_emg_info, dict) else None
                )
                _pl_str = f" pl={_pl}" if _pl is not None else ""
                print(f"  [EMERGENCY] ✅ Closed T{trade_id} {inst}{_pl_str}")
            else:
                result["errors"].append(
                    f"{inst} T{trade_id}: gate refused or close failed"
                )
        except Exception as exc:
            result["errors"].append(f"{inst} T{trade_id}: {exc}")

    _set_emergency_lock(
        f"emergency_close_all_v3 account={account_id} closed={result['closed']}"
    )
    print(
        f"[EMERGENCY] Closed {result['closed']} bot trades. "
        f"Skipped {result['skipped_manual']} manual. Lock set."
    )
    return result


def _parse_comment_sltp(comment: str) -> dict | None:
    """Parse strategy comment → {entry, SL, TP} plus optional {sc,rk,...}.

    Uses utils.utils.parse_strategy_comment (handles both old "v3 a=x b=y"
    space format and new "v3|a=x|b=y" pipe format, and returns aliases
    open_strength_score/open_strength_rank automatically).
    """

    out: dict | None = None
    try:
        parsed = parse_strategy_comment(comment or "")
    except Exception:
        parsed = {}
    if not parsed:
        return None
    entry = parsed.get("entry") or parsed.get("entry_f")
    sl = parsed.get("SL") or parsed.get("SL_f")
    tp = parsed.get("TP") or parsed.get("TP_f")
    try:
        if entry is None or sl is None or tp is None:
            return None
        entry = float(entry)
        sl = float(sl)
        tp = float(tp)
        out = {"entry": entry, "SL": sl, "TP": tp}
        # Also propagate optional strength / rank fields for audit print.
        if (
            "open_strength_score" in parsed
            and parsed["open_strength_score"] is not None
        ):
            out["sc"] = float(parsed["open_strength_score"])
        elif "sc" in parsed and parsed["sc"] not in (None, ""):
            try:
                out["sc"] = float(parsed["sc"])
            except Exception:
                pass
        if "open_strength_rank" in parsed and parsed["open_strength_rank"] is not None:
            out["rk"] = int(parsed["open_strength_rank"])
        elif "rk" in parsed and parsed["rk"] not in (None, ""):
            try:
                out["rk"] = int(parsed["rk"])
            except Exception:
                pass
        if "override" in parsed:
            out["override"] = parsed["override"]
        return out
    except (ValueError, TypeError):
        return out if out else None


def _sltp_guardian(dry_run: bool = False) -> dict:
    """Audit open bot-owned strategy trades → re-attach SL/TP if broker dropped them.

    SAFETY:
      • Only processes trades passing is_bot_owned_trade() — manual trades are skipped.
      • Uses attach_sl_tp_to_trade_id() with the concrete trade_id of EACH
        individual trade — NEVER resolves to "first trade of position" which
        could accidentally attach SL/TP onto a sibling manual position on the
        same instrument.
    """
    report = {
        "scanned": 0,
        "sl_repaired": 0,
        "tp_repaired": 0,
        "failed": 0,
        "skipped_manual": 0,
    }
    try:
        open_trades = _trading_core.get_all_open_trades()
    except Exception as exc:
        print(f"  [SL/TP GUARDIAN] Fetch failed: {_short_oanda_error(exc)}")
        report["failed"] += 1
        return report

    strategy_trades: List[Dict[str, Any]] = []
    for t in open_trades:
        if not is_bot_owned_trade(t):
            report["skipped_manual"] += 1
            continue
        tag = t.get("clientExtensions", {}).get("tag", "") or ""
        raw_tag = tag.split("::")[-1] if "::" in tag else tag
        if any(
            pfx in raw_tag for pfx in ("JPY-STRENGTH", "USD-STRENGTH", "CHF-STRENGTH")
        ):
            strategy_trades.append(t)
    if not strategy_trades:
        return report

    print(
        f"  [SL/TP GUARDIAN] Auditing {len(strategy_trades)} strategy trade(s) "
        f"(skipped_manual={report['skipped_manual']})..."
    )

    for trade in strategy_trades:
        report["scanned"] += 1
        inst = trade.get("instrument", "")
        cid = str(trade.get("id", "") or trade.get("tradeID", ""))
        if not cid:
            print(f"    [SKIP] {inst}: missing trade_id")
            continue
        comment = trade.get("clientExtensions", {}).get("comment", "")
        parsed = _parse_comment_sltp(comment)
        if not parsed:
            continue

        current_sl = trade.get("stopLossOrder", {}).get("price")
        current_tp = trade.get("takeProfitOrder", {}).get("price")
        want_sl = parsed["SL"]
        want_tp = parsed["TP"]
        missing_sl = current_sl is None
        missing_tp = current_tp is None

        # ---- Pretty-print a single audit line like v1.4.4 used to, so we
        # can visually verify ATR-calculated SL/TP actually propagated into
        # the broker (and weren't ±0.200 / ±1.000 placeholders):
        entry = parsed.get("entry")
        sc_str = ""
        if "sc" in parsed and parsed["sc"] not in (None, ""):
            sc_str = f" sc={parsed['sc']}"
        elif (
            "open_strength_score" in parsed
            and parsed["open_strength_score"] is not None
        ):
            try:
                sc_str = f" sc={float(parsed['open_strength_score']):+.4f}"
            except Exception:
                sc_str = ""
        rk_str = ""
        if ("rk" in parsed and parsed["rk"] not in (None, "")) or (
            parsed.get("open_strength_rank") is not None
        ):
            rk = (
                parsed.get("rk")
                if parsed.get("rk") not in (None, "")
                else parsed.get("open_strength_rank")
            )
            rk_str = f" rk={rk}"
        cur_s = f"SL={current_sl or '—'}"
        cur_t = f"TP={current_tp or '—'}"
        cal_s = f"CALC_SL={want_sl:.5f}"
        cal_t = f"CALC_TP={want_tp:.5f}"
        entry_s = f"entry={entry:.5f}" if entry is not None else "entry=n/a"
        decision = "SKIP(ok)"
        if missing_sl or missing_tp:
            missing_parts = []
            if missing_sl:
                missing_parts.append("SL")
            if missing_tp:
                missing_parts.append("TP")
            decision = "REPAIR(" + "+".join(missing_parts) + ")"
        else:
            if GUARDIAN_REPAIR_DRIFT:
                _sl_diff_ok = (
                    abs(float(current_sl) - float(want_sl)) < 0.0005
                    if not missing_sl
                    else True
                )
                _tp_diff_ok = (
                    abs(float(current_tp) - float(want_tp)) < 0.0005
                    if not missing_tp
                    else True
                )
                if not _sl_diff_ok or not _tp_diff_ok:
                    drift = []
                    if not _sl_diff_ok:
                        drift.append("SL-drift")
                    if not _tp_diff_ok:
                        drift.append("TP-drift")
                    decision = "WILL-REPAIR(" + "+".join(drift) + ")"
                    missing_sl = missing_sl or (not _sl_diff_ok)
                    missing_tp = missing_tp or (not _tp_diff_ok)
            else:
                decision = "OK(ignore-drift)"
        _sl_repair = missing_sl
        _tp_repair = missing_tp
        print(
            f"    T{cid} {inst} {entry_s} | {cur_s} {cur_t}  "
            f"| {cal_s} {cal_t} | {decision}{sc_str}{rk_str}"
        )

        if not (_sl_repair or _tp_repair):
            continue

        print(
            f"      → repairing (trade_id-specific attach: "
            f"SL missing/drifted={_sl_repair}, TP missing/drifted={_tp_repair})"
        )
        if dry_run:
            continue

        try:
            _send_sl = want_sl if _sl_repair else float(current_sl)
            _send_tp = want_tp if _tp_repair else float(current_tp)
            ok = _gated_attach_sltp_by_id(
                trade_id=cid,
                instrument=inst,
                stop_loss=_send_sl,
                take_profit=_send_tp,
                dry_run=False,
                client_request_id=f"GUARD_SLTP_{inst}_T{cid}",
                gate_name="SLTP-GUARDIAN",
            )
            if ok:
                if _sl_repair:
                    report["sl_repaired"] += 1
                if _tp_repair:
                    report["tp_repaired"] += 1
                print(f"      ✅ Repaired T{cid}")
            else:
                report["failed"] += 1
                print(f"      ❌ Repair failed or gate-refused T{cid}")
        except Exception as exc:
            report["failed"] += 1
            print(f"      ❌ Repair exception T{cid}: {exc}")

    print(
        f"  [SL/TP GUARDIAN] Scanned={report['scanned']} "
        f"SL_repaired={report['sl_repaired']} TP_repaired={report['tp_repaired']} "
        f"failed={report['failed']} skipped_manual={report['skipped_manual']}"
    )
    return report


def _print_dxy_reference(global_scores: dict | None = None) -> None:
    """Print DXY reference — try real yfinance first, fallback to homemade proxy."""
    print("\n  === DXY REFERENCE ===")
    real_dxy = None
    try:
        import yfinance as yf

        hist = yf.Ticker("DX-Y.NYB").history(period="3d", interval="1d", timeout=5)
        if len(hist) >= 2:
            latest = hist["Close"].iloc[-1]
            prev = hist["Close"].iloc[-2]
            real_dxy = {
                "value": round(latest, 2),
                "chg_pct": round((latest - prev) / prev * 100, 2),
            }
    except Exception:
        pass

    proxy = None
    if global_scores and "USD" in global_scores:
        usd_score = global_scores["USD"]
        proxy_trend = (
            "STRONG ▲"
            if usd_score > 1.5
            else (
                "MILD ▲"
                if usd_score > 0.3
                else (
                    "NEUTRAL ═"
                    if usd_score > -0.3
                    else "MILD ▼" if usd_score > -1.5 else "STRONG ▼"
                )
            )
        )
        proxy = {"score": usd_score, "trend": proxy_trend}

    if real_dxy:
        print(
            f"  [REAL] yfinance DXY = {real_dxy['value']} ({real_dxy['chg_pct']:+.2f}%)"
        )
    else:
        print("  [REAL] yfinance unavailable (offline or blocked)")
    if proxy:
        print(
            f"  [PROXY] _global_scores['USD'] = {proxy['score']:+.4f} → USD trend: {proxy['trend']}"
        )
    print("  === END DXY ===\n")


def _run_composite_observation(global_scores: dict | None = None) -> None:
    """Run Composite Strength observation — gated, isolated, never fails the runner.

    Spec §13: pure function over a copied snapshot, runs after the existing
    decision path, whole calculation wrapped in try/except, gated by its own
    master switch. No shared mutable state, no writes to anything the
    trading path reads.
    """
    if not _COMPOSITE_AVAILABLE:
        return
    if not global_scores or len(global_scores) < 2:
        return

    master = os.environ.get("COMPOSITE_INDEX_LOG", "off").strip().lower()
    if master not in ("1", "true", "yes", "on"):
        return

    try:
        log_dir = os.environ.get("COMPOSITE_LOG_DIR", "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "composite_observation.jsonl")

        weights_cfg_raw = os.environ.get("COMPOSITE_BASKET_WEIGHTS", "").strip()
        if weights_cfg_raw:
            try:
                weights_cfg = json.loads(weights_cfg_raw)
            except Exception:
                weights_cfg = None
        else:
            weights_cfg = None

        targets_raw = os.environ.get(
            "COMPOSITE_TARGETS", "JPY,USD,EUR,GBP,AUD,CHF"
        ).strip()
        targets = [t.strip() for t in targets_raw.split(",") if t.strip()]
        targets = [t for t in targets if t in global_scores]

        results: dict[str, object | None] = {}
        for target in targets:
            if weights_cfg is None:
                basket_w = {
                    c: 1.0 / (len(_SCORING_CURRENCIES) - 1)
                    for c in _SCORING_CURRENCIES
                    if c != target
                }
            else:
                basket_w = {
                    c: float(weights_cfg[c])
                    for c in weights_cfg
                    if c != target and c in global_scores
                }
                tot = sum(basket_w.values())
                if tot <= 0:
                    basket_w = {
                        c: 1.0 / (len(_SCORING_CURRENCIES) - 1)
                        for c in _SCORING_CURRENCIES
                        if c != target
                    }
                else:
                    basket_w = {c: w / tot for c, w in basket_w.items()}

            cfg = CompositeConfig.build(basket_w, target_code=target)
            obs = compute_composite(global_scores, cfg)
            results[target] = obs

        now_iso = datetime.now(timezone.utc).isoformat()
        results_sorted = sorted(
            [(t, r) for t, r in results.items() if r is not None],
            key=lambda x: x[1].raw_index if x[1] else float("-inf"),
            reverse=True,
        )

        print(
            "\n  ╔══════════════════════════════════════════════════════════════════╗"
        )
        print("  ║   COMPOSITE STRENGTH INDEX  (Observation-only, V1.1)              ║")
        print("  ╠══════════════════════════════════════════════════════════════════╣")
        for t, r in results_sorted:
            line = (
                f"  ║ {t:<4} RawIndex={r.raw_index:+.4f}  "
                f"DirBal={r.directional_balance:>5.1f}  "
                f"Breadth={r.breadth_positive}/{r.breadth_total}  "
                f"Rank={r.rank}/{r.rank_total}  "
                f"z={r.z_research:+.3f}  "
                f"S_{t}={r.target_strength:+.4f}"
            )
            if len(line) > 74:
                line = line[:72] + "═╗"
            else:
                line += "═" * (73 - len(line)) + "║"
            print(line)
        print(
            "  ╚══════════════════════════════════════════════════════════════════╝\n"
        )

        with open(log_path, "a", encoding="utf-8") as f:
            for t, r in results_sorted:
                record = {
                    "ts": now_iso,
                    "target": t,
                    "raw_index": r.raw_index,
                    "directional_balance": r.directional_balance,
                    "gap_score": r.gap_score,
                    "basket_mean": r.basket_mean,
                    "sigma_w": r.basket_dispersion_sigma_w,
                    "breadth_fraction": r.breadth_fraction,
                    "weighted_breadth": r.weighted_breadth,
                    "rank": r.rank,
                    "rank_total": r.rank_total,
                    "z": r.z_research,
                    "target_strength": r.target_strength,
                    "weight_hash": r.weight_hash,
                    "schema_version": r.schema_version,
                    "contributions": [
                        {
                            "c": cc.currency,
                            "w": cc.weight,
                            "g": cc.gap,
                            "C": cc.contribution,
                        }
                        for cc in r.contributions
                    ],
                }
                f.write(json.dumps(record, default=str) + "\n")

        print(f"  [COMPOSITE] appended {len(results_sorted)} record(s) → {log_path}")

    except Exception as exc:
        print(f"  [COMPOSITE] observation failed (non-fatal): {exc}")


def _print_mc_snapshot() -> None:
    """Print Markov-Chain regime snapshot for trade pairs (reference only, no trading decision)."""
    trade_pairs_all = []
    for gcfg in _strategy_groups.values():
        quote = gcfg["quote_ccy"]
        pairs = [
            p
            for p in getattr(_config_bot, "STRENGTH_PAIRS", [])
            if p.endswith(f"_{quote}")
        ]
        trade_pairs_all.extend(pairs)
    trade_pairs_all = list(dict.fromkeys(trade_pairs_all))

    if not trade_pairs_all:
        return

    print("  === MC DAILY REGIME SNAPSHOT ===")
    for pair in trade_pairs_all:
        item = _get_mc_item(pair)
        if item is None:
            print(f"  {pair:10s} | [No MC data]")
            continue
        raw_regime = item.get("regime", "N/A")
        regime = _clean_mc_regime(raw_regime)
        p_up_val = item.get("p_up", item.get("P(UP)"))
        p_down_val = item.get("p_down", item.get("P(DOWN)"))
        price = item.get("current_price", item.get("expected_price", "?"))
        _icon = {
            "STRONG_MOMENTUM": "⚡",
            "CONSOLIDATION": "🔹",
            "NEUTRAL": "🔸",
            "N/A": "❓",
        }.get(regime, "•")
        bias = ""
        if p_up_val is not None and p_down_val is not None:
            try:
                _pu = float(p_up_val)
                _pd = float(p_down_val)
                if _pu > _pd + 1:
                    bias = f"| ▲ UP-bias P(UP)={_pu:.1f}%"
                elif _pd > _pu + 1:
                    bias = f"| ▼ DOWN-bias P(DOWN)={_pd:.1f}%"
                else:
                    bias = f"| NEUTRAL P(UP)={_pu:.1f}% P(DOWN)={_pd:.1f}%"
            except (ValueError, TypeError):
                bias = f"| P(UP)={p_up_val}% P(DOWN)={p_down_val}%"
        print(f"  {pair:10s} | {_icon} {regime:15s} {bias} | last={price}")
    print("  === END MC SNAPSHOT ===\n")


def _clean_mc_regime(raw) -> str:
    if not raw:
        return "NEUTRAL"
    s = str(raw).upper()
    for key in ("STRONG_MOMENTUM", "CONSOLIDATION", "NEUTRAL"):
        if key in s:
            return key
    if "MOMENTUM" in s:
        return "STRONG_MOMENTUM"
    return "NEUTRAL"


def _regime_policy(mc_regime: str) -> str:
    reg = _clean_mc_regime(mc_regime)
    if reg == "CONSOLIDATION":
        return "cautious"
    if reg == "STRONG_MOMENTUM":
        return "aggressive"
    return "normal"


def _get_group_mc_regime(group_pairs: list[str]) -> str:
    """Majority-vote MC regime for a group of pairs."""
    regimes = []
    for pair in group_pairs:
        item = _get_mc_item(pair)
        if item is None:
            continue
        regimes.append(_clean_mc_regime(item.get("regime", "NEUTRAL")))

    if not regimes:
        return "NO_MC_DATA"

    from collections import Counter

    counts = Counter(regimes)
    top_regime, _ = counts.most_common(1)[0]
    return top_regime


def _get_global_mc_regime(all_trade_pairs: list[str]) -> str:
    """Majority-vote MC regime across ALL trade pairs (global risk stance)."""
    return _get_group_mc_regime(all_trade_pairs)


MC_CONSOLIDATION_STRENGTH_HURDLE = 0.30
MC_CONSOLIDATION_DISABLE_OVERRIDE = True
MC_CONSOLIDATION_SL_WIDEN_FACTOR = 1.2
MC_AGGRESSIVE_SL_NARROW_FACTOR = 0.9

MC_CONSOLIDATION_MAX_POSITIONS = getattr(
    _config_bot, "MC_MAX_POSITIONS_CONSOLIDATION", 1
)
MC_NEUTRAL_MAX_POSITIONS = getattr(_config_bot, "MC_MAX_POSITIONS_NEUTRAL", 2)
MC_STRONG_MOMENTUM_MAX_POSITIONS = getattr(
    _config_bot, "MC_MAX_POSITIONS_AGGRESSIVE", 3
)

# ── 震荡趋势（实时 ER）闸参数（2026-12-17）──
# 由 _CHOPPY_TREND_SPEC 在 import 早期写入 _config_bot；此处读取为模块常量。
CHOPPY_TREND_ENABLED = bool(getattr(_config_bot, "CHOPPY_TREND_ENABLED", False))
CHOPPY_TREND_LOOKBACK_BARS = int(
    getattr(_config_bot, "CHOPPY_TREND_LOOKBACK_BARS", 20)
)
CHOPPY_TREND_ER_MAX = float(getattr(_config_bot, "CHOPPY_TREND_ER_MAX", 0.35))
CHOPPY_TREND_D_MIN = float(getattr(_config_bot, "CHOPPY_TREND_D_MIN", 1.0))
CHOPPY_TREND_STRENGTH_HURDLE = float(
    getattr(_config_bot, "CHOPPY_TREND_STRENGTH_HURDLE", 0.50)
)
CHOPPY_TREND_SL_WIDEN_FACTOR = float(
    getattr(_config_bot, "CHOPPY_TREND_SL_WIDEN_FACTOR", 1.4)
)
CHOPPY_TREND_DISABLE_OVERRIDE = bool(
    getattr(_config_bot, "CHOPPY_TREND_DISABLE_OVERRIDE", True)
)

ENABLE_MC_CONFLICT_CHECK = getattr(_config_bot, "ENABLE_MC_CONFLICT_CHECK", True)
ENABLE_MC_CONFLICT_BLOCK = getattr(_config_bot, "ENABLE_MC_CONFLICT_BLOCK", False)
ENABLE_MC_CONFLICT_BLOCK_MODERATE = getattr(
    _config_bot, "ENABLE_MC_CONFLICT_BLOCK_MODERATE", False
)
MC_CONFLICT_PROB_THRESHOLD = getattr(_config_bot, "MC_CONFLICT_PROB_THRESHOLD", 0.52)
MC_CONFLICT_SEVERE_THRESHOLD = getattr(
    _config_bot, "MC_CONFLICT_SEVERE_THRESHOLD", 0.58
)

# ── MC 历史趋势闸（2026-12-03）──
# 单日快照给"水平"，序列给"拐头"。见 _fetch_mc_history_trend()。
MC_HISTORY_ENABLE = getattr(_config_bot, "MC_HISTORY_ENABLE", True)
MC_HISTORY_WINDOW_DAYS = int(getattr(_config_bot, "MC_HISTORY_WINDOW_DAYS", 5))
MC_HISTORY_PROB_DELTA_PCT = getattr(_config_bot, "MC_HISTORY_PROB_DELTA_PCT", 1.0)
MC_HISTORY_ENFORCE_BLOCK = getattr(_config_bot, "MC_HISTORY_ENFORCE_BLOCK", False)

_MC_CACHE: dict = {}
# cycle 内按 pair 缓存：{normalized_pair: {day: {p_up, p_down, ann_drift_pct}}}
_MC_HISTORY_CACHE: dict = {}
# cycle 内按 pair 缓存震荡趋势（实时 ER）检测结果：{PAIR: (is_choppy, reason, metrics)}
_CHOPPY_CACHE: dict = {}

# LOTS MANAGEMENT (Item 1): once-per-cycle MC probability index keyed by the
# MC snapshot key (e.g. "USDJPY=X").  Populated in run_cycle(); read in
# _execute_single_signal() for shrink-only entry sizing.  Empty → fail-closed.
_PROB_INDEX: dict = {}


def _get_mc_item(pair: str) -> dict | None:
    global _MC_CACHE
    if pair in _MC_CACHE:
        return _MC_CACHE[pair]
    try:
        from get_mc_data import get_mc_data
    except ImportError as exc:
        # P0 (2026-11-30): previously silent; now surface why regime data is absent.
        print(f"  [MC] {pair} unavailable: get_mc_data import failed: {exc}")
        return None
    try:
        # Absolute cache dir: cron may start from HOME, where the relative
        # "mc_results" dir does not exist. debug=True keeps fetch diagnostics
        # on stderr without changing the fail-closed return contract.
        mc = get_mc_data(
            timeframe="D",
            date_val="latest",
            pair=pair,
            local_dir=str(PROJECT_ROOT / "mc_results"),
            debug=True,
        )
        if mc and isinstance(mc, list) and mc:
            item = mc[0]
        elif isinstance(mc, dict) and mc.get("pairs"):
            item = mc["pairs"][0]
        else:
            item = None
        if item is not None:
            _MC_CACHE[pair] = item
        else:
            print(f"  [MC] {pair} unavailable: empty MC payload (NO_MC_DATA)")
        return item
    except Exception as exc:
        # P0 (2026-11-30): RuntimeError from get_mc_data (network failed AND no
        # local file) was swallowed silently; log reason, still return None.
        print(
            f"  [MC] {pair} unavailable: {type(exc).__name__}: "
            f"{str(exc)[:160]}"
        )
        return None


def _load_mc_cache(trade_pairs: list[str]) -> None:
    global _MC_CACHE
    _MC_CACHE.clear()
    _CHOPPY_CACHE.clear()
    for pair in trade_pairs:
        _get_mc_item(pair)
    if _MC_CACHE:
        print(f"  [MC] Cached {len(_MC_CACHE)}/{len(trade_pairs)} trade pairs")


def _fetch_mc_direction_prob(pair: str) -> dict | None:
    item = _get_mc_item(pair)
    if item is None:
        return None
    p_up = item.get("p_up", item.get("P(UP)"))
    p_down = item.get("p_down", item.get("P(DOWN)"))
    if p_up is None or p_down is None:
        return None
    try:
        return {
            "p_up": float(p_up) / 100.0 if float(p_up) > 1.5 else float(p_up),
            "p_down": float(p_down) / 100.0 if float(p_down) > 1.5 else float(p_down),
        }
    except (ValueError, TypeError):
        return None


def _normalize_mc_pair(pair: str) -> str:
    return str(pair).upper().replace("=X", "").replace("=", "").replace("_", "")


def _load_mc_history_series(pair: str) -> dict:
    """近 N 日 MC 日线序列 {day: {"p_up","p_down","ann_drift_pct"}}（按日升序）。

    合并两类落盘快照：per-pair（mc_D_<PAIR>_*.json）与 all_pairs（mc_D_all_pairs_*.json）；
    同日多份取时间戳最新者。cycle 内按 pair 缓存，避免重复读盘。
    """
    key = _normalize_mc_pair(pair)
    if key in _MC_HISTORY_CACHE:
        return _MC_HISTORY_CACHE[key]
    series: dict = {}
    mc_dir = PROJECT_ROOT / "mc_results"
    try:
        names = os.listdir(mc_dir)
    except OSError as exc:
        print(f"  [MC HIST] {pair} history scan failed: {exc}")
        _MC_HISTORY_CACHE[key] = series
        return series

    pat = re.compile(r"^mc_D_(.+?)_(\d{8})_(\d{4})\.json$")
    for name in names:
        m = pat.match(name)
        if not m:
            continue
        tag, day_raw, tm = m.group(1), m.group(2), m.group(3)
        is_self = tag == key
        is_all = tag == "all_pairs"
        if not (is_self or is_all):
            continue
        try:
            with open(mc_dir / name, "r") as f:
                data = json.load(f)
        except Exception:
            continue
        item = None
        if is_all:
            results = data.get("results") if isinstance(data, dict) else None
            if isinstance(results, dict):
                for k, v in results.items():
                    if _normalize_mc_pair(k) == key:
                        item = v
                        break
        elif isinstance(data, dict):
            item = data
        if not isinstance(item, dict):
            continue
        p_up = item.get("p_up", item.get("p_up_pct"))
        if p_up is None:
            continue
        day = f"{day_raw[:4]}-{day_raw[4:6]}-{day_raw[6:]}"
        rec_day = str(item.get("date") or day)
        try:
            p_up_f = float(p_up)
            p_down_f = float(
                item.get("p_down", item.get("p_down_pct", 100.0 - p_up_f))
            )
        except (ValueError, TypeError):
            continue
        prev = series.get(rec_day)
        if prev is None or tm >= prev["_tm"]:
            series[rec_day] = {
                "_tm": tm,
                "p_up": p_up_f,
                "p_down": p_down_f,
                "ann_drift_pct": item.get("ann_drift_pct"),
            }
    for rec in series.values():
        rec.pop("_tm", None)
    _MC_HISTORY_CACHE[key] = series
    return series


def _fetch_mc_history_trend(pair: str) -> dict | None:
    """近窗口 MC 一阶变化：Δp_up / Δp_down / Δdrift（相对 N 个交易日前的快照）。

    数据不足（可用交易日 < N+1）→ None（fail-open，退回纯当日快照逻辑）。
    交易日连续性护栏：base 快照必须落在 cur 之前 N+4 个日历日内，否则说明历史有
    缺口（稀疏快照），退化为 fail-open——宁可不算，也不拿"2 个月前的点"当"5 日前的点"。
    """
    if not MC_HISTORY_ENABLE:
        return None
    series = _load_mc_history_series(pair)
    days = sorted(series.keys())
    n = max(1, int(MC_HISTORY_WINDOW_DAYS))
    if len(days) < n + 1:
        return None
    try:
        base_gap = (
            datetime.strptime(days[-1], "%Y-%m-%d")
            - datetime.strptime(days[-1 - n], "%Y-%m-%d")
        ).days
    except ValueError:
        return None
    if base_gap > n + 4:
        return None
    cur, base = series[days[-1]], series[days[-1 - n]]
    drift_cur, drift_base = cur.get("ann_drift_pct"), base.get("ann_drift_pct")
    ddrift = None
    if drift_cur is not None and drift_base is not None:
        try:
            ddrift = float(drift_cur) - float(drift_base)
        except (ValueError, TypeError):
            ddrift = None
    return {
        "days_available": len(days),
        "window": n,
        "base_day": days[-1 - n],
        "cur_day": days[-1],
        "dp_up": cur["p_up"] - base["p_up"],
        "dp_down": cur["p_down"] - base["p_down"],
        "ddrift": ddrift,
    }


def _check_mc_direction_conflict(signals: list[dict]) -> list[dict]:
    if not ENABLE_MC_CONFLICT_CHECK:
        return signals
    if not signals:
        return signals
    remaining = []
    for s in signals:
        pair = s.get("pair")
        action = s.get("action", "").upper()
        mc_probs = _fetch_mc_direction_prob(pair)
        if not mc_probs:
            s["mc_conflict"] = None
            remaining.append(s)
            continue
        p_up = mc_probs["p_up"]
        p_down = mc_probs["p_down"]
        if action == "BUY":
            signal_prob = p_up
            reverse_prob = p_down
            reverse_dir = "DOWN"
        elif action == "SELL":
            signal_prob = p_down
            reverse_prob = p_up
            reverse_dir = "UP"
        else:
            s["mc_conflict"] = None
            remaining.append(s)
            continue
        s["mc_signal_prob"] = signal_prob
        s["mc_reverse_prob"] = reverse_prob
        if reverse_prob >= MC_CONFLICT_SEVERE_THRESHOLD:
            s["mc_conflict"] = "SEVERE"
            print(
                f"  [MC CONFLICT] {action} {pair} | Signal-P={signal_prob*100:.1f}% vs "
                f"MC-P={reverse_prob*100:.1f}%({reverse_dir}) [SEVERE]"
            )
            if ENABLE_MC_CONFLICT_BLOCK:
                print(f"    🚫 BLOCKED: MC CONFLICT {pair} (SEVERE, BLOCK=True)")
                continue
        elif reverse_prob >= MC_CONFLICT_PROB_THRESHOLD:
            s["mc_conflict"] = "MODERATE"
            print(
                f"  [MC CONFLICT] {action} {pair} | Signal-P={signal_prob*100:.1f}% vs "
                f"MC-P={reverse_prob*100:.1f}%({reverse_dir}) [MODERATE]"
            )
            if ENABLE_MC_CONFLICT_BLOCK and ENABLE_MC_CONFLICT_BLOCK_MODERATE:
                print(
                    f"    🚫 BLOCKED: MC CONFLICT {pair} (MODERATE, BLOCK + MODERATE_BLOCK=True)"
                )
                continue
        else:
            s["mc_conflict"] = None

        # ── MC 历史趋势前置条件（2026-12-03）──
        # 当日快照无冲突时，再看近 N 日反向概率是否在"拐头走强"：单点给水平，
        # 序列给拐头。命中 → 升级为 MODERATE_HISTORY（默认仅标记 + 日志）。
        if s.get("mc_conflict") is None:
            hist = _fetch_mc_history_trend(pair)
            if hist is not None:
                s["mc_hist_dp_up"] = round(hist["dp_up"], 2)
                s["mc_hist_d_drift"] = (
                    round(hist["ddrift"], 2) if hist["ddrift"] is not None else None
                )
                rev_delta = hist["dp_up"] if action == "SELL" else hist["dp_down"]
                if rev_delta >= MC_HISTORY_PROB_DELTA_PCT:
                    s["mc_conflict"] = "MODERATE_HISTORY"
                    _dr = (
                        f"{hist['ddrift']:+.2f}" if hist["ddrift"] is not None else "n/a"
                    )
                    print(
                        f"  [MC HIST] {action} {pair} | 反向概率{hist['window']}日 "
                        f"{rev_delta:+.1f}pt (Δp_up={hist['dp_up']:+.1f}, "
                        f"Δdrift={_dr}) [{hist['base_day']}→{hist['cur_day']}]"
                    )
                    if MC_HISTORY_ENFORCE_BLOCK:
                        print(
                            f"    🚫 BLOCKED: MC HISTORY 拐头 {pair} "
                            f"(ENFORCE_BLOCK=True)"
                        )
                        continue
        remaining.append(s)
    return remaining


def _apply_mc_gate(signals: list[dict], mc_regime: str, quote_ccy: str) -> list[dict]:
    """Filter/adjust signals based on MC regime."""
    signals = _check_mc_direction_conflict(signals)
    if mc_regime in ("NO_MC_DATA", "NEUTRAL", None):
        return signals

    mode = _regime_policy(mc_regime)

    if mode == "aggressive":
        # Part D.5.4 — STRONG_MOMENTUM anti-whipsaw guard:
        # Previously aggressive mode multiplied SL distance by the
        # (misleadingly named) MC_AGGRESSIVE_SL_NARROW_FACTOR = 0.9, which
        # actually *narrowed* the SL and self-swept positions out of strong
        # trends (the exact opposite of the user's "别自扫 SL" rule).  We
        # now leave the SL distance alone in aggressive mode so the
        # strategy-computed ATR-based band remains valid; also update the
        # banner to reflect current (non-tightening) behaviour.
        print(
            f"  [MC GATE] {quote_ccy} → STRONG_MOMENTUM → all signals pass, "
            "SL = baseline (anti-whipsaw ×1.0, no tighten)"
        )
        _widen_sl(signals, 1.0)
        return signals

    if mode == "cautious":
        print(
            f"  [MC GATE] {quote_ccy} → CONSOLIDATION → strength hurdle ≥ {MC_CONSOLIDATION_STRENGTH_HURDLE}, "
            f"override={'DISABLED' if MC_CONSOLIDATION_DISABLE_OVERRIDE else 'allowed'}, "
            f"SL ×{MC_CONSOLIDATION_SL_WIDEN_FACTOR}"
        )
        filtered = []
        for s in signals:
            if MC_CONSOLIDATION_DISABLE_OVERRIDE and s.get("is_override"):
                print(f"    🚫 DROP OVERRIDE {s['action']} {s['pair']} (consolidation)")
                continue
            if abs(s.get("strength_score", 0)) < MC_CONSOLIDATION_STRENGTH_HURDLE:
                print(
                    f"    🚫 DROP {s['action']} {s['pair']} strength={abs(s.get('strength_score',0)):.3f} < "
                    f"{MC_CONSOLIDATION_STRENGTH_HURDLE} (consolidation hurdle)"
                )
                continue
            filtered.append(s)
        _widen_sl(filtered, MC_CONSOLIDATION_SL_WIDEN_FACTOR)
        return filtered

    return signals


def _widen_sl(signals: list[dict], factor: float) -> None:
    """Narrow/widen SL in-place."""
    for s in signals:
        if "stop_loss" in s and "entry" in s:
            entry = s["entry"]
            sl = s["stop_loss"]
            pip_dist = abs(entry - sl)
            new_pip = pip_dist * factor
            direction = s["action"]
            if direction == "BUY":
                s["stop_loss"] = round(entry - new_pip, 5)
            else:
                s["stop_loss"] = round(entry + new_pip, 5)
            if "take_profit" in s and entry != sl:
                rr_old = abs(entry - s["take_profit"]) / pip_dist if pip_dist else 0
                new_tp_dist = new_pip * rr_old
                s["take_profit"] = round(
                    entry + new_tp_dist if direction == "BUY" else entry - new_tp_dist,
                    5,
                )


# ── 震荡趋势（实时 ER）闸（2026-12-17）───────────────────────────────
# 用户观察：盘整之外还有「震荡上/下行」——价格确有方向性位移但路径低效，
# 最易两头打 SL / 抓不住延续。用日线实时 Kaufman ER 识别（ER 低 + 确有位移），
# 命中后按严于 CONSOLIDATION 的方式谨慎处理（禁 override + 提高强度门槛 +
# 放宽 SL），但不整体跳过。
def _is_choppy_pair(pair: str) -> tuple[bool, str, dict]:
    """按 pair 缓存本周期 ER 检测结果（≈一次网络取数/周期）。"""
    key = str(pair).upper()
    if key in _CHOPPY_CACHE:
        return _CHOPPY_CACHE[key]
    try:
        from utils import range_detector as _rd

        res = _rd.is_choppy_trend(
            pair,
            lookback_bars=CHOPPY_TREND_LOOKBACK_BARS,
            er_max=CHOPPY_TREND_ER_MAX,
            d_min=CHOPPY_TREND_D_MIN,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"  [CHOPPY] {pair} detect failed (non-fatal): {exc}")
        res = (False, f"detect error: {exc}", {})
    _CHOPPY_CACHE[key] = res
    return res


def _apply_choppy_trend_gate(signals: list[dict], quote_ccy: str) -> list[dict]:
    """震荡趋势 → 比 CONSOLIDATION 更谨慎但不跳过。"""
    if not CHOPPY_TREND_ENABLED or not signals:
        return signals

    filtered: list[dict] = []
    hits: dict = {}
    for s in signals:
        pair = s.get("pair", "")
        choppy, reason, _metrics = _is_choppy_pair(pair)
        if not choppy:
            filtered.append(s)
            continue
        hits[pair] = reason
        if CHOPPY_TREND_DISABLE_OVERRIDE and s.get("is_override"):
            print(f"    🚫 DROP OVERRIDE {s['action']} {pair} (choppy trend)")
            continue
        if abs(s.get("strength_score", 0)) < CHOPPY_TREND_STRENGTH_HURDLE:
            print(
                f"    🚫 DROP {s['action']} {pair} "
                f"strength={abs(s.get('strength_score', 0)):.3f} < "
                f"{CHOPPY_TREND_STRENGTH_HURDLE} (choppy hurdle)"
            )
            continue
        filtered.append(s)

    if hits:
        print(
            f"  [CHOPPY GATE] {quote_ccy} → 震荡趋势 {sorted(hits)} → "
            f"strength hurdle ≥ {CHOPPY_TREND_STRENGTH_HURDLE}, "
            f"override={'DISABLED' if CHOPPY_TREND_DISABLE_OVERRIDE else 'allowed'}, "
            f"SL ×{CHOPPY_TREND_SL_WIDEN_FACTOR}"
        )
        for _p, _r in hits.items():
            print(f"    · {_p}: {_r}")
        _widen_sl(filtered, CHOPPY_TREND_SL_WIDEN_FACTOR)
    return filtered


# ==========================================
# Load strategy and run per group
# ==========================================

_strategy_groups = _config_bot.STRATEGY_GROUPS
_pip_map = _config_bot.PIP_SIZE_BY_QUOTE


def _apply_unified_universe_28() -> bool:
    """统一 28 对 universe：扩展 STRENGTH_PAIRS + 自动补齐报价货币分组。

    仅当 ``UNIFIED_28_ENABLED`` 为真时生效。做法（最小侵入，复用既有链路）：
      1. 把 mc_data.yml 的 28 对里、当前 STRENGTH_PAIRS 缺的对补齐（就地扩展，
         因而 config / config_bot / strategy_helpers 三处引用同步可见）；
      2. 为「有交易对但缺分组」的报价货币补建 group（tag_prefix={QUOTE}-STRENGTH，
         与既有 JPY/USD/CHF 组同构），从而复用同一条 tag 归属 / 敞口 / 净帽链路。

    这样《直盘/交叉盘》概念即被抹平：28 对统一由 build_strength_matrix 打分、
    经各组生成信号后，再由 _pick_global_basket 做全局择优。
    任何异常都被吞掉 → 保持原 12 对行为（fail-safe）。
    """
    try:
        from utils import unified_universe as _uu

        _universe = _uu.universe_28()
        if not _universe:
            print("[UNIFIED28] universe unavailable (mc_data.yml) → keep 12-pair universe")
            return False
        _extra, _new_groups = _uu.expand_universe(
            _config.STRENGTH_PAIRS, _strategy_groups
        )
        if _extra:
            _config.STRENGTH_PAIRS.extend(_extra)
        for _gname, _gcfg in _new_groups.items():
            _strategy_groups.setdefault(_gname, dict(_gcfg))
        print(
            f"[UNIFIED28] ENABLED | universe={len(_universe)} pairs | "
            f"STRENGTH_PAIRS {len(_universe) - len(_extra)}→{len(_config.STRENGTH_PAIRS)} "
            f"(+{len(_extra)})"
        )
        if _extra:
            print(f"[UNIFIED28] added pairs: {sorted(_extra)}")
        if _new_groups:
            print(f"[UNIFIED28] added quote-ccy groups: {sorted(_new_groups)}")
        print(f"[UNIFIED28] groups now: {sorted(_strategy_groups.keys())}")
        return True
    except Exception as _u28_exc:  # noqa: BLE001
        print(
            f"[UNIFIED28] disabled this run (non-fatal): "
            f"{type(_u28_exc).__name__}: {_u28_exc}"
        )
        return False


_UNIFIED_28_ACTIVE = (
    bool(_env_or_config("UNIFIED_28_ENABLED", False, value_type=bool))
    and _apply_unified_universe_28()
)
print(
    f"[CONFIG] UNIFIED_28_ENABLED = "
    f"{bool(_env_or_config('UNIFIED_28_ENABLED', False, value_type=bool))} "
    f"(active={_UNIFIED_28_ACTIVE})"
)

# Derive "instruments" mapping for each strategy group from STRENGTH_PAIRS.
# config_bot.STRATEGY_GROUPS only defines quote_ccy/tag_prefix — the actual
# pair list must be resolved at module load time so Gate 1 rank-comparison
# and _execute_single_signal _open_strength_rank work correctly.
for _gn, _gcfg in _strategy_groups.items():
    _q = _gcfg.get("quote_ccy")
    if _q and not _gcfg.get("instruments"):
        _pairs = [
            p
            for p in getattr(_config_bot, "STRENGTH_PAIRS", []) or []
            if str(p).endswith(f"_{_q}")
        ]
        # run.env pair-subsetting: blacklist-style (keep all auto-derived,
        # remove those the operator explicitly opted-out of via
        # JPY_SKIP_PAIRS="pair1,pair2" in run.env / shell env).
        # Only applied to the JPY group today (per user instruction: no NZD/CAD
        # expansions; only shrink the JPY group universe without touching
        # config_bot_v3 source files).
        #
        # NOTE on validation timing: unknown-pair and all-skipped validation are
        # intentionally deferred to _run_single_group() because here at module
        # load time we still don't know dry_run vs --live.  In _run_single_group
        # the unknown policy can be mode-sensitive (dry_run => WARN loudly;
        # live => ABORT JPY group signal generation).
        if _gn == "JPY" and _JPY_SKIP_PAIRS_APPLY:
            _auto_set = set(_pairs)
            _matched = sorted(_JPY_SKIP_PAIRS_APPLY & _auto_set)
            _kept = [p for p in _pairs if p not in _JPY_SKIP_PAIRS_APPLY]
            print(
                f"[CONFIG] JPY pair universe: auto={sorted(_auto_set)} "
                f"minus SKIP={_matched} "
                f"→ effective={sorted(_kept)}"
                + (
                    "  (unknown pair validation deferred to group-run — depends on --dry-run)"
                    if _JPY_SKIP_PAIRS_APPLY - _auto_set
                    else ""
                )
            )
            _pairs = _kept
        _gcfg["instruments"] = {p: {} for p in _pairs}
# Base net-cap — resolved once per process start via run.env/config.
# The actual effective cap is further adjusted in main() based on
# GLOBAL_MAX_GAP + MC regime so extreme-momentum runs are allowed to
# expand to 4 while consolidation periods are pinned to base.
#
# 2026-12-17：boost 上限 3→4，run.env BASE 2→3（用户决策「提高上限 3→4」）。
#   CROSS_MAX_NET_PER_CCY=3   # BASE; boost logic lifts to 4 under
#                              STRONG_MOMENTUM / NEUTRAL+gap / STRONG_GAP synthetic mc.
#     NEUTRAL + gap<1.8 → base=3
#     NEUTRAL + gap≥1.8 → 3→4 (boost) then +1 (STRONG_GAP) = 5
#     STRONG_MOMENTUM   → 3→4 (boost)
#   If you set BASE≥4, the base meets/exceeds the boost ceiling 4
#   (i.e. the "boosted" behaviour becomes the floor, which kills differentiation).
_CROSS_NET_CAP_BASE = _env_or_config("CROSS_MAX_NET_PER_CCY", 2, value_type=int)
_cross_net_cap = _CROSS_NET_CAP_BASE

# Part B — OVERRIDE priority channel.
# OVERRIDE signals (dominance-ratio extreme) get a dedicated entry slot
# independent of the general MC-driven position cap, but always remain
# subject to net-exposure / idempotency / SL-TP risk controls.
# The per-cycle ceiling avoids consecutive overrides overwhelming the
# basket allocation in a single 1h sweep.
OVERRIDE_MAX_PER_CYCLE = 1

GUARDIAN_REPAIR_DRIFT = _env_or_config("GUARDIAN_REPAIR_DRIFT", False, value_type=bool)
print(f"[CONFIG] GUARDIAN_REPAIR_DRIFT = {GUARDIAN_REPAIR_DRIFT}")

OVERRIDE_MAX_OPEN = _env_or_config("OVERRIDE_MAX_OPEN", 0, value_type=int)

_IS_LIVE = os.environ.get("OANDA_ENV", "practice").lower() in ("live", "real")
_MAX_OPEN_POSITIONS = getattr(_config_bot, "MC_MAX_POSITIONS_NEUTRAL", 2)

# ---- MC REGIME → 最小仓位 / 网格补仓（run.env 软开关, 无条件生效）--------
# MIN_LOT_STRONG_ENABLED=true  → 启用新开仓 regime 分档和满足门槛的老仓网格补仓
# MIN_LOT_STRONG_ENABLED=false → 整条规则休眠
# 老仓补仓还要求本轮有同 pair、同方向的有效策略信号；旧阶梯不再生效。
_MC_MIN_POS_ENABLED = bool(
    _env_or_config("MIN_LOT_STRONG_ENABLED", False, value_type=bool)
)
# 最小单笔手数（live=1 / demo=×1000）——run_cycle() 里按当前环境重新解析。
_MC_MIN_LOT = 1
_MC_LOT_LADDER_MULT = (1, 2, 4, 8)

# ---- MC-TOPUP 补仓网格 & 最小持仓门槛（run.env 软开关, 无条件生效）----------
# MIN_POSITION_HOLD_MIN：老仓持仓未满该分钟数 → 不加仓（避免逐轮迅速堆满）。
# MC_TOPUP_COOLDOWN_MIN：距该 pair 上次补仓不足该分钟数 → 不加仓（补仓冷却）。
# MC_TOPUP_SPLIT_RATIOS：补仓网格分割比例（相对名义手数 _EFFECTIVE_LOTS，
#   四舍五入取整 → 升序去重格子）。默认 0.125/0.25/0.5/1.0 → lots=10 得 (1,3,5,10)。
# run_cycle() 里按 run.env > config_bot > 默认 重新解析。
_MC_MIN_HOLD_MIN = 120
_MC_TOPUP_COOLDOWN_MIN = 120
_MC_TOPUP_SPLIT_RATIOS: tuple[float, ...] = (0.125, 0.25, 0.5, 1.0)

# ---- MC-TOPUP cap guard mode（run.env 软开关；默认 off）--------------------
# MC_TOPUP_CAP_GUARD=off|shadow|enforce
#   off     : 无 cap 行为变化；不额外读 broker（默认）
#   shadow  : 对通过全部资格检查的候选计算 would-block，仅记录（JSONL）不阻断
#   enforce : 命中 cap 即阻断该 pair 下单（须 Owner 单独批准；见 Stage 4）
# 非法值 → 大声告警并回退 off（不使调度器崩溃）。
_MC_TOPUP_CAP_GUARD_VALID = ("off", "shadow", "enforce")
_MC_TOPUP_CAP_GUARD_DEFAULT = "off"


def _resolve_mc_topup_cap_guard() -> str:
    """解析 MC_TOPUP_CAP_GUARD：run.env > config > 默认 off；非法值回退 off。"""
    raw = _env_or_config("MC_TOPUP_CAP_GUARD", _MC_TOPUP_CAP_GUARD_DEFAULT)
    mode = str(raw).strip().lower()
    if mode in _MC_TOPUP_CAP_GUARD_VALID:
        return mode
    print(
        f"[CONFIG] WARNING: MC_TOPUP_CAP_GUARD={raw!r} is invalid "
        f"(expected off|shadow|enforce) — falling back to 'off'"
    )
    return _MC_TOPUP_CAP_GUARD_DEFAULT


_MC_TOPUP_CAP_GUARD = _resolve_mc_topup_cap_guard()

# ---- Step 3a: read-only Router shadow（run.env 软开关；默认 off）-------------
# ROUTER_SHADOW=true 时，在 _pick_global_basket 之后调用「只看不做」的影子桥，
# 记录路由层评分前端与篮子执行器的对比（JSONL）。它不改任何订单/状态，且任何
# 异常都被吞掉——执行层绝不受影响。
_ROUTER_SHADOW_ENABLED = _ee_bool("ROUTER_SHADOW", False)


def _resolve_min_lot() -> int:
    """最小单笔手数：run.env MIN_LOT_LIVE/DEMO > 代码默认（live=1 / demo=1000）。"""
    is_live = os.environ.get("OANDA_ENV", "practice").lower() in ("live", "real")
    env_key = "MIN_LOT_LIVE" if is_live else "MIN_LOT_DEMO"
    default = 1 if is_live else 1000
    try:
        return max(1, int(_env_or_config(env_key, default, value_type=int)))
    except Exception:
        return default


def _regime_tier_units(mc_regime: str, min_lot: int, max_lots: int) -> int:
    """regime 目标档手数：CONSOLIDATION=最小 / NEUTRAL=最小×2 / STRONG_MOMENTUM=最大。"""
    reg = _clean_mc_regime(mc_regime)
    try:
        _min = max(1, int(min_lot))
        _max = max(1, int(max_lots))
    except Exception:
        return 1
    if reg == "CONSOLIDATION":
        return max(1, min(_min, _max))
    if reg == "NEUTRAL":
        return max(1, min(_min * 2, _max))
    # STRONG_MOMENTUM / 未知 → 最大仓位档
    return _max


def _netcap_should_boost(global_mc: str, max_gap: float) -> bool:
    """CROSS_MAX_NET_PER_CCY 提额资格（2026-11-30 Task 2）。

    注意必须用**原始 regime 标签**判定，不能走 ``_clean_mc_regime``：
    该函数把 ``NO_MC_DATA`` / 空值都归一为 NEUTRAL，会让"数据缺失"
    被误读成"中性可提额"。规则：
      - STRONG_MOMENTUM：直接提；
      - NEUTRAL：横截面 gap ≥ 1.8 才提；
      - NO_MC_DATA / CONSOLIDATION / 空 / 其它：不提（数据缺席 ≠ 风险偏好）。
    """
    raw = str(global_mc or "").strip().upper()
    if raw == "STRONG_MOMENTUM":
        return True
    if raw != "NEUTRAL":
        return False
    try:
        return float(max_gap) >= 1.8
    except (TypeError, ValueError):
        return False


def _next_ladder_units(cur_units: int, min_lot: int, cap_units: int) -> int | None:
    """严格大于 cur_units 的下一阶梯手数（最小仓位 × 1/2/4/8），并按 cap_units 封顶。

    已到顶或无可升 → None（调用方据此不再加仓）。
    """
    try:
        cur = int(cur_units)
        floor = max(1, int(min_lot))
        cap = max(1, int(cap_units))
    except Exception:
        return None
    if cur >= cap:
        return None
    for mult in _MC_LOT_LADDER_MULT:
        lvl = floor * mult
        if lvl > cur:
            return min(lvl, cap)
    return None


def _first_entry_units_fallback() -> int:
    """首仓基准缺失（无历史 tag/comment）时的回退值 = ``LIVE_LOT_SIZE``。

    读取 run.env ``LIVE_LOT_SIZE`` / ``DEMO_LOT_SIZE``（按当前环境）→ config_bot
    默认。刻意忽略 CLI --lots：本回退代表"配置的名义首仓手数"，与补仓规则
    v3.1 的"无历史回退 LIVE_LOT_SIZE"约定一致。
    """
    is_live = os.environ.get("OANDA_ENV", "practice").lower() in ("live", "real")
    key = "LIVE_LOT_SIZE" if is_live else "DEMO_LOT_SIZE"
    default = 10 if is_live else 1000
    try:
        return max(1, int(_env_or_config(key, default, value_type=int)))
    except Exception:
        return default


def _resolve_min_hold_min() -> int:
    """补仓最小持仓时长（分钟）：run.env MIN_POSITION_HOLD_MIN > config_bot > 120。

    ≤0 = 关闭该门槛（允许立即补仓）。
    """
    try:
        return max(0, int(_ee_int("MIN_POSITION_HOLD_MIN", 120)))
    except Exception:
        return 120


def _resolve_topup_cooldown_min() -> int:
    """补仓冷却时长（分钟）：run.env MC_TOPUP_COOLDOWN_MIN > config_bot > 120。

    距该 pair 上次补仓（持仓 comment `tu=`）不足该时长 → 不加仓。≤0 = 关闭。
    """
    try:
        return max(0, int(_ee_int("MC_TOPUP_COOLDOWN_MIN", 120)))
    except Exception:
        return 120


def _resolve_topup_split_ratios() -> tuple[float, ...]:
    """补仓网格分割比例（相对名义手数）：run.env > config_bot > 默认 (0.125,0.25,0.5,1.0)。

    run.env 格式：逗号/分号分隔（如 ``0.125,0.25,0.5,1.0``）。合法值须 > 0；
    个别非法值忽略，全部非法 → 回退 config_bot / 默认。
    """
    _default = (0.125, 0.25, 0.5, 1.0)
    raw = _ENV_LOADED_KEYS.get("MC_TOPUP_SPLIT_RATIOS")
    if raw is None:
        raw = os.environ.get("MC_TOPUP_SPLIT_RATIOS")
    if raw is not None and str(raw).strip() != "":
        vals: list[float] = []
        for p in str(raw).replace(";", ",").split(","):
            p = p.strip()
            if not p:
                continue
            try:
                v = float(p)
            except (TypeError, ValueError):
                print(f"[CONFIG] WARNING: MC_TOPUP_SPLIT_RATIOS token {p!r} ignored (not a float)")
                continue
            if v > 0:
                vals.append(v)
            else:
                print(f"[CONFIG] WARNING: MC_TOPUP_SPLIT_RATIOS token {p!r} ignored (must be > 0)")
        if vals:
            return tuple(vals)
        print(
            f"[CONFIG] WARNING: MC_TOPUP_SPLIT_RATIOS={raw!r} has no valid token — using default"
        )
    cfg_vals = getattr(_config_bot, "MC_TOPUP_SPLIT_RATIOS", _default)
    try:
        out = tuple(float(v) for v in cfg_vals if float(v) > 0)
        return out or _default
    except Exception:
        return _default


def _topup_grid_levels(lots: int, ratios) -> list[int]:
    """补仓网格格子（升序去重）：``lots × 比例`` 四舍五入取整（half-up），至少 1。

    以 lots=10、比例 (0.125,0.25,0.5,1.0) 为例 → (1,3,5,10)；lots=8 → (1,2,4,8)。
    最高格恒等于 ``lots``（满格）。
    """
    try:
        _lots = max(1, int(lots))
    except Exception:
        return []
    levels: set[int] = {_lots}
    for r in ratios or ():
        try:
            lvl = int(math.floor(_lots * float(r) + 0.5))  # 四舍五入（half-up）
        except (TypeError, ValueError):
            continue
        if lvl >= 1:
            levels.add(min(lvl, _lots))
    return sorted(levels)


def _next_grid_units(cur_units: int, lots: int, ratios) -> int | None:
    """严格大于 ``cur_units`` 的下一格（网格跳格）；无更高格（已到满格）→ None。"""
    try:
        cur = int(cur_units)
    except Exception:
        return None
    for lvl in _topup_grid_levels(lots, ratios):
        if lvl > cur:
            return lvl
    return None


PROJECT_ROOT = Path(__file__).resolve().parent


# -------------------------------------------
# Helper: run ONE strategy group
# -------------------------------------------
def _quote_ccy_global_rank(
    quote_ccy: str, global_scores: dict, exclude_from_rank: set | None = None
) -> tuple:
    """Rank of ``quote_ccy`` in the global strength matrix.

    Returns ``(rank, total, reason)`` with ``rank`` 1-based and 1 = strongest;
    ``(0, total, reason)`` when the currency is absent from the ranked set.
    Ranking follows the strength ordering (same as ``format_strength_ranking``),
    but ``total`` may be smaller than the banner's currency count when
    ``exclude_from_rank`` is non-empty — the banner always lists the full
    6-currency matrix, while this gate ranks only the post-exclusion set.
    The SKIP log explicitly reconciles this denominator difference so the
    operator sees both numbers side by side.

    ``exclude_from_rank``: set of currency codes to skip when building the
    ranking. Only affects which currencies COMPETE for rank slots — the
    original ``global_scores`` dict is never mutated, so USD's score (and every
    other currency) is preserved exactly as returned by ``build_strength_matrix``.
    Use this to "sidelane" correlated currencies (e.g. CHF when evaluating JPY
    gate) without contaminating the shared 6-currency normalisation.
    """
    _xf = exclude_from_rank or set()
    try:
        ranked = sorted(
            (
                (c, s)
                for c, s in (global_scores or {}).items()
                if s is not None and c not in _xf
            ),
            key=lambda kv: kv[1],
            reverse=True,
        )
    except Exception:
        ranked = []
    total = len(ranked)
    for i, (ccy, _score) in enumerate(ranked, 1):
        if ccy == quote_ccy:
            if i == 1:
                reason = "strongest currency"
            elif i == total:
                reason = "weakest currency"
            else:
                reason = "mid-table"
            return i, total, reason
    return 0, total, "absent from global matrix"


def _jpy_gate_shadow_log(record: dict, summary: str) -> None:
    """追加一行 shadow JSONL + 打印一行摘要。

    写入失败（磁盘满/权限等）只打印 ERROR，绝不中断主流程。
    """
    try:
        log_dir = os.environ.get("JPY_WEIGHT_GATE_LOG_DIR", "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "jpy_weighted_gate_shadow.jsonl")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception as exc:  # noqa: BLE001 — 日志失败必须无害
        print(f"[JPY GATE] ERROR: shadow log write failed (non-fatal): {exc}")
    try:
        print(summary)
    except Exception:
        pass


def _compute_jpy_dynamic_weights(
    global_scores: dict,
    *,
    jpy_score,
    base_weights: dict,
    exclude_ccies: set,
    min_abs_score: float,
    alpha: float,
    delta_cap: float,
    pass_threshold: float,
    strong_min_count: int,
) -> dict:
    """计算动态归一化权重与 shadow 决策。

    公式：
        delta_c = S_JPY - S_c
        R_c     = B_c × (1 + alpha × min(|delta_c|, delta_cap))
        W_c     = R_c / Σ_{j∈A} R_j     (A = 合格集合，ΣW=1)

    合格集合 A = { c ≠ JPY | c ∉ exclude | S_c 有限 | B_c > 0 }，
    归一化分母固定在该集合上，不随 min_abs_score 筛选而漂移。
    阵营归属仍按现有逻辑（|delta_c| ≥ min_abs_score 且以 delta 符号分 bull/bear）。

    纯计算函数：任何非法输入（非有限/除零/权重解析失败）都会抛异常，由调用方
    捕获后退化为静态权重（fail-closed）。
    """
    try:
        s_jpy = float(jpy_score)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"JPY score unparsable: {jpy_score!r}") from exc
    if not math.isfinite(s_jpy):
        raise ValueError(f"JPY score non-finite: {s_jpy}")

    a = float(alpha)
    cap = float(delta_cap)
    if not math.isfinite(a) or a < 0:
        raise ValueError(f"invalid alpha={alpha!r}")
    if not math.isfinite(cap) or cap <= 0:
        raise ValueError(f"invalid delta_cap={delta_cap!r}")

    detail: dict = {}
    R: dict = {}
    for ccy, opp_score in (global_scores or {}).items():
        if ccy == "JPY":
            detail[ccy] = {
                "B_c": None,
                "S_opp": s_jpy,
                "delta": 0.0,
                "in_qualified": False,
                "exclude_reason": "jpy_self",
                "R_c": None,
                "W_c": None,
                "contribution": 0.0,
            }
            continue

        row = {
            "B_c": None,
            "S_opp": None,
            "delta": None,
            "in_qualified": False,
            "exclude_reason": None,
            "R_c": None,
            "W_c": None,
            "contribution": 0.0,
        }
        detail[ccy] = row

        if ccy in (exclude_ccies or set()):
            row["exclude_reason"] = "excluded"
            continue
        if opp_score is None:
            row["exclude_reason"] = "score_missing"
            continue
        try:
            s_opp = float(opp_score)
        except (TypeError, ValueError):
            row["exclude_reason"] = "score_unparsable"
            continue
        row["S_opp"] = s_opp
        if not math.isfinite(s_opp):
            row["exclude_reason"] = "score_nonfinite"
            continue

        delta = s_jpy - s_opp
        row["delta"] = delta

        try:
            b = float(base_weights.get(ccy, 0.0))
        except (TypeError, ValueError):
            row["exclude_reason"] = "weight_unparsable"
            continue
        row["B_c"] = b
        if not math.isfinite(b) or b <= 0:
            row["exclude_reason"] = "weight<=0"
            continue

        row["in_qualified"] = True
        r = b * (1.0 + a * min(abs(delta), cap))
        if not math.isfinite(r):
            raise ValueError(f"non-finite R for {ccy}: {r}")
        R[ccy] = r

    total_r = sum(R.values())
    if not R or not math.isfinite(total_r) or total_r <= 0:
        raise ValueError(f"invalid ΣR={total_r} (qualified={sorted(R)})")

    W = {c: r / total_r for c, r in R.items()}
    for c, w in W.items():
        detail[c]["R_c"] = R[c]
        detail[c]["W_c"] = w

    shadow_bull_sum = 0.0
    shadow_bear_sum = 0.0
    shadow_bull_count = 0
    shadow_bear_count = 0
    for ccy, row in detail.items():
        if ccy == "JPY" or not row["in_qualified"]:
            continue
        delta = row["delta"]
        if delta is None or not math.isfinite(delta):
            continue
        if abs(delta) < min_abs_score:
            continue
        contrib = delta * row["W_c"]
        row["contribution"] = contrib
        if delta > 0:
            shadow_bull_sum += contrib
            shadow_bull_count += 1
        elif delta < 0:
            shadow_bear_sum += contrib
            shadow_bear_count += 1

    shadow_bull_ok = (
        shadow_bull_sum >= pass_threshold and shadow_bull_count >= strong_min_count
    )
    shadow_bear_ok = (
        shadow_bear_sum <= -pass_threshold and shadow_bear_count >= strong_min_count
    )
    if shadow_bull_ok and not shadow_bear_ok:
        shadow_passed, shadow_direction = True, "SELL"
    elif shadow_bear_ok and not shadow_bull_ok:
        shadow_passed, shadow_direction = True, "BUY"
    else:
        shadow_passed, shadow_direction = False, None

    return {
        "qualified": sorted(R.keys()),
        "detail": detail,
        "W": W,
        "shadow_bull_sum": shadow_bull_sum,
        "shadow_bear_sum": shadow_bear_sum,
        "shadow_bull_count": shadow_bull_count,
        "shadow_bear_count": shadow_bear_count,
        "shadow_passed": shadow_passed,
        "shadow_direction": shadow_direction,
    }


def _compute_jpy_dynamic_weights_v2(
    global_scores: dict,
    *,
    jpy_score,
    base_weights: dict,
    exclude_ccies: set,
    min_abs_score: float,
    alpha: float,
    delta_cap: float,
    pass_threshold: float,
    strong_min_count: int,
    flatten_base: bool = True,
) -> dict:
    """v2 动态权重：分阵营独立归一化 + 信号强度驱动（强势货币权重高）。

    与 v1 的核心区别：
      1. bull(delta>0) / bear(delta<0) 阵营各自独立计算 R_c 并归一化(ΣW=1)，
         阵营间不共享权重分母 → 一阵营的强信号不会稀释另一阵营的权重份额，
         从根本上避免 v1 中 |delta| 同时放大多空头部、推高矛盾率的问题。
      2. flatten_base=True 时基础权重拉平（非 CHF=1.0，CHF=0.5 仅保留流动性
         折价），去除 EUR 静态高权重的先验偏见，让 delta（信号强度）主导权重。
      3. 阵营 sum = Σ(delta_c × W_c) = 阵营内加权平均 delta。
         pass_threshold 即「加权平均强度差」门槛，默认 0.35。

    纯计算函数：非法输入抛异常，由调用方退化（fail-closed）。
    """
    try:
        s_jpy = float(jpy_score)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"JPY score unparsable: {jpy_score!r}") from exc
    if not math.isfinite(s_jpy):
        raise ValueError(f"JPY score non-finite: {s_jpy}")

    a = float(alpha)
    cap = float(delta_cap)
    if not math.isfinite(a) or a < 0:
        raise ValueError(f"invalid alpha={alpha!r}")
    if not math.isfinite(cap) or cap <= 0:
        raise ValueError(f"invalid delta_cap={delta_cap!r}")

    # 拉平基础权重：去除 EUR 静态高权重先验；CHF 保留小幅流动性折价。
    if flatten_base:
        base: dict = {}
        for c in base_weights:
            base[c] = 0.5 if c == "CHF" else 1.0
    else:
        base = dict(base_weights)

    detail: dict = {}
    bull_R: dict = {}   # delta > 0 (JPY强 → SELL阵营)
    bear_R: dict = {}   # delta < 0 (JPY弱 → BUY阵营)
    bull_delta: dict = {}
    bear_delta: dict = {}

    for ccy, opp_score in (global_scores or {}).items():
        row = {
            "B_c": None, "S_opp": None, "delta": None,
            "camp": None, "in_qualified": False, "exclude_reason": None,
            "R_c": None, "W_c": None, "contribution": 0.0,
        }
        detail[ccy] = row

        if ccy == "JPY":
            row["exclude_reason"] = "jpy_self"
            continue
        if ccy in (exclude_ccies or set()):
            row["exclude_reason"] = "excluded"
            continue
        if opp_score is None:
            row["exclude_reason"] = "score_missing"
            continue
        try:
            s_opp = float(opp_score)
        except (TypeError, ValueError):
            row["exclude_reason"] = "score_unparsable"
            continue
        row["S_opp"] = s_opp
        if not math.isfinite(s_opp):
            row["exclude_reason"] = "score_nonfinite"
            continue

        delta = s_jpy - s_opp
        row["delta"] = delta
        if abs(delta) < min_abs_score:
            row["exclude_reason"] = "below_min_abs"
            continue

        try:
            b = float(base.get(ccy, 0.0))
        except (TypeError, ValueError):
            row["exclude_reason"] = "weight_unparsable"
            continue
        row["B_c"] = b
        if not math.isfinite(b) or b <= 0:
            row["exclude_reason"] = "weight<=0"
            continue

        r = b * (1.0 + a * min(abs(delta), cap))
        if not math.isfinite(r):
            raise ValueError(f"non-finite R for {ccy}: {r}")
        row["R_c"] = r
        row["in_qualified"] = True

        if delta > 0:
            row["camp"] = "bull"
            bull_R[ccy] = r
            bull_delta[ccy] = delta
        elif delta < 0:
            row["camp"] = "bear"
            bear_R[ccy] = r
            bear_delta[ccy] = delta
        # delta == 0 不进入任何阵营（贡献为0，无方向意义）

    # 阵营内独立归一化（ΣW=1），阵营间不共享分母。
    bull_total = sum(bull_R.values())
    bear_total = sum(bear_R.values())
    if bull_R and (not math.isfinite(bull_total) or bull_total <= 0):
        raise ValueError(f"invalid bull ΣR={bull_total}")
    if bear_R and (not math.isfinite(bear_total) or bear_total <= 0):
        raise ValueError(f"invalid bear ΣR={bear_total}")

    bull_W = {c: r / bull_total for c, r in bull_R.items()} if bull_R else {}
    bear_W = {c: r / bear_total for c, r in bear_R.items()} if bear_R else {}

    # 阵营 sum = 加权平均 delta（因 ΣW=1）
    bull_sum = sum(bull_delta[c] * w for c, w in bull_W.items()) if bull_W else 0.0
    bear_sum = sum(bear_delta[c] * w for c, w in bear_W.items()) if bear_W else 0.0

    for c, w in bull_W.items():
        detail[c]["W_c"] = w
        detail[c]["contribution"] = bull_delta[c] * w
    for c, w in bear_W.items():
        detail[c]["W_c"] = w
        detail[c]["contribution"] = bear_delta[c] * w

    bull_count = len(bull_W)
    bear_count = len(bear_W)
    bull_ok = bull_sum >= pass_threshold and bull_count >= strong_min_count
    bear_ok = bear_sum <= -pass_threshold and bear_count >= strong_min_count

    if bull_ok and not bear_ok:
        v2_passed, v2_direction = True, "SELL"
    elif bear_ok and not bull_ok:
        v2_passed, v2_direction = True, "BUY"
    else:
        # 双边同时达标(矛盾) 或 未达标 → 均不放行
        v2_passed, v2_direction = False, None

    return {
        "bull_W": bull_W,
        "bear_W": bear_W,
        "bull_sum": bull_sum,
        "bear_sum": bear_sum,
        "bull_count": bull_count,
        "bear_count": bear_count,
        "passed": v2_passed,
        "direction": v2_direction,
        "detail": detail,
        "flatten_base": flatten_base,
        "alpha": a,
        "delta_cap": cap,
        "pass_threshold": pass_threshold,
    }


def _dlot_scale_for_extension(abs_ext: float) -> tuple:
    """追势延伸度 → (scale, reason) 纯映射（2026-11-30 Task 5，便于单测）。

    档位：< TIER1 → 1.0；[TIER1, TIER2) → TIER1_SCALE(0.75)；
          ≥ TIER2 → MIN_SCALE(0.50)。回调（非追势）不经过本函数。
    """
    t1 = float(DYNAMIC_LOT_TIER1_ATR)
    t2 = float(DYNAMIC_LOT_TIER2_ATR)
    s1 = float(DYNAMIC_LOT_TIER1_SCALE)
    smin = float(DYNAMIC_LOT_MIN_SCALE)
    if abs_ext < t1:
        return 1.0, "chase_below_tier1"
    if abs_ext < t2:
        return s1, "chase_tier1_075"
    return smin, "chase_tier2_floor"


def _compute_extension_lot_scale(pair: str, action: str) -> dict:
    """趋势延伸度驱动的追势减仓（H4 框架，ATR 归一化）。

    extension = (close - SMA20) / ATR14  （单位：ATR 倍数）
    追势判定（信号方向与延伸同向 → 减仓）：
      SELL 且 extension<0（价格已在均线下方，追跌）→ 减仓
      BUY  且 extension>0（价格已在均线上方，追涨）→ 减仓
      反向（回调入场）→ scale=1.0 不减
    阶梯（仅追势；2026-11-30 Task 5）：|ext|<TIER1→1.0；
    TIER1≤|ext|<TIER2→TIER1_SCALE(0.75)；|ext|≥TIER2→MIN_SCALE(0.50)。
    任何异常 → scale=1.0（fail-open，不阻断入场）。
    """
    if not DYNAMIC_LOT_ENABLED:
        return {"scale": 1.0, "extension": None, "reason": "disabled"}
    try:
        candles = _get_oanda_candles_raw(pair, "H4", count=30)
        _API.candles_exhausted += _pop_candle_exhausted()
        closes = [float(c["mid"]["c"]) for c in candles if c.get("complete")]
        if len(closes) < 20:
            return {"scale": 1.0, "extension": None, "reason": "insufficient_candles"}

        current_close = closes[-1]
        sma20 = sum(closes[-20:]) / 20.0

        # ATR(14) 自算（与 H4 同框架）
        highs = [float(c["mid"]["h"]) for c in candles if c.get("complete")]
        lows = [float(c["mid"]["l"]) for c in candles if c.get("complete")]
        if len(highs) < 15:
            return {"scale": 1.0, "extension": None, "reason": "insufficient_for_atr"}
        trs = []
        prev_c = closes[0]
        for i in range(1, len(closes)):
            trs.append(max(highs[i] - lows[i],
                           abs(highs[i] - prev_c),
                           abs(lows[i] - prev_c)))
            prev_c = closes[i]
        if len(trs) < 14:
            return {"scale": 1.0, "extension": None, "reason": "atr_short"}
        atr14 = sum(trs[-14:]) / 14.0
        if atr14 <= 0 or not math.isfinite(atr14):
            return {"scale": 1.0, "extension": None, "reason": "atr_invalid"}

        extension = (current_close - sma20) / atr14
        if not math.isfinite(extension):
            return {"scale": 1.0, "extension": None, "reason": "ext_nonfinite"}

        act = (action or "").upper()
        is_chase = (act == "SELL" and extension < 0) or (act == "BUY" and extension > 0)
        if not is_chase:
            return {"scale": 1.0, "extension": extension, "atr": atr14,
                    "reason": "counter_trend_no_scale"}

        abs_ext = abs(extension)
        scale, reason = _dlot_scale_for_extension(abs_ext)
        return {"scale": scale, "extension": extension, "atr": atr14,
                "reason": reason}
    except Exception as exc:  # noqa: BLE001 — fail-open
        return {"scale": 1.0, "extension": None, "reason": f"calc_error:{exc}"}


def _jpy_only_weighted_gate(
    global_scores: dict,
    *,
    weights: dict,
    pass_threshold: float,
    strong_min_count: int,
    min_abs_score: float,
    exclude_ccies: set | None = None,
) -> dict:
    """JPY-ONLY 加权 gate：判断JPY相对非JPY阵营是否形成单边共识。
    与 Composite Index 定义完全一致：
        delta_c = S_JPY - S_c
        delta_c > 0 → JPY强 → SELL 交叉盘 = direction="SELL"
        delta_c < 0 → JPY弱 → BUY  交叉盘 = direction="BUY"

    权重路径（由 JPY_WEIGHT_* 配置控制，见模块顶部注释）：
        静态(旧)：weighted = delta_c × B_c（未归一化）
        动态(新)：R_c = B_c × (1 + alpha × min(|delta_c|, cap))
                 W_c = R_c / Σ_{j∈A} R_j  （合格集合 A 上归一化，ΣW=1）
        SHADOW_ONLY=true（默认）时动态权重仅用于 shadow 记录，不改变实际判定；
        任何动态计算异常 → WARNING 并退化为静态权重（fail-closed）。

    参数与返回结构保持不变（仅新增字段）。
    """
    _xf = exclude_ccies or set()
    bull_set: list = []   # JPY 强势：delta > 0 → SELL crosses
    bear_set: list = []   # JPY 弱势：delta < 0 → BUY crosses
    bull_sum = 0.0
    bear_sum = 0.0
    reasons: list = []

    jpy_score = global_scores.get("JPY")
    if jpy_score is None:
        reasons.append("JPY score not available")
        _jpy_gate_shadow_log(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "run_mode": "dry-run" if _dry_run_val else "live",
                "profile": _profile_name,
                "alpha": float(JPY_WEIGHT_ALPHA),
                "delta_cap": float(JPY_WEIGHT_DELTA_CAP),
                "pass_threshold": pass_threshold,
                "strong_min_count": strong_min_count,
                "min_abs_score": min_abs_score,
                "shadow_only": bool(JPY_WEIGHT_SHADOW_ONLY),
                "qualified": None,
                "basket": None,
                "old_bull_sum": 0.0,
                "old_bear_sum": 0.0,
                "old_passed": False,
                "old_direction": None,
                "shadow_bull_sum": None,
                "shadow_bear_sum": None,
                "shadow_passed": None,
                "shadow_direction": None,
                "decision_match": None,
                "mismatch_reason": "JPY score not available",
            },
            (
                f"[JPY GATE] alpha={float(JPY_WEIGHT_ALPHA)} "
                f"cap={float(JPY_WEIGHT_DELTA_CAP)} "
                f"shadow_only={str(bool(JPY_WEIGHT_SHADOW_ONLY)).lower()} "
                "W=n/a old=FAIL shadow=n/a match=N (JPY score missing)"
            ),
        )
        return {"passed": False, "direction": None, "reasons": reasons}

    for ccy, opp_score in (global_scores or {}).items():
        if ccy == "JPY":
            continue
        if ccy in _xf:
            continue
        if opp_score is None:
            continue

        w = float(weights.get(ccy, 0.0))
        delta = jpy_score - opp_score       # ✅ JPY相对差值
        abs_delta = abs(delta)

        if abs_delta < min_abs_score:         # ✅ 用相对差值做门槛
            continue

        weighted = delta * w
        if delta > 0:
            # JPY 强于该货币 → 计入 SELL 阵营
            bull_set.append((ccy, delta, w, weighted))
            bull_sum += weighted
        elif delta < 0:
            # JPY 弱于该货币 → 计入 BUY 阵营
            bear_set.append((ccy, delta, w, weighted))
            bear_sum += weighted

    bull_count = len(bull_set)
    bear_count = len(bear_set)
    passed = False
    direction: str | None = None

    # bull = JPY Bull = SELL crosses
    bull_ok = bull_sum >= pass_threshold and bull_count >= strong_min_count
    # bear = JPY Bear = BUY crosses
    bear_ok = bear_sum <= -pass_threshold and bear_count >= strong_min_count

    if bull_ok and not bear_ok:
        passed = True
        direction = "SELL"  # ✅ JPY Bull → SELL Yen crosses
        reasons.append(
            f"JPY Bull 通过 sum={bull_sum:.3f}≥{pass_threshold} cnt={bull_count}≥{strong_min_count}"
        )
    elif bear_ok and not bull_ok:
        passed = True
        direction = "BUY"   # ✅ JPY Bear → BUY Yen crosses
        reasons.append(
            f"JPY Bear 通过 sum={bear_sum:.3f}≤{-pass_threshold} cnt={bear_count}≥{strong_min_count}"
        )
    elif bull_ok and bear_ok:
        passed = False  # ✅ 真正矛盾时不强行放行
        reasons.append(
            f"双阵营同时达标(矛盾) JPY_SELL({bull_sum:.2f}/{bull_count}) vs JPY_BUY({bear_sum:.2f}/{bear_count}) → 拒绝放行"
        )
    else:
        reasons.append(
            f"未达标：JPY_SELL sum={bull_sum:.3f}/{bull_count} | JPY_BUY sum={bear_sum:.3f}/{bear_count} "
            f"(需要 |sum|≥{pass_threshold} 且 cnt≥{strong_min_count})"
        )

    # ------------------------------------------------------------------
    # 动态权重路径（shadow 对比 / 可选实际生效）——以上判定即旧逻辑结果。
    # ------------------------------------------------------------------
    _old_bull_sum = bull_sum
    _old_bear_sum = bear_sum
    _old_passed = passed
    _old_direction = direction

    _alpha = float(JPY_WEIGHT_ALPHA)
    _delta_cap = float(JPY_WEIGHT_DELTA_CAP)
    _shadow_only = bool(JPY_WEIGHT_SHADOW_ONLY)
    _dyn = None
    _dyn_err = None
    try:
        _dyn = _compute_jpy_dynamic_weights(
            global_scores,
            jpy_score=jpy_score,
            base_weights=weights,
            exclude_ccies=_xf,
            min_abs_score=min_abs_score,
            alpha=_alpha,
            delta_cap=_delta_cap,
            pass_threshold=pass_threshold,
            strong_min_count=strong_min_count,
        )
    except Exception as exc:  # NaN/Inf/除零/权重解析失败 → 退化旧逻辑
        _dyn_err = str(exc)
        print(
            f"[JPY GATE] WARNING: dynamic weight computation failed ({exc}) "
            "→ fall back to static weights (fail-closed)."
        )

    # SHADOW_ONLY=false 且动态计算成功时，实际判定改用归一化动态权重。
    if _dyn is not None and not _shadow_only:
        passed = _dyn["shadow_passed"]
        direction = _dyn["shadow_direction"]
        reasons.append(
            f"[动态权重v1生效] alpha={_alpha} cap={_delta_cap} "
            f"W-决策={'PASS/' + str(direction) if passed else 'FAIL'}"
            "（已覆盖静态权重判定）"
        )

    # ------------------------------------------------------------------
    # v2 动态权重（分阵营独立归一化 + 基础权重拉平）——直接生效。
    # v1 与静态仅作记录对比；v2 计算异常 → 保持 v1/静态决策（fail-closed）。
    # ------------------------------------------------------------------
    _v2_enabled = bool(JPY_WEIGHT_V2_ENABLED)
    _v2_alpha = float(JPY_WEIGHT_V2_ALPHA)
    _v2_pass = float(JPY_WEIGHT_V2_PASS_THRESHOLD)
    _v2_flatten = bool(JPY_WEIGHT_V2_FLATTEN_BASE)
    _v2 = None
    _v2_err = None
    if _v2_enabled:
        try:
            _v2 = _compute_jpy_dynamic_weights_v2(
                global_scores,
                jpy_score=jpy_score,
                base_weights=weights,
                exclude_ccies=_xf,
                min_abs_score=min_abs_score,
                alpha=_v2_alpha,
                delta_cap=_delta_cap,
                pass_threshold=_v2_pass,
                strong_min_count=strong_min_count,
                flatten_base=_v2_flatten,
            )
        except Exception as exc:  # noqa: BLE001 — fail-closed
            _v2_err = str(exc)
            print(
                f"[JPY GATE] WARNING: v2 dynamic weight computation failed ({exc}) "
                "→ keep v1/static decision (fail-closed)."
            )

    _v1_passed = passed
    _v1_direction = direction
    if _v2 is not None:
        passed = _v2["passed"]
        direction = _v2["direction"]
        reasons.append(
            f"[动态权重v2生效] alpha={_v2_alpha} flatten={_v2_flatten} "
            f"阈值={_v2_pass} 决策={'PASS/' + str(direction) if passed else 'FAIL'} "
            f"(bull_sum={_v2['bull_sum']:+.3f}/{_v2['bull_count']} "
            f"bear_sum={_v2['bear_sum']:+.3f}/{_v2['bear_count']})"
            "（已覆盖v1/静态判定）"
        )

    # v2 shadow 记录字段（两分支共用）
    if _v2 is not None:
        _v2_bull_w_str = "{" + ",".join(
            f"{c}:{w:.2f}" for c, w in sorted(_v2["bull_W"].items(), key=lambda kv: -kv[1])
        ) + "}" if _v2["bull_W"] else "{}"
        _v2_bear_w_str = "{" + ",".join(
            f"{c}:{w:.2f}" for c, w in sorted(_v2["bear_W"].items(), key=lambda kv: -kv[1])
        ) + "}" if _v2["bear_W"] else "{}"
        _v2_match_v1 = (_v1_passed == _v2["passed"] and _v1_direction == _v2["direction"])
        _v2_record = {
            "v2_enabled": True,
            "v2_alpha": _v2_alpha,
            "v2_pass_threshold": _v2_pass,
            "v2_flatten_base": _v2_flatten,
            "v2_bull_W": _v2_bull_w_str,
            "v2_bear_W": _v2_bear_w_str,
            "v2_bull_sum": _v2["bull_sum"],
            "v2_bear_sum": _v2["bear_sum"],
            "v2_bull_count": _v2["bull_count"],
            "v2_bear_count": _v2["bear_count"],
            "v2_passed": _v2["passed"],
            "v2_direction": _v2["direction"],
            "v2_vs_v1_match": _v2_match_v1,
            "v2_error": None,
        }
        _v2_summary = (
            f" v2={'PASS/' + str(_v2['direction']) if _v2['passed'] else 'FAIL'}"
            f"(α={_v2_alpha},thr={_v2_pass},flat={str(_v2_flatten).lower()})"
            f" v1→v2={'same' if _v2_match_v1 else 'FLIP'}"
        )
    else:
        _v2_record = {
            "v2_enabled": _v2_enabled,
            "v2_alpha": _v2_alpha,
            "v2_pass_threshold": _v2_pass,
            "v2_flatten_base": _v2_flatten,
            "v2_bull_W": None, "v2_bear_W": None,
            "v2_bull_sum": None, "v2_bear_sum": None,
            "v2_bull_count": None, "v2_bear_count": None,
            "v2_passed": None, "v2_direction": None,
            "v2_vs_v1_match": None,
            "v2_error": _v2_err,
        }
        if not _v2_enabled:
            _v2_summary = " v2=disabled"
        else:
            _v2_summary = f" v2=n/a(err={_v2_err})"

    if _dyn is not None:
        _sh_bull = _dyn["shadow_bull_sum"]
        _sh_bear = _dyn["shadow_bear_sum"]
        _sh_passed = _dyn["shadow_passed"]
        _sh_dir = _dyn["shadow_direction"]
        _match = (_old_passed == _sh_passed and _old_direction == _sh_dir)
        if _match:
            _mismatch = ""
        else:
            _mismatch = (
                f"old(passed={_old_passed},dir={_old_direction},"
                f"bull={_old_bull_sum:+.4f},bear={_old_bear_sum:+.4f}) vs "
                f"shadow(passed={_sh_passed},dir={_sh_dir},"
                f"bull={_sh_bull:+.4f},bear={_sh_bear:+.4f}); "
                "量纲不同：静态未归一化(ΣW≠1) vs 动态归一化(ΣW=1)"
            )
        _w_str = "{" + ",".join(
            f"{c}:{w:.2f}"
            for c, w in sorted(_dyn["W"].items(), key=lambda kv: -kv[1])
        ) + "}"
        _record = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "run_mode": "dry-run" if _dry_run_val else "live",
            "profile": _profile_name,
            "alpha": _alpha,
            "delta_cap": _delta_cap,
            "pass_threshold": pass_threshold,
            "strong_min_count": strong_min_count,
            "min_abs_score": min_abs_score,
            "shadow_only": _shadow_only,
            "qualified": _dyn["qualified"],
            "basket": [
                {
                    "ccy": c,
                    "B_c": d["B_c"],
                    "S_opp": d["S_opp"],
                    "delta": d["delta"],
                    "in_qualified": d["in_qualified"],
                    "exclude_reason": d["exclude_reason"],
                    "R_c": d["R_c"],
                    "W_c": d["W_c"],
                    "contribution": d["contribution"],
                }
                for c, d in _dyn["detail"].items()
            ],
            "old_bull_sum": _old_bull_sum,
            "old_bear_sum": _old_bear_sum,
            "old_passed": _old_passed,
            "old_direction": _old_direction,
            "shadow_bull_sum": _sh_bull,
            "shadow_bear_sum": _sh_bear,
            "shadow_passed": _sh_passed,
            "shadow_direction": _sh_dir,
            "decision_match": _match,
            "mismatch_reason": _mismatch,
            **_v2_record,
        }
        _summary = (
            f"[JPY GATE] alpha={_alpha} cap={_delta_cap} "
            f"shadow_only={str(_shadow_only).lower()} W={_w_str} "
            f"old={'PASS' if _old_passed else 'FAIL'} "
            f"shadow={'PASS' if _sh_passed else 'FAIL'} "
            f"match={'Y' if _match else 'N'}"
            + _v2_summary
        )
    else:
        _record = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "run_mode": "dry-run" if _dry_run_val else "live",
            "profile": _profile_name,
            "alpha": _alpha,
            "delta_cap": _delta_cap,
            "pass_threshold": pass_threshold,
            "strong_min_count": strong_min_count,
            "min_abs_score": min_abs_score,
            "shadow_only": _shadow_only,
            "qualified": None,
            "basket": None,
            "old_bull_sum": _old_bull_sum,
            "old_bear_sum": _old_bear_sum,
            "old_passed": _old_passed,
            "old_direction": _old_direction,
            "shadow_bull_sum": None,
            "shadow_bear_sum": None,
            "shadow_passed": None,
            "shadow_direction": None,
            "decision_match": None,
            "mismatch_reason": f"dynamic computation failed: {_dyn_err}",
            "error": _dyn_err,
            **_v2_record,
        }
        _summary = (
            f"[JPY GATE] alpha={_alpha} cap={_delta_cap} "
            f"shadow_only={str(_shadow_only).lower()} W=n/a "
            f"old={'PASS' if _old_passed else 'FAIL'} shadow=n/a match=N "
            "(dynamic failed → static fallback)"
            + _v2_summary
        )

    _jpy_gate_shadow_log(_record, _summary)

    return {
        "passed": passed,
        "direction": direction,
        "bull_set": bull_set,
        "bear_set": bear_set,
        "bull_sum": bull_sum,
        "bear_sum": bear_sum,
        "bull_count": bull_count,
        "bear_count": bear_count,
        "reasons": reasons,
        "shadow_only": _shadow_only,
        "dynamic": _dyn,
        "dynamic_v2": _v2,
    }

def _run_single_group(group_name: str, group_cfg: dict, global_scores: dict) -> dict:
    """
    Execute one strategy group. Returns result dict:
        {"signals": [...], "strategy": BaseCurrencyTrendStrategy, "cfg": group_cfg,
         "group_name": str, "mc_regime": str}
    """
    quote_ccy = group_cfg["quote_ccy"]
    tag_prefix = group_cfg["tag_prefix"]

    # ---- JPY_SKIP_PAIRS runtime validation (NEW ENTRIES only) ----------------
    # Must run here because only inside group dispatch do we know dry_run mode
    # (module-level parse happens before argparse resolves --dry-run).
    # Policies (review hardening):
    #   * Unknown pair names  →  --live: ABORT JPY signals + explicit ERROR
    #                           --dry-run: WARN loudly (fail-closed on unknowns)
    #   * All 4 JPY pairs skipped →  return empty signals + explicit log,
    #                           NEVER fall back to auto-derived 4 pairs.
    if group_name == "JPY" and _JPY_SKIP_PAIRS_APPLY:
        _auto_jpy = sorted(
            [
                p
                for p in getattr(_config_bot, "STRENGTH_PAIRS", []) or []
                if str(p).endswith(f"_{quote_ccy}")
            ]
        )
        _auto_set = set(_auto_jpy)
        _unknown = sorted(_JPY_SKIP_PAIRS_APPLY - _auto_set)
        _eff_jpy = sorted(group_cfg.get("instruments") or {})
        print(f"\n{'─' * 70}")
        print(f"[GROUP {group_name}] JPY_SKIP_PAIRS validation ...")
        if _unknown:
            if _dry_run_val:
                print(
                    f"  ⚠️  [JPY_SKIP_PAIRS] DRY-RUN: unknown JPY pair(s) in skip list: "
                    f"{_unknown}. Available={_auto_jpy}. Proceeding ONLY with known skips; "
                    f"this WILL BE REJECTED on --live."
                )
            else:
                print(
                    f"  🚫 [JPY_SKIP_PAIRS] LIVE MODE ABORT: unknown JPY pair(s) "
                    f"in skip list: {_unknown}. Available={_auto_jpy}. "
                    f"No new JPY entries this cycle. Review run.env."
                )
                print(
                    f"  [GROUP {group_name}] quote_ccy={quote_ccy} | tag_prefix={tag_prefix}"
                )
                print(
                    "  [JPY GLOBAL-EXTREME] N/A — aborted because JPY_SKIP_PAIRS contains unknown pair names. "
                    "(Note: MAINTAIN JPY / SL/TP Guardian / early-exit / risk gates continue to run "
                    "on open trades.)"
                )
                print(f"{'─' * 70}")
                return {
                    "signals": [],
                    "strategy": None,
                    "cfg": group_cfg,
                    "group_name": group_name,
                    "mc_regime": "NOT_EVALUATED",
                    "skip_reason": "JPY_SKIP_UNKNOWN_PAIRS_LIVE_ABORT",
                    "skip_detail": {"unknown_pairs": _unknown, "available": _auto_jpy},
                }
        if not _eff_jpy:
            print(
                f"  🚫 [JPY_SKIP_PAIRS] ALL JPY pairs skipped (SKIP={sorted(_JPY_SKIP_PAIRS_APPLY)}). "
                f"No new JPY entries this cycle. Refusing to fall back to full universe."
            )
            print(
                f"  [GROUP {group_name}] quote_ccy={quote_ccy} | tag_prefix={tag_prefix}"
            )
            print(
                "  [JPY GLOBAL-EXTREME] N/A — aborted because JPY_SKIP_PAIRS collapsed the "
                "universe to ∅. (Note: MAINTAIN JPY / SL/TP Guardian / early-exit / risk "
                "gates continue to run on open trades.)"
            )
            print(f"{'─' * 70}")
            return {
                "signals": [],
                "strategy": None,
                "cfg": group_cfg,
                "group_name": group_name,
                "mc_regime": "NOT_EVALUATED",
                "skip_reason": "JPY_SKIP_ALL_PAIRS",
                "skip_detail": {
                    "skipped": sorted(_JPY_SKIP_PAIRS_APPLY),
                    "auto": _auto_jpy,
                },
            }
        print(f"  [JPY_SKIP_PAIRS] OK. effective TRADE_PAIRS={_eff_jpy}")
        print(f"{'─' * 70}")

    # ---- JPY runner-level gate: weighted (JPY-ONLY) or extreme-rank (default) ---
    # Checked BEFORE any MC/candle work so a skipped group costs nothing.
    #
    # Two mutually exclusive paths — chosen by (JPY_ONLY_USE_WEIGHTED_GATE AND
    # --trade-jpy-only) vs legacy JPY_REQUIRE_GLOBAL_EXTREME extreme-rank mode.
    #
    # DISTINCT from the pair-level EXTREMES-ONLY gate that runs inside the
    # strategy and ranks the individual JPY pairs.  This runner-level gate
    # ranks the *currencies* globally and decides whether the JPY group may
    # produce ANY new entries this cycle.
    _gate_exclude: set | None = (
        _JPY_GATE_EXCLUDE_SET
        if (quote_ccy == "JPY" and _JPY_GATE_EXCLUDE_SET)
        else None
    )
    _use_weighted_gate: bool = (
        quote_ccy == "JPY" and _GROUP_ONLY_NAME == "JPY" and JPY_ONLY_USE_WEIGHTED_GATE
    )
    _weighted_gate_result: dict | None = None
    _rank, _total, _rank_reason = (0, 0, "")
    _extreme_gate = False

    if _use_weighted_gate:
        # ==================================================================
        # PATH A — 加权 gate（仅 JPY-ONLY 模式）
        # ==================================================================
        _weighted_gate_result = _jpy_only_weighted_gate(
            global_scores,
            weights=JPY_WEIGHTED_WEIGHTS,
            pass_threshold=JPY_WEIGHTED_PASS_THRESHOLD,
            strong_min_count=JPY_WEIGHTED_STRONG_MIN_COUNT,
            min_abs_score=JPY_WEIGHTED_CCY_MIN_ABS_SCORE,
            exclude_ccies=_gate_exclude,
        )
        if not _weighted_gate_result["passed"]:
            print(f"\n{'─' * 70}")
            print(
                f"[GROUP {group_name}] quote_ccy={quote_ccy} | tag_prefix={tag_prefix}"
            )
            print(
                f"  [GROUP {group_name}] SKIP — JPY-ONLY 加权 gate 未通过 "
                f"({'; '.join(_weighted_gate_result['reasons'])})."
            )
            print("  [JPY WEIGHTED-GATE] 阵营明细：")
            _bs = _weighted_gate_result["bull_set"]
            print(
                f"    BULL sum={_weighted_gate_result['bull_sum']:.3f} "
                f"cnt={_weighted_gate_result['bull_count']}:"
            )
            if _bs:
                for c, s, w, ws in sorted(_bs, key=lambda x: -x[3]):
                    print(f"      {c}: score={s:+.4f} × w={w} = {ws:+.4f}")
            else:
                print("      (∅ — 无合格非JPY强势货币)")
            _rs = _weighted_gate_result["bear_set"]
            print(
                f"    BEAR sum={_weighted_gate_result['bear_sum']:.3f} "
                f"cnt={_weighted_gate_result['bear_count']}:"
            )
            if _rs:
                for c, s, w, ws in sorted(_rs, key=lambda x: -x[3]):
                    print(f"      {c}: |score|={abs(s):.4f} × w={w} = {ws:+.4f}")
            else:
                print("      (∅ — 无合格非JPY弱势货币)")
            if _gate_exclude:
                print(
                    f"    [注] gate 计算排除了 {sorted(_gate_exclude)}；"
                    f"banner 中的 {len(global_scores or {})} 货币 score 本身不变"
                )
            print(
                "  [JPY WEIGHTED-GATE] no new JPY entries this cycle "
                "(exits / Guardian / SL updates unaffected)."
            )
            print(f"{'─' * 70}")
            return {
                "signals": [],
                "strategy": None,
                "cfg": group_cfg,
                "group_name": group_name,
                "mc_regime": "NOT_EVALUATED",
                "skip_reason": "JPY_WEIGHTED_GATE_BLOCKED",
            }
    else:
        # ==================================================================
        # PATH B — 原 extreme-rank gate（非 JPY-ONLY 或加权 gate 显式关闭）
        # ==================================================================
        _rank, _total, _rank_reason = _quote_ccy_global_rank(
            quote_ccy, global_scores, exclude_from_rank=_gate_exclude
        )
        if _gate_exclude:
            _rank_reason += f"  [gate excludes {sorted(_gate_exclude)}]"
        _extreme_gate = quote_ccy == "JPY" and JPY_REQUIRE_GLOBAL_EXTREME
        # Fail-CLOSED when the rank is unknown (`_rank == 0`): JPY is absent from the
        # ranked set — e.g. every currency was excluded, or the matrix came back
        # empty.  Testing `_rank not in (1, _total)` alone is NOT sufficient: with
        # `_total == 0` it evaluates `0 not in (1, 0)` → False, so the gate would
        # PASS and silently bypass itself instead of blocking.
        if _extreme_gate and (_rank == 0 or _rank not in (1, _total)):
            print(f"\n{'─' * 70}")
            print(
                f"[GROUP {group_name}] quote_ccy={quote_ccy} | tag_prefix={tag_prefix}"
            )
            print(
                f"  [GROUP {group_name}] SKIP — {quote_ccy} ranks {_rank}/{_total} in the "
                f"global strength ranking (needs 1 or {_total}; {_rank_reason})."
            )
            if _rank == 0:
                print(
                    f"  [JPY GLOBAL-EXTREME] {quote_ccy} is ABSENT from the ranked set "
                    "→ it cannot be top or bottom. Fail-closed: no new JPY entries "
                    "this cycle (exits unaffected)."
                )
            else:
                print(
                    "  [JPY GLOBAL-EXTREME] JPY is neither the strongest nor the weakest "
                    "currency → no new JPY entries this cycle (exits unaffected)."
                )
            if _gate_exclude:
                print(
                    f"  [JPY GLOBAL-EXTREME] NOTE: gate ranking excluded "
                    f"{sorted(_gate_exclude)} — the banner lists all "
                    f"{len(global_scores or {})} currencies and every score is "
                    "unchanged (the exclusion is ranking-only)."
                )
            print(f"{'─' * 70}")
            return {
                "signals": [],
                "strategy": None,
                "cfg": group_cfg,
                "group_name": group_name,
                "mc_regime": "NOT_EVALUATED",
                "skip_reason": "JPY_NOT_GLOBAL_EXTREME",
            }

    trade_pairs = [
        p
        for p in getattr(_config_bot, "STRENGTH_PAIRS", [])
        if p.endswith(f"_{quote_ccy}")
    ]
    mc_regime = _get_group_mc_regime(trade_pairs)
    mode = _regime_policy(mc_regime)

    print(f"\n{'─' * 70}")
    print(
        f"[GROUP {group_name}] quote_ccy={quote_ccy} | tag_prefix={tag_prefix} | MC={mc_regime} (mode={mode})"
    )
    if group_name == "JPY":
        print(
            "  [JPY Composite Index] EXTREMES-ONLY gate DISABLED (rank-free); "
            "PASS_THRESHOLD=0.8 controls entry; abs(score)≥1.8 → OVERRIDE"
            "promote to OVERRIDE channel to bypass general MAX_POSITIONS cap."
        )
    if _use_weighted_gate and _weighted_gate_result is not None:
        # weighted gate PASS banner
        _dir = _weighted_gate_result.get("direction") or "ANY"
        _dir_hint = (
            "偏 BUY XXX_JPY（非JPY强 → 做多XXX/做空JPY）"
            if _dir == "BUY"
            else (
                "偏 SELL XXX_JPY（非JPY弱 → 做空XXX/做多JPY）"
                if _dir == "SELL"
                else "双阵营均达标，方向交由 strategy 层决定"
            )
        )
        print(
            f"  [JPY WEIGHTED-GATE] PASS — "
            f"{'/'.join(_weighted_gate_result['reasons'])} → entries allowed."
        )
        print(
            f"  [JPY WEIGHTED-GATE] 阵营方向提示：{_dir_hint}"
            f" （最终方向仍由 strategy 层 pair-level 排名决定）"
        )
        print(
            f"  [JPY WEIGHTED-GATE] BULL={_weighted_gate_result['bull_count']}/{_weighted_gate_result['bull_sum']:.3f} "
            f"BEAR={_weighted_gate_result['bear_count']}/{_weighted_gate_result['bear_sum']:.3f} "
            f"(要求 sum≥{JPY_WEIGHTED_PASS_THRESHOLD}, cnt≥{JPY_WEIGHTED_STRONG_MIN_COUNT})"
        )
    elif _extreme_gate:
        print(
            f"  [JPY GLOBAL-EXTREME] PASS — {quote_ccy} ranks {_rank}/{_total} "
            f"({_rank_reason}) → entries allowed."
        )
    print(f"{'─' * 70}")

    strategy = BaseCurrencyTrendStrategy(
        quote_ccy=quote_ccy,
        # trade_pairs ctor-param: when None, the strategy auto-derives again
        # from STRENGTH_PAIRS (which would lose the JPY_SKIP_PAIRS blacklist
        # we applied at module-load time to group_cfg["instruments"]).
        # Pass the resolved instrument keys explicitly so run.env-based
        # pair-subsetting (JPY_SKIP_PAIRS="EUR_JPY,AUD_JPY") propagates all
        # the way into the strategy's internal consensus / pair-ranking loop.
        trade_pairs=(
            list(group_cfg["instruments"].keys())
            if group_cfg.get("instruments")
            else None
        ),
        enable_atr_min_filter=_PROFILE_CFG.get("ENABLE_ATR_MINIMUM_FILTER", True),
        atr_min_pips=_PROFILE_CFG.get("ATR_MIN_PIPS", 6.0),
        atr_min_relative_pct=_PROFILE_CFG.get("ATR_MIN_RELATIVE_PCT", 0.045),
        atr_min_filter_bypass_override=_PROFILE_CFG.get(
            "ATR_MIN_FILTER_BYPASS_OVERRIDE", False
        ),
        atr_rel_vol_shadow=_PROFILE_CFG.get("ATR_REL_VOL_SHADOW", True),
        min_rr_gate_enabled=_PROFILE_CFG.get("ENABLE_MIN_RR_GATE", False),
        min_strength_passing_pairs=group_cfg.get("MIN_STRENGTH_PASSING_PAIRS"),
        min_dominant_pairs=group_cfg.get("MIN_DOMINANT_PAIRS"),
        min_valid_pairs_to_trade=group_cfg.get("MIN_VALID_PAIRS_TO_TRADE"),
        mc_regime=mc_regime,  # Part C: strategy uses this for CHF threshold relaxation
        jpy_require_extreme_rank=(
            JPY_REQUIRE_EXTREME_RANK if quote_ccy == "JPY" else False
        ),
        jpy_gate_exclude_currencies=(
            _JPY_GATE_EXCLUDE_SET if quote_ccy == "JPY" else frozenset()
        ),
        unified_universe=_UNIFIED_28_ACTIVE,
    )

    signals = strategy.generate_signals(global_scores)

    for s in signals:
        s["is_override"] = bool(s.get("override_source"))

    for _s in signals:
        _safe_emit(
            "STRATEGY_CANDIDATE",
            account_id=_account_id,
            instrument=str(_s.get("pair", "")),
            status="GENERATED",
            tag=tag_prefix,
            comment=f"action={_s.get('action')} score={_s.get('strength_score')}",
            payload={
                "action": _s.get("action"),
                "strength_score": _s.get("strength_score"),
                "entry_price": _s.get("entry"),
                "stop_loss": _s.get("stop_loss"),
                "take_profit": _s.get("take_profit"),
                "risk_reward_ratio": _s.get("risk_reward"),
                "mc_conflict": _s.get("mc_conflict"),
                "mc_signal_prob": _s.get("mc_signal_prob"),
                "mc_reverse_prob": _s.get("mc_reverse_prob"),
                "is_override": bool(_s.get("override_source")),
                "group_name": group_name,
            },
        )

    signals = _apply_mc_gate(signals, mc_regime, quote_ccy)
    signals = _apply_choppy_trend_gate(signals, quote_ccy)

    return {
        "signals": signals,
        "strategy": strategy,
        "cfg": group_cfg,
        "group_name": group_name,
        "mc_regime": mc_regime,
    }


# -------------------------------------------
# Build net exposure from open strategy trades
# -------------------------------------------
def _strategy_exposure(trades) -> tuple[dict, int, list]:
    """Filter broker trades to bot-owned strategy trades → shared exposure view.

    This is the SINGLE source of ownership + exposure bookkeeping for the
    position-management paths.  Returns ``(net, count, eligible)``:

    • ``eligible`` — the trade records that pass ownership (the population every
      cap / held / same-pair check must agree on).
    • ``count``    — number of eligible trades, one per broker trade (NOT
      ``len(held)``: a pair can hold both a long and a short trade).
    • ``net``      — per-currency signed exposure; each eligible trade
      contributes ``s = +1`` (units > 0) or ``-1`` to its base currency and
      ``-s`` to its quote currency.

    Ownership = ``is_bot_owned_trade`` AND a ``_strategy_groups`` ``tag_prefix``
    appearing as a SUBSTRING of the raw tag (``p in raw_tag``) — NOT
    ``startswith``, and with no top-level ``tag`` fallback.

    An eligible record that is malformed (missing ``instrument``, un-splittable
    pair, non-numeric ``currentUnits``) raises, so callers keep their existing
    fail-closed handling instead of silently treating it as empty exposure.
    """
    _prefixes = {cfg["tag_prefix"] for cfg in _strategy_groups.values()}
    net: dict = {}
    eligible: list = []
    for t in trades:
        if not is_bot_owned_trade(t):
            continue
        tag = t.get("clientExtensions", {}).get("tag", "") or ""
        raw_tag = _extract_raw_tag(tag)
        if not any(p in raw_tag for p in _prefixes):
            continue
        inst = t["instrument"]
        base, quote = inst.split("_")
        units = float(t.get("currentUnits", 0))
        s = 1 if units > 0 else -1
        net[base] = net.get(base, 0) + s
        net[quote] = net.get(quote, 0) - s
        eligible.append(t)
    return net, len(eligible), eligible


def _build_open_exposure() -> tuple[dict, set]:
    """
    Scan ONLY bot-owned open trades → build net exposure + held set.

    HARD-INVARIANT: Manual trades / other-bot trades NEVER enter this view.
    A manual BUY on EUR_USD must NOT count as bot exposure, must NOT block
    a bot-generated signal, and must NOT change the idempotency `held` set.

    Delegates ownership + net bookkeeping to `_strategy_exposure` so this view
    and the execution-time cap view cannot drift.
    """
    net, _count, eligible = _strategy_exposure(_all_open_trades_snapshot())

    held = set()
    for t in eligible:
        inst = t["instrument"]
        units = float(t.get("currentUnits", 0))
        s = 1 if units > 0 else -1
        held.add((inst, s))

    return net, held


# -------------------------------------------
def _count_open_override_trades() -> int:
    _prefixes = {cfg["tag_prefix"] for cfg in _strategy_groups.values()}
    n = 0
    for t in _all_open_trades_snapshot():
        if not is_bot_owned_trade(t):
            continue
        tag = t.get("clientExtensions", {}).get("tag", "") or ""
        raw_tag = _extract_raw_tag(tag)
        if any(p in raw_tag for p in _prefixes) and "_OVERRIDE" in raw_tag:
            n += 1
    return n


# -------------------------------------------
# T2: 篮子择单增强打分（norm_dom / pair_consistency / dir_purity）
# -------------------------------------------
_NORM_DOM_DENOM = 3.0  # dominance 归一化分母（Q4：先写死，待实盘日志校准）
_THEME_TOP_N = 2  # T3: 强/弱主题簇各自最多入选候选数（组内按 adjusted_score 降序，不足则取实际数量）


def _strength_of(global_scores: dict | None, ccy: str) -> float | None:
    if not global_scores:
        return None
    val = global_scores.get(ccy)
    return None if val is None else float(val)


def _global_max_gap(global_scores: dict | None) -> float:
    """R7: 本轮 15 对中 abs(base_strength - quote_strength) 的最大值（不可用 → 0）。"""
    if not global_scores:
        return 0.0
    pairs = _s28.consistency_pairs() if _S28_AVAILABLE else []
    mx = 0.0
    for p in pairs:
        b, q = p.split("_")
        sb, sq = _strength_of(global_scores, b), _strength_of(global_scores, q)
        if sb is not None and sq is not None:
            mx = max(mx, abs(sb - sq))
    return mx


def _group_gap_medians(global_scores: dict | None) -> dict:
    """按 quote 货币分组，返回 {quote: median(|base_strength - quote_strength|)}。

    与 custom_strategy_v3._apply_dominance_ratio_filter 口径一致（组内各对 gap 的
    中位数；偶数取中间两项均值）。缺数据的分组不进入结果（调用方 fail-open）。
    """
    medians: dict = {}
    if not global_scores:
        return medians
    groups: dict = {}
    for p in getattr(_config_bot, "STRENGTH_PAIRS", []) or []:
        if "_" not in p:
            continue
        groups.setdefault(p.split("_")[1], []).append(p)
    for quote, plist in groups.items():
        gaps = []
        for p in plist:
            b, q = p.split("_")
            sb, sq = _strength_of(global_scores, b), _strength_of(global_scores, q)
            if sb is not None and sq is not None:
                gaps.append(abs(sb - sq))
        if not gaps:
            continue
        gaps.sort()
        n = len(gaps)
        medians[quote] = (
            gaps[n // 2] if n % 2 == 1 else (gaps[n // 2 - 1] + gaps[n // 2]) / 2
        )
    return medians


def _pair_dominance_ratio(
    pair: str, global_scores: dict | None, group_medians: dict | None = None
) -> float:
    """该对相对其 quote 分组 gap 中位数的 dominance ratio；不可用 → 1.0（fail-open）。"""
    if "_" not in pair or not global_scores:
        return 1.0
    base, quote = pair.split("_")
    sb, sq = _strength_of(global_scores, base), _strength_of(global_scores, quote)
    if sb is None or sq is None:
        return 1.0
    medians = (
        group_medians if group_medians is not None else _group_gap_medians(global_scores)
    )
    median = medians.get(quote)
    if not median or median <= 1e-6:
        return 1.0
    return abs(sb - sq) / median


def _adjusted_components(
    sig: dict,
    global_scores: dict | None,
    group_medians: dict | None = None,
    global_max_gap: float | None = None,
) -> tuple[float, float, float, float, float]:
    """返回 (adjusted_score, norm_dom, pair_consistency, dir_purity, dominance_ratio)。

    - ``norm_dom = min(dominance_ratio / 3.0, 1.0)``；
    - ``pair_consistency = ccy_consistency[base] × ccy_consistency[quote]``；
    - ``dir_purity = |strength_score| / global_max_gap``（gap==0 → 0.5）；
    - STRENGTH28 不可用/缺失 → 回退 ``adjusted_score = norm_dom``（另两项权重归零）。
    """
    pair = str(sig.get("pair", "") or "")
    dom_ratio = _pair_dominance_ratio(pair, global_scores, group_medians)
    norm_dom = min(dom_ratio / _NORM_DOM_DENOM, 1.0) if _NORM_DOM_DENOM > 0 else 1.0

    # ML 进打分系统（2026-12-03）：置信度（中性 0.5）作为中性乘子并入 adjusted_score。
    # ml_mult = 1 + ML_SCORE_WEIGHT × (ml_conf − 0.5) × 2 → 范围 [1−W, 1+W]。
    # 关闭/缺失/未训练 → ml_conf=0.5 → ml_mult=1.0（零行为变化）。
    _ml_on = bool(getattr(_config_bot, "ML_SCORE_ENABLED", False))
    _ml_w = float(getattr(_config_bot, "ML_SCORE_WEIGHT", 0.0))
    _ml_raw = sig.get("ml_confidence")
    _ml_conf = float(_ml_raw) if (_ml_on and _ml_raw is not None) else 0.5
    ml_mult = 1.0 + _ml_w * (_ml_conf - 0.5) * 2.0

    report = _GLOBAL_REPORT_28
    if not (_S28_AVAILABLE and report is not None) or "_" not in pair:
        return (
            float(norm_dom * ml_mult),
            float(norm_dom),
            1.0,
            0.5,
            float(dom_ratio),
        )

    base, quote = pair.split("_")
    pair_consistency = float(report.ccy_consistency.get(base, 1.0)) * float(
        report.ccy_consistency.get(quote, 1.0)
    )
    max_gap = _global_max_gap(global_scores) if global_max_gap is None else global_max_gap
    ss = abs(float(sig.get("strength_score") or 0.0))
    dir_purity = min(ss / max_gap, 1.0) if max_gap > 0 else 0.5

    w_dom = float(getattr(_config_bot, "WEIGHT_DOMINANCE", 0.50))
    w_cons = float(getattr(_config_bot, "WEIGHT_CONSISTENCY", 0.30))
    w_pur = float(getattr(_config_bot, "WEIGHT_PURITY", 0.20))
    base_adj = w_dom * norm_dom + w_cons * pair_consistency + w_pur * dir_purity
    adj = base_adj * ml_mult
    return (
        float(adj),
        float(norm_dom),
        float(pair_consistency),
        float(dir_purity),
        float(dom_ratio),
    )


def _theme_clusters(
    pairs: list,
    adj_by_pair: dict,
    global_scores: dict | None,
    top_n: int,
) -> tuple:
    """T3 主题簇识别 + 组内 TOP-N 限额（纯函数，便于验证）。

    返回 ``(strong_ccy, weak_ccy, label_of, elim_reason)``：
      - ``strong_ccy`` / ``weak_ccy`` = 六货币中 strength 最强 / 最弱（可用 < 2 → 均 None）；
      - ``label_of[pair]`` ∈ {"STRONG", "WEAK", "NEUTRAL"}，**互斥**：强主题优先于弱主题
        （消除「某对同时含 #1 与 #6」的二义，见 REVIEW §8 R4）；
      - ``elim_reason[pair]`` = 因超出组内 TOP-N 被淘汰的簇名（仅 STRONG/WEAK 会淘汰）。
    中性对（两边都非 #1/#6）不占名额、永不淘汰。
    """
    if not (global_scores and _S28_AVAILABLE):
        return (None, None, {}, {})
    _avail = [
        (c, _strength_of(global_scores, c)) for c in _s28.CONSISTENCY_CCY
    ]
    _avail = [(c, v) for c, v in _avail if v is not None]
    if len(_avail) < 2:
        return (None, None, {}, {})
    _avail.sort(key=lambda t: t[1], reverse=True)
    strong, weak = _avail[0][0], _avail[-1][0]

    label_of: dict = {}
    for p in pairs:
        legs = set(str(p).split("_")) if "_" in str(p) else set()
        if strong in legs:
            label_of[p] = "STRONG"
        elif weak in legs:
            label_of[p] = "WEAK"
        else:
            label_of[p] = "NEUTRAL"

    elim: dict = {}
    for tname in ("STRONG", "WEAK"):
        members = [p for p in pairs if label_of.get(p) == tname]
        members.sort(key=lambda p: adj_by_pair.get(p, 0.0), reverse=True)
        for idx, p in enumerate(members):
            if idx >= top_n:
                elim[p] = tname
    return (strong, weak, label_of, elim)


# -------------------------------------------
# Global ranking → pick TOP signal across all groups
# -------------------------------------------
def _pick_global_basket(
    all_results: list[dict],
    max_entries: int = 1,
    open_net: dict | None = None,
    held: set | None = None,
    global_scores: dict | None = None,
) -> list[dict]:
    """
    Rank all signals across ALL groups by abs(strength_score) × MC weights,
    then greedily pick top `max_entries` while respecting:
      1. Already-held positions (skip duplicates, flag reversals for idempotency path)
      2. Cross-currency net exposure cap (per-side cap from open_net + pending picks)
      3. BASE-currency thesis contradiction against existing exposure

    The highest-ranked valid signal always wins — weak signals never veto strong ones.

    Exposure bookkeeping tracks base AND quote ccy (net[] accumulates both) and the
    NET CAP (#2) is enforced on both sides — so EUR_USD BUY + GBP_USD BUY = double
    short USD is still capped. The thesis check (#3) is enforced on the BASE ccy only:
    the quote-side sign is structural (every BUY shorts its quote), not a thesis clash,
    so checking it would wrongly veto legitimate structures such as
    EUR_USD BUY + USD_JPY BUY.

    Returns list of entry dicts: {"signal": {...}, "group_name": str, ...}
    """
    mc_sev_w = getattr(_config_bot, "CROSS_MC_SEVERE_WEIGHT", 0.6)
    mc_mod_w = getattr(_config_bot, "CROSS_MC_MODERATE_WEIGHT", 0.8)
    cap = _cross_net_cap  # uses per-cycle dynamic value (BASE or BOOSTED) set in main()

    all_entries = []
    for gr in all_results:
        for sig in gr["signals"]:
            all_entries.append(
                {
                    "signal": sig,
                    "group_name": gr["group_name"],
                    "tag_prefix": gr["cfg"]["tag_prefix"],
                    "group_cfg": gr["cfg"],
                }
            )

    if not all_entries:
        return []

    # T2: 增强打分（norm_dom / pair_consistency / dir_purity）；STRENGTH28 不可用 →
    # adjusted_score = norm_dom（另两项权重归零，见 REVIEW §8 Q4）。
    _pair_sel = bool(getattr(_config_bot, "PAIR_SELECTION_ENABLED", True))
    _gm = _group_gap_medians(global_scores)
    _gmax = _global_max_gap(global_scores)
    _comp: dict[int, tuple] = {
        id(_e): _adjusted_components(_e["signal"], global_scores, _gm, _gmax)
        for _e in all_entries
    }

    def _mc_weight(sig):
        mc = sig.get("mc_conflict")
        if mc == "SEVERE":
            return mc_sev_w
        if mc == "MODERATE":
            return mc_mod_w
        return 1.0

    def _adj_factor(e):
        if _pair_sel:
            return _comp[id(e)][0]
        # 旧行为回退：s28 乘子（截断 0.5–1.5；报告缺失/覆盖不全 → 1.0）
        if _S28_AVAILABLE and _GLOBAL_REPORT_28 is not None:
            return _s28.basket_multiplier(
                _GLOBAL_REPORT_28,
                e["signal"].get("pair", ""),
                e["signal"].get("action", ""),
            )
        return 1.0

    def _ranking_score(e):
        return (
            abs(e["signal"]["strength_score"])
            * _mc_weight(e["signal"])
            * _adj_factor(e)
        )

    all_entries.sort(
        key=lambda e: (
            _ranking_score(e),
            _comp[id(e)][2],  # 同分破序：pair_consistency
            _comp[id(e)][3],  # → dir_purity
            _comp[id(e)][4],  # → dominance_ratio
            e["signal"]["pair"],
        ),
        reverse=True,
    )

    # T3: 主题簇（#1 最强 / #6 最弱）→ 组内 TOP-N；中性对独立、与主题互斥。
    #      仅当 pair-selection 开启且 global_scores 可用时启用；否则全量进池（fail-open）。
    _adj_by_pair = {e["signal"].get("pair", ""): _comp[id(e)][0] for e in all_entries}
    _strong_ccy, _weak_ccy, _theme_of, _theme_elim = (None, None, {}, {})
    if _pair_sel and global_scores:
        _strong_ccy, _weak_ccy, _theme_of, _theme_elim = _theme_clusters(
            list(_adj_by_pair.keys()), _adj_by_pair, global_scores, _THEME_TOP_N
        )
    _theme_active = bool(_theme_of)

    # T2 审计日志：每个候选的三维分数与名次
    _s28_state = (
        "ON"
        if (_S28_AVAILABLE and _GLOBAL_REPORT_28 is not None)
        else "OFF/fallback→norm_dom"
    )
    _ml_scoring_on = bool(getattr(_config_bot, "ML_SCORE_ENABLED", False))
    _ml_w_disp = float(getattr(_config_bot, "ML_SCORE_WEIGHT", 0.0))
    print(
        f"\n[RANKING] adjusted_score (enabled={_pair_sel}, STRENGTH28={_s28_state}) "
        f"= {float(getattr(_config_bot,'WEIGHT_DOMINANCE',0.5)):.2f}×norm_dom "
        f"+ {float(getattr(_config_bot,'WEIGHT_CONSISTENCY',0.3)):.2f}×pair_consistency "
        f"+ {float(getattr(_config_bot,'WEIGHT_PURITY',0.2)):.2f}×dir_purity "
        f"× ml_mult(ML_SCORE_ENABLED={_ml_scoring_on}, W={_ml_w_disp:.2f})"
    )
    for _i, _e in enumerate(all_entries, 1):
        _sig = _e["signal"]
        _adj, _nd, _cons, _pur, _dom = _comp[id(_e)]
        _mlraw = _sig.get("ml_confidence")
        _mlc = float(_mlraw) if (_ml_scoring_on and _mlraw is not None) else 0.5
        _mlmult = 1.0 + _ml_w_disp * (_mlc - 0.5) * 2.0 if _ml_scoring_on else 1.0
        print(
            f"  [RANKING] {_sig.get('pair',''):<7} {_sig.get('action',''):<4} — "
            f"adj={_adj:.2f} norm_dom={_nd:.2f} consistency={_cons:.2f} "
            f"purity={_pur:.2f} (dom={_dom:.2f}) ml={_mlc:.2f}×{_mlmult:.2f} "
            f"→ RANK #{_i}"
        )

    # T3 主题日志：THEME（强/弱簇 TOP-N 入选/淘汰）+ NEUTRAL（独立不占名额）
    if _theme_active:
        print(
            f"\n[THEME] #1-strong={_strong_ccy} | #6-weak={_weak_ccy} "
            f"→ theme cap {_THEME_TOP_N}/cluster"
        )
        for _tname, _label in (
            ("STRONG", f"{_strong_ccy}-Strong"),
            ("WEAK", f"{_weak_ccy}-Weak"),
        ):
            _members = [
                e for e in all_entries
                if _theme_of.get(e["signal"].get("pair", "")) == _tname
            ]
            if not _members:
                continue
            _members.sort(key=lambda e: _comp[id(e)][0], reverse=True)
            print(
                f"[THEME] {_label} ({len(_members)} candidates) "
                f"→ TOP {min(_THEME_TOP_N, len(_members))} RANKED"
            )
            for _idx, _e in enumerate(_members, 1):
                _sig = _e["signal"]
                _adj, _cons = _comp[id(_e)][0], _comp[id(_e)][2]
                if _idx <= _THEME_TOP_N:
                    print(
                        f"  ✓ {_sig.get('pair','')} {_sig.get('action','')} — "
                        f"adj={_adj:.2f} consistency={_cons:.2f} → RANK #{_idx}"
                    )
                else:
                    print(
                        f"  ✗ {_sig.get('pair','')} {_sig.get('action','')} — "
                        f"adj={_adj:.2f} consistency={_cons:.2f} → "
                        f"RANK #{_idx} (theme cap {_THEME_TOP_N})"
                    )
        for _e in all_entries:
            if _theme_of.get(_e["signal"].get("pair", "")) == "NEUTRAL":
                _sig = _e["signal"]
                print(
                    f"[NEUTRAL] {_sig.get('pair','')} — neither #{_strong_ccy} strong "
                    f"nor #{_weak_ccy} weak → independent evaluation"
                )

    _eligible = [
        e for e in all_entries if e["signal"].get("pair", "") not in _theme_elim
    ]
    if _theme_active and _eligible:
        print(
            "Final ranking: "
            + ", ".join(
                f"{e['signal'].get('pair','')} #{_i}"
                for _i, e in enumerate(_eligible, 1)
            )
        )

    net = dict(open_net or {})
    held_now = set(held or ())
    basket = []
    skipped_due_to_conflict = 0
    skipped_due_to_held = 0
    skipped_due_to_cap = 0
    skipped_due_to_group_cap = 0
    skipped_due_to_override_open_cap = 0
    selected_groups: set[str] = set()
    _accepted_override_count = 0
    _open_override_count = _count_open_override_trades() if OVERRIDE_MAX_OPEN > 0 else 0

    print(f"\n{'─' * 70}")
    print(f"[GLOBAL] Picking basket (max={max_entries}, net-cap={cap}/ccy):")
    if net:
        _net_str = ", ".join(f"{c}:{v:+d}" for c, v in sorted(net.items()))
        print(f"  [NET from open] {_net_str}")

    for i, entry in enumerate(_eligible):
        sig = entry["signal"]
        pair = sig["pair"]
        action = sig["action"]
        base, quote = pair.split("_")
        s = 1 if action == "BUY" else -1
        deltas = {base: s, quote: -s}
        base_delta = {base: s}

        _is_override = bool(sig.get("override_source"))
        _tag = "⚡OVERRIDE" if _is_override else "  NORMAL  "
        _mc_tag = f" ⚠️MC:{sig['mc_conflict']}" if sig.get("mc_conflict") else ""
        _rank = _ranking_score(entry)

        # Part B2 rule #1: never accept more OVERRIDE signals per cycle
        # than the dedicated-channel ceiling.  NORMAL picks keep flowing.
        if _is_override and _accepted_override_count >= OVERRIDE_MAX_PER_CYCLE:
            print(
                f"  {i+1}. {pair} {action} score={sig['strength_score']:+.4f} → "
                f"[OVERRIDE FULL {_accepted_override_count}/{OVERRIDE_MAX_PER_CYCLE}]"
                f"{_tag}{_mc_tag}"
            )
            continue

        if (
            OVERRIDE_MAX_OPEN > 0
            and _is_override
            and _open_override_count + _accepted_override_count >= OVERRIDE_MAX_OPEN
        ):
            print(
                f"  {i+1}. {pair} {action} score={sig['strength_score']:+.4f} → "
                f"[OVERRIDE OPEN CAP {_open_override_count + _accepted_override_count}/{OVERRIDE_MAX_OPEN}]"
                f"{_tag}{_mc_tag}"
            )
            skipped_due_to_override_open_cap += 1
            continue

        rev = (pair, -s) in held_now
        dup = (pair, s) in held_now
        if dup and not rev:
            print(
                f"  {i+1}. {pair} {action} score={sig['strength_score']:+.4f} → [SKIP HELD]{_tag}{_mc_tag}"
            )
            skipped_due_to_held += 1
            continue
        if rev:
            print(
                f"  {i+1}. {pair} {action} score={sig['strength_score']:+.4f} → [REVERSE PENDING]{_tag}{_mc_tag}"
            )

        oppose = [c for c, d in base_delta.items() if net.get(c, 0) * d < 0]
        if oppose and not rev:
            _detail = ", ".join(
                f"{c}:{net.get(c,0):+d}→{d:+d}" for c, d in base_delta.items()
            )
            print(
                f"  {i+1}. {pair} {action} score={sig['strength_score']:+.4f} → [OPPOSES {oppose}] | {_detail} {_tag}{_mc_tag}"
            )
            skipped_due_to_conflict += 1
            continue

        cap_hit = [c for c, d in deltas.items() if abs(net.get(c, 0) + d) > cap]
        if cap_hit:
            _detail = ", ".join(
                f"{c}:{net.get(c,0):+d}+{d:+d}→{net.get(c,0)+d:+d}"
                for c, d in deltas.items()
            )
            print(
                f"  {i+1}. {pair} {action} score={sig['strength_score']:+.4f} → [NET CAP {cap_hit}] {_tag}{_mc_tag}"
            )
            print(
                f"  [NETCAP] {pair} — selected but blocked by per-ccy net cap={cap}"
            )
            skipped_due_to_cap += 1
            continue

        _group_name = str(entry.get("group_name") or "")
        if _group_name and _group_name in selected_groups:
            print(
                f"  {i+1}. {pair} {action} score={sig['strength_score']:+.4f} → "
                f"[GROUP CAP {_group_name}] one entry already selected this cycle "
                f"{_tag}{_mc_tag}"
            )
            skipped_due_to_group_cap += 1
            continue

        basket.append(entry)
        if _group_name:
            selected_groups.add(_group_name)
        if _is_override:
            _accepted_override_count += 1
        for c, d in deltas.items():
            net[c] = net.get(c, 0) + d
        held_now.add((pair, s))
        print(
            f"  {i+1}. ✅ {pair} {action} score={sig['strength_score']:+.4f} {_tag}{_mc_tag}"
        )

        if len(basket) >= max_entries:
            break

    _sel_str = ", ".join(
        f"{e['signal']['pair']} {e['signal']['action']}" for e in basket
    ) or "(none)"
    print(f"--max-entries={max_entries} → SELECTED: {_sel_str}")

    _summary = []
    if skipped_due_to_held:
        _summary.append(f"held={skipped_due_to_held}")
    if skipped_due_to_conflict:
        _summary.append(f"oppose={skipped_due_to_conflict}")
    if skipped_due_to_cap:
        _summary.append(f"cap={skipped_due_to_cap}")
    if skipped_due_to_group_cap:
        _summary.append(f"group-cap={skipped_due_to_group_cap}")
    if skipped_due_to_override_open_cap:
        _summary.append(f"override-open-cap={skipped_due_to_override_open_cap}")
    if _accepted_override_count:
        _summary.append(f"override={_accepted_override_count}/{OVERRIDE_MAX_PER_CYCLE}")
    if OVERRIDE_MAX_OPEN > 0:
        _summary.append(
            f"override-open={_open_override_count + _accepted_override_count}/{OVERRIDE_MAX_OPEN}"
        )
    if _summary:
        print(f"  [SKIP breakdown] {', '.join(_summary)}")
    print(f"{'─' * 70}")

    return basket


# -------------------------------------------
# Execute ONE top signal
# -------------------------------------------
def _execute_single_signal(
    top_entry: dict,
    dry_run: bool,
    *,
    cycle_override_issued_before: int = 0,
    global_scores: dict | None = None,
) -> tuple[bool, str | None]:
    """Execute a basket signal.

    Returns
    -------
    (submitted_ok, blocked_reason)
      - submitted_ok    : True iff execute_market_trade returned True / dry-run
                          would have been submitted (signal actually issued).
      - blocked_reason  : None if submitted_ok, else one of
                          {"OVERRIDE_CHAN_FULL", "OVERRIDE_OPEN_CAP",
                           "FETCH_ERR", "MAX_POSITIONS", "ALREADY_HELD"}
    (Override issuance counter semantics remain unchanged: the caller adds +1
    only when submitted_ok AND the signal was an OVERRIDE.)
    """
    sig = top_entry["signal"]
    pair = sig["pair"]
    action = sig["action"]
    tag_prefix = top_entry["tag_prefix"]
    group_name = top_entry["group_name"]
    is_override = bool(sig.get("override_source"))
    override_type = sig.get("override_type") if is_override else None
    override_ratio = float(sig.get("override_ratio") or 0.0) if is_override else 0.0

    # Stage C 影子日志：为本次信号分配周期内序号（log-only）。
    global _SHADOW_SEQ
    _SHADOW_SEQ += 1

    print(
        f"\n{'─' * 70}\n"
        f"[EXECUTE {group_name}] tag_prefix={tag_prefix} | {action} {pair}"
        + (
            f" | OVERRIDE[{override_type}] ratio={override_ratio:.2f}"
            if is_override and override_type
            else ""
        )
        + f"\n{'─' * 70}"
    )

    print(
        f"  ✅ SIGNAL [{group_name}]: {action} {pair}\n"
        f"     Entry: {sig['entry']} | SL: {sig['stop_loss']} | TP: {sig['take_profit']} | "
        f"R:R={sig['risk_reward']:.2f}"
    )
    if is_override:
        print(
            f"     ⚡ Source: OVERRIDE ({sig['override_source']}, type={override_type})"
        )

    if sig.get("mc_conflict"):
        _lvl = sig["mc_conflict"]
        _sp = sig.get("mc_signal_prob", 0) * 100
        _rp = sig.get("mc_reverse_prob", 0) * 100
        print(
            f"     ⚠️ MC DIRECTION CONFLICT [{_lvl}]: Signal-P={_sp:.1f}% vs Reverse-P={_rp:.1f}%"
        )

    if dry_run:
        print(f"  [{group_name}] DRY-RUN → skipping order submission")
        _safe_emit(
            "ORDER_RESULT",
            account_id=_account_id,
            instrument=str(pair),
            status="SUCCESS",
            tag=tag_prefix,
            comment=f"DRY-RUN {action} {pair} — skipped submission",
            trade_id=None,
            payload={
                "action": action,
                "dry_run": True,
                "reason": "DRY_RUN_SKIP",
            },
        )
        return True, None

    # -------- LIVE_ACCOUNT_SINGLE_HOST: multi-host double-fill guard ----------
    # Entries only.  Uses broker open-trades snapshot as shared witness, which
    # is robust to hostname-based /tmp lock files not colliding between hosts.
    # Fail-closed: any API error → we skip.
    if SINGLE_HOST_GUARD_ENABLED:
        try:
            _recent, _info = _single_host_recent_entry_detected(
                window_min=SINGLE_HOST_WINDOW_MIN
            )
        except Exception as _e:
            print(
                f"  [LOCK] [{group_name}] LIVE_ACCOUNT_SINGLE_HOST check raised "
                f"{type(_e).__name__}: {_e} → fail-closed, skip entry"
            )
            _safe_emit(
                "STRATEGY_REJECT",
                account_id=_account_id,
                instrument=str(pair),
                status="REJECTED",
                tag=tag_prefix,
                comment="reason=SINGLE_HOST_CHECK_ERR",
                payload={
                    "reason_code": "SINGLE_HOST_CHECK_ERR",
                    "action": action,
                    "strength_score": sig.get("strength_score"),
                },
            )
            return False, "SINGLE_HOST_CHECK_ERR"
        if _recent:
            print(
                f"  [LOCK] [{group_name}] LIVE_ACCOUNT_SINGLE_HOST: recent entry "
                f"detected (window={SINGLE_HOST_WINDOW_MIN}min) → skip new entries "
                f"this cycle. info={_info or '(unknown)'}"
            )
            _safe_emit(
                "STRATEGY_REJECT",
                account_id=_account_id,
                instrument=str(pair),
                status="REJECTED",
                tag=tag_prefix,
                comment="reason=SINGLE_HOST_RECENT_ENTRY",
                payload={
                    "reason_code": "SINGLE_HOST_RECENT_ENTRY",
                    "action": action,
                    "strength_score": sig.get("strength_score"),
                },
            )
            return False, "SINGLE_HOST_RECENT_ENTRY"

    # Part B2 rule #1 — secondary OVERRIDE issuance ceiling at the
    # execution layer.  The basket layer already capped it, but a
    # previous basket signal might have just been filled in the same
    # cycle, so we re-check to avoid any 2-OVERRIDE race.
    if is_override and cycle_override_issued_before >= OVERRIDE_MAX_PER_CYCLE:
        print(
            f"  🚫 [{group_name}] OVERRIDE CHANNEL FULL — "
            f"cycle_count={cycle_override_issued_before}/{OVERRIDE_MAX_PER_CYCLE} → "
            f"HOLDING, no new OVERRIDE entries"
        )
        _safe_emit(
            "STRATEGY_REJECT",
            account_id=_account_id,
            instrument=str(pair),
            status="REJECTED",
            tag=tag_prefix,
            comment="reason=OVERRIDE_CHAN_FULL",
            payload={
                "reason_code": "OVERRIDE_CHAN_FULL",
                "action": action,
                "strength_score": sig.get("strength_score"),
            },
        )
        return False, "OVERRIDE_CHAN_FULL"

    if is_override and OVERRIDE_MAX_OPEN > 0:
        _open_ovr = _count_open_override_trades()
        if _open_ovr >= OVERRIDE_MAX_OPEN:
            print(
                f"  🚫 [{group_name}] OVERRIDE OPEN CAP REACHED — "
                f"open={_open_ovr}/{OVERRIDE_MAX_OPEN} → HOLDING, no new OVERRIDE entries"
            )
            _safe_emit(
                "STRATEGY_REJECT",
                account_id=_account_id,
                instrument=str(pair),
                status="REJECTED",
                tag=tag_prefix,
                comment="reason=OVERRIDE_OPEN_CAP",
                payload={
                    "reason_code": "OVERRIDE_OPEN_CAP",
                    "action": action,
                    "strength_score": sig.get("strength_score"),
                },
            )
            return False, "OVERRIDE_OPEN_CAP"

    try:
        _existing = _all_open_trades_snapshot()
        # Shared ownership/exposure view — same population as the basket caps.
        # net is unused here (the net-exposure cap is enforced in the basket
        # layer); this path needs the trade count + same-pair check only.
        _, _strategy_open, _eligible = _strategy_exposure(_existing)
        _bot_has_this_pair = any(t.get("instrument") == pair for t in _eligible)
    except Exception as exc:
        print(
            f"  ❌ [{group_name}] Cannot fetch open trades ({exc}) → fail-closed, skip entry"
        )
        _safe_emit(
            "STRATEGY_REJECT",
            account_id=_account_id,
            instrument=str(pair),
            status="REJECTED",
            tag=tag_prefix,
            comment="reason=FETCH_ERR",
            payload={
                "reason_code": "FETCH_ERR",
                "action": action,
                "strength_score": sig.get("strength_score"),
            },
        )
        return False, "FETCH_ERR"

    # Part B2 rule #2 — OVERRIDE channel bypasses the general MC-driven
    # position ceiling.  Every other risk guard (this-pair held, net
    # exposure, SL/TP/ATR) remains enforced below and downstream.
    _over_cap = _strategy_open >= _MAX_OPEN_POSITIONS
    if _over_cap:
        if is_override:
            _channel_n = cycle_override_issued_before + 1
            print(
                f"  ⚡ OVERRIDE CHANNEL — bypass general position cap "
                f"(general={_strategy_open}/{_MAX_OPEN_POSITIONS}) "
                f"| cycle_count={_channel_n}/{OVERRIDE_MAX_PER_CYCLE}"
            )
        else:
            print(
                f"  🚫 [{group_name}] Position limit reached: "
                f"{_strategy_open}/{_MAX_OPEN_POSITIONS} bot-owned open → HOLDING, no new entries"
            )
            _safe_emit(
                "STRATEGY_REJECT",
                account_id=_account_id,
                instrument=str(pair),
                status="REJECTED",
                tag=tag_prefix,
                comment="reason=MAX_POSITIONS",
                payload={
                    "reason_code": "MAX_POSITIONS",
                    "action": action,
                    "strength_score": sig.get("strength_score"),
                },
            )
            return False, "MAX_POSITIONS"

    if _bot_has_this_pair:
        print(
            f"  🚫 [{group_name}] Already holds bot-owned position on {pair} → "
            f"skipping (idempotency / manual trades on same pair ignored by design)"
        )
        _safe_emit(
            "STRATEGY_REJECT",
            account_id=_account_id,
            instrument=str(pair),
            status="REJECTED",
            tag=tag_prefix,
            comment="reason=ALREADY_HELD",
            payload={
                "reason_code": "ALREADY_HELD",
                "action": action,
                "strength_score": sig.get("strength_score"),
            },
        )
        return False, "ALREADY_HELD"

    print(
        f"  [{group_name}] Open bot-owned positions: {_strategy_open}/{_MAX_OPEN_POSITIONS}"
        + ("" if not _over_cap or not is_override else " (via OVERRIDE CHANNEL)")
    )

    strategy_tag = make_strategy_tag(pair, action, tag_prefix)
    if is_override:
        strategy_tag += "_OVERRIDE"
    if sig.get("mc_conflict") == "SEVERE":
        strategy_tag += "_MCSEV"
    elif sig.get("mc_conflict") == "MODERATE":
        strategy_tag += "_MCMOD"

    # ---- Stash open-time strength score + rank into comment so the
    # 5-gate early-exit engine can later detect "strength reversal" against
    # an apples-to-apples baseline.  (Score is already computed here at ENTRY
    # TIME; at close-time strength will be re-measured vs the entry baseline.)
    _open_strength_score: float | None = sig.get("strength_score")
    _open_strength_rank: int | None = None
    try:
        _quote_ccy: str | None = None
        _group_name_find: str | None = None
        for _gn, _g in _strategy_groups.items():
            _inst = _g.get("instruments") or {}
            if isinstance(_inst, dict) and pair in _inst:
                _quote_ccy = _g.get("quote_ccy")
                _group_name_find = _gn
                break
        if _quote_ccy is None and group_name and group_name in _strategy_groups:
            _g0 = _strategy_groups[group_name]
            _quote_ccy = _g0.get("quote_ccy")
            _group_name_find = group_name

        if _quote_ccy and _open_strength_score is None and global_scores:
            _b = pair.replace("_" + _quote_ccy, "")
            if _b in global_scores and _quote_ccy in global_scores:
                _open_strength_score = float(
                    global_scores[_b] - global_scores[_quote_ccy]
                )

        if _group_name_find is not None and _quote_ccy and global_scores:
            try:
                _grp_cfg = _strategy_groups[_group_name_find]
                _grp_pairs = list((_grp_cfg.get("instruments") or {}).keys())

                def _sc2(p):
                    b = p.replace("_" + _quote_ccy, "")
                    if b not in global_scores or _quote_ccy not in global_scores:
                        return None
                    return float(global_scores[b] - global_scores[_quote_ccy])

                _ranked = sorted(
                    [(p, _sc2(p)) for p in _grp_pairs if _sc2(p) is not None],
                    key=lambda x: x[1],
                )
                for _idx, (_p, _s) in enumerate(_ranked):
                    if _p == pair:
                        _open_strength_rank = _idx
                        break
            except Exception:
                _open_strength_rank = None
    except Exception:
        _open_strength_rank = None

    # ---- Determine EXIT MODE (xm=TH vs xm=STD) for immutable Gate 2 authority.
    # TH (Trend-Hold) = D + H4 + H1 + M30 all aligned with the trade direction.
    # STD (Standard)  = default — exit authority on H4 + H1 + M30.
    # Stored in clientExtensions.comment so it survives OANDA round-trips.
    _exit_mode = "STD"
    try:
        _d_direction = check_ma5_cross(
            pair,
            timeframes=["D"],
            verbose=False,
            require_aligned=0.0,
        )
        if _d_direction is not None and _d_direction == action:
            _exit_mode = "TH"
    except Exception:
        _exit_mode = "STD"

    extra_meta = {}
    extra_meta["xm"] = _exit_mode
    if is_override:
        extra_meta["override"] = sig["override_source"]
        if override_type:
            extra_meta["ovr_t"] = override_type
        if override_ratio:
            extra_meta["ovr_r"] = f"{override_ratio:.2f}"
    if group_name:
        extra_meta["grp"] = str(group_name)
    if tag_prefix:
        extra_meta["pfx"] = str(tag_prefix)
    strategy_comment = make_strategy_comment(
        sig["entry"],
        sig["stop_loss"],
        sig["take_profit"],
        RUNNER_VERSION,
        strength_score=_open_strength_score,
        strength_rank=_open_strength_rank,
        extra=extra_meta or None,
    )
    if sig.get("mc_conflict"):
        _mc_p = sig.get("mc_reverse_prob", 0) * 100
        strategy_comment += f" | MC_CONFLICT:{sig['mc_conflict']}(reverse={_mc_p:.1f}%)"
    sig["tag"], sig["comment"] = strategy_tag, strategy_comment

    # ---- 动态仓位缩放（追势减仓）：按 H4 延伸度阶梯减仓 --------------------
    _dlot_scale = 1.0
    _dlot_info = {"scale": 1.0, "reason": "skipped"}
    try:
        _dlot_info = _compute_extension_lot_scale(pair, action)
        _dlot_scale = float(_dlot_info.get("scale", 1.0))
        if not math.isfinite(_dlot_scale) or _dlot_scale <= 0:
            _dlot_scale = 1.0
    except Exception:  # noqa: BLE001 — fail-open
        _dlot_scale = 1.0
    # OANDA 要求 units 为 >=1 的整数。减仓后若不足 1 手（例如 live LOT_SIZE=1 × 0.5 = 0.5），
    # 说明 lots 不够，则不减仓、回退满仓，避免 broker 拒单（BROKER_REJECT）。
    _order_units = _EFFECTIVE_LOTS
    if _dlot_scale < 1.0:
        _reduced_units = int(_EFFECTIVE_LOTS * _dlot_scale)
        if _reduced_units >= 1:
            _order_units = _reduced_units
        else:
            _dlot_scale = 1.0
            _dlot_info["reason"] = f"{_dlot_info.get('reason')}_skip_lt_1unit"
            print(
                f"  📐 [动态仓位] {action} {pair}: lots={_EFFECTIVE_LOTS} 不足 1 手，"
                f"跳过减仓（scale→1.0, {_dlot_info.get('reason')}）"
            )
    if _dlot_scale < 1.0:
        _ext_str = f"{_dlot_info.get('extension'):+.2f}" if _dlot_info.get("extension") is not None else "n/a"
        strategy_comment += f" | DLOT:{_dlot_scale:.2f}(ext={_ext_str}ATR,{_dlot_info.get('reason')})"
        sig["comment"] = strategy_comment
        print(
            f"  📐 [动态仓位] {action} {pair}: scale={_dlot_scale:.2f} "
            f"units={_EFFECTIVE_LOTS}→{_order_units:g} "
            f"(ext={_ext_str}ATR, {_dlot_info.get('reason')})"
        )

    # ---- MC REGIME 分档（最小仓位）: regime 为基数，只能在其上再缩 ----
    # CONSOLIDATION → 最小仓位 | NEUTRAL → 最小仓位×2 | STRONG_MOMENTUM → 最大仓位。
    # 与 dlot 同为 shrink-only，取二者较小值；下方 prob-zone 再叠乘只缩不放大。
    if _MC_MIN_POS_ENABLED:
        try:
            _mc_rec = _PROB_INDEX.get(_to_mc_key(pair)) if _PROB_INDEX else None
            _regime_now = _clean_mc_regime(
                (_mc_rec or {}).get("regime")
                or ((_get_mc_item(pair) or {}).get("regime"))
            )
            _tier_units = _regime_tier_units(_regime_now, _MC_MIN_LOT, _EFFECTIVE_LOTS)
            if _tier_units < _order_units:
                print(
                    f"  📊 [MC-REGIME] {action} {pair}: regime={_regime_now} → "
                    f"tier={_tier_units} 手 ({_order_units}→{_tier_units})"
                )
                _order_units = _tier_units
        except Exception as _reg_exc:
            print(f"  [MC-REGIME] tiering skipped (non-fatal): {_reg_exc}")

    # ---- LOTS MGMT (Item 1): prob-conviction shrink-only entry sizing ----
    # Composes ON TOP of the dynamic-lot `_order_units`; only shrinks (never放大).
    try:
        _pz_cfg = getattr(_config, "PROB_ZONE_SIZING", None)
        if isinstance(_pz_cfg, dict) and _pz_cfg.get("ENABLED"):
            # 键修复: prob-zone 内部读 `MIN_LOT`，config 定义的是 MIN_LOT_LIVE/DEMO。
            _pz_cfg = {
                **_pz_cfg,
                "MIN_LOT": _pz_cfg.get(
                    "MIN_LOT_LIVE" if _IS_LIVE else "MIN_LOT_DEMO", 1
                ),
            }
            _pz_rec = _PROB_INDEX.get(_to_mc_key(pair)) if _PROB_INDEX else None
            _pz_plan = _compute_prob_plan(
                _pz_rec,
                action,
                _pz_cfg,
                _order_units,
                regime=(_pz_rec or {}).get("regime"),
            )
            if _pz_plan.get("skip"):
                print(
                    f"  [LOTS/PROB] SKIP {pair} {action}: {_pz_plan.get('reason')}"
                )
                return False, "PROB_ZONE_SKIP"
            print(f"  [LOTS/PROB] {_format_prob_audit(pair, action, _pz_plan)}")
            if _pz_cfg.get("SHADOW"):
                _log_sizing_shadow(
                    {"pair": pair, "direction": action, "applied": True, **_pz_plan}
                )
            _order_units = int(_pz_plan["size_units"])
    except Exception as _pz_exc:
        print(f"  [LOTS/PROB] overlay skipped (non-fatal): {_pz_exc}")

    # ---- LOTS CLAMP (整数手, [最小仓位, 名义手数]) ----
    # 名义手数 = _EFFECTIVE_LOTS (CLI --lots > run.env LIVE/DEMO_LOT_SIZE > config_bot)。
    # 下限 = 最小仓位（MIN_LOT_STRONG_ENABLED 关闭时回退为 1）。
    try:
        _lot_floor = _MC_MIN_LOT if _MC_MIN_POS_ENABLED else 1
        _lot_floor = max(1, min(int(_lot_floor), int(_EFFECTIVE_LOTS)))
        _order_units = max(_lot_floor, min(int(_order_units), int(_EFFECTIVE_LOTS)))
    except Exception:
        _order_units = int(_EFFECTIVE_LOTS)

    # ---- P3 Doc A: 风险金额化影子对照（默认只记录；RISK_BUDGET_APPLY_UNITS=1 才允许覆盖手数） ----
    try:
        from utils import risk_budget as _rb
        if _rb.shadow_enabled():
            _entry_p = sig.get("entry")
            _sl_p = sig.get("stop_loss")
            _sl_dist = (
                abs(float(_entry_p) - float(_sl_p))
                if _entry_p and _sl_p else None
            )
            _nav, _nav_reason = _rb.fetch_nav()
            _plan = _rb.plan_units(
                equity=_nav,
                sl_distance=_sl_dist,
                existing_risk_amount=0.0,  # 组合累计风险额由 P3.2 暴露层接入
            )
            _rb.append_shadow(
                _plan.to_row(
                    pair=pair,
                    action=action,
                    planned_units=_order_units,
                    nav_reason=_nav_reason,
                    applied=False,
                )
            )
            if (
                _rb.apply_units_enabled()
                and _plan.status in ("PASS", "DEGRADED")
                and _plan.units >= 1
            ):
                _order_units = max(1, min(int(_plan.units), int(_EFFECTIVE_LOTS)))
    except Exception as _rb_exc:
        print(
            f"  [RISK_BUDGET] shadow skipped (non-fatal): "
            f"{type(_rb_exc).__name__}: {_rb_exc}"
        )

    # ---- T4 Step 1: 记录首仓实际成交手数 first_entry_units ---------------
    # 在此单的 clientExtensions.comment 最前写入 `feu=<提交手数>`，作为补仓
    # 规则 v3.1 的"首仓基准"；读取不到历史时回退 LIVE_LOT_SIZE。刻意放在注释
    # 最前，避免 128 字符截断（MC_CONFLICT / DLOT 后缀可能撑满注释）把它截掉。
    try:
        strategy_comment = f"feu={int(_order_units)}|{strategy_comment}"
        sig["comment"] = strategy_comment
        print(f"  [POSITION] No position → opening {int(_order_units)} units")
        print(
            f"  [POSITION] first_entry_units recorded: {pair} = {int(_order_units)} units"
        )
    except Exception as _feu_exc:  # noqa: BLE001
        print(f"  [POSITION] first_entry_units record skipped (non-fatal): {_feu_exc}")

    # ---- Stage C 影子日志：记录完整入场决策链（log-only，下单前）----------
    # 记录最终 units、SL 距离、强度、MC 冲突、override、exit_mode、动态仓位等；
    # 不改变任何下单参数。
    _shadow_record_decision(
        pair,
        action,
        sig.get("entry"),
        sig.get("stop_loss"),
        sig.get("take_profit"),
        risk_reward=sig.get("risk_reward"),
        units=_order_units,
        strength_score=_open_strength_score,
        strength_rank=_open_strength_rank,
        mc_conflict=sig.get("mc_conflict"),
        is_override=is_override,
        override_type=override_type,
        exit_mode=_exit_mode,
        dlot_scale=_dlot_scale,
        dlot_reason=_dlot_info.get("reason"),
    )

    try:  # log-only risk gate
        from utils import risk_gate_shadow as _rgs
        from utils import risk_budget as _rgs_rb
        _rgs.log_entry(
            "entry", _account_id, pair, action, _order_units,
            _all_open_trades_snapshot, _fetch_h1_candles_risk, _rgs_rb.fetch_nav,
        )
    except Exception as _rgs_exc:
        print(f"  [RISK_GATE] unavailable (non-fatal): {_rgs_exc}")

    _exec_res = _trading_core.execute_market_trade(
        instrument=pair,
        action=action,
        units=_order_units,
        stop_loss=sig["stop_loss"],
        take_profit=sig["take_profit"],
        dry_run=False,
        client_extensions=build_client_extensions(
            sig, strategy_tag=strategy_tag, bar_time=sig.get("bar_time")
        ),
    )
    if _exec_res:
        print(f"  ✅ [{group_name}] Order submitted: {action} {pair}")
        _safe_emit(
            "ORDER_RESULT",
            account_id=_account_id,
            instrument=str(pair),
            status="SUCCESS",
            tag=tag_prefix,
            comment=f"Filled @ {_exec_res.get('filled_price', '?')} | SL/TP attached={_exec_res.get('sl_included')}/{_exec_res.get('tp_included')}",
            trade_id=_exec_res.get("trade_id") or None,
            payload={
                "order_id": _exec_res.get("order_id"),
                "trade_id": _exec_res.get("trade_id"),
                "filled_price": _exec_res.get("filled_price"),
                "action": _exec_res.get("action", action),
                "units": _exec_res.get("units", _order_units),
                "stop_loss": _exec_res.get("stop_loss"),
                "take_profit": _exec_res.get("take_profit"),
                "sl_included": _exec_res.get("sl_included"),
                "tp_included": _exec_res.get("tp_included"),
                "entry_price": sig.get("entry"),
                "dry_run": False,
            },
        )
        return True, None
    else:
        print(f"  ❌ [{group_name}] Order failed: {action} {pair}")
        _safe_emit(
            "ORDER_RESULT",
            account_id=_account_id,
            instrument=str(pair),
            status="FAILED",
            tag=tag_prefix,
            comment=f"EXEC {action} {pair} — broker reject",
            trade_id=None,
            payload={
                "action": action,
                "dry_run": False,
                "reason_code": "BROKER_REJECT",
                "units": _order_units,
            },
        )
        return False, "BROKER_REJECT"


def _scale_out_scan_v31(dry_run: bool) -> None:
    """分批止盈：+1R 平 50% / +2R 平 50%（只减不增，永不抛异常）。

    • R 锚定在**初始** entry/SL（comment 里的 SL=…）上，永不因追踪 SL 漂移。
    • 只处理本 runner 自己的持仓（is_bot_owned_trade）。
    • ENABLED=apply；SHADOW=同时写影子日志（apply + shadow）。
    """
    so_cfg = getattr(_config, "SCALE_OUT", None)
    if not isinstance(so_cfg, dict) or not so_cfg.get("ENABLED"):
        return
    try:
        open_trades = _trading_core.get_all_open_trades()
    except Exception as exc:
        print(f"  [SCALE-OUT] snapshot failed (non-fatal): {_short_oanda_error(exc)}")
        return

    state = _scale_out.load_state()
    keep_ids: list = []
    try:
        for trade in open_trades:
            tid = str(trade.get("id") or trade.get("tradeID") or "")
            if not tid:
                continue
            keep_ids.append(tid)
            if not is_bot_owned_trade(trade):
                continue
            instr = trade.get("instrument")
            try:
                cur_units = float(trade.get("currentUnits", 0) or 0)
            except (TypeError, ValueError):
                continue
            if not instr or cur_units == 0:
                continue
            direction = "BUY" if cur_units > 0 else "SELL"
            remaining = int(abs(cur_units))

            comment = (trade.get("clientExtensions") or {}).get("comment")
            parsed = parse_strategy_comment(comment) if isinstance(comment, str) else {}
            entry = trade.get("price") or trade.get("entryPrice") or parsed.get("entry_f")
            init_sl = parsed.get("SL_f") or (trade.get("stopLossOrder") or {}).get("price")

            try:
                bid, ask = _trading_core.get_bid_ask(instr)
            except Exception:
                continue
            if bid is None or ask is None:
                continue
            price = (float(bid) + float(ask)) / 2.0

            tstate = _scale_out.get_trade_state(state, tid)
            original = tstate.get("original_units")
            if not original or int(original) <= 0:
                original = remaining
                _scale_out.record_original_units(state, tid, remaining)
            fired = _scale_out.fired_rung_indices(state, tid)

            plan = _scale_out.compute_scale_out_plan(
                direction=direction,
                entry=entry,
                init_sl=init_sl,
                current_price=price,
                remaining_units=remaining,
                original_units=original,
                fired_rungs=fired,
                cfg=so_cfg,
            )
            audit = _scale_out.format_scale_out_audit(instr, tid, plan)

            applied = False
            if plan.get("fire"):
                if dry_run:
                    print(f"  [SCALE-OUT] (dry-run) {audit}")
                else:
                    ok, info = _trading_core.close_trade_partial(
                        tid,
                        plan["close_units"],
                        client_request_id=f"SCALEOUT-{tid}-R{plan.get('rung_index')}",
                    )
                    applied = bool(ok)
                    if ok:
                        _scale_out.mark_fired(
                            state, tid, plan.get("rung_index"), original_units=original
                        )
                        print(f"  [SCALE-OUT] ✅ {audit} | {info.get('realizedPL', '')}")
                    else:
                        print(f"  [SCALE-OUT] ❌ close failed: {audit} | {info.get('error', info)}")

            # 影子日志：只要锚点有效（r 可算）就记录决策，保证「always shadow」。
            if so_cfg.get("SHADOW") and plan.get("r") is not None:
                try:
                    _scale_out.log_scale_out_shadow(
                        {
                            "pair": instr,
                            "trade_id": tid,
                            "direction": direction,
                            "applied": applied,
                            "dry_run": bool(dry_run),
                            **plan,
                        }
                    )
                except Exception:
                    pass
    finally:
        try:
            _scale_out.save_state(_scale_out.prune_state(state, keep_ids))
        except Exception:
            pass


def _weak_exit_scan_v31(dry_run: bool, global_scores: dict | None) -> None:
    """主动出局：把「组内支撑分垫底」的持仓平掉（与入场对称，只减不增）。

    • 分组 = 计价货币（quote）；组内按方向调整支撑分升序，垫底 N 名先平。
    • 用户确认：不做 tag/comment 所有权过滤，也不跳过 OVERRIDE；
      bot 账号不手工开仓 → 「条件够一律关」安全。
    • 组规模闸：组内可评估笔数 < MIN_GROUP_SIZE（默认 2）→ 整组本轮不主动平。
    • ENABLED=apply；SHADOW=同时写影子日志（apply + shadow）。
    • run.env 软开关 WEAK_EXIT_ENABLED（无条件生效）覆盖 config.ENABLED。
    """
    we_cfg = getattr(_config, "WEAK_STRENGTH_EXIT", None)
    if not isinstance(we_cfg, dict):
        return
    # run.env 软开关：true → 启用（真平仓）；false → 关闭本轮主动平仓。
    _we_env = _env_or_config("WEAK_EXIT_ENABLED", None, value_type=bool)
    if _we_env is not None:
        we_cfg = {**we_cfg, "ENABLED": bool(_we_env)}
    if not we_cfg.get("ENABLED"):
        return
    try:
        open_trades = _all_open_trades_snapshot()
    except Exception as exc:
        print(f"  [WEAK-EXIT] snapshot failed (non-fatal): {_short_oanda_error(exc)}")
        return

    now = datetime.now(timezone.utc)
    positions: List[Dict[str, Any]] = []
    for t in open_trades:
        try:
            tid = str(t.get("id") or t.get("tradeID") or "")
            instr = str(t.get("instrument") or "")
            cu = float(t.get("currentUnits", 0) or 0)
        except Exception:
            continue
        if not tid or not instr or cu == 0:
            continue
        side = "BUY" if cu > 0 else "SELL"
        sup = _weak_exit.support_score(global_scores, instr, side)
        if sup is None:
            continue
        _open_dt = _parse_oanda_openTime(t.get("openTime"))
        age_min = (
            max(0.0, (now - _open_dt).total_seconds() / 60.0)
            if _open_dt is not None
            else None
        )
        _pair = _weak_exit.split_pair(instr)
        positions.append(
            {
                "trade_id": tid,
                "instrument": instr,
                "quote": (_pair[1] if _pair else ""),
                "side": side,
                "support": sup,
                "age_min": age_min,
            }
        )

    if not positions:
        return
    plan = _weak_exit.compute_weak_exit_plan(positions, cfg=we_cfg)
    if not plan["close_ids"]:
        return

    for d in plan["details"]:
        _tag = "DRY " if dry_run else ""
        print(f"  [WEAK-EXIT] {_tag}FIRE {_weak_exit.format_weak_exit_audit(d)}")

    applied_ids: List[str] = []
    if not dry_run:
        _stamp = int(now.timestamp())
        for d in plan["details"]:
            tid = str(d["trade_id"])
            try:
                # 走权属门禁：非 bot-owned 单一律拒绝（bot-only 账户下行为不变，
                # 一旦账户被其它进程/人工占用则自动拒平而非误平）。
                ok, info = _gated_close_trade_by_id(
                    tid,
                    client_request_id=f"WEAKEXIT_{tid}_{_stamp}",
                    gate_name="WEAK-EXIT",
                )
            except Exception as exc:
                ok, info = False, {"error": str(exc)}
            if ok:
                applied_ids.append(tid)
                _pl = info.get("realizedPL") if isinstance(info, dict) else None
                print(f"  [WEAK-EXIT] ✅ closed T{tid} {d.get('instrument')} pl={_pl}")
            else:
                _err = info.get("error") if isinstance(info, dict) else info
                print(f"  [WEAK-EXIT] ❌ close failed T{tid}: {_err}")

    if we_cfg.get("SHADOW"):
        try:
            _weak_exit.log_weak_exit_shadow(
                {
                    "dry_run": bool(dry_run),
                    "applied_ids": applied_ids,
                    "close_ids": plan["close_ids"],
                    "details": plan["details"],
                    "skipped": plan["skipped"],
                }
            )
        except Exception:
            pass


def _mc_topup_cap_guard_shadow_log(record: dict, summary: str) -> None:
    """Stage 2b：MC-TOPUP cap-guard shadow 记录（追加 JSONL + 一行摘要）。

    写入失败（磁盘满/权限等）只打印 ERROR，绝不中断或改变主流程。
    """
    try:
        log_dir = os.environ.get("MC_TOPUP_CAP_GUARD_LOG_DIR", "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "mc_topup_cap_guard_shadow.jsonl")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception as exc:  # noqa: BLE001 — 日志失败必须无害
        print(f"  [MC-TOPUP CAP-GUARD] ERROR: shadow log write failed (non-fatal): {exc}")
    try:
        print(summary)
    except Exception:
        pass


def _mc_topup_runtime_view(trades) -> tuple[dict, int, dict]:
    """从 open_trades 构建运行时 cap 状态 (net, count, pair_net)。

    net/count 来自共享 `_strategy_exposure`（与 cap / 敞口视图同一口径）；
    pair_net 为逐 pair 净 units，供下单后复核的预期/实测对照。
    malformed eligible 记录会 raise（fail-closed，调用方据此中止）。
    """
    net, count, eligible = _strategy_exposure(trades)
    pair_net: Dict[str, float] = {}
    for t in eligible:
        instr = t.get("instrument")
        pair_net[instr] = pair_net.get(instr, 0.0) + float(t.get("currentUnits", 0) or 0)
    return net, count, pair_net


def _mc_topup_post_fill_refresh(
    instr: str, submitted_units: int, prev_pair_net: float, prev_count: int
) -> tuple[bool, dict]:
    """Stage 2b：成功下单后只读复核 broker 敞口（绝不阻断/改变下单流程）。

    返回 ``(ok, payload)``：
      ok=False → ``{"refresh_error": ...}``；调用方须停止本轮后续评估。
      ok=True  → ``{"net","count","pair_net","record"}``；``record`` 记录预期/实测
      pair net、前后笔数，以及实测像"新开一笔"还是"并入既有仓"。
    """
    try:
        snap = _all_open_trades_snapshot()
        net, count, eligible = _strategy_exposure(snap)
    except Exception as exc:  # noqa: BLE001
        return False, {"refresh_error": str(exc)}
    pair_net: Dict[str, float] = {}
    for t in eligible:
        _i = t.get("instrument")
        pair_net[_i] = pair_net.get(_i, 0.0) + float(t.get("currentUnits", 0) or 0)
    observed_pair_net = pair_net.get(instr, 0.0)
    expected_pair_net = prev_pair_net + submitted_units
    matched = math.isclose(
        observed_pair_net - prev_pair_net, submitted_units, rel_tol=0, abs_tol=1e-6
    )
    delta_count = count - prev_count
    if delta_count == 1:
        fill_kind = "new_trade"
    elif delta_count == 0:
        fill_kind = "merged"
    else:
        fill_kind = f"other({delta_count:+d})"
    return True, {
        "net": net,
        "count": count,
        "pair_net": pair_net,
        "record": {
            "instrument": instr,
            "submitted_units": submitted_units,
            "prev_pair_net": prev_pair_net,
            "expected_pair_net": expected_pair_net,
            "observed_pair_net": observed_pair_net,
            "observed_count_before": prev_count,
            "observed_count_after": count,
            "fill_kind": fill_kind,
            "matched": matched,
        },
    }


def _mc_min_position_topup_scan_v31(
    dry_run: bool,
    cross_net_cap: int | None = None,
    max_open_positions: int | None = None,
    cap_guard_mode: str = "off",
    fresh_signals_by_pair: dict[str, dict] | None = None,
) -> None:
    """MC regime 同向补仓（只针对老仓）—— **规则 = 一次到位（regime 档 × prob-zone）+ 双时间门槛**：

    • 每轮扫描本 runner 名下的 bot-owned 老仓（按 pair 聚合净持仓）。
    • 仅当 regime == STRONG_MOMENTUM 且 MC 方向概率与持仓方向一致时触发；
      且本轮同 pair 必须有策略生成的同向有效信号；否则跳过。
    • 新补仓单使用该有效信号重新计算出的 entry / SL / TP，不继承旧 trade 的保护价。
    • **最小持仓门槛**：该 pair 最早开仓时间起的年龄 < ``MIN_POSITION_HOLD_MIN``
      （默认 120 分钟）→ 不加仓（openTime 缺失亦不加，fail-safe）。每轮只判定一次。
    • **补仓冷却门槛**：距该 pair 上次补仓（持仓 comment 里的 ``tu=<epoch>``，
      OANDA 逐单分离不并单，故可持久）不足 ``MC_TOPUP_COOLDOWN_MIN``
      （默认 120 分钟）→ 不加仓。补仓下单时写入 ``tu=<epoch>``。
    • **一次到位**：目标手数 = regime 档位（``_regime_tier_units``）经 prob-zone
      （``compute_prob_plan``，shrink-only）缩仓后取整，**与新开仓 sizing 一致**；
      单笔补到目标（``add = target − 当前``），已在/超过目标 → 不加（不再逐格爬升）。
    • ``first_entry_units``（该对首次入场写入）仅用于日志；缺失 → 回退 ``LIVE_LOT_SIZE``。
    • **旧阶梯 (1,2,4,8) 与网格跳格均已取消**（仅保留函数，不再被调用）。
    • 受控绕过新开仓的幂等保护（ALREADY_HELD）——这是唯一被允许追加同向单的入口。
    • 关闭 MIN_LOT_STRONG_ENABLED 时整条规则休眠。

    Stage 1：`cross_net_cap` / `max_open_positions` / `cap_guard_mode` 由 run_cycle
    显式传入本轮取值（不再读上一轮遗留的 module global）。

    Stage 2b `cap_guard_mode`（默认 "off"）：
      • off     : 不改下单行为；不额外读 broker。
      • shadow  : 对通过全部资格检查的候选计算 would-block，仅记录（JSONL）不阻断；
                  成功下单后再取新快照复核，并用复核结果作为下一 pair 的模拟状态。
      • enforce : 命中 cap 即阻断该 pair 下单（严格告警 / halt 属 Stage 4）。
      候选聚合与运行时 net/count 均来自共享 `_strategy_exposure`（与 cap 口径一致）。
    """
    _guard = str(cap_guard_mode or "off").strip().lower()
    if _guard not in _MC_TOPUP_CAP_GUARD_VALID:
        _guard = "off"
    _guard_active = _guard in ("shadow", "enforce")

    if not _MC_MIN_POS_ENABLED:
        return
    # T5: 一次到位（regime 档 × prob-zone）+ 双时间门槛 + 本轮有效同向策略信号；
    # 旧阶梯 (1,2,4,8) 与网格跳格均已取消。
    print(
        f"  [MC-TOPUP] rule=one-shot (grid stepping disabled) | "
        f"target=regime-tier×prob-zone max={int(_EFFECTIVE_LOTS)} "
        f"hold≥{_MC_MIN_HOLD_MIN}min cooldown≥{_MC_TOPUP_COOLDOWN_MIN}min"
    )
    try:
        open_trades = _all_open_trades_snapshot()
    except Exception as exc:
        print(f"  [MC-TOPUP] snapshot failed (non-fatal): {_short_oanda_error(exc)}")
        return

    # 候选聚合与运行时状态必须来自同一份快照、同一所有权口径（Stage 2b）：
    # 复用共享 _strategy_exposure —— bot-owned 且 clientExtensions.tag 子串命中
    # 某一 _strategy_groups tag_prefix。malformed 记录 → raise，此处 fail-closed：
    # 中止整轮 scan（绝不把读取/解析失败当作空敞口继续补仓）。
    try:
        _rt_net, _rt_count, _rt_pair_net = _mc_topup_runtime_view(open_trades)
    except Exception as exc:
        print(f"  [MC-TOPUP] 敞口视图 init 失败 → 中止本轮 scan（fail-closed）: {exc}")
        return

    # 按 pair 聚合 eligible 净持仓与原始策略 tag（与 cap 同范围）。
    agg: Dict[str, Dict[str, Any]] = {}
    for t in _strategy_exposure(open_trades)[2]:
        instr = str(t.get("instrument") or "")
        cu = float(t.get("currentUnits", 0) or 0)
        rec = agg.setdefault(
            instr,
            {
                "net": 0.0,
                "raw_tag": "",
                "first_entry_units": None,
                "open_dt": None,
                "last_topup_ts": None,
            },
        )
        rec["net"] += cu
        # 最小持仓门槛：记录该 pair 最早的开仓时间（老仓年龄 = 由它判定）。
        _ot_dt = _parse_oanda_openTime(t.get("openTime"))
        if _ot_dt is not None and (
            rec["open_dt"] is None or _ot_dt < rec["open_dt"]
        ):
            rec["open_dt"] = _ot_dt
        _ce = t.get("clientExtensions") or {}
        if not rec["raw_tag"]:
            _tag = str(_ce.get("tag") or "")
            if _tag:
                rec["raw_tag"] = _extract_raw_tag(_tag)
        # T4 Step 1 读取端：优先取 comment 里开仓时写入的 `feu=<n>`；无则留 None，
        # 由下方按 LIVE_LOT_SIZE 回退。
        if rec.get("first_entry_units") is None:
            _feu_raw = parse_strategy_comment(str(_ce.get("comment") or "")).get("feu")
            if _feu_raw is not None:
                try:
                    _feu_i = int(float(_feu_raw))
                    if _feu_i > 0:
                        rec["first_entry_units"] = _feu_i
                except (TypeError, ValueError):
                    pass
        # 补仓冷却：读历史补仓单 comment 里的 `tu=<epoch>`（路线 A：以服务器为准，
        # OANDA 逐单分离不并单），取该 pair 最新的补仓时间，供「距上次补仓 ≥ N 分钟」。
        _tu_raw = parse_strategy_comment(str(_ce.get("comment") or "")).get("tu")
        if _tu_raw is not None:
            try:
                _tu_f = float(_tu_raw)
                if rec["last_topup_ts"] is None or _tu_f > rec["last_topup_ts"]:
                    rec["last_topup_ts"] = _tu_f
            except (TypeError, ValueError):
                pass

    if not agg:
        return

    _shadow_eval_alive = True

    for instr, rec in agg.items():
        net = float(rec.get("net") or 0.0)
        cur = abs(net)
        if cur <= 0:
            continue
        side = "BUY" if net > 0 else "SELL"

        item = _get_mc_item(instr) or {}
        regime = _clean_mc_regime(item.get("regime", "NEUTRAL"))
        if regime != "STRONG_MOMENTUM":
            continue

        probs = _fetch_mc_direction_prob(instr)
        if not probs:
            print(f"  [MC-TOPUP] {instr}: STRONG 但无 MC 方向概率 → 不动")
            continue
        aligned = (
            probs["p_up"] >= probs["p_down"]
            if side == "BUY"
            else probs["p_down"] >= probs["p_up"]
        )
        if not aligned:
            print(
                f"  [POSITION] Opposite direction exists — SKIP "
                f"({instr}: 持仓={side}, MC 方向与持仓不符 → 不动)"
            )
            continue

        # 补仓必须由本轮策略的有效同向信号背书，保护价用当前信号重新计算。
        _fresh_signal = (fresh_signals_by_pair or {}).get(instr)
        if not isinstance(_fresh_signal, dict):
            print(
                f"  [MC-TOPUP] {instr}: no fresh strategy signal → SKIP"
            )
            continue
        if str(_fresh_signal.get("action") or "").upper() != side:
            print(
                f"  [MC-TOPUP] {instr}: fresh strategy signal direction "
                f"mismatch → SKIP"
            )
            continue
        try:
            _fresh_entry = float(_fresh_signal["entry"])
            sl = float(_fresh_signal["stop_loss"])
            tp = float(_fresh_signal["take_profit"])
        except (KeyError, TypeError, ValueError):
            print(f"  [MC-TOPUP] {instr}: fresh signal missing valid entry/SL/TP → SKIP")
            continue
        if not all(math.isfinite(v) and v > 0 for v in (_fresh_entry, sl, tp)):
            print(f"  [MC-TOPUP] {instr}: fresh signal has invalid entry/SL/TP → SKIP")
            continue
        if (side == "BUY" and not sl < _fresh_entry < tp) or (
            side == "SELL" and not tp < _fresh_entry < sl
        ):
            print(f"  [MC-TOPUP] {instr}: fresh signal SL/TP geometry invalid → SKIP")
            continue

        # ---- 一次到位：目标手数 = regime 档 → prob-zone 缩仓（与新开仓 sizing 一致）----
        # 单笔补到目标；已在/超过目标 → 不加（不再逐格爬升）。
        # 首仓基准 first_entry_units 仅用于日志（缺失 → 回退 LIVE_LOT_SIZE）。
        _feu = rec.get("first_entry_units")
        if _feu is None:
            _feu = _first_entry_units_fallback()
            print(
                f"  [POSITION] first_entry_units missing → "
                f"fallback to LIVE_LOT_SIZE={_feu}"
            )
        _feu = int(_feu)

        # (1) 最小持仓门槛 —— 按该 pair 最早开仓时间计年龄（每轮只判一次）。
        _open_dt = rec.get("open_dt")
        _age_min = (
            max(0.0, (datetime.now(timezone.utc) - _open_dt).total_seconds() / 60.0)
            if _open_dt is not None
            else None
        )
        if _MC_MIN_HOLD_MIN > 0 and (
            _age_min is None or _age_min < float(_MC_MIN_HOLD_MIN)
        ):
            _age_txt = f"{_age_min:.0f}min" if _age_min is not None else "openTime-missing"
            print(
                f"  [POSITION] Hold-time gate — SKIP "
                f"({instr}: 持仓 {_age_txt} < MIN_POSITION_HOLD_MIN={_MC_MIN_HOLD_MIN}min → 不加仓)"
            )
            continue

        # (1b) 补仓冷却门槛 —— 距该 pair 上次补仓（comment `tu=`）不足 N 分钟 → 不加仓。
        _last_tu = rec.get("last_topup_ts")
        if _MC_TOPUP_COOLDOWN_MIN > 0 and _last_tu is not None:
            _since_min = max(
                0.0, (datetime.now(timezone.utc).timestamp() - float(_last_tu)) / 60.0
            )
            if _since_min < float(_MC_TOPUP_COOLDOWN_MIN):
                print(
                    f"  [POSITION] Cooldown gate — SKIP "
                    f"({instr}: 距上次补仓 {_since_min:.0f}min < "
                    f"MC_TOPUP_COOLDOWN_MIN={_MC_TOPUP_COOLDOWN_MIN}min → 不加仓)"
                )
                continue

        # (2) 目标手数：regime 档位作基，经 prob-zone shrink-only 缩仓后取整。
        _tier = int(_regime_tier_units(regime, _MC_MIN_LOT, _EFFECTIVE_LOTS))
        target = _tier
        try:
            _pz_cfg = getattr(_config, "PROB_ZONE_SIZING", None)
            if isinstance(_pz_cfg, dict) and _pz_cfg.get("ENABLED"):
                # 键修复: prob-zone 内部读 `MIN_LOT`，config 定义的是 MIN_LOT_LIVE/DEMO。
                _pz_cfg = {
                    **_pz_cfg,
                    "MIN_LOT": _pz_cfg.get(
                        "MIN_LOT_LIVE" if _IS_LIVE else "MIN_LOT_DEMO", 1
                    ),
                }
                _pz_rec = _PROB_INDEX.get(_to_mc_key(instr)) if _PROB_INDEX else None
                _pz_plan = _compute_prob_plan(
                    _pz_rec, side, _pz_cfg, _tier, regime=regime
                )
                if _pz_plan.get("skip"):
                    print(
                        f"  [MC-TOPUP] {instr}: prob-zone SKIP "
                        f"({_pz_plan.get('reason')}) → 不补仓"
                    )
                    continue
                print(f"  [LOTS/PROB] {_format_prob_audit(instr, side, _pz_plan)}")
                if _pz_cfg.get("SHADOW"):
                    _log_sizing_shadow(
                        {
                            "pair": instr,
                            "direction": side,
                            "applied": True,
                            "source": "MC-TOPUP",
                            **_pz_plan,
                        }
                    )
                target = int(_pz_plan["size_units"])
        except Exception as _pz_exc:
            print(
                f"  [MC-TOPUP] {instr}: prob-zone sizing skipped (non-fatal): {_pz_exc}"
            )
        _lot_floor = max(1, min(int(_MC_MIN_LOT), int(_EFFECTIVE_LOTS)))
        target = max(_lot_floor, min(int(target), int(_EFFECTIVE_LOTS)))
        add_units = target - int(cur)
        if add_units <= 0:
            print(
                f"  [POSITION] At target — cannot increment "
                f"({instr}: {int(cur)} 已达目标 {target} 手 | tier={_tier} → 不加仓)"
            )
            continue

        print(
            f"  [POSITION] Same-direction exists → one-shot to target +{add_units} "
            f"({int(cur)}→{target} | tier={_tier} first={_feu})"
        )

        # ---- Stage 2b: cap guard ------------------------------------------
        # 位置：全部资格检查（regime / 方向 / target / SL·TP）之后、dry-run/下单
        # 决策之前 —— 仅对真正会提交的候选评估，避免误导性 block 日志。
        _signed_units = add_units if side == "BUY" else -add_units
        if _guard_active and _shadow_eval_alive:
            try:
                _base, _quote = instr.split("_")
                _s_unit = 1 if _signed_units > 0 else -1
                _new_base = _rt_net.get(_base, 0) + _s_unit
                _new_quote = _rt_net.get(_quote, 0) - _s_unit
                _new_count = _rt_count + 1
                _would_block_reason = None
                if cross_net_cap is not None and (
                    abs(_new_base) > cross_net_cap or abs(_new_quote) > cross_net_cap
                ):
                    _would_block_reason = "NET_CAP"
                elif (
                    max_open_positions is not None
                    and _new_count > max_open_positions
                ):
                    _would_block_reason = "MAX_OPEN_POSITIONS"
            except Exception as exc:
                # 单 pair cap 评估失败 → 仅跳过该 pair，不影响其它 pair
                print(f"  [MC-TOPUP] {instr}: cap 评估失败 → 跳过该 pair: {exc}")
                continue
            _mc_topup_cap_guard_shadow_log(
                {
                    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "event": "MC_TOPUP_CAP_GUARD",
                    "mode": _guard,
                    "instrument": instr,
                    "side": side,
                    "units_from": int(cur),
                    "units_to": int(target),
                    "add_units": add_units,
                    "signed_units": _signed_units,
                    "cross_net_cap": cross_net_cap,
                    "max_open_positions": max_open_positions,
                    "runtime_net": dict(_rt_net),
                    "runtime_count": _rt_count,
                    "would_block": bool(_would_block_reason),
                    "reason": _would_block_reason or "OK",
                },
                f"  [MC-TOPUP {_guard.upper()}] {instr} {side} +{add_units} | "
                f"net_cap={cross_net_cap} max_pos={max_open_positions} "
                f"rt_count={_rt_count} | "
                f"{'WOULD BLOCK: ' + _would_block_reason if _would_block_reason else 'ok'}",
            )
            if _guard == "enforce" and _would_block_reason:
                print(
                    f"  [MC-TOPUP CAP-GUARD] ❌ enforce BLOCK {instr} {side} "
                    f"+{add_units} ({_would_block_reason})"
                )
                continue

        print(
            f"  [MC-TOPUP] {'DRY ' if dry_run else ''}{side} {instr}: "
            f"STRONG_MOMENTUM + 方向一致 | {int(cur)}→{target} 手 (+{add_units}) "
            f"| rule=one-shot first={_feu} max={_EFFECTIVE_LOTS} "
            f"hold≥{_MC_MIN_HOLD_MIN}min cooldown≥{_MC_TOPUP_COOLDOWN_MIN}min "
            f"| fresh entry={_fresh_entry} SL={sl} TP={tp}"
        )
        if dry_run:
            continue

        try:
            _ce = build_client_extensions(
                {
                    "pair": instr,
                    "action": side,
                    "stop_loss": sl,
                    "take_profit": tp,
                    "comment": (
                        f"MC-TOPUP prev={int(cur)} add={add_units} "
                        f"regime=STRONG tu={int(datetime.now(timezone.utc).timestamp())}"
                    ),
                },
                strategy_tag=(rec.get("raw_tag") or f"MC-TOPUP_{instr}"),
            )
            try:  # log-only risk gate
                from utils import risk_gate_shadow as _rgs
                from utils import risk_budget as _rgs_rb
                _rgs.log_entry(
                    "topup", _account_id, instr, side, add_units,
                    _all_open_trades_snapshot, _fetch_h1_candles_risk, _rgs_rb.fetch_nav,
                )
            except Exception as _rgs_exc:
                print(f"  [RISK_GATE] unavailable (non-fatal): {_rgs_exc}")

            _res = _trading_core.execute_market_trade(
                instrument=instr,
                action=side,
                units=add_units,
                stop_loss=float(sl),
                take_profit=float(tp),
                dry_run=False,
                client_extensions=_ce,
            )
        except Exception as exc:
            print(f"  [MC-TOPUP] ❌ execute error {instr}: {exc}")
            continue
        if not _res:
            print(f"  [MC-TOPUP] ❌ order failed {instr}")
            continue
        print(f"  [MC-TOPUP] ✅ {side} {instr} +{add_units} 手 submitted")

        # ---- Stage 2b: 成功下单后只读复核 --------------------------------
        # 用复核结果（而非假定的 +1）作为下一 pair 的模拟状态。复核失败：
        # shadow 仅停止 shadow 评估（绝不阻断实盘流程）；enforce 依 fail-closed
        # 中止本轮剩余补仓（严格告警/operator alert 属 Stage 4）。
        if _guard_active and _shadow_eval_alive:
            _ok, _payload = _mc_topup_post_fill_refresh(
                instr, _signed_units, _rt_pair_net.get(instr, 0.0), _rt_count
            )
            if not _ok:
                _shadow_eval_alive = False
                _mc_topup_cap_guard_shadow_log(
                    {
                        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "event": "MC_TOPUP_CAP_GUARD_REFRESH_FAIL",
                        "mode": _guard,
                        "instrument": instr,
                        "error": _payload.get("refresh_error"),
                    },
                    f"  [MC-TOPUP {_guard.upper()}] ⚠️ 复核失败 {instr} "
                    f"(不阻断下单): {_payload.get('refresh_error')}",
                )
                if _guard == "enforce":
                    print(
                        "  [MC-TOPUP CAP-GUARD] ❌ enforce 复核失败 → "
                        "中止本轮剩余补仓（fail-closed）"
                    )
                    break
            else:
                _rt_net = _payload["net"]
                _rt_count = _payload["count"]
                _rt_pair_net = _payload["pair_net"]
                _rec = _payload["record"]
                _mc_topup_cap_guard_shadow_log(
                    dict(
                        _rec,
                        ts=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        event="MC_TOPUP_CAP_GUARD_REFRESH",
                        mode=_guard,
                    ),
                    f"  [MC-TOPUP {_guard.upper()}] 复核 {instr} "
                    f"submitted={_signed_units:+d} expected="
                    f"{_rec['expected_pair_net']} observed={_rec['observed_pair_net']} "
                    f"count {_rec['observed_count_before']}→"
                    f"{_rec['observed_count_after']} kind={_rec['fill_kind']} "
                    f"matched={_rec['matched']}",
                )


# -------------------------------------------
# SL/TP Maintenance (per group)
# -------------------------------------------
def _maintain_group_positions(
    group_name: str, group_cfg: dict, dry_run: bool, global_scores: dict | None = None
) -> None:
    tag_prefix = group_cfg["tag_prefix"]
    quote_ccy = group_cfg["quote_ccy"]

    # Candle caches are keyed off the CYCLE-SCOPED `_CYCLE_CANDLES` below:
    # the same (instrument, timeout, count) request is fetched at most once
    # per cycle, across ALL groups, instead of once per group.
    print(
        f"\n  [MAINTAIN {group_name}] Scanning open trades tagged {tag_prefix}* (bot-owned only)"
    )
    try:
        open_trades = _all_open_trades_snapshot()
    except Exception as exc:
        print(f"  [MAINTAIN {group_name}] Fetch failed: {_short_oanda_error(exc)}")
        return

    # -----------------------------------------------------------------
    # HARD-INVARIANT boundary:
    #   ALL open_trades (DISCOVERY)
    #     → bot_owned_trades (AUTHORIZATION)
    #       → strategy_group filter (LOGIC)
    #
    # Any trade that does not pass `is_bot_owned_trade` is dropped
    # HERE — before risk processing, before override/early-exit
    # decisions, before SL updates.
    # -----------------------------------------------------------------
    bot_trades: List[Dict[str, Any]] = []
    skipped_manual = 0
    for t in open_trades:
        if is_bot_owned_trade(t):
            bot_trades.append(t)
        else:
            skipped_manual += 1
    if skipped_manual:
        print(
            f"  [MAINTAIN {group_name}] Ownership filter: "
            f"{len(bot_trades)} bot-owned kept / {skipped_manual} manual/other dropped"
        )

    # -----------------------------------------------------------------
    # Prune the risk-engine's pending-exit map against the set of trade
    # IDs currently open on the broker.  This removes stale entries for
    # positions closed by broker SL/TP, manual intervention or
    # unresolved partial fills (Bug #5 / Claude v22→v23 patch).
    # ALWAYS print an audit line so cycle logs prove the step ran.
    # -----------------------------------------------------------------
    _all_open_ids: List[str] = []
    for t in bot_trades:
        _tid = str(t.get("id", "") or t.get("tradeID", ""))
        if _tid:
            _all_open_ids.append(_tid)
    _prune = _risk_runner.prune_pending_exits(_all_open_ids)
    print(
        f"  [INFO] prune pending_exits: {_prune['removed']} removed | "
        f"open={_prune['open_count']} | pending={_prune['pending_count']}"
    )

    for trade in bot_trades:
        if not is_strategy_trade(trade, tag_prefix):
            continue
        instrument = trade.get("instrument", "")
        current_units = float(trade.get("currentUnits", 0))
        side = "BUY" if current_units > 0 else "SELL"
        tags = trade.get("clientExtensions", {}).get("tag", "")

        trade_id = str(trade.get("id", "") or trade.get("tradeID", ""))
        risk_side = "LONG" if current_units > 0 else "SHORT"
        _sl_raw = trade.get("stopLossOrder", {}).get("price")
        current_sl_val = float(_sl_raw) if _sl_raw else None

        # --- Gate-0 (min-hold) for RISK processing: ----------------------
        # Claude review: if a trade was opened seconds ago on a higher-TF
        # signal, the H1 momentum ratio may already be below -deadzone and
        # a noise-triggered false exit could fire before the trade has
        # any evidence.  To prevent this, we require the trade to be at
        # least MIN_HOLD_RISK_MIN minutes old before invoking process_h1_bar
        # / process_daily_bar.  Early-exit Gate-0 below enforces its own
        # (stricter) 180min / 7d thresholds independently.
        _ot_raw = None
        if hasattr(trade, "openTime"):
            _ot_raw = trade.openTime
        if _ot_raw is None and isinstance(trade, dict):
            _ot_raw = trade.get("openTime")
        if _ot_raw is None:
            try:
                raw_dict = getattr(trade, "dict", lambda: {})()
                if isinstance(raw_dict, dict):
                    _ot_raw = raw_dict.get("openTime")
            except Exception:
                _ot_raw = None
        _open_dt = _parse_oanda_openTime(_ot_raw)
        _age_min = 0.0
        _gate0_risk_hold_min = float(group_cfg.get("MIN_HOLD_RISK_PROCESS_MIN", 45))
        if _open_dt is not None:
            _age_min = max(
                0.0, (datetime.now(timezone.utc) - _open_dt).total_seconds() / 60.0
            )
        _risk_gate0_ok = _open_dt is not None and _age_min >= _gate0_risk_hold_min

        _gate0_need = max(0.0, _gate0_risk_hold_min)
        if not trade_id:
            print(
                f"  [RISK-H1 {group_name}] {instrument} {risk_side}: SKIP — no trade_id on record"
            )
        elif not _risk_gate0_ok:
            _age_str = (
                f"{_age_min:.0f}min" if _open_dt is not None else "openTime-missing"
            )
            print(
                f"  [RISK GATE0 SKIP] age={_age_str} < {_gate0_need:.0f}min "
                f"— HOLD, no risk processing for T{trade_id} {instrument} {risk_side}"
            )
            print(
                f"  [RISK-H1 {group_name}] T{trade_id} {instrument} {risk_side}: "
                f"SKIP Gate-0 risk hold — age={_age_str} (need ≥{_gate0_need:.0f}min)"
            )
            print(
                f"  [RISK-D {group_name}] T{trade_id} {instrument} {risk_side}: "
                f"SKIP Gate-0 risk hold — daily SL untouched"
            )
        else:
            print(
                f"  [RISK GATE0 OK] age={_age_min:.0f}min ≥ MIN_HOLD {_gate0_need:.0f}min "
                f"— PASSED (T{trade_id} {instrument})"
            )
            h1_candles = _fetch_h1_candles_risk(instrument, count=40)
            report = _risk_runner.process_h1_bar(
                trade_id=trade_id,
                symbol=instrument,
                side=risk_side,
                raw_h1_candles=h1_candles,
                is_in_event_window=False,
            )
            print(
                f"  [RISK-H1 {group_name}] T{trade_id} {instrument} {risk_side}: "
                f"{report.status.name} | {report.message}"
            )
            if report.status == ReconcileStatus.STATE_UNKNOWN:
                print(
                    f"    ⚠️  STATE UNKNOWN — trigger alert, manual check recommended "
                    f"(remaining_units={report.remaining_units})"
                )
            if report.status in (
                ReconcileStatus.SUCCESS_CLOSED,
                ReconcileStatus.ALREADY_CLOSED,
            ):
                continue

            if dry_run:
                print(
                    f"  [RISK-D {group_name}] T{trade_id} {instrument} {risk_side}: "
                    f"DRY-RUN — skip daily SL update"
                )
            else:
                daily_candles = _fetch_daily_candles_risk(instrument, count=120)
                try:
                    bid, ask = _trading_core.get_bid_ask(instrument)
                    if bid is None or ask is None:
                        raise ValueError("bid/ask unavailable")
                except Exception as _sl_exc:
                    print(
                        f"  [RISK-D {group_name}] T{trade_id} {instrument}: "
                        f"skip SL update — {_sl_exc}"
                    )
                else:
                    try:
                        sl_result = _risk_runner.process_daily_bar(
                            trade_id=trade_id,
                            symbol=instrument,
                            side=risk_side,
                            current_broker_sl=current_sl_val,
                            current_bid=bid,
                            current_ask=ask,
                            raw_daily_candles=daily_candles,
                        )
                        print(
                            f"  [RISK-D {group_name}] T{trade_id} {instrument} {risk_side}: "
                            f"SL={sl_result.name} | bid={bid} ask={ask}"
                        )
                    except ValueError as _ve:
                        print(
                            f"  [RISK-D {group_name}] T{trade_id} {instrument}: "
                            f"daily ATR not ready ({_ve}) — will retry next cycle"
                        )

        # ============================================================
        # EARLY-EXIT (runner-initiated close): original 5-Gate logic only.
        #
        # The ExitArbitrator used to encapsulate this; it has been removed,
        # so the 5-gate logic below is the single source of truth.
        #
        # OVERRIDE TRADES: by default gate-0 threshold = 10080 min (7 days)
        #   AND runner close is disabled entirely. Overrides live/die
        #   only by broker SL/TP.
        # ============================================================
        is_override_trade = "OVERRIDE" in tags or (
            isinstance(tags, str) and "override" in tags.lower()
        )

        ee_cfg = _EARLY_EXIT_CFG
        if is_override_trade and ee_cfg["OVERRIDE_DISABLE_RUNNER"]:
            print(
                f"  [MAINTAIN {group_name}] {instrument}: OVERRIDE trade "
                f"→ runner close disabled (broker SL/TP only); tag={tags}"
            )
            continue

        min_hold_min = (
            ee_cfg["OVERRIDE_MIN_HOLD_MIN"]
            if is_override_trade
            else ee_cfg["MIN_HOLD_MIN"]
        )
        ma_req = (
            ee_cfg["MA_REQ_OVERRIDE"] if is_override_trade else ee_cfg["MA_REQ_NORMAL"]
        )
        # ---- Resolve exit_mode (xm) from clientExtensions.comment.
        # TH (Trend-Hold) trades strip M30 from exit authority — only D/H4/H1
        # can trigger Gate 2, so intraday M30 flickers don't kill a D-trend.
        # Legacy positions without xm tag default to STD (backward compatible).
        _exit_mode = "STD"
        try:
            _ce = getattr(trade, "clientExtensions", None)
            _cmt = (
                getattr(_ce, "comment", None)
                if _ce is not None
                else (
                    trade.get("clientExtensions", {}).get("comment", "")
                    if isinstance(trade, dict)
                    else None
                )
            )
            if isinstance(_cmt, str) and _cmt:
                _xm_val = parse_strategy_comment(_cmt).get("xm", "STD")
                if _xm_val in ("TH", "STD"):
                    _exit_mode = _xm_val
        except Exception:
            _exit_mode = "STD"
        _tf_ma_base = ee_cfg["TF_MA"]
        if _exit_mode == "TH":
            tf_ma = ["D", "H4", "H1"]
        else:
            tf_ma = list(_tf_ma_base)
        tf_macd = ee_cfg["TF_MACD"]
        macd_agree_min = ee_cfg["MACD_AGREE_TF"]
        rev_abs_min = ee_cfg["STRENGTH_REV_ABS"]
        rev_rank_drop = ee_cfg["STRENGTH_REV_RANK_DROP"]
        allow_at_loss = ee_cfg["ALLOW_AT_LOSS"]
        require_h4 = ee_cfg["REQUIRE_H4"]

        ee_label = "OVERRIDE-EXIT" if is_override_trade else "EARLY-EXIT"

        # ---- Gate 0: MIN-HOLD ----
        gate0_ok = False
        age_min_str = "n/a"
        _ot_raw = None
        if hasattr(trade, "openTime"):
            _ot_raw = trade.openTime
        if _ot_raw is None and isinstance(trade, dict):
            _ot_raw = trade.get("openTime")
        if _ot_raw is None:
            try:
                # Fallback: inspect dict() accessor (oandapyV20 objects expose this)
                raw = getattr(trade, "dict", lambda: {})()
                if isinstance(raw, dict):
                    _ot_raw = raw.get("openTime")
            except Exception:
                _ot_raw = None
        open_dt = _parse_oanda_openTime(_ot_raw)
        if open_dt is not None:
            age_min = max(
                0.0, (datetime.now(timezone.utc) - open_dt).total_seconds() / 60.0
            )
            age_min_str = f"{age_min:.0f}min"
            gate0_ok = age_min >= float(min_hold_min)
        else:
            # If we cannot determine age, fail-closed: keep trade open.
            gate0_ok = False
            print(
                f"  [{ee_label} {group_name}] {instrument}: gate0(MIN_HOLD) SKIP — cannot parse openTime"
            )

        # ---- Gate 1: STRENGTH reversal ----
        # For Gate 1 we need the per-instrument strength score against the
        # group's quote-side peers.  Uses the precomputed `global_scores`
        # dict (currency → float) that is built ONCE per runner cycle, so
        # no redundant API calls and no signature drift risk.
        gate1_ok = False
        gate1_reason = None
        try:
            g_quote_ccy = group_cfg.get("quote_ccy", "USD")
            g_inst_dict = group_cfg.get("instruments") or {}
            group_pairs_peer = list(g_inst_dict.keys())
            # The strength comparison set must contain ALL peers of the group
            # so rank-drop is meaningful.  Fall back to the group's full
            # instrument list even if only one pair is open right now.
            compare_set = list(dict.fromkeys(group_pairs_peer + [instrument]))
            _scores = global_scores or {}
            inst_base = instrument.replace("_" + g_quote_ccy, "")

            def _score(pair: str) -> float | None:
                b = pair.replace("_" + g_quote_ccy, "")
                if b not in _scores or g_quote_ccy not in _scores:
                    return None
                return _scores[b] - _scores[g_quote_ccy]

            current_score = _score(instrument) if _scores else None

            # --- Declare open_score/open_rank BEFORE any fallback usage.
            # open_score/open_rank come from the trade's clientExtensions
            # comment string; we parse them early so the single-pair FALLBACK
            # block can safely print them.
            open_score: float | None = None
            open_rank: int | None = None
            try:
                _comment_str = None
                try:
                    ce = getattr(trade, "clientExtensions", None)
                    if ce is not None:
                        _comment_str = getattr(ce, "comment", None)
                except Exception:
                    _comment_str = None
                if isinstance(_comment_str, str) and _comment_str:
                    _parsed = parse_strategy_comment(_comment_str)
                    if isinstance(_parsed, dict):
                        for _k in (
                            "entry_strength_score",
                            "open_strength_score",
                            "sc",
                            "strength_score",
                        ):
                            if _k in _parsed and _parsed[_k] is not None:
                                try:
                                    open_score = float(_parsed[_k])
                                    break
                                except Exception:
                                    pass
                        for _k in ("entry_strength_rank", "open_rank", "rk", "rank"):
                            if _k in _parsed and _parsed[_k] is not None:
                                try:
                                    open_rank = int(_parsed[_k])
                                    break
                                except Exception:
                                    pass
            except Exception:
                open_score = None
                open_rank = None

            # --- Part 4 Gate1 FALLBACK for single-pair groups --------------
            # Groups like CHF with only one instrument (USD_CHF) have an
            # empty compare_set.  Instead of closing Gate1 forever (which
            # leaves the position *only* protected by broker SL/TP), we
            # substitute "current strength percentile within self-history
            # of recent H1 score proxies" for the group rank.  When rank
            # flips from near-top to near-bottom (≥drop thresholds) we
            # still fire reversal.
            _used_fallback_rank = False
            _fallback_rank: int | None = None
            _fallback_window_size = 20  # ~20h of history, proxy for intraday
            _fallback_total_peers = 5  # synthetic 5-bucket ranking: 0..4
            if len(compare_set) <= 1 and current_score is not None:
                try:
                    _fallback_candles = _fetch_h1_candles_risk(
                        instrument, count=_fallback_window_size + 1
                    )
                    if len(_fallback_candles) >= 3:
                        _closes = [
                            float(c.get("close", 0.0))
                            for c in _fallback_candles
                            if float(c.get("close", 0.0)) > 0
                        ]
                        if _closes and len(_closes) >= 3:
                            # Proxy per-bar "relative strength" = current close
                            # vs the previous bars.  We then compute the
                            # current bar's rank within a sliding synthetic
                            # peer list of size 5 — the higher the current
                            # close vs history the stronger the buy-side rank.
                            _latest = _closes[-1]
                            _hist = _closes[:-1] if len(_closes) > 1 else _closes
                            _rank_val = sum(1 for x in _hist if _latest > x)
                            _n = max(len(_hist), 1)
                            # Map [0..n-1] → 0..(N-1) quantile buckets
                            _q = (
                                int(_rank_val * _fallback_total_peers / _n)
                                if _n > 0
                                else 0
                            )
                            _fallback_rank = max(0, min(_fallback_total_peers - 1, _q))
                            _used_fallback_rank = True
                            print(
                                f"    [GATE1 FALLBACK] {group_name} single-pair → "
                                f"use self-history rank (window={len(_closes)}h, "
                                f"open_rank bucket={open_rank}, current_rank bucket="
                                f"{_fallback_rank})"
                            )
                except Exception as _fb_exc:
                    print(
                        f"    [GATE1 FALLBACK WARN] {group_name} self-history err: "
                        f"{_fb_exc} — keeping group-score gate"
                    )
            # ---------------------------------------------------------------
            # (note: the comment-tag parsing block that used to live here
            # was hoisted above so the FALLBACK block above can reference
            # open_score/open_rank before they are overwritten by later
            # gate logic).
            # --- Post-open strength-reversal via score sign-flip + min abs

            # Strength-reversal via score sign-flip + min abs
            if (
                current_score is not None
                and open_score is not None
                and open_score != 0.0
            ):
                sign_flip = (open_score > 0.0 and current_score < 0.0) or (
                    open_score < 0.0 and current_score > 0.0
                )
                if sign_flip and abs(current_score) >= rev_abs_min:
                    gate1_ok = True
                    gate1_reason = (
                        f"SCORE open={open_score:+.3f}→now={current_score:+.3f} "
                        f"(flip+abs≥{rev_abs_min})"
                    )

            # Strength-reversal via rank drop
            _did_rank_compare = False
            if not gate1_ok and open_rank is not None and compare_set:
                # Compute current rank (sort by score ASC so #0 = weakest)
                scored = [(p, _score(p)) for p in compare_set]
                scored = [(p, s) for (p, s) in scored if s is not None]
                scored.sort(key=lambda x: x[1])
                current_rank = next(
                    (i for i, (p, _) in enumerate(scored) if p == instrument), None
                )
                if current_rank is not None:
                    _did_rank_compare = True
                    drop = abs(current_rank - open_rank)
                    # Reversal: rank went from "top of list (strong buy)"
                    # to "bottom of list (strong sell)" relative side = flipped.
                    signs_differ = True
                    if (
                        current_score is not None
                        and open_score is not None
                        and open_score != 0.0
                    ):
                        signs_differ = (open_score > 0) != (current_score > 0)
                    if drop >= rev_rank_drop and signs_differ:
                        gate1_ok = True
                        gate1_reason = (
                            f"RANK open={open_rank}→now={current_rank} "
                            f"(drop={drop}≥{rev_rank_drop})"
                        )

            # Part 4 Gate1 FALLBACK branch (for CHF-style single-pair groups):
            # When compare_set is empty, treat synthetic rank buckets the same
            # as multi-pair ranks.  Note: for true 1-pair groups, open_rank is
            # always 0 (since there's only one ranked peer), so we compare
            # against the history-bucket mean — if we dropped ≥ 2 buckets
            # *and* strength sign flipped, trigger.
            if (
                not gate1_ok
                and not _did_rank_compare
                and _used_fallback_rank
                and _fallback_rank is not None
            ):
                _bucket_drop_threshold = max(
                    2,
                    int(max(1, int(rev_rank_drop * 3 / 4)) + 1),
                )
                _signs_differ_fb = False
                if (
                    current_score is not None
                    and open_score is not None
                    and open_score != 0.0
                ):
                    _signs_differ_fb = (open_score > 0) != (current_score > 0)
                _center_ref_bucket = (
                    int(_fallback_total_peers / 2)
                    if (open_rank is None or len(compare_set) <= 1)
                    else int(open_rank)
                )
                # -------------------------------------------------------
                # DIRECTION-AWARE deterioration (P0 fix).
                #
                # The previous `abs(_fallback_rank - _center_ref_bucket)`
                # treated BOTH tails as deterioration: for a BUY, a rank
                # of 4 (price making new highs === thesis INTACT) and a
                # rank of 0 (price breaking down === thesis BROKEN) were
                # equally "2 buckets away from centre".  That is a
                # self-confirming reversal loop: the better the trade
                # performed, the more certainly Gate 1 declared it dead.
                # (Observed on USD_CHF 2026-09-30: price printing new
                # highs, gate1=PASS, bucket 2→4.)
                #
                # Deterioration is now measured ONLY in the direction that
                # damages the open position:
                #   BUY  → rank must FALL below the reference  (weakness)
                #   SELL → rank must RISE above the reference  (strength)
                # Moving favourably yields drop=0 and can never fire Gate 1.
                # -------------------------------------------------------
                if side == "SELL":
                    _drop_fb = max(0, _fallback_rank - _center_ref_bucket)
                else:
                    # BUY (default/fallback-safe): weakness = lower rank
                    _drop_fb = max(0, _center_ref_bucket - _fallback_rank)
                if _drop_fb >= _bucket_drop_threshold or (
                    current_score is not None
                    and open_score is not None
                    and open_score != 0.0
                    and ((open_score > 0) != (current_score > 0))
                    and abs(current_score) >= rev_abs_min
                    and _drop_fb >= max(1, _bucket_drop_threshold - 1)
                ):
                    gate1_ok = True
                    gate1_reason = (
                        f"RANK FALLBACK open(bucket={_center_ref_bucket})→"
                        f"now(bucket={_fallback_rank}) "
                        f"(drop={_drop_fb}≥{_bucket_drop_threshold})"
                    )
                    if _signs_differ_fb:
                        gate1_reason += " + sign-flip match"
            # If no open_score/open_rank in comment, fail-closed gate1
            # (we need an apples-to-apples comparison to claim "reversal").
            if not gate1_ok and (open_score is None and open_rank is None):
                gate1_reason = (
                    "NO_OPEN_SCORE/RANK (cannot compute reversal) → gate1 CLOSED"
                )
            elif not gate1_ok:
                gate1_reason = (
                    f"open_sc={open_score} now_sc={current_score} "
                    f"open_rk={open_rank} → no reversal"
                )
        except Exception as _e1:
            gate1_ok = False
            gate1_reason = f"STRENGTH lookup err: {_e1}"

        # ---- Gate 2: MA aligned against side ----
        gate2_ok = False
        ma_align: str | None = None
        try:
            ma_result = check_ma5_cross(
                instrument,
                require_aligned=ma_req,
                timeframes=tf_ma,
                cross_lookback=4,
                cross_weight=1.0,
                slope_weight=0.8,
                verbose=False,
            )
            ma_align = ma_result
            # ma_align ∈ {"BUY","SELL",None,"ABOVE","BELOW"} depending on
            # the helper path; map to side tokens.
            ma_opposite = False
            if isinstance(ma_align, str):
                ma_up = ma_align in ("BUY", "ABOVE", "LONG", "EXPAND_UP")
                ma_down = ma_align in ("SELL", "BELOW", "SHORT", "EXPAND_DOWN")
                # For a BUY trade, ma_down is opposite.
                if side == "BUY" and ma_down:
                    ma_opposite = True
                elif side == "SELL" and ma_up:
                    ma_opposite = True
                else:
                    # If the helper produced a numeric alignment score we
                    # also try to interpret via alignment_count key on the
                    # raw returned dict variant.
                    pass
            # Try dict form: {"direction":"BUY","aligned_count":3, ...}
            try:
                if isinstance(ma_result, dict) and "aligned_count" in ma_result:
                    d = (ma_result.get("direction") or "").upper()
                    if (side == "BUY" and d.startswith("SELL")) or (
                        side == "SELL" and d.startswith("BUY")
                    ):
                        ac = int(ma_result.get("aligned_count", 0))
                        if ac >= int(ma_req):
                            ma_opposite = True
            except Exception:
                pass
            # H4 confirmation check
            h4_confirms = True
            if require_h4:
                try:
                    h4_align = check_ma5_cross(
                        instrument,
                        require_aligned=0.1,
                        timeframes=["H4"],
                        cross_lookback=4,
                        cross_weight=1.0,
                        slope_weight=0.8,
                        verbose=False,
                    )
                    h4_up = isinstance(h4_align, str) and h4_align in (
                        "BUY",
                        "ABOVE",
                        "LONG",
                        "EXPAND_UP",
                    )
                    h4_down = isinstance(h4_align, str) and h4_align in (
                        "SELL",
                        "BELOW",
                        "SHORT",
                        "EXPAND_DOWN",
                    )
                    if side == "BUY" and not h4_down:
                        h4_confirms = False
                    elif side == "SELL" and not h4_up:
                        h4_confirms = False
                except Exception:
                    h4_confirms = False  # fail-closed if H4 cannot be read
            gate2_ok = bool(ma_opposite) and bool(h4_confirms)
        except Exception as _e2:
            gate2_ok = False
            ma_align = f"err:{_e2}"

        # ---- Gate 3: MACD histogram opposite on ≥N TFs ----
        gate3_ok = False
        macd_per_tf: dict[str, str | None] = {}
        try:
            macd_info = check_macd_histogram(
                instrument,
                timeframes=tf_macd,
                verbose=False,
            )
            agree = 0
            if isinstance(macd_info, dict):
                per_tf = macd_info.get("per_tf") or {}
                for tf_key in tf_macd:
                    tf_d = None
                    if isinstance(per_tf, dict) and tf_key in per_tf:
                        tf_entry = per_tf[tf_key]
                        if isinstance(tf_entry, dict):
                            tf_d = (
                                tf_entry.get("direction") or tf_entry.get("trend") or ""
                            ).upper()
                        elif isinstance(tf_entry, str):
                            tf_d = tf_entry.upper()
                    else:
                        tf_d = None
                    macd_per_tf[tf_key] = tf_d
                    if not tf_d:
                        continue
                    up = ("UP" in tf_d) or ("EXPAND_UP" == tf_d) or ("BUY" == tf_d)
                    down = (
                        ("DOWN" in tf_d) or ("EXPAND_DOWN" == tf_d) or ("SELL" == tf_d)
                    )
                    if (side == "BUY" and down) or (side == "SELL" and up):
                        agree += 1
            gate3_ok = agree >= macd_agree_min
        except Exception as _e3:
            gate3_ok = False

        # ---- Gate 4: P/L rule (don't exit at loss unless allowed) ----
        gate4_ok = False
        pl_brief = "n/a"
        try:
            # Unrealized P/L extraction (P0 fix).
            #
            # OANDA's v20 Trade object exposes `unrealizedPL` as a plain
            # attribute, but the runner also receives trades as raw dicts
            # and as objects that only surface values through .dict().
            # The original `getattr(trade, "unrealizedPL", None)` therefore
            # yielded pl=n/a on every cycle in the live log, which silently
            # held Gate 4 permanently CLOSED — and, because the 5-gate model
            # is an AND, made the entire early-exit engine inert.
            #
            # Resolution order (first value that parses wins):
            #   1. attribute  unrealizedPL
            #   2. attribute  unrealized_pl
            #   3. mapping    trade["unrealizedPL"]
            #   4. mapping    trade["unrealized_pl"]
            #   5. .dict()    "unrealizedPL" / "unrealized_pl"
            # If ALL fail we keep the historical fail-closed behaviour
            # (Gate 4 stays closed) — see note below.
            upl = getattr(trade, "unrealizedPL", None)
            if upl is None:
                upl = getattr(trade, "unrealized_pl", None)
            if upl is None and isinstance(trade, dict):
                upl = trade.get("unrealizedPL", trade.get("unrealized_pl"))
            if upl is None:
                try:
                    _raw_d = getattr(trade, "dict", lambda: {})()
                    if isinstance(_raw_d, dict):
                        upl = _raw_d.get("unrealizedPL", _raw_d.get("unrealized_pl"))
                except Exception:
                    upl = None
            price = getattr(trade, "price", None)
            if upl is not None:
                try:
                    f_upl = float(upl)
                    pl_brief = f"unrealPL={f_upl:+.2f}"
                    if f_upl >= 0.0:
                        gate4_ok = True
                    elif allow_at_loss:
                        gate4_ok = True
                        pl_brief += " (LOSS EXIT ALLOWED)"
                except Exception:
                    pass
            else:
                pl_brief = "n/a (unrealizedPL not exposed by broker feed)"
            # If no unrealPL field, we can't tell → fail-closed for safety
        except Exception as _e4:
            gate4_ok = False
            pl_brief = f"pl-err:{_e4}"

        gates_passed = gate0_ok and gate1_ok and gate2_ok and gate3_ok and gate4_ok

        # ---- Summary log (single line every cycle, so we can audit) ----
        def _b(v):
            return "PASS" if v else "----"

        print(
            f"  [{ee_label} GATES {group_name}] {instrument} {side} "
            f"[age={age_min_str}] "
            f"G0(minhold)={_b(gate0_ok)} G1(strength-rev)={_b(gate1_ok)} "
            f"G2(MA-opp)={_b(gate2_ok)} G3(MACD≥{macd_agree_min})={_b(gate3_ok)} "
            f"G4(PL-rule)={_b(gate4_ok)} | "
            f"ma={ma_align} macd={macd_per_tf} pl={pl_brief} "
            f"g1={gate1_reason or ''}"
        )

        if gates_passed:
            reasons = []
            if gate0_ok:
                reasons.append(f"age≥{min_hold_min}min")
            reasons.append(f"STRENGTH:{gate1_reason or 'reversed'}")
            reasons.append(f"MA-OPPOSITE:{ma_align}")
            reasons.append(f"MACD-OPPOSITE({gate3_ok})")
            reasons.append(f"PL:{pl_brief}")
            print(
                f"  [{ee_label} {group_name}] {instrument} {side}: "
                f"ALL 5 GATES PASSED → {' + '.join(reasons)} → closing (bot-owned only)"
            )
            if not dry_run:
                ok, info = _close_bot_trades_for_instrument(
                    instrument,
                    req_id_prefix=(
                        "OVERRIDE_BOT" if is_override_trade else "EARLYEXIT_BOT"
                    ),
                )
                pl_line = ""
                if isinstance(info, dict):
                    for _k in ("realizedPL", "pl", "p/l"):
                        if _k in info and info[_k] not in (None, ""):
                            pl_line = f" pl={info[_k]}"
                            break
                print(f"    close result: ok={ok}{pl_line} info={info}")
            else:
                print(f"    [DRY-RUN] Would close bot trades on {instrument}")
        # ---- END EARLY-EXIT 5 GATES ----


# -------------------------------------------
# Main cycle
# -------------------------------------------
_early_exit_cfg = {
    "MIN_HOLD_MIN": 180,
    "ALLOW_AT_LOSS": False,
    "STRENGTH_REV_ABS": 0.3,
    "MA_REQ_NORMAL": 2,
    "TF_MA": ["D", "H4", "H1", "M30"],
    "TF_MACD": ["D", "H4", "H1"],
    "MACD_AGREE_TF": 2,
}


def run_cycle(dry_run: bool = None):
    _cycle_start = time.time()
    if dry_run is None:
        dry_run = _args.dry_run

    _lock = _acquire_profile_lock(_args.profile, account_id=_account_id)

    # Self-check banner for LOCK isolation (per-hostname + per-account + per-profile).
    # If two accounts share a single hostname (e.g. demo+live profiles sharing
    # oraclevm), each account will get a DIFFERENT lock file and can truly run
    # concurrently.  Same account on two hosts also get different locks.
    try:
        import socket as _sck

        _chk_host = _sck.gethostname().strip().lower() or "unknownhost"
    except Exception:
        _chk_host = "unknownhost"
    print(
        f"[LOCK] Isolation OK: hostname={_chk_host} account={_account_id} "
        f"profile=p{_args.profile} → concurrent runners on different "
        "accounts/hosts no longer block each other."
    )

    if _check_emergency_lock():
        print(
            "[EMERGENCY] Lock file exists — skipping cycle. Delete .emergency_close_lock_v3 to resume."
        )
        return

    global _EFFECTIVE_LOTS, _MAX_OPEN_POSITIONS, _cross_net_cap, _MC_MIN_LOT
    global _MC_MIN_POS_ENABLED
    global _MC_TOPUP_CAP_GUARD
    global _MC_MIN_HOLD_MIN, _MC_TOPUP_SPLIT_RATIOS, _MC_TOPUP_COOLDOWN_MIN
    _EFFECTIVE_LOTS = _resolve_effective_lots()
    _MC_MIN_LOT = _resolve_min_lot()
    _MC_MIN_POS_ENABLED = bool(
        _env_or_config("MIN_LOT_STRONG_ENABLED", _MC_MIN_POS_ENABLED, value_type=bool)
    )
    _MC_TOPUP_CAP_GUARD = _resolve_mc_topup_cap_guard()
    _MC_MIN_HOLD_MIN = _resolve_min_hold_min()
    _MC_TOPUP_COOLDOWN_MIN = _resolve_topup_cooldown_min()
    _MC_TOPUP_SPLIT_RATIOS = _resolve_topup_split_ratios()

    # Clear every cycle-scoped cache at the START of the cycle so that no
    # snapshot / candle / spec survives into the next run (the scheduler may
    # invoke run_cycle() repeatedly in one process).
    _cycle_cache_reset()

    # Stage C 影子日志：为本周期生成 cycle_id 并重置信号序号（log-only）。
    _shadow_cycle_new()
    try:  # risk gate: record day-start / peak NAV every cycle
        from utils import risk_gate_shadow as _rgs
        from utils import risk_budget as _rgs_rb
        _rgs.observe_nav(_account_id, _rgs_rb.fetch_nav)
    except Exception as _rgs_exc:
        print(f"  [RISK_GATE] unavailable (non-fatal): {_rgs_exc}")

    # Resolve cycle-level configuration ONCE.  _strategy_groups / TRADE_JPY /
    # STRENGTH_PAIRS are immutable for the duration of the cycle, so re-reading
    # them in three separate loops only adds overhead and creates opportunities
    # for the loops to disagree with each other.
    #
    # IMPORTANT: the pre-filter list (pattern -> _all_trade_pairs) is
    # deliberately NOT used to decide which groups are iterated.  Group
    # iteration stays keyed on _strategy_groups exactly as before, so a group
    # whose pairs happen not to match the `_<quote>` pattern still gets its
    # MAINTAIN (risk + early-exit) pass.  Dropping that pass would silently
    # weaken risk management for open positions.
    _trade_jpy_enabled = bool(getattr(_config_bot, "TRADE_JPY", True))
    _trade_chf_enabled = bool(getattr(_config_bot, "TRADE_CHF", True))

    _group_enabled_map: dict[str, bool] = {
        "JPY": _trade_jpy_enabled,
        "CHF": _trade_chf_enabled,
    }

    _enabled_groups: list[tuple[str, dict]] = []
    for gname, gcfg in _strategy_groups.items():
        if _GROUP_ONLY_NAME is not None:
            if gname != _GROUP_ONLY_NAME:
                continue
        else:
            if gname in _group_enabled_map and not _group_enabled_map[gname]:
                continue
        _enabled_groups.append((gname, gcfg))

    _skipped_group_names = [
        gname
        for gname in _strategy_groups
        if not any(gn == gname for gn, _ in _enabled_groups)
    ]

    _now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    _groups_str = ", ".join(
        f"{g}[{cfg['quote_ccy']}]" for g, cfg in _strategy_groups.items()
    )
    print(
        f"\n{'=' * 70}\n"
        f"  BASE-CURRENCY STRENGTH BOT — SCHEDULED RUNNER v3.0\n"
        f"{'=' * 70}\n"
        f"  Strategy : Global strength matrix → per-group dominance filter → signal\n"
        f"  Groups   : {_groups_str}\n"
        f"  NetCap   : {_cross_net_cap}/ccy | Override  : enabled={getattr(_config_bot, 'DOMINANCE_OVERRIDE_ENABLED', True)}\n"
        f"  Profile  : {_profile_name} | Env: {_oanda_profile['env'].upper()} | DryRun: {dry_run}\n"
        f"  Account  : {_account_id}\n"
        f"  Lots     : {_EFFECTIVE_LOTS}\n"
        f"  MinLot   : {_MC_MIN_LOT} | MCregimeSignal={'ON' if _MC_MIN_POS_ENABLED else 'OFF'}\n"
        f"  MaxPos   : {_MAX_OPEN_POSITIONS} ({'LIVE' if _IS_LIVE else 'DEMO'}) | "
        f"MaxEntries: {_args.max_entries}\n"
        f"  Time     : {_now}\n"
        f"{'=' * 70}"
    )

    _safe_emit(
        "BOT_CYCLE",
        account_id=_account_id,
        status="STARTED",
        comment=f"profile={_profile_name} dry_run={dry_run}",
        payload={
            "profile": _profile_name,
            "dry_run": dry_run,
            "strategy_version": "v3.2.0",
            "source_host": None,
        },
    )

    _sltp_guardian(dry_run=dry_run)

    print("\n[RUNNER] Building global strength matrix (shared across all groups)...")
    _global_scores = build_strength_matrix()
    print(format_strength_ranking(_global_scores))

    _print_dxy_reference(_global_scores)

    _run_composite_observation(_global_scores)

    _jpy_index = print_live_jpy_index(_global_scores)

    # ===== P1: 28 对横截面强弱矩阵（默认开；失败仅告警，不影响主链路/下单） =====
    global _GLOBAL_REPORT_28
    _GLOBAL_REPORT_28 = None
    if _S28_AVAILABLE and _s28.enabled():
        try:
            _GLOBAL_REPORT_28 = _s28.safe_compute()
            if _GLOBAL_REPORT_28 is not None:
                print(_GLOBAL_REPORT_28.ranking_lines())
        except Exception as _s28_exc:
            print(
                f"  [STRENGTH28] cycle skipped (non-fatal): "
                f"{type(_s28_exc).__name__}: {_s28_exc}"
            )
            _GLOBAL_REPORT_28 = None

    if _skipped_group_names:
        print(
            f"\n  [SKIP GROUPS {', '.join(_skipped_group_names)}] disabled via CLI/run.env "
            "→ skip MAINTAIN (risk + early-exit) for these groups."
        )

    for gname, gcfg in _enabled_groups:
        _maintain_group_positions(gname, gcfg, dry_run, _global_scores)

    # ===== 主动出局 (WEAK-STRENGTH EXIT): 平掉组内支撑分垫底的持仓 =====
    try:
        _weak_exit_scan_v31(dry_run, _global_scores)
    except Exception as e:
        print(f"  [WEAK-EXIT] scan error (non-fatal): {_short_oanda_error(e)}")

    # ===== LOTS MGMT (Item 2): SCALE-OUT — +1R 50% / +2R 50% =====
    try:
        _scale_out_scan_v31(dry_run)
    except Exception as e:
        print(f"  [SCALE-OUT] scan error (non-fatal): {_short_oanda_error(e)}")

    # Pre-index quote-ccy → STRENGTH_PAIRS matches ONCE per cycle.  Previously
    # this scanned the full STRENGTH_PAIRS list for every enabled group and
    # only then de-duplicated; grouping by quote currency first is equivalent
    # (same pairs, same order) but single-pass.
    _pairs_by_quote: dict[str, list] = {}
    for p in getattr(_config_bot, "STRENGTH_PAIRS", []) or []:
        _pairs_by_quote.setdefault(str(p).rsplit("_", 1)[-1], []).append(p)

    _all_trade_pairs: list = []
    for _gn, _gcfg in _enabled_groups:
        _all_trade_pairs.extend(_pairs_by_quote.get(str(_gcfg["quote_ccy"]), ()))
    _all_trade_pairs = list(dict.fromkeys(_all_trade_pairs))
    if _all_trade_pairs:
        _load_mc_cache(_all_trade_pairs)

    # ---- LOTS MGMT (Item 1): load MC probability index ONCE per cycle ----
    global _PROB_INDEX
    _PROB_INDEX = {}
    try:
        _pz_cfg_all = getattr(_config, "PROB_ZONE_SIZING", None)
        if isinstance(_pz_cfg_all, dict) and _pz_cfg_all.get("ENABLED"):
            _PROB_INDEX = _load_prob_index(
                datetime.now(timezone.utc).strftime("%Y%m%d"),
                _pz_cfg_all.get("MC_TIMEFRAME", "D"),
            )
            if _PROB_INDEX:
                print(f"  [LOTS/PROB] MC prob index loaded: {len(_PROB_INDEX)} pairs")
    except Exception as _pz_exc:
        print(f"  [LOTS/PROB] index load failed (non-fatal): {_pz_exc}")
        _PROB_INDEX = {}

    _global_mc = (
        _get_global_mc_regime(_all_trade_pairs) if _all_trade_pairs else "NO_MC_DATA"
    )
    if _global_mc == "CONSOLIDATION":
        _MAX_OPEN_POSITIONS = MC_CONSOLIDATION_MAX_POSITIONS
        print(
            f"\n  [GLOBAL MC] → CONSOLIDATION → max positions = {_MAX_OPEN_POSITIONS}"
        )
    elif _global_mc == "STRONG_MOMENTUM":
        _MAX_OPEN_POSITIONS = MC_STRONG_MOMENTUM_MAX_POSITIONS
        print(
            f"\n  [GLOBAL MC] → STRONG_MOMENTUM → max positions = {_MAX_OPEN_POSITIONS}"
        )
    else:
        _MAX_OPEN_POSITIONS = MC_NEUTRAL_MAX_POSITIONS
        print(
            f"\n  [GLOBAL MC] → {_global_mc} → max positions = {_MAX_OPEN_POSITIONS} (NEUTRAL default)"
        )

    # --- Dynamic CROSS_MAX_NET_PER_CCY (per-ccy net-exposure cap) ---
    # Philosophy (per user spec): expand to 3 ONLY under extreme conditions,
    # otherwise stick to the run.env/config base (typically 2).
    #
    # Conditions for BOOST to 3 (all must hold):
    #   A. Global MC regime is NOT CONSOLIDATION (no "warning" from MC)
    #   B. Either: global strength gap ≥ 1.8 (OVERRIDE threshold = "很强"),
    #             OR  MC regime == STRONG_MOMENTUM
    # Gap = (max score − min score).  A full sort computes exactly the same two
    # elements in O(n log n); max()/min() is O(n).  Semantics unchanged.
    _score_values = list(_global_scores.values())
    _global_max_gap = (
        (max(_score_values) - min(_score_values)) if len(_score_values) >= 2 else 0.0
    )
    if _CROSS_NET_CAP_BASE > 3:
        print(
            f"  [NETCAP BASE⚠️] run.env CROSS_MAX_NET_PER_CCY={_CROSS_NET_CAP_BASE} > 3. "
            "The base already meets/exceeds the boost ceiling (4); differentiation lost. "
            "Recommended BASE≤3 so STRONG_MOMENTUM/STRONG_GAP can show meaningful lift."
        )
    _boost_net_cap = _netcap_should_boost(_global_mc, _global_max_gap)
    if _global_mc == "NO_MC_DATA":
        print(
            "  [NETCAP] MC=NO_MC_DATA → keep base cap; "
            "no cross-net-cap boost on missing data"
        )
    # Force floor at 4 during boost, but never go below the user-configured base
    # (so a run.env base of 4 stays 4 regardless; a base of 2/3 expands only when safe)
    # 2026-12-17：boost 上限 3→4（用户决策「提高上限 3→4」）。强动量/强 gap 下
    # 可对同一货币多加一档同向敞口；CONSOLIDATION 仍钉在 base。
    _cross_net_cap = (
        max(_CROSS_NET_CAP_BASE, 4) if _boost_net_cap else _CROSS_NET_CAP_BASE
    )
    if _boost_net_cap:
        print(
            f"  [NETCAP BOOST] gap={_global_max_gap:.3f} MC={_global_mc} → "
            f"CROSS_MAX_NET_PER_CCY {_CROSS_NET_CAP_BASE}→{_cross_net_cap}"
        )
    else:
        print(
            f"  [NETCAP BASE]  gap={_global_max_gap:.3f} MC={_global_mc} → "
            f"CROSS_MAX_NET_PER_CCY = {_cross_net_cap} (no boost)"
        )

    # --- Part D — STRONG_GAP synthetic MC label -------------------------
    # Pure MC can be NEUTRAL even when the global strength matrix shows a
    # spread ≥ 1.8 (e.g. USD 1.12 vs CHF -2.02 → 3.14 gap).  This is an
    # independent "strong signal" dimension, so we synthesize STRONG_GAP
    # and apply its own deltas: cross-net-cap +1, general position cap +0
    # (per user: do NOT blindly add risk via max-positions until observed).
    # The original raw MC (NEUTRAL) remains the group-level regime label
    # because per-group MC classification must not be retroactively altered
    # by a global spread-derived signal.
    STRONG_GAP_GAP_THRESHOLD = 1.8
    STRONG_GAP_NET_CAP_BOOST = 1
    STRONG_GAP_MAX_POS_BOOST = 0
    _was_neutral = _global_mc == "NEUTRAL"
    _gap_ok = _global_max_gap >= STRONG_GAP_GAP_THRESHOLD
    if _was_neutral and _gap_ok:
        _net_before = _cross_net_cap
        _mp_before = _MAX_OPEN_POSITIONS
        # Apply deltas — clamp net_cap to a sensible hard floor so an env
        # with base=1 doesn't leap to 10 overnight:
        _cross_net_cap = max(
            _CROSS_NET_CAP_BASE, _cross_net_cap + STRONG_GAP_NET_CAP_BOOST
        )
        _cross_net_cap = min(_cross_net_cap, 8)
        _MAX_OPEN_POSITIONS = max(1, _MAX_OPEN_POSITIONS + STRONG_GAP_MAX_POS_BOOST)
        print(
            f"  [MC SYNTHESIS] GAP={_global_max_gap:.4f} ≥{STRONG_GAP_GAP_THRESHOLD} "
            f"→ MC upgraded NEUTRAL→STRONG_GAP | "
            f"net_cap boosted {_net_before}→{_cross_net_cap}"
            + (
                f" | max_pos {_mp_before}→{_MAX_OPEN_POSITIONS}"
                if STRONG_GAP_MAX_POS_BOOST
                else f" | max_pos unchanged (={_MAX_OPEN_POSITIONS})"
            )
        )

    _print_mc_snapshot()

    # Diagnostics use the FIRST enabled group's quote_ccy AND its actual
    # instruments list (after run.env pair-subsetting like JPY_SKIP_PAIRS).
    # Constructing BaseCurrencyTrendStrategy without explicit trade_pairs
    # would re-derive 4 JPY pairs from STRENGTH_PAIRS and misrepresent the
    # true TRADE_PAIRS seen during signal generation.
    _first_gname, _first_gcfg = next(iter(_strategy_groups.items()))
    _first_ccy = _first_gcfg["quote_ccy"]
    _first_trade_pairs = (
        list(_first_gcfg["instruments"].keys())
        if _first_gcfg.get("instruments")
        else None
    )
    _diag_strat = BaseCurrencyTrendStrategy(
        quote_ccy=_first_ccy,
        trade_pairs=_first_trade_pairs,
        enable_atr_min_filter=_PROFILE_CFG.get("ENABLE_ATR_MINIMUM_FILTER", True),
        atr_min_pips=_PROFILE_CFG.get("ATR_MIN_PIPS", 6.0),
        atr_min_relative_pct=_PROFILE_CFG.get("ATR_MIN_RELATIVE_PCT", 0.045),
        atr_min_filter_bypass_override=_PROFILE_CFG.get(
            "ATR_MIN_FILTER_BYPASS_OVERRIDE", False
        ),
        atr_rel_vol_shadow=_PROFILE_CFG.get("ATR_REL_VOL_SHADOW", True),
        min_rr_gate_enabled=_PROFILE_CFG.get("ENABLE_MIN_RR_GATE", False),
    )
    print("\n" + "=" * 60)
    _diag_groups = [g["quote_ccy"] for g in _strategy_groups.values()]
    print(
        f"[STRATEGY DIAGNOSTICS] Runtime parameters (applied to groups: {', '.join(_diag_groups)})"
    )
    print("=" * 60)
    s = _diag_strat
    print(f"  QUOTE_CCY            : {s.quote_ccy}")
    print(f"  TRADE_PAIRS          : {s.trade_pairs}")
    # Per-group TRADE_PAIRS audit lines (regression guard; USD/CHF are not
    # necessarily the "first" group so _diag_strat alone doesn't prove they
    # kept their pre-JPY_SKIP_PAIRS universes when JPY_SKIP_PAIRS is unset).
    # Expected baselines (identical to auto-derivation from STRENGTH_PAIRS
    # before this feature existed): JPY=4, USD=4, CHF=1.
    for _audit_gn, (_audit_pairs, _audit_ccy) in {
        _gn: (
            list(_gcfg.get("instruments") or {}),
            _gcfg.get("quote_ccy"),
        )
        for _gn, _gcfg in _strategy_groups.items()
    }.items():
        print(
            f"  TRADE_PAIRS[{_audit_gn:>3s}] quote={_audit_ccy:<3s} n={len(_audit_pairs):>2d}"
            f" : {sorted(_audit_pairs)}"
        )
    print(f"  MIN_VALID_PAIRS      : {s.MIN_VALID_PAIRS}")
    print(f"  MIN_DOMINANT_PAIRS   : {s.MIN_DOMINANT_PAIRS}")
    print(f"  MIN_STRENGTH_PASS    : {s.MIN_STRENGTH_PASSING_PAIRS}")
    print(f"  ALIGNMENT_THRESHOLD  : {s.TREND_ALIGNMENT_REQUIRED} timeframes", end="")
    _cfg_align_maj = getattr(_config_bot, "ALIGNMENT_REQUIRE_MAJORITY", None)
    _cfg_align_min = getattr(_config_bot, "ALIGNMENT_THRESHOLD_MIN", None)
    _strat_align_maj = getattr(s, "ALIGNMENT_REQUIRE_MAJORITY", None)
    _strat_align_min = getattr(s, "ALIGNMENT_THRESHOLD_MIN", None)

    if _cfg_align_maj is None:
        _cfg_align_maj = False
    if _cfg_align_min is None:
        _cfg_align_min = 2

    _tp_count = len(s.trade_pairs) if hasattr(s, "trade_pairs") and s.trade_pairs else 3

    if _strat_align_maj:
        print(f" (MAJORITY mode: need ≥{_strat_align_min}/{_tp_count} aligned)")
    else:
        print(f" (STRICT mode: all {s.TREND_ALIGNMENT_REQUIRED} must match)")

    _align_warnings = []
    if _strat_align_maj != _cfg_align_maj:
        _align_warnings.append(
            f"ALIGNMENT_REQUIRE_MAJORITY: config={_cfg_align_maj} ≠ strategy-internal={_strat_align_maj}"
        )
    if _strat_align_min != _cfg_align_min:
        _align_warnings.append(
            f"ALIGNMENT_THRESHOLD_MIN: config={_cfg_align_min} ≠ strategy-internal={_strat_align_min}"
        )

    if _align_warnings:
        print(
            "  ⚠️ [ALIGNMENT SELF-CHECK] MISMATCH — actual behavior may differ from logged:"
        )
        for _w in _align_warnings:
            print(f"     ⚠️ {_w}")
    else:
        if (
            getattr(_config_bot, "ALIGNMENT_REQUIRE_MAJORITY", None) is None
            or getattr(_config_bot, "ALIGNMENT_THRESHOLD_MIN", None) is None
        ):
            _miss = []
            if getattr(_config_bot, "ALIGNMENT_REQUIRE_MAJORITY", None) is None:
                _miss.append("ALIGNMENT_REQUIRE_MAJORITY")
            if getattr(_config_bot, "ALIGNMENT_THRESHOLD_MIN", None) is None:
                _miss.append("ALIGNMENT_THRESHOLD_MIN")
            print(
                f"  ℹ️ [ALIGNMENT SELF-CHECK] {', '.join(_miss)} missing → using strategy defaults"
            )
        else:
            print(f"  ✅ [ALIGNMENT SELF-CHECK] OK: logged matches strategy behavior")
    print(
        f"  STRENGTH_CUTOFF_RATIO: {s.STRENGTH_CUTOFF_RATIO} (dynamic = max_gap × ratio)"
    )
    print(f"  MIN_STRENGTH_SCORE   : ±{s.MIN_STRENGTH_SCORE}")
    print(f"  MIN_MARKET_STRENGTH  : {s.MIN_MARKET_STRENGTH}")
    print(f"  ENABLE_ATR_MIN_FILTER: {s.ENABLE_ATR_MIN_FILTER}")
    if s.ENABLE_ATR_MIN_FILTER:
        print(
            f"  ATR_MIN_PIPS         : {s.ATR_MIN_ABSOLUTE_PIPS} → absolute={s.ATR_MIN_ABSOLUTE} (×pip={s.pip})"
        )
        print(f"  ATR_MIN_RELATIVE%    : {s.ATR_MIN_RELATIVE_PCT}%")
    print(f"  ENABLE_ATR_SLTP      : {getattr(_config_bot, 'ENABLE_ATR_SLTP', True)}")
    print(
        f"  MIN_RR               : {s.MIN_RR} "
        f"(gate {'ON — blocks' if getattr(s, 'ENABLE_MIN_RR_GATE', False) else 'OFF — recorded only'})"
    )
    print(
        f"  ENABLE_MACRO_PROTEC  : {getattr(_config_bot, 'ENABLE_MACRO_PROTECTION', False)}"
    )
    print(f"  SKIP_SIDEWAYS_PAIRS  : {s.SKIP_SIDEWAYS_PAIRS}")
    print(f"  TRADE_TOP_PAIRS      : {s.TRADE_TOP_PAIRS}")
    print(f"  PIP_SIZE             : {s.pip}")
    print(f"  ── DOMINANCE FILTER ──")
    print(
        f"  DOMINANCE_RATIO      : enabled={s.DOMINANCE_RATIO_ENABLED} threshold={s.DOMINANCE_RATIO_THRESHOLD}"
    )
    print(f"  GAP_SEPARATION       : {s.GAP_SEPARATION_THRESHOLD}")
    print(f"  ── OVERRIDE MODE ──")
    print(
        f"  OVERRIDE             : enabled={s.DOMINANCE_OVERRIDE_ENABLED} threshold={s.DOMINANCE_OVERRIDE_THRESHOLD}"
    )
    _override_floor = getattr(_config_bot, "DOMINANCE_OVERRIDE_MEDIAN_FLOOR", None)
    if _override_floor is not None:
        print(
            f"  OVERRIDE_MEDIAN_FLOOR: {_override_floor} (prevents noise-triggered OVERRIDE)"
        )
    print(f"  ── MC CONFLICT CHECK ──")
    print(f"  MC_CONFLICT_CHECK    : enabled={ENABLE_MC_CONFLICT_CHECK}")
    print(
        f"  MC_CONFLICT_BLOCK    : enabled={ENABLE_MC_CONFLICT_BLOCK} (SEVERE always blocked when True)"
    )
    print(
        f"  MC_MODERATE_BLOCK    : enabled={ENABLE_MC_CONFLICT_BLOCK_MODERATE} (MODERATE needs BOTH BLOCK flags True)"
    )
    print(
        f"  MC_CONFLICT_PROB_TH  : ≥{MC_CONFLICT_PROB_THRESHOLD*100:.0f}% reverse prob = MODERATE"
    )
    print(
        f"  MC_CONFLICT_SEVERE_TH: ≥{MC_CONFLICT_SEVERE_THRESHOLD*100:.0f}% reverse prob = SEVERE"
    )
    print(f"  ── CROSS-GROUP (exposure-based) ──")
    print(f"  CROSS_MAX_NET_PER_CCY: {_cross_net_cap}")
    print(
        f"  CROSS_GROUP_MUTEX    : DEPRECATED (no effect in v3; see patches/ for jcs legacy)"
    )
    print("=" * 60)

    if _skipped_group_names:
        print(
            "\n"
            + "─" * 70
            + "\n"
            + "[SKIP GROUPS "
            + ", ".join(_skipped_group_names)
            + "] disabled via CLI/run.env → "
            "skip STRATEGY execution (signal generation bypassed)\n" + "─" * 70
        )

    all_results = []
    for gname, gcfg in _enabled_groups:
        try:
            result = _run_single_group(gname, gcfg, _global_scores)
            all_results.append(result)
        except Exception as exc:
            print(
                f"  ❌ [GROUP {gname}] Strategy execution FAILED: {type(exc).__name__}: {exc}"
            )
            traceback.print_exc()

    # P1: 把 28 对横截面对齐分挂到信号上（仅供排序加权；异常按 0.0 → 乘子 1.0）
    if _GLOBAL_REPORT_28 is not None:
        for _gr in all_results:
            for _sig in (_gr.get("signals") or []):
                try:
                    _sig["s28_alignment"] = _GLOBAL_REPORT_28.alignment(
                        _sig.get("pair", ""), _sig.get("action", "")
                    )
                except Exception:
                    _sig["s28_alignment"] = 0.0

    # TOPUP runs only after this cycle's strategy signals exist, so each add-on
    # can use fresh, same-direction entry/SL/TP levels from a valid signal.
    _fresh_signals_by_pair = {
        str(_sig.get("pair") or ""): _sig
        for _gr in all_results
        for _sig in (_gr.get("signals") or [])
        if _sig.get("pair")
    }
    try:
        _mc_min_position_topup_scan_v31(
            dry_run,
            cross_net_cap=_cross_net_cap,
            max_open_positions=_MAX_OPEN_POSITIONS,
            cap_guard_mode=_MC_TOPUP_CAP_GUARD,
            fresh_signals_by_pair=_fresh_signals_by_pair,
        )
    except Exception as _topup_exc:
        print(f"  [MC-TOPUP] scan error (non-fatal): {_short_oanda_error(_topup_exc)}")

    _executed_count = 0
    _rejected_count = 0
    _skipped_filtered_count = 0

    try:
        _open_net, _held = _build_open_exposure()
    except Exception as exc:
        print(
            f"  ❌ [GLOBAL] Cannot read open trades ({exc}) → HOLD this cycle (fail-closed)"
        )
        print(f"\n{'=' * 70}\n[RUNNER v3] Cycle complete\n{'=' * 70}")
        _safe_emit(
            "BOT_CYCLE",
            account_id=_account_id,
            status="COMPLETED",
            comment=f"executed={_executed_count} rejected={_rejected_count} | fail=CANNOT_READ_OPEN_TRADES",
            payload={
                "executed_count": _executed_count,
                "rejected_count": _rejected_count,
                "skipped_filtered_count": _skipped_filtered_count,
                "global_max_gap": round(_global_max_gap, 4),
                "global_mc_regime": _global_mc,
                "api_open_trades": _API.open_trades,
                "api_candles": _API.candles,
                "api_candles_exhausted": _API.candles_exhausted,
                "duration_sec": round(time.time() - _cycle_start, 3),
                "fail_reason": "CANNOT_READ_OPEN_TRADES",
            },
        )
        return

    # ---- P3 T3.2 暴露层影子摘要（net/gross 风险单位；log-only，不改排序/下单） ----
    _eb = None
    _exp_views: list = []
    _exp_net: dict = {}
    _exp_gross: dict = {}
    _exp_total = 0.0
    try:
        from utils import exposure_budget as _eb
        for _inst, _s in (_held or set()):
            _exp_views.append(_eb.PositionView(
                pair=str(_inst).replace("_", "/"),
                side="LONG" if _s > 0 else "SHORT",
                risk_units=1.0,  # 影子口径与现有 net 账本一致（每笔 1 风险单位）
            ))
        _exp_net = _eb.net_map(_exp_views)
        _exp_gross = _eb.gross_map(_exp_views)
        _exp_total = _eb.portfolio_risk_units(_exp_net)
        _ccy_summary = {k: round(v, 2) for k, v in sorted(_exp_net.items())}
        print(f"  [EXPOSURE] net_units={_exp_total:.2f} per_ccy={_ccy_summary}")
    except Exception as _ex_exc:
        print(f"  [EXPOSURE] summary skipped (non-fatal): {type(_ex_exc).__name__}: {_ex_exc}")

    _basket = _pick_global_basket(
        all_results,
        max_entries=_args.max_entries,
        open_net=_open_net,
        held=_held,
        global_scores=_global_scores,
    )

    # --- Step 3a: read-only Router shadow (评分前端 vs 篮子执行器) --------------
    # ROUTER_SHADOW（默认 off）。只读对比，不触碰 _basket / 任何 runner 状态；
    # 懒加载 + 全包裹 try/except：失败仅打印，绝不影响随后的下单链路。
    if _ROUTER_SHADOW_ENABLED:
        try:
            from router_shadow_bridge import run_shadow as _router_run_shadow

            _router_run_shadow(
                all_results=all_results,
                global_scores=_global_scores,
                open_net=_open_net,
                held=_held,
                basket=_basket,
                account=_account_id,
                cycle_id=_SHADOW_CYCLE_ID or None,
            )
        except Exception as _router_shadow_exc:
            print(f"[ROUTER-SHADOW] skipped ({_router_shadow_exc})")
    # ---- P3 T3.2 暴露闸影子对照：篮子候选过 net/gross 帽检查（只写 verdict，不阻断、不改排序） ----
    try:
        if _eb is not None and (_exp_views or _basket) and _eb.shadow_enabled():
            _verdicts = []
            for _entry in _basket:
                _sig = _entry["signal"]
                _pair = str(_sig.get("pair", "")).replace("_", "/")
                _side = "LONG" if _sig.get("action") == "BUY" else "SHORT"
                _ok, _reasons, _after_net = _eb.check_caps(
                    _exp_views, _pair, _side, cand_units=1.0
                )
                _verdicts.append({
                    "pair": _pair,
                    "side": _side,
                    "ok": bool(_ok),
                    "reasons": list(_reasons),
                })
            _eb.append_shadow({
                "open_positions": len(_exp_views),
                "net": {k: round(v, 4) for k, v in _exp_net.items()},
                "gross": {
                    sd: {k: round(v, 4) for k, v in m.items()}
                    for sd, m in _exp_gross.items()
                },
                "net_total_units": round(_exp_total, 4),
                "basket_verdicts": _verdicts,
                "applied": False,
            })
    except Exception as _ex_sh_exc:
        print(f"  [EXPOSURE] shadow record skipped (non-fatal): "
              f"{type(_ex_sh_exc).__name__}: {_ex_sh_exc}")

    # ===== P2: Router v1.1.5 影子仲裁 + 反事实记录（只写日志；不发单、不改排序/仓位） =====
    try:
        from utils import router_adapter as _ra
        from utils import router_counterfactual as _rcf
        import router_v115_overlay as _r5

        _all_sigs = [s for _gr in all_results for s in (_gr.get("signals") or [])]
        _cands = _ra.signals_to_candidates(_all_sigs)
        if _cands:
            _chosen_pairs = [e["signal"].get("pair", "") for e in _basket]
            _best, _rec = _r5.shadow_arbitration(_cands, chosen_pairs=_chosen_pairs)
            _rcf.record_candidate(_rec, prefix="router_shadow")
            _chosen_slash = {p.replace("_", "/") for p in _chosen_pairs}
            for _cand in _cands:
                if _cand.pair in _chosen_slash:
                    continue
                _src = next(
                    (s for s in _all_sigs
                     if str(s.get("pair", "")).replace("_", "/") == _cand.pair),
                    {},
                )
                _rcf.record_candidate({
                    "pair": _cand.pair,
                    "side": _cand.side,
                    "entry": _src.get("entry"),
                    "sl": _src.get("stop_loss"),
                    "tp": _src.get("take_profit"),
                    "phase": "REJECTED_BASKET",
                    "router_best": _best.get("pair"),
                    "router_rejected": _rec.get("rejected", []),
                }, prefix="router_cf")
    except Exception as _r5_exc:
        print(
            f"  [ROUTER28] shadow arbitration skipped (non-fatal): "
            f"{type(_r5_exc).__name__}: {_r5_exc}"
        )

    # Cycle tallies MUST exist before the basket branch: the completion event
    # below is emitted on HOLD cycles too (no-signal / all-groups-skipped).
    # Previously they were defined inside `else:`, so a HOLD cycle raised
    # UnboundLocalError on _cycle_override_issued (and _safe_emit swallowed it).
    _executed_count = 0
    _skipped_filtered_count = (
        0  # filtered by basket-level net/oppose/cap (pre-execution)
    )
    _rejected_count = 0  # rejected at execution-layer (post-dispatch)
    _rejected_breakdown: dict[str, int] = {}
    _cycle_override_issued = 0

    if not _basket:
        print("\n[GLOBAL] No qualifying signals from any group → HOLD")
    else:
        print(f"\n[GLOBAL] Executing basket: {len(_basket)} signal(s)")
        for entry in _basket:
            _submitted_ok, _block_reason = _execute_single_signal(
                entry,
                dry_run,
                cycle_override_issued_before=_cycle_override_issued,
                global_scores=_global_scores,
            )
            _sig = entry["signal"]
            _is_override = bool(_sig.get("override_source"))
            if _submitted_ok:
                _executed_count += 1
                if _is_override:
                    _cycle_override_issued += 1
            else:
                if _block_reason in (
                    "OVERRIDE_CHAN_FULL",
                    "OVERRIDE_OPEN_CAP",
                    "MAX_POSITIONS",
                    "ALREADY_HELD",
                ):
                    _skipped_filtered_count += 1
                else:
                    _rejected_count += 1
                if _block_reason:
                    _rejected_breakdown[_block_reason] = (
                        _rejected_breakdown.get(_block_reason, 0) + 1
                    )
                    # Stage C 影子日志：记录该信号被拦截的原因（log-only）。
                    _shadow_record_block(
                        _sig.get("pair"),
                        _sig.get("action"),
                        _block_reason,
                        is_override=_is_override,
                    )

        # Final audit line (three-state tally, never mis-report the count).
        print(
            f"\n[GLOBAL] Basket complete: "
            f"✅ EXECUTED={_executed_count}/{len(_basket)} sent"
            + (
                f" | ⏸️ SKIPPED={_skipped_filtered_count} filtered "
                f"(cap/limit/override-full/held)"
                if _skipped_filtered_count
                else ""
            )
            + (
                f" | 🚫 REJECTED={_rejected_count} "
                + (
                    (
                        "("
                        + ", ".join(
                            f"{k}={v}" for k, v in sorted(_rejected_breakdown.items())
                        )
                        + ")"
                    )
                    if _rejected_breakdown
                    else "(broker/system)"
                )
                if _rejected_count
                else ""
            )
            + (
                f" | override_issued={_cycle_override_issued}/{OVERRIDE_MAX_PER_CYCLE}"
                if _cycle_override_issued
                or any(e["signal"].get("override_source") for e in _basket)
                else ""
            )
        )

    print(
        f"  [API] open-trades fetches={_API.open_trades} "
        f"(cached snapshot + one live read per ownership gate) | "
        f"candle fetches={_API.candles} (unique instrument/TF/count per cycle) | "
        f"degraded={_API.candles_exhausted} (exhausted retries — cycle ran on partial data)"
    )
    _dominant_ccy = None
    _dominant_score = None
    _weakest_ccy = None
    _weakest_score = None
    if _global_scores:
        _dominant_ccy = max(_global_scores, key=_global_scores.get)
        _dominant_score = float(_global_scores[_dominant_ccy])
        _weakest_ccy = min(_global_scores, key=_global_scores.get)
        _weakest_score = float(_global_scores[_weakest_ccy])
    # ---- Stage C 影子日志：周期级汇总（持仓/止损 + 同周期多笔累计）----------
    # 复用本周期已抓取的 broker 快照（不新增任何 broker 调用）。
    if _shadow_entry is not None:
        try:
            _shadow_entry.record_cycle(
                cycle_id=_SHADOW_CYCLE_ID,
                basket_size=len(_basket),
                executed=_executed_count,
                rejected=_rejected_count,
                skipped=_skipped_filtered_count,
                override=_cycle_override_issued,
                positions=_shadow_entry.project_positions(_LAST_OPEN_TRADES_SNAPSHOT),
                snapshot_status=(
                    "available"
                    if _LAST_OPEN_TRADES_SNAPSHOT is not None
                    else "unavailable"
                ),
                open_net=_open_net,
                account_id=_account_id,
                global_scores=_global_scores,
            )
        except Exception:
            pass

    _safe_emit(
        "BOT_CYCLE",
        account_id=_account_id,
        status="COMPLETED",
        comment=f"signals={len(_basket)} executed={_executed_count} rejected={_rejected_count} skipped={_skipped_filtered_count} override={_cycle_override_issued}",
        payload={
            "signal_count": len(_basket),
            "executed_count": _executed_count,
            "rejected_count": _rejected_count,
            "skipped_filtered_count": _skipped_filtered_count,
            "override_count": _cycle_override_issued,
            "global_max_gap": round(_global_max_gap, 4),
            "dominant_ccy": _dominant_ccy,
            "dominant_score": round(_dominant_score, 4) if _dominant_score is not None else None,
            "weakest_ccy": _weakest_ccy,
            "weakest_score": round(_weakest_score, 4) if _weakest_score is not None else None,
            "global_mc_regime": _global_mc,
            "cross_net_cap": _cross_net_cap,
            "api_open_trades": _API.open_trades,
            "api_candles": _API.candles,
            "api_candles_exhausted": _API.candles_exhausted,
            "duration_sec": round(time.time() - _cycle_start, 3),
        },
    )
    print(f"\n{'=' * 70}\n[RUNNER v3] Cycle complete\n{'=' * 70}")


def _resolve_effective_lots() -> int:
    is_live = os.environ.get("OANDA_ENV", "practice").lower() in ("live", "real")
    if _args.lots is not None:
        return _args.lots
    env_key = "LIVE_LOT_SIZE" if is_live else "DEMO_LOT_SIZE"
    env_val = os.getenv(env_key)
    if env_val and env_val.strip():
        try:
            return int(env_val)
        except ValueError:
            pass
    return _config_bot.LIVE_LOT_SIZE if is_live else _config_bot.DEMO_LOT_SIZE


if __name__ == "__main__":
    run_cycle()