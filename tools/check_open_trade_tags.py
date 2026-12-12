"""READ-ONLY: list open trades on the PRACTICE account with their tags and how the runner's
ownership and exposure rules classify each one. Places no orders. Run from the repo root."""
import os, sys
sys.path.insert(0, ".")
os.environ["OANDA_ENV"] = "practice"

import config_oanda as c
profile = c.get_oanda_profile("practice")
client = profile.get("oanda_client")
from utils.trading_core_v2 import TradingCore
from utils.utils import is_bot_owned_trade, _extract_raw_tag
import config_bot

acct = getattr(c, "OANDA_ACCOUNT_ID_1", "")
if profile.get("env") != "practice":
    sys.exit(f"Refusing to run: expected practice environment, got {profile.get('env')!r}.")
if client is None:
    sys.exit("Refusing to run: practice OANDA client was not created (check demo token).")
if not acct or acct.startswith("001-") or acct not in profile.get("account_ids", []):
    sys.exit("Refusing to run: profile 1 practice account not found (or it looks like a live ID).")
tc = TradingCore(
    oanda_client=client,
    oanda_account_id=acct,
    dry_run=True,
    market_closed=False,
)
prefixes = {g["tag_prefix"] for g in config_bot.STRATEGY_GROUPS.values()}
print(f"group prefixes: {sorted(prefixes)}\n")
trades = list(tc.get_all_open_trades())
print(f"{len(trades)} open trades")
for t in sorted(trades, key=lambda x: int(x.get("id", 0))):
    ce = t.get("clientExtensions") or {}
    tag = str(t.get("tag") or ce.get("tag") or "")
    raw = _extract_raw_tag(tag)
    owned = is_bot_owned_trade(t)
    match = any(p in raw for p in prefixes)
    print(f"T{t.get('id'):>6} {t.get('instrument'):8} units={t.get('currentUnits'):>8} "
          f"owned={owned!s:5} prefix_match={match!s:5} tag={tag!r}")