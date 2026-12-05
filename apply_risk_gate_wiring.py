"""Insert log-only risk gate calls into scheduled_runner_v3.py. Run from the repo root."""
import shutil, sys
from pathlib import Path

path = Path("scheduled_runner_v3.py")
src = path.read_text(encoding="utf-8")
if "risk_gate_shadow" in src:
    sys.exit("Already wired; nothing changed.")

def call(indent, source, pair, action, units):
    lines = [
        "try:  # log-only risk gate",
        "    from utils import risk_gate_shadow as _rgs",
        "    from utils import risk_budget as _rgs_rb",
        "    _rgs.log_entry(",
        f'        "{source}", _account_id, {pair}, {action}, {units},',
        "        _all_open_trades_snapshot, _fetch_h1_candles_risk, _rgs_rb.fetch_nav,",
        "    )",
        "except Exception as _rgs_exc:",
        '    print(f"  [RISK_GATE] unavailable (non-fatal): {_rgs_exc}")',
        "",
    ]
    return "".join((indent + l if l else "") + "\n" for l in lines)

nav = (
    "    try:  # risk gate: record day-start / peak NAV every cycle\n"
    "        from utils import risk_gate_shadow as _rgs\n"
    "        from utils import risk_budget as _rgs_rb\n"
    "        _rgs.observe_nav(_account_id, _rgs_rb.fetch_nav)\n"
    "    except Exception as _rgs_exc:\n"
    '        print(f"  [RISK_GATE] unavailable (non-fatal): {_rgs_exc}")\n'
)

edits = [  # (anchor, replacement)
    ("    _shadow_cycle_new()\n", "    _shadow_cycle_new()\n" + nav),
    ("    _exec_res = _trading_core.execute_market_trade(\n",
     call("    ", "entry", "pair", "action", "_order_units")
     + "    _exec_res = _trading_core.execute_market_trade(\n"),
    ("            _res = _trading_core.execute_market_trade(\n",
     call("            ", "topup", "instr", "side", "add_units")
     + "            _res = _trading_core.execute_market_trade(\n"),
]
for anchor, new in edits:
    hits = src.count("\n" + anchor)
    if hits != 1:
        sys.exit(f"Anchor found {hits} times, nothing changed: {anchor.strip()}")
    src = src.replace("\n" + anchor, "\n" + new)
compile(src, str(path), "exec")
shutil.copy(path, "/tmp/scheduled_runner_v3.py.bak")
path.write_text(src, encoding="utf-8")
print("Wired. Backup: /tmp/scheduled_runner_v3.py.bak")
