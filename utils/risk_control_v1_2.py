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
                   peak_nav, calendar, group_pnl=None, now=None, dry_run=None):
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
        reducing = held * side < 0 and units <= abs(held)
        if not reducing:
            if instrument not in STANDARD_28:
                reasons.append(f"{instrument} not in the 28-pair whitelist")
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