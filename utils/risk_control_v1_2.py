"""OANDA 28-pair pre-entry risk gate v1.2 (demo). Pure functions; caller supplies state."""
from datetime import datetime, timedelta, timezone
import math
import os
import pandas as pd

DRY_RUN = True                      # True = never blocks or resizes, only reports
_CHECK_DRAWDOWN = os.environ.get("RISK_GATE_CHECK_DRAWDOWN", "false").lower() in ("1", "true", "t", "yes", "y", "on")
_CHECK_EXPOSURE = os.environ.get("RISK_GATE_CHECK_EXPOSURE", "true").lower() in ("1", "true", "t", "yes", "y", "on")
_CHECK_CORRELATION = os.environ.get("RISK_GATE_CHECK_CORRELATION", "true").lower() in ("1", "true", "t", "yes", "y", "on")
_CHECK_EVENTS = os.environ.get("RISK_GATE_CHECK_EVENTS", "true").lower() in ("1", "true", "t", "yes", "y", "on")
CORR_THRESHOLD = 0.85
CORR_WINDOW = 50                    # returns
MAX_PRICE_AGE = timedelta(hours=2)  # age of last completed H1 bar's timestamp
MAX_NET_LEGS = {"JPY": 3, "USD": 5, "EUR": 4, "GBP": 3, "AUD": 3, "CAD": 2, "CHF": 2, "NZD": 2}
DAILY_LOSS_LIMIT = 0.03
DRAWDOWN_TIERS = ((0.09, 0.25), (0.06, 0.5))
EVENT_WINDOW = timedelta(minutes=30)
EVENT_MAX_POSITIONS = 2
EVENT_MULT = 0.5

STANDARD_28 = frozenset("""EUR_USD GBP_USD USD_JPY USD_CHF AUD_USD NZD_USD USD_CAD
EUR_GBP EUR_JPY EUR_CHF EUR_AUD EUR_CAD EUR_NZD GBP_JPY GBP_CHF GBP_AUD GBP_CAD GBP_NZD
AUD_JPY AUD_CHF AUD_CAD AUD_NZD CAD_JPY CAD_CHF CHF_JPY NZD_JPY NZD_CHF NZD_CAD""".split())

def norm(instrument):
    return instrument.strip().upper().replace("/", "_")

def sign(x):
    return (x > 0) - (x < 0)

def net_legs(positions):
    """Signed count per currency: long EUR_USD = EUR +1, USD -1. Not size-weighted."""
    net = {}
    for inst, units in positions.items():
        base, quote = inst.split("_")
        s = sign(units)
        net[base] = net.get(base, 0) + s
        net[quote] = net.get(quote, 0) - s
    return net

def group_violations(instrument, side, positions):
    before = net_legs(positions)
    base, quote = instrument.split("_")
    out = []
    for ccy, delta in ((base, side), (quote, -side)):
        old = before.get(ccy, 0)
        new = old + delta
        if abs(new) > abs(old) and abs(new) > MAX_NET_LEGS.get(ccy, 0):
            out.append(f"{ccy} net legs {new:+d} exceeds {MAX_NET_LEGS.get(ccy, 0)}")
    return out

def correlation_violations(instrument, side, positions, closes, now):
    """closes: completed H1 closes, tz-aware index, one column per instrument."""
    if not positions:
        return []
    if closes is None or closes.empty:
        return ["no price data"]
    df = closes.rename(columns=norm).sort_index()
    if df.index.tz is None:
        return ["price index is not timezone-aware"]
    if now - df.index[-1] > MAX_PRICE_AGE:
        return ["price data is stale"]
    out = []
    for other, units in positions.items():
        if other == instrument:
            continue
        if instrument not in df or other not in df:
            out.append(f"no prices for {instrument}/{other}")
            continue
        pair = df[[instrument, other]].tail(CORR_WINDOW + 1)
        rets = pair.pct_change(fill_method=None).dropna()
        corr = rets[instrument].corr(rets[other]) if len(rets) >= CORR_WINDOW else math.nan
        if math.isnan(corr):
            out.append(f"correlation unavailable for {other}")
        elif corr * side * sign(units) > CORR_THRESHOLD:
            out.append(f"same bet as open {other} (corr {corr:+.2f})")
    return out

def drawdown_status(nav, day_start_nav, peak_nav):
    values = (nav, day_start_nav, peak_nav)
    if any(v is None or not math.isfinite(v) or v <= 0 for v in values):
        return None
    total = max(0.0, 1 - nav / max(peak_nav, nav))
    daily = max(0.0, 1 - nav / day_start_nav)
    mult = next((m for level, m in DRAWDOWN_TIERS if total >= level - 1e-9), 1.0)
    return {"total_dd": total, "daily_dd": daily, "multiplier": mult,
            "daily_halt": daily >= DAILY_LOSS_LIMIT - 1e-9}

def active_event(now, calendar):
    """Returns event name or None. Raises on a malformed entry or missing calendar."""
    if calendar is None:
        raise ValueError("calendar not loaded")
    for ev in calendar:
        if ev["time"].tzinfo is None:
            raise ValueError("event time is not timezone-aware")
        if ev["impact"] == "high" and abs(ev["time"] - now) <= EVENT_WINDOW:
            return ev.get("name", "high impact")
    return None

def pre_entry_gate(instrument, direction, units, closes, positions, nav, day_start_nav,
                   peak_nav, calendar, group_pnl=None, now=None, dry_run=None,
                   dynamic_whitelist=None, new_trade=False):
    """positions: instrument -> signed units. units: positive size of the new order.
    Pure reductions must be sent to the broker as reduce-only."""
    dry_run = DRY_RUN if dry_run is None else dry_run
    now = now or datetime.now(timezone.utc)
    instrument = norm(instrument)
    side = {"long": 1, "short": -1}.get(direction)
    reasons, mult, reducing = [], 1.0, False

    if side is None or not units > 0:
        reasons.append("invalid direction or units")
    else:
        positions = {norm(k): v for k, v in positions.items() if v != 0}
        held = positions.get(instrument, 0)
        reducing = (not new_trade) and held * side < 0 and units <= abs(held)
        if not reducing:
            active_whitelist = dynamic_whitelist if dynamic_whitelist is not None else STANDARD_28
            if instrument not in active_whitelist:
                reasons.append(f"{instrument} not in the active whitelist")
            else:
                if _CHECK_EXPOSURE:
                    reasons += group_violations(instrument, side, positions)
                if _CHECK_CORRELATION:
                    reasons += correlation_violations(instrument, side, positions, closes, now)
            if _CHECK_DRAWDOWN:
                dd = drawdown_status(nav, day_start_nav, peak_nav)
                if dd is None:
                    reasons.append("NAV data missing or invalid")
                else:
                    mult = dd["multiplier"]
                    if dd["daily_halt"]:
                        reasons.append("account daily loss limit")
                    for ccy in instrument.split("_"):
                        if (group_pnl or {}).get(ccy, 0) <= -DAILY_LOSS_LIMIT * day_start_nav:
                            reasons.append(f"{ccy} daily loss limit")
            if _CHECK_EVENTS:
                try:
                    event = active_event(now, calendar)
                    if event:
                        mult *= EVENT_MULT
                        if instrument not in positions and len(positions) >= EVENT_MAX_POSITIONS:
                            reasons.append(f"position cap during {event}")
                except (KeyError, TypeError, ValueError) as e:
                    reasons.append(f"event calendar error: {e}")

    would_allow = not reasons
    would_mult = mult if would_allow else 0.0
    return {"allowed": True if dry_run else would_allow,
            "multiplier": 1.0 if dry_run else would_mult,
            "would_allow": would_allow, "would_multiplier": would_mult,
            "reduce_only": reducing, "dry_run": dry_run,
            "reason": "; ".join(reasons) or "OK"}

def calculate_position_size_from_risk(
    account_nav: float,
    risk_per_trade_percentage: float,
    stop_loss_pips: float,
    pip_value_in_account_currency: float,
) -> int:
    """
    Calculates position size based on account NAV, risk percentage, and stop loss.
    """
    if (
        account_nav <= 0
        or risk_per_trade_percentage <= 0
        or stop_loss_pips <= 0
        or pip_value_in_account_currency <= 0
    ):
        return 0

    risk_amount_in_account_currency = account_nav * (risk_per_trade_percentage / 100.0)
    single_pip_loss_in_account_currency = stop_loss_pips * pip_value_in_account_currency
    
    if single_pip_loss_in_account_currency <= 0:
        return 0
        
    units = risk_amount_in_account_currency / single_pip_loss_in_account_currency
    return int(units)

import sys
import os
from typing import Dict, Any, List, Optional

# Add project root to the Python path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from utils.weak_strength_exit import compute_weak_exit_plan, support_score
from risk_engine_v22 import RiskManagementRunner, CompleteCandleFilter

from utils.strategy_helpers import check_ma5_cross, check_macd_histogram

class ExitArbitrator:
    def __init__(self, trading_core, risk_engine_config, early_exit_config):
        self.trading_core = trading_core
        self.risk_engine_runner = RiskManagementRunner(
            broker_adapter=trading_core,
            state_path=risk_engine_config.get("STATE_PATH", "./risk_state.json")
        )
        self.weak_strength_config = risk_engine_config.get("WEAK_STRENGTH_EXIT", {})
        self.early_exit_config = early_exit_config

    def arbitrate(self, trade: Dict[str, Any], open_trades: List[Dict[str, Any]], strength_scores: Dict[str, float], global_scores: Dict[str, float]) -> Optional[str]:
        """
        Arbitrates between different exit signals and returns a reason string if an exit is decided.
        Priority:
        1. Weak-Strength Exit
        2. Trend Reversal Exit (5 Gates Model)
        """
        # 1. Check for Weak-Strength Exit
        if self.weak_strength_config.get("ENABLED", False):
            positions_for_weak_exit = [
                {
                    "trade_id": t["id"],
                    "instrument": t["instrument"],
                    "quote": t["instrument"].split("_")[1],
                    "side": "BUY" if float(t["currentUnits"]) > 0 else "SELL",
                    "support": support_score(strength_scores, t["instrument"], "BUY" if float(t["currentUnits"]) > 0 else "SELL"),
                    "age_min": (self.trading_core.get_utc_now() - self.trading_core.parse_time(t["openTime"])).total_seconds() / 60.0
                }
                for t in open_trades
            ]
            weak_exit_plan = compute_weak_exit_plan(positions_for_weak_exit, self.weak_strength_config)
            if trade["id"] in weak_exit_plan.get("close_ids", []):
                return f"WEAK_STRENGTH_EXIT: {weak_exit_plan}"

        # 2. Check for Trend Reversal Exit (5 Gates Model)
        ee_cfg = self.early_exit_config
        
        # Gate 0: MIN-HOLD
        min_hold_min = ee_cfg.get("MIN_HOLD_MIN", 180)
        open_dt = self.trading_core.parse_time(trade.get("openTime"))
        if open_dt:
            age_min = (self.trading_core.get_utc_now() - open_dt).total_seconds() / 60.0
            if age_min < min_hold_min:
                return None # Not old enough

        # Gate 1: STRENGTH reversal
        gate1_ok = False
        rev_abs_min = ee_cfg.get("STRENGTH_REV_ABS", 0.3)
        open_score = trade.get("clientExtensions", {}).get("comment", {}).get("open_strength_score")
        if open_score and global_scores:
            instrument = trade.get("instrument")
            base_ccy, quote_ccy = instrument.split("_")
            current_score = global_scores.get(base_ccy, 0) - global_scores.get(quote_ccy, 0)
            
            sign_flip = (open_score > 0.0 and current_score < 0.0) or (open_score < 0.0 and current_score > 0.0)
            if sign_flip and abs(current_score) >= rev_abs_min:
                gate1_ok = True
        
        if not gate1_ok:
            return None # Strength has not reversed

        # Gate 4: P/L rule
        allow_at_loss = ee_cfg.get("ALLOW_AT_LOSS", False)
        if not allow_at_loss and float(trade.get("unrealizedPL", 0)) < 0:
            return None # Not allowed to close at a loss

        # Gate 2: MA aligned against side
        gate2_ok = False
        ma_req = ee_cfg.get("MA_REQ_NORMAL", 2)
        tf_ma = ee_cfg.get("TF_MA", ["D", "H4", "H1", "M30"])
        ma_align = check_ma5_cross(trade.get("instrument"), require_aligned=ma_req, timeframes=tf_ma)
        if ma_align:
            side = "BUY" if float(trade.get("currentUnits", 0)) > 0 else "SELL"
            if (side == "BUY" and ma_align == "SELL") or (side == "SELL" and ma_align == "BUY"):
                gate2_ok = True

        if not gate2_ok:
            return None # MA is not aligned against the trade

        # Gate 3: MACD histogram opposite on >=N TFs
        gate3_ok = False
        tf_macd = ee_cfg.get("TF_MACD", ["D", "H4", "H1"])
        macd_agree_min = ee_cfg.get("MACD_AGREE_TF", 2)
        macd_info = check_macd_histogram(trade.get("instrument"), timeframes=tf_macd)
        if macd_info:
            side = "BUY" if float(trade.get("currentUnits", 0)) > 0 else "SELL"
            opposite_count = 0
            for tf, macd_side in macd_info.items():
                if (side == "BUY" and macd_side == "SELL") or (side == "SELL" and macd_side == "BUY"):
                    opposite_count += 1
            if opposite_count >= macd_agree_min:
                gate3_ok = True

        if not gate3_ok:
            return None # MACD is not aligned against the trade

        # All gates passed, so we can exit
        return "EARLY_EXIT_MODEL"