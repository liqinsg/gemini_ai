# utils/trading_core.py
"""
Core trading utilities: OANDA client, order execution, price formatting, Gemini helpers
"""

from datetime import datetime
import json
import random
import time
import importlib
from oandapyV20 import API
from google import genai
from google.genai import types
import oandapyV20.endpoints.instruments as instruments
import oandapyV20.endpoints.pricing as pricing
from config_oanda import OANDA_ACCOUNT_ID
from utils.oanda_state import build_client_extensions

from config_oanda import (
    OANDA_ENV,
    OANDA_API_TOKEN,
    OANDA_ACCOUNT_ID,
)
from config import (
    GEMINI_API_KEY,
    GEMINI_NEWS_MODEL,
    USE_GEMINI_AI,
)

# --------------------------
# Initialize Clients
# --------------------------
oanda_client = API(access_token=OANDA_API_TOKEN, environment=OANDA_ENV)
gemini_client = genai.Client(api_key=GEMINI_API_KEY) if USE_GEMINI_AI else None


# --------------------------
# Basic Helpers
# --------------------------
def format_price_for_instrument(price, instrument: str) -> str:
    try:
        numeric_price = float(price)
    except (TypeError, ValueError):
        return str(price)
    return (
        f"{numeric_price:.3f}"
        if instrument.endswith("_JPY")
        else f"{numeric_price:.5f}"
    )


def get_open_position(instrument: str):
    positions_module = importlib.import_module("oandapyV20.endpoints.positions")
    req = positions_module.OpenPositions(accountID=OANDA_ACCOUNT_ID)
    oanda_client.request(req)
    return next(
        (
            p
            for p in req.response.get("positions", [])
            if p.get("instrument") == instrument
        ),
        None,
    )


def attach_sl_tp_to_open_trade(signal, instrument: str | None = None, dry_run: bool = False) -> bool:
    instrument = instrument or signal.pair_to_trade
    position = get_open_position(instrument)
    if not position:
        print(f"[EXEC] No open position for {instrument}")
        return False
    trade_ids = []
    for side in (position.get("long", {}), position.get("short", {})):
        trade_ids.extend(side.get("tradeIDs", []))
    if not trade_ids:
        return False
    trade_id = trade_ids[0]
    sl_str = format_price_for_instrument(signal.stop_loss, instrument)
    tp_str = format_price_for_instrument(signal.take_profit, instrument)
    if dry_run:
        print(f"[DRY-RUN] Would attach SL/TP to {instrument} trade={trade_id} SL={sl_str} TP={tp_str}")
        return True
    trades_mod = importlib.import_module("oandapyV20.endpoints.trades")
    payload = {
        "stopLoss": {
            "price": sl_str,
            "timeInForce": "GTC",
        },
        "takeProfit": {
            "price": tp_str,
            "timeInForce": "GTC",
        },
    }
    try:
        oanda_client.request(
            trades_mod.TradeCRCDO(OANDA_ACCOUNT_ID, trade_id, data=payload)
        )
        print(f"[EXEC] SL/TP attached to {instrument}")
        return True
    except Exception as e:
        print(f"[EXEC ERROR] {e}")
        return False


def verify_sl_tp_on_trade(trade_id: str, instrument: str) -> None:
    trades_mod = importlib.import_module("oandapyV20.endpoints.trades")
    try:
        resp = oanda_client.request(
            trades_mod.TradeDetails(OANDA_ACCOUNT_ID, trade_id)
        ).response
        sl = resp["trade"].get("stopLossOrder", {})
        tp = resp["trade"].get("takeProfitOrder", {})
        (
            print(f"[VERIFY] SL={sl.get('price')}, TP={tp.get('price')}")
            if sl or tp
            else print("[VERIFY] No SL/TP found")
        )
    except Exception as e:
        print(f"[VERIFY ERROR] {e}")


def get_recent_range(
    instrument: str, granularity: str = "H1", lookback: int = 20
) -> tuple[float, float, float] | None:
    inst_mod = importlib.import_module("oandapyV20.endpoints.instruments")
    try:

        resp = oanda_client.request(
            inst_mod.InstrumentsCandles(
                instrument, params={"count": lookback + 1, "granularity": granularity}
            )
        ).response
        candles = [c for c in resp["candles"] if c["complete"]]
        if len(candles) < lookback:
            return None
        highs = [float(c["mid"]["h"]) for c in candles[:-1]]
        lows = [float(c["mid"]["l"]) for c in candles[:-1]]
        return max(highs), min(lows), float(candles[-1]["mid"]["c"])

    except Exception as e:
        print(f"[RANGE ERROR] {e}")
        return None


def execute_market_trade(signal, units_override=None, dry_run: bool = False, client_extensions: dict | None = None):
    if not signal or signal.action == "HOLD":
        print("[EXEC] No action")
        return False
    if get_open_position(signal.pair_to_trade):
        print("[EXEC] Already have position")
        return False

    pricing_mod = importlib.import_module("oandapyV20.endpoints.pricing")
    try:
        resp = oanda_client.request(
            pricing_mod.PricingInfo(
                OANDA_ACCOUNT_ID, {"instruments": signal.pair_to_trade}
            )
        )
        ask = float(resp["prices"][0]["asks"][0]["price"])
        bid = float(resp["prices"][0]["bids"][0]["price"])
        if (
            signal.action == "BUY"
            and (signal.stop_loss >= ask or signal.take_profit <= ask)
        ) or (
            signal.action == "SELL"
            and (signal.stop_loss <= bid or signal.take_profit >= bid)
        ):
            print("[EXEC] Invalid SL/TP")
            return False
    except Exception as e:
        print(f"[PRICE CHECK] {e}")
        return False

    units = (
        (units_override or 10000)
        if signal.action == "BUY"
        else -(units_override or 10000)
    )
    pair = signal.pair_to_trade
    sl_str = format_price_for_instrument(signal.stop_loss, pair)
    tp_str = format_price_for_instrument(signal.take_profit, pair)
    client_extensions = client_extensions or build_client_extensions(
        {
            "pair": pair,
            "action": signal.action,
            "stop_loss": signal.stop_loss,
            "take_profit": signal.take_profit,
            "reasoning": signal.reasoning,
        },
        strategy_tag="ai_strategy",
    )
    if dry_run:
        print(
            f"[DRY-RUN] Would {signal.action} {pair} units={units} "
            f"SL={sl_str} TP={tp_str}"
        )
        return True
    orders_mod = importlib.import_module("oandapyV20.endpoints.orders")
    payload = {
        "order": {
            "units": str(units),
            "instrument": pair,
            "timeInForce": "FOK",
            "type": "MARKET",
            "stopLossOnFill": {
                "price": sl_str
            },
            "takeProfitOnFill": {
                "price": tp_str
            },
            "clientExtensions": client_extensions,
            "tradeClientExtensions": client_extensions,
        }
    }
    try:
        resp = oanda_client.request(orders_mod.OrderCreate(OANDA_ACCOUNT_ID, payload))
        # Ensure we received a fill transaction
        if "orderFillTransaction" not in resp:
            print(f"[EXEC] Order sent but no fill transaction in response: {resp}")
            return False

        fill = resp["orderFillTransaction"]
        # Extract trade id if present
        trade_id = None
        if fill.get("tradeOpened"):
            trade_id = fill["tradeOpened"].get("tradeID")
        elif fill.get("tradeReduced"):
            trade_id = fill["tradeReduced"].get("tradeID")

        print(
            f"[EXEC] Filled {signal.action} {pair} @ {fill.get('price')} (order id {fill.get('id')}, trade {trade_id})"
        )

        # Log whether the OANDA response included SL/TP info in the fill transaction
        sl_order = fill.get("stopLossOrder") or {}
        tp_order = fill.get("takeProfitOrder") or {}
        if sl_order or tp_order:
            print(f"[EXEC] OANDA returned SL={sl_order.get('price')} TP={tp_order.get('price')}")
        else:
            print("[EXEC] OANDA fill did NOT include attached SL/TP in response — will verify on account and attempt repair")

        # Verify trade details from OANDA and attach SL/TP if missing (self-healing)
        try:
            trades_mod = importlib.import_module("oandapyV20.endpoints.trades")
            if trade_id:
                resp_td = oanda_client.request(trades_mod.TradeDetails(OANDA_ACCOUNT_ID, trade_id))
                trade_info = resp_td.get("trade") or resp_td.get("response", {}).get("trade") or resp_td
            else:
                trade_info = None

            verified_sl = None
            verified_tp = None
            if trade_info:
                verified_sl = trade_info.get("stopLossOrder", {})
                verified_tp = trade_info.get("takeProfitOrder", {})

            if (not verified_sl or not verified_sl.get("id")) or (not verified_tp or not verified_tp.get("id")):
                # Attempt to attach SL/TP using existing signal values
                attached = attach_sl_tp_to_open_trade(signal, dry_run=dry_run)
                if attached:
                    print(f"[EXEC] SL/TP attach attempt succeeded for {pair} (trade {trade_id})")
                else:
                    print(f"[EXEC] SL/TP attach attempt FAILED for {pair} (trade {trade_id})")
                # Re-run a quick verify and log results
                try:
                    if trade_id:
                        resp_td2 = oanda_client.request(trades_mod.TradeDetails(OANDA_ACCOUNT_ID, trade_id))
                        trade_info2 = resp_td2.get("trade") or resp_td2.get("response", {}).get("trade") or resp_td2
                        sl2 = trade_info2.get("stopLossOrder", {})
                        tp2 = trade_info2.get("takeProfitOrder", {})
                        print(f"[EXEC VERIFY] After attach: SL={sl2.get('price')} TP={tp2.get('price')}")
                except Exception as e:
                    print(f"[EXEC VERIFY ERROR] {e}")

        except Exception as e:
            print(f"[EXEC VERIFY ERROR] {e}")

        return True
    except Exception as e:
        print(f"[EXEC ERROR] {e}")
        return False


# --------------------------
# Gemini Enhancements
# --------------------------


def get_latest_news_sentiment() -> str:
    if not USE_GEMINI_AI or not gemini_client:
        return "Gemini disabled"
    try:
        res = gemini_client.models.generate_content(
            model=GEMINI_NEWS_MODEL,
            contents="Summarize today's major FX/macro news: JPY, USD, EUR, GBP drivers + next 24h risk events.",
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())], temperature=0.1
            ),
        )
        return res.text.strip()
    except Exception as e:
        print(f"[SENTIMENT ERROR] {e}")
        return "No sentiment available"


def validate_signal_with_fundamentals(signal: dict, sentiment: str) -> tuple[bool, str]:
    if not USE_GEMINI_AI:
        return True, "Gemini disabled"
    prompt = f"""
    TECHNICAL: {signal['action']} {signal['pair']} | SL={signal['stop_loss']} TP={signal['take_profit']}
    MACRO: {sentiment}
    Return JSON: {{"approve": true/false, "reason": "..."}}
    """
    try:
        res = gemini_client.models.generate_content(
            model=GEMINI_NEWS_MODEL, contents=prompt, temperature=0.0
        )
        data = json.loads(res.text.strip("`json \n"))
        return data.get("approve", True), data.get("reason", "")
    except Exception as e:
        print(f"[VALIDATION ERROR] {e}")
        return True, "Validation skipped"


def get_news_risk_bias(pair: str) -> dict:
    if not USE_GEMINI_AI:
        return {"impact": 0, "bias": "NEUTRAL"}
    prompt = f'Search high-impact events for {pair} next 24h. Return JSON: {{"impact":0-3, "bias":"BUY/SELL/NEUTRAL"}}'
    try:
        res = gemini_client.models.generate_content(
            model=GEMINI_NEWS_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())]
            ),
        )
        return json.loads(res.text.strip("`json \n"))
    except Exception:
        return {"impact": 0, "bias": "NEUTRAL"}


def get_ensemble_consensus(prompt: str):
    # ✅ Import HERE only — breaks circular dependency
    from models_ensemble import (
        get_gemini_decision,
        get_qwen_decision,
        get_deepseek_decision,
        use_qwen,
        use_deepseek,
    )

    signals = []
    try:
        signals.append(("gemini", get_gemini_decision(prompt)))
    except Exception as e:
        print(f"[ENSEMBLE] Gemini: {e}")
    if use_qwen:
        try:
            signals.append(("qwen", get_qwen_decision(prompt)))
        except Exception as e:
            print(f"[ENSEMBLE] Qwen: {e}")
    if use_deepseek:
        try:
            signals.append(("deepseek", get_deepseek_decision(prompt)))
        except Exception as e:
            print(f"[ENSEMBLE] DeepSeek: {e}")
    if not signals:
        return None, signals
    if len({s.pair_to_trade for _, s in signals}) != 1:
        return None, signals
    actions = [s.action for _, s in signals]
    best = max(set(actions), key=actions.count)
    return next(s for _, s in signals if s.action == best), signals


def run_trading_cycle():
    from custom_strategy import analyze_custom_strategy, get_last_signal

    print("\n=== START TRADING CYCLE ===")
    try:
        report = analyze_custom_strategy()
        signal = get_last_signal()
        if not signal:
            print("[STRATEGY] No signal — HOLD")
            return
        sentiment = get_latest_news_sentiment()
        news = get_news_risk_bias(signal["pair"])
        if news["impact"] >= 2:
            print("[NEWS RISK] High impact — HOLD")
            return
        ok, reason = validate_signal_with_fundamentals(signal, sentiment)
        if not ok:
            print(f"[GEMINI REJECT] {reason}")
            return
        final_signal, _ = get_ensemble_consensus(f"{report}\n{sentiment}")
        if final_signal:
            execute_market_trade(final_signal)
    except Exception as e:
        print(f"[CYCLE ERROR] {e}")


# Candle-fetch retry telemetry.  Incremented when all retries are exhausted
# (upstream OANDA 5xx); callers pop it to report cycles that ran on partial data.
_candle_fetch_exhausted = 0


def pop_candle_fetch_exhausted_count() -> int:
    """Return and reset the count of candle fetches that exhausted all retries."""
    global _candle_fetch_exhausted
    n = _candle_fetch_exhausted
    _candle_fetch_exhausted = 0
    return n


def short_oanda_error(exc: object, *, max_len: int = 300) -> str:
    """Condense an exception (often an OANDA HTTP error body) into one short line.

    OANDA 5xx responses come back as full HTML pages (with embedded base64 fonts
    and images). Logging them verbatim bloats the run log by ~170 KB per event,
    so collapse HTML / oversized messages to a compact marker.
    """
    msg = str(exc)
    low = msg.lower()
    if "<!doctype html" in low or "<html" in low:
        return "<HTML response (server error)>"
    msg = " ".join(msg.split())  # collapse newlines / whitespace runs
    if len(msg) > max_len:
        msg = msg[:max_len] + "…(truncated)"
    return msg


def get_candles(
    instrument: str,
    granularity: str = "D",
    count: int = 50,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list:
    """Fetch historical candles from OANDA API, matches unified format"""
    global _candle_fetch_exhausted
    params = {"granularity": granularity, "count": count}
    if start:
        params["from"] = start.isoformat()
    if end:
        params["to"] = end.isoformat()
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        try:
            req = instruments.InstrumentsCandles(instrument=instrument, params=params)
            resp = oanda_client.request(req)
            candles = resp.get("candles", [])
            return [c for c in candles if c.get("complete")]
        except Exception as e:
            short = short_oanda_error(e)
            print(f"[OANDA] Error fetching candles for {instrument} {granularity} (attempt {attempt}/{max_attempts}): {short}")
            if attempt < max_attempts:
                # Exponential backoff WITH jitter, so retried cycles don't
                # stampede the upstream after a transient 5xx.
                backoff = 1.0 * (2 ** (attempt - 1)) + random.uniform(0.0, 0.5)
                time.sleep(backoff)
                continue
            _candle_fetch_exhausted += 1
            return []


def get_latest_price(instrument: str) -> float | None:
    """Get latest mid price from OANDA"""
    try:
        req = pricing.PricingInfo(
            accountID=OANDA_ACCOUNT_ID, params={"instruments": instrument}
        )
        resp = oanda_client.request(req)
        prices = resp.get("prices", [])
        if not prices:
            return None
        bid = float(prices[0]["bids"][0]["price"])
        ask = float(prices[0]["asks"][0]["price"])
        return round((bid + ask) / 2, 5)
    except Exception as e:
        print(f"[OANDA] Error fetching price: {short_oanda_error(e)}")
        return None


def close_position(instrument: str, dry_run: bool = False) -> bool:
    positions_mod = importlib.import_module("oandapyV20.endpoints.positions")

    try:
        pos_req = positions_mod.OpenPositions(accountID=OANDA_ACCOUNT_ID)
        oanda_client.request(pos_req)

        position = next(
            (
                p
                for p in pos_req.response.get("positions", [])
                if p.get("instrument") == instrument
            ),
            None,
        )

        if not position:
            print(f"[CLOSE] No open position for {instrument}")
            return False

        long_units = int(float(position.get("long", {}).get("units", 0)))

        short_units = int(float(position.get("short", {}).get("units", 0)))

        payload = {}

        if long_units > 0:
            payload["longUnits"] = str(long_units)

        if short_units < 0:
            payload["shortUnits"] = str(abs(short_units))

        if dry_run:
            print(f"[DRY-RUN] Would CLOSE {instrument} payload={payload}")
            return True

        req = positions_mod.PositionClose(
            accountID=OANDA_ACCOUNT_ID,
            instrument=instrument,
            data=payload,
        )

        oanda_client.request(req)

        print(f"[CLOSE] Closed {instrument}")
        return True

    except Exception as e:
        print(f"[CLOSE ERROR] {e}")
        return False


# 2026-11-30 Task 6: legacy calendar-based ``forex_market_closed()`` removed.
# Authoritative halt gate = ``config_oanda.is_market_open()`` (OANDA tradeable);
# runner v3 blocks every mutation path in ``utils/trading_core_v2.py`` when
# market_closed=True. Do not reintroduce clock/session windows here.


def diagnose_pair_position(pair: str):
    """Read-only diagnostic: compare trades and positions for one pair."""

    print(f"\n{'=' * 60}")
    print(f"[DIAGNOSTIC] {pair}")
    print(f"{'=' * 60}")

    # 1. Query OpenTrades
    try:
        trades_module = importlib.import_module(
            "oandapyV20.endpoints.trades"
        )

        req = trades_module.OpenTrades(
            accountID=OANDA_ACCOUNT_ID
        )

        oanda_client.request(req)

        trades = req.response.get("trades", [])

        print(f"\n[OPEN TRADES] Total: {len(trades)}")

        for trade in trades:
            if trade.get("instrument") != pair:
                continue

            print({
                "id": trade.get("id"),
                "instrument": trade.get("instrument"),
                "currentUnits": trade.get("currentUnits"),
                "openTime": trade.get("openTime"),
                "clientExtensions": trade.get("clientExtensions"),
                "stopLossOrder": trade.get("stopLossOrder"),
                "takeProfitOrder": trade.get("takeProfitOrder"),
            })

    except Exception as exc:
        print(f"[OPEN TRADES ERROR] {exc}")

    # 2. Query OpenPositions
    try:
        positions_module = importlib.import_module(
            "oandapyV20.endpoints.positions"
        )

        req = positions_module.OpenPositions(
            accountID=OANDA_ACCOUNT_ID
        )

        oanda_client.request(req)

        positions = req.response.get("positions", [])

        print(f"\n[OPEN POSITIONS] Total: {len(positions)}")

        for position in positions:
            if position.get("instrument") != pair:
                continue

            print({
                "instrument": position.get("instrument"),
                "long": position.get("long"),
                "short": position.get("short"),
            })

    except Exception as exc:
        print(f"[OPEN POSITIONS ERROR] {exc}")