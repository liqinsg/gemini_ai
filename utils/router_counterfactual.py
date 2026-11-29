"""反事实样本记录与离线结算（P2 T2.4）。

用途：被过滤 / 未被篮子选中的候选，按统一规则记录假设入场参数；
后续用历史 K 线离线结算 R 倍数，避免只评价“已成交的赢家/输家”。

结算规则（保守、可复现）：
  - 从假设入场后的 K 线顺序扫描；先触 SL 记 SL，先触 TP 记 TP；
  - ``n_bars`` 内两者均未触达记 TIMEOUT，以最后收盘价估值；
  - R = LONG: (exit-entry)/|entry-sl|；SHORT: (entry-exit)/|entry-sl|。

边界：本模块只写 JSONL 与纯函数结算，不访问 broker、不产生订单。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"


def record_candidate(record: Dict, prefix: str = "router_cf") -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    path = LOG_DIR / f"{prefix}_{day}.jsonl"
    row = dict(record)
    row["record_ts"] = datetime.now(timezone.utc).isoformat()
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def settle(
    record: Dict,
    candles: Dict[str, np.ndarray],
    n_bars: int = 12,
) -> Dict:
    """按 K 线高/低顺序结算；返回追加 status/exit_price/r_multiple 的新 dict。"""
    side = str(record.get("side", "LONG")).upper()
    entry = float(record["entry"])
    sl = float(record["sl"])
    tp = record.get("tp")
    tp = float(tp) if tp not in (None, 0) else None
    risk = abs(entry - sl)
    if risk <= 1e-12:
        return {**record, "status": "INVALID_RISK", "r_multiple": 0.0}

    h = np.asarray(candles["h"], dtype=float)
    l = np.asarray(candles["l"], dtype=float)
    c = np.asarray(candles["c"], dtype=float)
    n = min(n_bars, len(c))
    if n == 0:
        return {**record, "status": "NO_BARS", "r_multiple": 0.0}

    status, exit_price = None, None
    for i in range(n):
        if side == "LONG":
            if l[i] <= sl:
                status, exit_price = "SL", sl
                break
            if tp is not None and h[i] >= tp:
                status, exit_price = "TP", tp
                break
        else:
            if h[i] >= sl:
                status, exit_price = "SL", sl
                break
            if tp is not None and l[i] <= tp:
                status, exit_price = "TP", tp
                break
    if status is None:
        status = "TIMEOUT"
        exit_price = float(c[n - 1])

    r_mult = (exit_price - entry) / risk if side == "LONG" else (entry - exit_price) / risk
    return {
        **record,
        "status": status,
        "exit_price": round(float(exit_price), 6),
        "r_multiple": round(float(r_mult), 4),
        "bars_used": n,
    }


def summarize(records: List[Dict]) -> Dict:
    """分组汇总：数量、TP/SL/TIMEOUT 占比、平均 R、中位 R。样本 <30 仅展示。"""
    out: Dict[str, Any] = {"n": len(records)}
    if not records:
        return out
    by_status: Dict[str, List[float]] = {}
    for r in records:
        by_status.setdefault(r.get("status", "?"), []).append(float(r.get("r_multiple", 0.0)))
    out["by_status"] = {
        k: {"n": len(v), "avg_r": round(float(np.mean(v)), 4)}
        for k, v in by_status.items()
    }
    rs = [float(r.get("r_multiple", 0.0)) for r in records]
    out["avg_r"] = round(float(np.mean(rs)), 4)
    out["median_r"] = round(float(np.median(rs)), 4)
    out["note"] = "sample<30: observation only, no tuning inference" if len(rs) < 30 else ""
    return out
