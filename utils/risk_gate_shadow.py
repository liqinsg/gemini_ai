"""Log-only wrapper around risk_control_v1_2. Never raises, never changes an order."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

LOG_DIR = Path(os.environ.get("RISK_GATE_LOG_DIR", "logs"))
NY = ZoneInfo("America/New_York")

def _trading_day(now):
    """OANDA-style day: rolls over at 17:00 New York."""
    return (now.astimezone(NY) + timedelta(hours=7)).date().isoformat()

def _append(row):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOG_DIR / "risk_gate_shadow.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")

def observe_nav(account_id, fetch_nav, now=None):
    """Update persisted day-start and peak NAV. Returns (nav, day_start, peak, note)."""
    try:
        now = now or datetime.now(timezone.utc)
        nav, note = fetch_nav()
        if nav is None or not float(nav) > 0:
            return None, None, None, f"nav unavailable: {note}"
        nav = float(nav)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = LOG_DIR / f"risk_gate_state_{account_id}.json"
        state = json.loads(path.read_text()) if path.exists() else {}
        day = _trading_day(now)
        if state.get("day") != day:
            state["day"], state["day_start"] = day, nav
        state["peak"] = max(nav, state.get("peak", nav))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(path)
        return nav, state["day_start"], state["peak"], str(note)
    except Exception as exc:
        print(f"  [RISK_GATE] nav observe failed (non-fatal): {type(exc).__name__}: {exc}")
        return None, None, None, str(exc)

def _closes(instruments, fetch_candles):
    import pandas as pd
    cols = {}
    for inst in instruments:
        try:
            bars = [c for c in fetch_candles(inst, 80) if c["complete"]]
            cols[inst] = pd.Series([c["close"] for c in bars],
                                   index=pd.to_datetime([c["time"] for c in bars], utc=True))
        except Exception as exc:
            print(f"  [RISK_GATE] candles failed for {inst}: {exc}")
    return pd.DataFrame(cols).dropna().sort_index()

def log_entry(source, account_id, pair, action, units, fetch_trades, fetch_candles, fetch_nav):
    try:
        from utils.risk_control_v1_2 import pre_entry_gate
        positions = {}
        for t in fetch_trades():  # all account trades, including manual ones
            inst = t["instrument"]
            positions[inst] = positions.get(inst, 0.0) + float(t["currentUnits"])
        direction = {"BUY": "long", "SELL": "short"}.get(str(action).upper())
        nav, day_start, peak, nav_note = observe_nav(account_id, fetch_nav)
        held = {k: v for k, v in positions.items() if v != 0}
        closes = _closes(sorted(set(held.keys()) | {pair}), fetch_candles)
        result = pre_entry_gate(pair, direction, units, closes, held, nav, day_start, peak,
                                calendar=[], dry_run=True, new_trade=True)
        _append({"time": datetime.now(timezone.utc).isoformat(), "source": source,
                 "account": account_id, "pair": pair, "action": action, "units": units,
                 "positions": held, "nav": nav, "day_start_nav": day_start, "peak_nav": peak,
                 "nav_note": nav_note, "event_check": False,
                 "would_allow": result["would_allow"],
                 "would_multiplier": result["would_multiplier"], "reason": result["reason"]})
        print(f"  [RISK_GATE shadow] {action} {pair}: would_allow={result['would_allow']} "
              f"mult={result['would_multiplier']} | {result['reason']}")
    except Exception as exc:
        print(f"  [RISK_GATE] shadow skipped (non-fatal): {type(exc).__name__}: {exc}")