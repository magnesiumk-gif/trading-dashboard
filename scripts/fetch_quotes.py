#!/usr/bin/env python3
"""
Fast quote refresher.

Writes data/quotes.json with near-live intraday prices for the tracked
universe plus the currently selected tickers. Uses Yahoo's chart endpoint,
which returns a live-ish last price (~1 min delayed on the free tier) rather
than the ~15-minute delayed daily bars the main pipeline uses.

The browser cannot call Yahoo directly (no CORS headers on any finance
endpoint), so this file is the bridge: cheap enough to run every few minutes
because it is one small request per ticker and no history processing.
"""

import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

DATA_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data"))
os.makedirs(DATA_DIR, exist_ok=True)

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def load_symbols():
    """Universe from daily_signals plus any pinned extras."""
    symbols = []
    sig_path = os.path.join(DATA_DIR, "daily_signals.json")
    if os.path.exists(sig_path):
        try:
            with open(sig_path, encoding="utf-8") as f:
                payload = json.load(f)
            symbols = [s["ticker"] for s in payload.get("signals", [])]
        except Exception as e:
            sys.stderr.write(f"could not read daily_signals: {e}\n")

    extra_path = os.path.join(DATA_DIR, "..", "watchlist.json")
    extra_path = os.path.normpath(extra_path)
    if os.path.exists(extra_path):
        try:
            with open(extra_path, encoding="utf-8") as f:
                cfg = json.load(f)
            for t in (cfg.get("watchlist", {}).get("tickers") or []):
                t = str(t).upper().strip()
                if t and t not in symbols:
                    symbols.append(t)
        except Exception:
            pass

    for bench in ("SPY", "QQQ", "IWM", "^VIX", "GLD"):
        if bench not in symbols:
            symbols.append(bench)

    # Long-term growth tickers (includes names outside the S&P 100)
    lt_path = os.path.join(DATA_DIR, "long_term.json")
    if os.path.exists(lt_path):
        try:
            with open(lt_path, encoding="utf-8") as f:
                lt = json.load(f)
            for row in (lt.get("growth_stocks") or []):
                t = str(row.get("ticker") or "").upper().strip()
                if t and t not in symbols:
                    symbols.append(t)
        except Exception as e:
            sys.stderr.write(f"could not read long_term.json: {e}\n")

    return symbols


def fetch_quote(symbol: str):
    """One chart call per ticker. Returns dict or None."""
    for host in ("query1", "query2"):
        url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}"
               f"?interval=1m&range=1d")
        try:
            r = requests.get(url, headers=HEADERS, timeout=12)
            if r.status_code != 200:
                continue
            result = r.json().get("chart", {}).get("result")
            if not result:
                continue
            meta = result[0].get("meta", {})
            last = meta.get("regularMarketPrice")
            prev = meta.get("previousClose")
            if last is None or prev is None:
                continue
            change = last - prev
            change_pct = (change / prev * 100.0) if prev else 0.0
            ts = meta.get("regularMarketTime")
            return {
                "price": round(float(last), 2),
                "previous_close": round(float(prev), 2),
                "change": round(float(change), 2),
                "change_pct": round(float(change_pct), 2),
                "day_high": round(float(meta["regularMarketDayHigh"]), 2) if meta.get("regularMarketDayHigh") else None,
                "day_low": round(float(meta["regularMarketDayLow"]), 2) if meta.get("regularMarketDayLow") else None,
                "day_volume": meta.get("regularMarketVolume"),
                "quote_time": (datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
                               if ts else None),
            }
        except Exception:
            continue
    return None


def main():
    symbols = load_symbols()
    quotes = {}
    failed = []

    for sym in symbols:
        q = fetch_quote(sym)
        if q:
            quotes[sym] = q
        else:
            failed.append(sym)
        time.sleep(0.12)

    payload = {
        "updated": datetime.now(timezone.utc).isoformat(),
        "count": len(quotes),
        "failed": failed,
        "quotes": quotes,
    }

    out = os.path.join(DATA_DIR, "quotes.json")
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        # Deterministic output: sorted keys + fixed indent keeps git diffs
        # minimal and avoids rebase conflicts between concurrent CI runs.
        json.dump(payload, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, out)

    print(f"quotes: {len(quotes)} ok, {len(failed)} failed -> {out}")


if __name__ == "__main__":
    main()
