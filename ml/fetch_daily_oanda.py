#!/usr/bin/env python
"""Fetch closed daily mid candles from OANDA into ml/data/daily_oanda/ (GET only).

    OANDA_API_TOKEN=... python ml/fetch_daily_oanda.py            # practice account
    OANDA_API_TOKEN=... python ml/fetch_daily_oanda.py --env live

Defaults to the same date window as ml/data/daily, so a rerun changes the data
source only. Never touches ml/data/daily. Standard library only.
"""
import argparse
import csv
import json
import os
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

ML = Path(__file__).resolve().parent
HOSTS = {"practice": "https://api-fxpractice.oanda.com", "live": "https://api-fxtrade.oanda.com"}
PAIRS = sorted(p.stem for p in (ML / "data" / "daily").glob("*.csv"))


def get_json(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def fetch(pair: str, start: date, end: date, host: str, token: str, get=get_json) -> dict:
    """{trading_date: (o, h, l, c)} for complete candles with start <= date <= end.

    A daily candle opens at 17:00 New York (OANDA default) and is dated by the day
    it closes, so the Sunday-evening open is Monday's bar.
    """
    rows = {}
    year = start.year
    while year <= end.year:  # one request per year stays far below the 5000-candle cap
        lo = max(start - timedelta(days=5), date(year, 1, 1) - timedelta(days=1))
        hi = min(end + timedelta(days=1), date(year + 1, 1, 1), date.today())
        if lo < hi:
            query = urllib.parse.urlencode({
                "granularity": "D", "price": "M", "dailyAlignment": 17,
                "alignmentTimezone": "America/New_York",
                "from": f"{lo}T00:00:00Z", "to": f"{hi}T00:00:00Z"})
            body = get(f"{host}/v3/instruments/{pair}/candles?{query}", token)
            for c in body["candles"]:
                if not c.get("complete"):
                    continue
                day = datetime.strptime(c["time"][:10], "%Y-%m-%d").date() + timedelta(days=1)
                if start <= day <= end and day.weekday() < 5:
                    m = c["mid"]
                    rows[day] = (m["o"], m["h"], m["l"], m["c"])
        year += 1
    return rows


def write(all_rows: dict, out: Path) -> None:
    """Keep only dates every pair has (the replay needs one shared calendar)."""
    common = set.intersection(*(set(r) for r in all_rows.values()))
    if not common:
        raise SystemExit("no dates shared by all pairs; nothing written")
    out.mkdir(parents=True, exist_ok=True)
    for pair, rows in all_rows.items():
        with (out / f"{pair}.csv").open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["timestamp", "open", "high", "low", "close"])
            for day in sorted(common):
                w.writerow([day.isoformat(), *rows[day]])
        print(f"{pair}: {len(rows)} fetched, {len(rows) - len(common)} dropped (not shared)")
    print(f"{len(common)} shared dates, {min(common)} to {max(common)} -> {out}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", choices=HOSTS, default="practice")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2021, 12, 3))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 3))
    ap.add_argument("--out", type=Path, default=ML / "data" / "daily_oanda")
    args = ap.parse_args()
    names = (["OANDA_API_TOKEN_LIVE"] if args.env == "live"
             else ["OANDA_API_TOKEN_DEMO", "OANDA_API_TOKEN"])  # same order as config_oanda
    token = next((os.environ[n] for n in names if os.environ.get(n)), None)
    if not token:
        raise SystemExit(f"set {' or '.join(names)}")
    if args.out.resolve() == (ML / "data" / "daily").resolve():
        raise SystemExit("refusing to overwrite ml/data/daily")
    write({p: fetch(p, args.start, args.end, HOSTS[args.env], token) for p in PAIRS}, args.out)


if __name__ == "__main__":
    main()
