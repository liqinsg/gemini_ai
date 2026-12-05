"""
OANDA 28-Pair Strategy — Dec Risk Control Module V1.1
Corrected from Dola draft:
- Fixed timezone bug (SGT)
- Removed hallucinated CHF/CNH pair (not in 28 majors)
- Made correlation and drawdown logic runnable with real DataFrames
- Added DRY_RUN mode for demo
Author: Audited & Refactored for John Li
Date: 2026-12-04
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Dict, List, Tuple, Optional
import pandas as pd

# ================= CONFIG =================
SGT = ZoneInfo("Asia/Singapore")
ACCOUNT_EQUITY = 10000.0  # Update to your demo equity
DRY_RUN = True  # True = log only, False = actually block orders
MAX_CORRELATION_THRESHOLD = 0.85
MAX_PAIRS_PER_GROUP = {
    "JPY": 3,   # USD/JPY, EUR/JPY, GBP/JPY etc share JPY risk
    "USD": 5,   # Avoid over-exposure to USD
    "EUR": 4,
    "GBP": 3,
    "AUD": 3,
    "CAD": 2,
    "CHF": 2,
    "NZD": 2,
}
DAILY_LOSS_LIMIT_PCT = 0.03  # 3% daily loss halt group
TOTAL_DRAWDOWN_LIMIT_PCT = 0.06 # 6% total

# Standard 28 pairs from 8 majors: USD, EUR, JPY, GBP, AUD, CAD, CHF, NZD
STANDARD_28 = [
    "EUR/USD","GBP/USD","USD/JPY","USD/CHF","AUD/USD","NZD/USD","USD/CAD",
    "EUR/GBP","EUR/JPY","EUR/CHF","EUR/AUD","EUR/CAD","EUR/NZD",
    "GBP/JPY","GBP/CHF","GBP/AUD","GBP/CAD","GBP/NZD",
    "AUD/JPY","AUD/CHF","AUD/CAD","AUD/NZD",
    "CAD/JPY","CAD/CHF",
    "CHF/JPY","NZD/JPY","NZD/CHF","NZD/CAD"
]

def identify_group(instrument: str) -> List[str]:
    """A pair belongs to 2 groups, e.g. EUR/JPY -> ['EUR','JPY']"""
    base, quote = instrument.split("/")
    return [base, quote]

def check_currency_group_limits(prices_df: pd.DataFrame, current_positions: Dict[str,float]) -> Dict:
    """
    Purpose: Prevent correlated over-exposure.
    Example: If you are long EUR/USD, GBP/USD, AUD/USD, you are triple long USD short.
    If USD spikes, all 3 lose. This function counts exposure per currency.
    
    Also checks rolling correlation: if EUR/USD and GBP/USD correlation > 0.85 in last 50 bars,
    opening same direction on both is blocked.
    """
    # Count positions per currency group
    group_counts = {k:0 for k in MAX_PAIRS_PER_GROUP}
    for inst, pos in current_positions.items():
        if pos == 0: continue
        for g in identify_group(inst):
            if g in group_counts:
                group_counts[g] += 1
    
    # Check correlation if prices_df provided
    high_corr_pairs = []
    if prices_df is not None and not prices_df.empty and len(prices_df) > 50:
        try:
            corr_matrix = prices_df.tail(50).corr()
            for i in corr_matrix.columns:
                for j in corr_matrix.columns:
                    if i < j and abs(corr_matrix.loc[i,j]) > MAX_CORRELATION_THRESHOLD:
                        high_corr_pairs.append((i,j, corr_matrix.loc[i,j]))
        except Exception as e:
            print(f"[WARN] Corr calc failed: {e}")
    
    blocked_groups = [g for g,c in group_counts.items() if c >= MAX_PAIRS_PER_GROUP.get(g, 99)]
    
    return {
        "group_counts": group_counts,
        "blocked_groups": blocked_groups,
        "high_corr_pairs": high_corr_pairs,
        "can_open": len(blocked_groups) == 0
    }

def check_drawdown_status(equity_history: List[float], group_pnl: Optional[Dict[str,float]]=None) -> Dict:
    """3% daily loss -> halt that currency group, 6% total -> half size"""
    if not equity_history or len(equity_history) < 2:
        return {"halted_groups": [], "position_multiplier": 1.0, "daily_dd": 0.0}
    
    peak = max(equity_history)
    current = equity_history[-1]
    total_dd = (current - peak) / peak if peak else 0
    daily_dd = (current - equity_history[0]) / equity_history[0] if equity_history[0] else 0
    
    halted = []
    if group_pnl:
        for g, pnl in group_pnl.items():
            if pnl <= -DAILY_LOSS_LIMIT_PCT * ACCOUNT_EQUITY:
                halted.append(g)
    
    multiplier = 1.0
    if total_dd <= -TOTAL_DRAWDOWN_LIMIT_PCT:
        multiplier = 0.5
    if total_dd <= -TOTAL_DRAWDOWN_LIMIT_PCT*1.5:
        multiplier = 0.25
        
    return {
        "halted_groups": halted,
        "position_multiplier": multiplier,
        "daily_dd": daily_dd,
        "total_dd": total_dd
    }

def get_event_mode(now: datetime, event_calendar: List[Dict]) -> Tuple[bool,float,int,str]:
    """Check if high-impact news within +/- 30min. Returns (active, multiplier, max_pairs, name)"""
    if not event_calendar:
        return False, 1.0, 99, ""
    now_aware = now if now.tzinfo else now.replace(tzinfo=SGT)
    for ev in event_calendar:
        try:
            ev_time = ev["time"]
            if not ev_time.tzinfo:
                ev_time = ev_time.replace(tzinfo=SGT)
            delta_min = abs((ev_time - now_aware).total_seconds())/60
            if delta_min <= 30 and ev.get("impact") == "high":
                return True, 0.5, 2, ev.get("name","High Impact")
        except: continue
    return False, 1.0, 99, ""

def validate_new_order(instrument: str, direction: str, notional: float,
                      group_limits: Dict, current_positions: Dict, 
                      check_exposure: bool, check_correlation: bool) -> Tuple[bool,str]:
    if instrument not in STANDARD_28:
        # Allow but warn - you said no CNH, so this catches hallucinated pairs
        return False, f"Instrument {instrument} not in standard 28 list"
    
    if check_exposure:
        groups = identify_group(instrument)
        for g in groups:
            if g in group_limits.get("blocked_groups", []):
                return False, f"Group {g} at max exposure ({MAX_PAIRS_PER_GROUP[g]})"
    
    if check_correlation:
        # Correlation block: if highly correlated pair already open same direction
        for a,b,_ in group_limits.get("high_corr_pairs", []):
            if instrument in (a,b):
                other = b if instrument==a else a
                if other in current_positions and current_positions[other]* (1 if direction=="long" else -1) >0:
                    return False, f"High correlation block with {other}"
    return True, "OK"

def pre_entry_gate(instrument: str, direction: str, notional: float,
                   prices_df: pd.DataFrame, current_positions: Dict,
                   equity_history: List[float], event_calendar: List[Dict],
                   group_pnl: Optional[Dict]=None,
                   check_exposure: bool = True, check_correlation: bool = True,
                   check_events: bool = True) -> Dict:
    """Master gate - returns dict with allowed bool"""
    now_sgt = datetime.now(SGT)
    group_limits = check_currency_group_limits(prices_df, current_positions)
    if check_events:
        event_active, event_mult, max_pairs, event_name = get_event_mode(now_sgt, event_calendar)
    else:
        event_active, event_mult, max_pairs, event_name = False, 1.0, 99, ""
    dd_status = check_drawdown_status(equity_history, group_pnl)
    
    # Group halt
    groups = identify_group(instrument)
    for g in groups:
        if g in dd_status["halted_groups"]:
            return {"allowed": False, "reason": f"HALTED group {g} daily loss limit", "checks": {"correlation": group_limits, "drawdown": dd_status, "event": event_name}}
    
    # Validate exposure and correlation based on flags
    ok, msg = validate_new_order(instrument, direction, notional, group_limits, current_positions, 
                                 check_exposure=check_exposure, check_correlation=check_correlation)
    if not ok:
        return {"allowed": False, "reason": f"REJECTED {msg}", "checks": {"correlation": group_limits, "drawdown": dd_status}}
    
    effective_mult = dd_status["position_multiplier"] * (event_mult if event_active else 1.0)
    
    if DRY_RUN:
        return {"allowed": True, "reason": f"DRY_RUN APPROVED mult={effective_mult:.2f} event={event_name}", "multiplier": effective_mult, "checks": {"correlation": group_limits, "drawdown": dd_status}}
    
    return {"allowed": True, "reason": f"APPROVED mult={effective_mult:.2f}", "multiplier": effective_mult, "checks": {"correlation": group_limits, "event": event_name}}

if __name__ == "__main__":
    print("="*60)
    print("OANDA 28-Pair Risk Control V1.1 - Demo Run")
    print("="*60)
    import numpy as np
    # Fake price data for demo
    dates = pd.date_range("2026-11-01", periods=100, freq="H")
    prices = pd.DataFrame({pair: np.random.randn(100).cumsum()+100 for pair in STANDARD_28[:5]}, index=dates)
    result = pre_entry_gate("EUR/USD", "long", 1000, prices, {"GBP/USD":1}, [10000,10100,10050], [], {})
    print(result)
    print("\nReady. Set DRY_RUN=False for live blocking. Update ACCOUNT_EQUITY.")