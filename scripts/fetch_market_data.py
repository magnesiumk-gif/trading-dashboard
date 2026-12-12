#!/usr/bin/env python3
"""
Stock & Options Trading Dashboard - Data Pipeline
Fetches equity data, options chains, computes technicals, generates signals.
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests
import yfinance as yf

import logging

from scoring import score_with_audit

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
DATA_DIR = os.path.normpath(DATA_DIR)
os.makedirs(DATA_DIR, exist_ok=True)

BENCHMARK_SYMBOLS = ["SPY", "QQQ", "IWM", "^VIX", "GLD"]

# S&P 100 constituents — the 100 largest US companies by market cap.
# Every symbol validated against Yahoo's chart endpoint (101 candidates,
# GOOG dropped as a duplicate of GOOGL).
DEFAULT_UNIVERSE = [
    "AAPL", "ABBV", "ABT", "ACN", "ADBE", "AIG", "AMD", "AMGN",
    "AMT", "AMZN", "AVGO", "AXP", "BA", "BAC", "BKNG", "BLK",
    "BMY", "BRK-B", "C", "CAT", "CHTR", "CL", "CMCSA", "COF",
    "COP", "COST", "CRM", "CSCO", "CVS", "CVX", "DE", "DHR",
    "DIS", "DOW", "DUK", "EMR", "EXC", "F", "FDX", "GD",
    "GE", "GILD", "GM", "GOOGL", "GS", "HD", "HON", "IBM",
    "INTC", "JNJ", "JPM", "KHC", "KO", "LIN", "LLY", "LMT",
    "LOW", "MA", "MCD", "MDLZ", "MDT", "MET", "META", "MMM",
    "MO", "MRK", "MS", "MSFT", "NEE", "NFLX", "NKE", "NVDA",
    "ORCL", "PEP", "PFE", "PG", "PLTR", "PM", "PYPL", "QCOM",
    "RTX", "SBUX", "SCHW", "SO", "SPG", "T", "TGT", "TMO",
    "TMUS", "TSLA", "TXN", "UNH", "UNP", "UPS", "USB", "V",
    "VZ", "WFC", "WMT", "XOM",
]

# Display names, so the UI never shows a bare ticker symbol.
COMPANY_NAMES = {
    "AAPL": "Apple Inc.",
    "ABBV": "AbbVie Inc.",
    "ABT": "Abbott Laboratories",
    "ACN": "Accenture plc",
    "ADBE": "Adobe Inc.",
    "AIG": "American International Group, Inc.",
    "AMD": "Advanced Micro Devices, Inc.",
    "AMGN": "Amgen Inc.",
    "AMT": "American Tower Corporation",
    "AMZN": "Amazon.com, Inc.",
    "AVGO": "Broadcom Inc.",
    "AXP": "American Express Company",
    "BA": "The Boeing Company",
    "BAC": "Bank of America Corporation",
    "BKNG": "Booking Holdings Inc.",
    "BLK": "BlackRock, Inc.",
    "BMY": "Bristol-Myers Squibb Company",
    "BRK-B": "Berkshire Hathaway Inc.",
    "C": "Citigroup Inc.",
    "CAT": "Caterpillar Inc.",
    "CHTR": "Charter Communications, Inc.",
    "CL": "Colgate-Palmolive Company",
    "CMCSA": "Comcast Corporation",
    "COF": "Capital One Financial Corporation",
    "COP": "ConocoPhillips",
    "COST": "Costco Wholesale Corporation",
    "CRM": "Salesforce, Inc.",
    "CSCO": "Cisco Systems, Inc.",
    "CVS": "CVS Health Corporation",
    "CVX": "Chevron Corporation",
    "DE": "Deere & Company",
    "DHR": "Danaher Corporation",
    "DIS": "The Walt Disney Company",
    "DOW": "Dow Inc.",
    "DUK": "Duke Energy Corporation",
    "EMR": "Emerson Electric Co.",
    "EXC": "Exelon Corporation",
    "F": "Ford Motor Company",
    "FDX": "FedEx Corporation",
    "GD": "General Dynamics Corporation",
    "GE": "GE Aerospace",
    "GILD": "Gilead Sciences, Inc.",
    "GM": "General Motors Company",
    "GOOGL": "Alphabet Inc.",
    "GS": "The Goldman Sachs Group, Inc.",
    "HD": "The Home Depot, Inc.",
    "HON": "Honeywell International Inc.",
    "IBM": "International Business Machines Corporation",
    "INTC": "Intel Corporation",
    "JNJ": "Johnson & Johnson",
    "JPM": "JPMorgan Chase & Co.",
    "KHC": "The Kraft Heinz Company",
    "KO": "The Coca-Cola Company",
    "LIN": "Linde plc",
    "LLY": "Eli Lilly and Company",
    "LMT": "Lockheed Martin Corporation",
    "LOW": "Lowe's Companies, Inc.",
    "MA": "Mastercard Incorporated",
    "MCD": "McDonald's Corporation",
    "MDLZ": "Mondelez International, Inc.",
    "MDT": "Medtronic plc",
    "MET": "MetLife, Inc.",
    "META": "Meta Platforms, Inc.",
    "MMM": "3M Company",
    "MO": "Altria Group, Inc.",
    "MRK": "Merck & Co., Inc.",
    "MS": "Morgan Stanley",
    "MSFT": "Microsoft Corporation",
    "NEE": "NextEra Energy, Inc.",
    "NFLX": "Netflix, Inc.",
    "NKE": "NIKE, Inc.",
    "NVDA": "NVIDIA Corporation",
    "ORCL": "Oracle Corporation",
    "PEP": "PepsiCo, Inc.",
    "PFE": "Pfizer Inc.",
    "PG": "The Procter & Gamble Company",
    "PLTR": "Palantir Technologies Inc.",
    "PM": "Philip Morris International Inc.",
    "PYPL": "PayPal Holdings, Inc.",
    "QCOM": "QUALCOMM Incorporated",
    "RTX": "RTX Corporation",
    "SBUX": "Starbucks Corporation",
    "SCHW": "The Charles Schwab Corporation",
    "SO": "The Southern Company",
    "SPG": "Simon Property Group, Inc.",
    "T": "AT&T Inc.",
    "TGT": "Target Corporation",
    "TMO": "Thermo Fisher Scientific Inc.",
    "TMUS": "T-Mobile US, Inc.",
    "TSLA": "Tesla, Inc.",
    "TXN": "Texas Instruments Incorporated",
    "UNH": "UnitedHealth Group Incorporated",
    "UNP": "Union Pacific Corporation",
    "UPS": "United Parcel Service, Inc.",
    "USB": "U.S. Bancorp",
    "V": "Visa Inc.",
    "VZ": "Verizon Communications Inc.",
    "WFC": "Wells Fargo & Company",
    "WMT": "Walmart Inc.",
    "XOM": "ExxonMobil Holdings Corporation",
}

# Liquidity defaults (configurable via watchlist.json)
MIN_DTE = 7
MAX_DTE = 45
MIN_OI = 250
MIN_VOL = 50
MAX_SPREAD_PCT = 10.0


# ---------------------------------------------------------------------------
# Technical indicators
# ---------------------------------------------------------------------------

def calculate_rsi(prices: pd.Series, period: int = 14) -> float:
    delta = prices.diff()
    gain = delta.where(delta > 0, 0.0).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(window=period).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    val = rsi.iloc[-1]
    return float(val) if pd.notna(val) else 50.0


def calculate_macd(prices: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    ema_fast = prices.ewm(span=fast, adjust=False).mean()
    ema_slow = prices.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line
    return (
        float(macd_line.iloc[-1]),
        float(signal_line.iloc[-1]),
        float(histogram.iloc[-1]),
    )


def calculate_atr(high, low, close, period: int = 14) -> float:
    tr1 = high - low
    tr2 = (high - close.shift()).abs()
    tr3 = (low - close.shift()).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.rolling(window=period).mean()
    val = atr.iloc[-1]
    return float(val) if pd.notna(val) else 0.0


def calculate_bollinger(prices: pd.Series, period: int = 20, nstd: float = 2.0):
    sma = prices.rolling(window=period).mean()
    sd = prices.rolling(window=period).std()
    upper = (sma + sd * nstd).iloc[-1]
    mid = sma.iloc[-1]
    lower = (sma - sd * nstd).iloc[-1]
    return (
        float(upper) if pd.notna(upper) else 0.0,
        float(mid) if pd.notna(mid) else 0.0,
        float(lower) if pd.notna(lower) else 0.0,
    )


def calculate_hv30(prices: pd.Series) -> float:
    log_ret = np.log(prices / prices.shift(1))
    hv = log_ret.rolling(window=30).std() * np.sqrt(252)
    val = hv.iloc[-1]
    return float(val * 100) if pd.notna(val) else 0.0


def calculate_slope(prices: pd.Series, period: int = 14) -> float:
    if len(prices) < period:
        return 0.0
    recent = prices.tail(period).values
    x = np.arange(len(recent))
    return float(np.polyfit(x, recent, 1)[0])


def pct_return(prices: pd.Series, days: int) -> float:
    if len(prices) <= days:
        return 0.0
    base = prices.iloc[-(days + 1)]
    if base == 0 or pd.isna(base):
        return 0.0
    return float(((prices.iloc[-1] / base) - 1.0) * 100)


# ---------------------------------------------------------------------------
# Trend classification (ordered, no catch-all fallback)
# ---------------------------------------------------------------------------

def classify_trend(price, sma20, sma50, sma200, rsi, macd_hist, atr_pct, slope14) -> str:
    stacked_up = sma200 <= sma50 <= sma20 <= price
    stacked_down = price <= sma20 <= sma50 <= sma200

    if stacked_up and rsi >= 55:
        return "Strong Uptrend"
    if price > sma200 and price < sma20 and rsi < 48:
        return "Pullback in Uptrend"
    if stacked_down or (price < sma200 and sma50 < sma200 and rsi < 42):
        return "Breakdown"
    if price < sma200 and rsi < 50:
        return "Downtrend"
    # Range when MAs are compressed and momentum is flat
    ma_spread = abs(sma20 - sma50) / sma50 if sma50 else 1.0
    if ma_spread < 0.025 and 42 <= rsi <= 60:
        return "Range / Mean-Reverting"
    if atr_pct < 2.0 and abs(slope14) / price < 0.002:
        return "Volatility Squeeze"
    if price > sma50:
        return "Uptrend (developing)"
    return "Downtrend (developing)"


# ---------------------------------------------------------------------------
# Options chain
# ---------------------------------------------------------------------------

def _row_ok(row, min_oi, min_vol, max_spread_pct) -> bool:
    """Liquidity gate tolerant of missing Yahoo openInterest."""
    bid = row.get("bid")
    ask = row.get("ask")
    if bid is None or ask is None or pd.isna(bid) or pd.isna(ask) or ask <= 0:
        return False
    if bid <= 0:
        return False

    oi = row.get("openInterest")
    vol = row.get("volume")
    oi_known = oi is not None and not pd.isna(oi)
    vol_known = vol is not None and not pd.isna(vol)
    oi_val = float(oi) if oi_known else None
    vol_val = float(vol) if vol_known else 0.0

    spread_pct = (ask - bid) / ((ask + bid) / 2.0) * 100.0
    if spread_pct > max_spread_pct:
        return False

    # Pass if OI is known and sufficient
    if oi_val is not None and oi_val >= min_oi:
        return True
    # Yahoo frequently omits OI; fall back to traded volume
    if oi_val is None and vol_val >= max(25, min_vol // 2):
        return True
    if oi_val is not None and oi_val < min_oi and vol_val >= min_vol:
        return True
    return False


def fetch_options_data(ticker_symbol: str, underlying_price: float):
    try:
        ticker = yf.Ticker(ticker_symbol)
        expirations = ticker.options
        if not expirations:
            return None

        today = datetime.now()
        candidates = []
        for exp_str in expirations:
            try:
                dte = (datetime.strptime(exp_str, "%Y-%m-%d") - today).days
            except ValueError:
                continue
            if MIN_DTE <= dte <= MAX_DTE:
                candidates.append((exp_str, dte))

        if not candidates:
            # Relax to nearest future expiry inside 5..60 DTE
            for exp_str in expirations:
                try:
                    dte = (datetime.strptime(exp_str, "%Y-%m-%d") - today).days
                except ValueError:
                    continue
                if 3 <= dte <= 60:
                    candidates.append((exp_str, dte))
            if not candidates:
                return None

        candidates.sort(key=lambda x: x[1])

        # Try expirations in order of closeness until one yields liquid strikes
        for exp_str, dte in candidates[:4]:
            chain = ticker.option_chain(exp_str)
            calls = chain.calls.copy()
            puts = chain.puts.copy()
            if calls.empty and puts.empty:
                continue

            crows = [r for _, r in calls.iterrows()
                     if _row_ok(r, MIN_OI, MIN_VOL, MAX_SPREAD_PCT)]
            prows = [r for _, r in puts.iterrows()
                     if _row_ok(r, MIN_OI, MIN_VOL, MAX_SPREAD_PCT)]

            if not crows and not prows:
                continue

            # ATM IV from nearest liquid call, else liquid put
            atm_iv = None
            for rows, side in ((crows, "c"), (prows, "p")):
                if rows:
                    best = min(rows, key=lambda r: abs(float(r["strike"]) - underlying_price))
                    iv = best.get("impliedVolatility")
                    if iv is not None and not pd.isna(iv):
                        atm_iv = float(iv) * 100.0
                        break

            if atm_iv is None:
                continue

            def pack(rows):
                out = []
                for r in rows:
                    out.append({
                        "strike": float(r["strike"]),
                        "bid": float(r["bid"]),
                        "ask": float(r["ask"]),
                        "mid": float((r["bid"] + r["ask"]) / 2.0),
                        "volume": None if pd.isna(r.get("volume")) else float(r["volume"]),
                        "open_interest": None if pd.isna(r.get("openInterest")) else float(r["openInterest"]),
                        "iv": float(r["impliedVolatility"]) * 100.0 if not pd.isna(r.get("impliedVolatility")) else None,
                    })
                return sorted(out, key=lambda x: x["strike"])

            return {
                "expiration": exp_str,
                "dte": dte,
                "calls": pack(crows),
                "puts": pack(prows),
                "atm_iv": atm_iv,
            }

        return None
    except Exception as e:
        logger.warning(f"options {ticker_symbol}: {e}")
        return None


def fetch_earnings_date(ticker_symbol: str):
    try:
        cal = yf.Ticker(ticker_symbol).calendar
        if not cal:
            return None
        ed = None
        if isinstance(cal, dict):
            ed = cal.get("Earnings Date")
        else:
            try:
                ed = cal.loc["Earnings Date"].iloc[0]
            except Exception:
                ed = None
        if ed is None:
            return None
        if isinstance(ed, (list, tuple)):
            ed = ed[0] if ed else None
        if ed is None:
            return None
        if hasattr(ed, "strftime"):
            return ed.strftime("%Y-%m-%d")
        return str(ed)[:10]
    except Exception:
        return None


def fetch_news(ticker_symbol: str, limit: int = 4) -> List[Dict]:
    """Fetch headlines from Yahoo's search endpoint (yfinance .news is unreliable)."""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    for host in ("query1", "query2"):
        url = (f"https://{host}.finance.yahoo.com/v1/finance/search"
               f"?q={ticker_symbol}&newsCount={limit + 2}&quotesCount=0")
        try:
            r = requests.get(url, headers=headers, timeout=15)
            if not r.ok:
                continue
            items = r.json().get("news", []) or []
            out = []
            for it in items[:limit]:
                title = it.get("title") or ""
                if not title:
                    continue
                out.append({
                    "title": title,
                    "publisher": it.get("publisher", ""),
                    "link": it.get("link", ""),
                    "published": it.get("providerPublishTime", 0),
                })
            if out:
                return out
        except Exception as e:
            logger.debug(f"news {ticker_symbol} via {host}: {e}")
    return []


# ---------------------------------------------------------------------------
# Signal generation
# ---------------------------------------------------------------------------

def score_equity(price, sma20, sma50, sma200, rsi, macd_hist, rvol,
                 atr_pct, slope14, rel_1m, trend) -> Tuple[float, List[str]]:
    """Backwards-compatible wrapper: returns (score, human-readable reasons)."""
    total, factors = score_with_audit(
        price, sma20, sma50, sma200, rsi, macd_hist, rvol,
        atr_pct, slope14, rel_1m, trend)
    return total, [f"{f['name']}: {f['points']:+.2f}" for f in factors]


def signal_from_score(score: float) -> str:
    if score >= 3.0:
        return "STRONG BUY"
    if score >= 1.75:
        return "ACCUMULATE"
    if score >= 0.75:
        return "WATCH"
    if score > -0.75:
        return "NEUTRAL"
    if score > -2.0:
        return "TRIM / SELL"
    return "AVOID"


def build_equity_signal(ticker_symbol, hist, spy_close, news, earnings) -> Optional[Dict]:
    close = hist["Close"].dropna()
    if len(close) < 60:
        return None

    price = float(close.iloc[-1])
    sma20 = float(close.rolling(20).mean().iloc[-1])
    sma50 = float(close.rolling(50).mean().iloc[-1])
    sma200 = float(close.rolling(200).mean().iloc[-1]) if len(close) >= 200 else float(close.mean())
    rsi = calculate_rsi(close)
    _, _, macd_hist = calculate_macd(close)
    atr = calculate_atr(hist["High"], hist["Low"], close)
    atr_pct = (atr / price) * 100 if price else 0.0
    slope14 = calculate_slope(close, 14)
    bb_u, bb_m, bb_l = calculate_bollinger(close)

    vol = hist["Volume"].dropna()
    # Drop the last bar if today's session is still open (partial volume)
    vol_cmp = vol.iloc[:-1] if len(vol) > 21 else vol
    vol_avg20 = float(vol_cmp.tail(20).mean()) if len(vol_cmp) >= 20 else float(vol_cmp.mean() or 1)
    rvol = float(vol_cmp.iloc[-1] / vol_avg20) if vol_avg20 else 1.0

    perf_1w = pct_return(close, 5)
    perf_1m = pct_return(close, 21)
    perf_3m = pct_return(close, 63)

    spy_1m = pct_return(spy_close, 21) if spy_close is not None else 0.0
    rel_1m = perf_1m - spy_1m

    trend = classify_trend(price, sma20, sma50, sma200, rsi, macd_hist, atr_pct, slope14)
    score, factors = score_with_audit(
        price, sma20, sma50, sma200, rsi, macd_hist, rvol,
        atr_pct, slope14, rel_1m, trend)
    signal = signal_from_score(score)
    why = [f["reason"] for f in factors if f["points"] != 0 or f["name"] == "Trend structure"]

    if signal in ("STRONG BUY", "ACCUMULATE"):
        entry_low = round(price - atr * 0.5, 2)
        entry_high = round(price + atr * 0.2, 2)
        stop_loss = round(price - atr * 2.0, 2)
        target = round(price + atr * 3.0, 2)
    else:
        entry_low = entry_high = stop_loss = target = 0.0

    return {
        "ticker": ticker_symbol,
        "name": COMPANY_NAMES.get(ticker_symbol, ticker_symbol),
        "price": round(price, 2),
        "signal": signal,
        "score": score,
        "trend": trend,
        "rsi": round(rsi, 1),
        "macd_histogram": round(macd_hist, 3),
        "atr": round(atr, 2),
        "atr_percent": round(atr_pct, 2),
        "rvol": round(rvol, 2),
        "slope_14": round(slope14, 3),
        "performance_1w": round(perf_1w, 2),
        "performance_1m": round(perf_1m, 2),
        "performance_3m": round(perf_3m, 2),
        "relative_strength_1m": round(rel_1m, 2),
        "entry_zone": {"low": entry_low, "high": entry_high},
        "stop_loss": stop_loss,
        "target": target,
        "why": why,
        "factors": factors,
        "score_breakdown": {
            "total": score,
            "max_possible": 5.0,
            "min_possible": -5.0,
            "positive": round(sum(f["points"] for f in factors if f["points"] > 0), 2),
            "negative": round(sum(f["points"] for f in factors if f["points"] < 0), 2),
        },
        "sma_20": round(sma20, 2),
        "sma_50": round(sma50, 2),
        "sma_200": round(sma200, 2),
        "bollinger": {"upper": round(bb_u, 2), "mid": round(bb_m, 2), "lower": round(bb_l, 2)},
        "earnings_date": earnings,
        "news": news,
        "sparkline": [round(float(x), 2) for x in close.tail(60).tolist()],
    }


# ---------------------------------------------------------------------------
# Options strategy selection with explicit strikes
# ---------------------------------------------------------------------------

def pick_strikes(rows: List[Dict], underlying: float, side: str, width: float):
    """Return (near_strike, far_strike) rows anchored near ATM."""
    if not rows:
        return None
    atm_row = min(rows, key=lambda r: abs(r["strike"] - underlying))

    if side == "call":
        long_row = atm_row
        short_candidates = [r for r in rows if r["strike"] >= long_row["strike"] + width * 0.6]
        short_row = min(short_candidates, key=lambda r: r["strike"]) if short_candidates else None
    else:
        long_row = atm_row
        short_candidates = [r for r in rows if r["strike"] <= long_row["strike"] - width * 0.6]
        short_row = max(short_candidates, key=lambda r: r["strike"]) if short_candidates else None

    if short_row is None:
        return None
    return long_row, short_row


def generate_options_setup(sig: Dict, opt: Dict, hv30: float) -> Optional[Dict]:
    trend = sig["trend"]
    price = sig["price"]
    atm_iv = opt["atm_iv"]
    calls, puts = opt["calls"], opt["puts"]
    iv_hv = (atm_iv / hv30) if hv30 else 1.0
    high_iv = iv_hv >= 1.10
    low_iv = iv_hv <= 0.95
    atr = sig["atr"] or price * 0.02
    width = max(round(atr * 1.5), round(price * 0.01)) or 5.0

    strategy = None
    if trend in ("Strong Uptrend", "Uptrend (developing)"):
        strategy = "Bull Put Credit Spread" if high_iv else "Bull Call Debit Spread"
    elif trend == "Pullback in Uptrend":
        strategy = "Bull Put Credit Spread" if high_iv else "Long Call"
    elif trend == "Breakdown" or trend == "Downtrend":
        strategy = "Bear Call Credit Spread" if high_iv else "Bear Put Debit Spread"
    elif trend == "Range / Mean-Reverting":
        strategy = "Iron Condor" if high_iv else "Bull Call Debit Spread"
    elif trend == "Volatility Squeeze":
        strategy = "Long Call" if sig["score"] > 0 else "Long Put"
    if not strategy:
        return None

    legs = {}
    debit = credit = None
    if strategy == "Bull Call Debit Spread":
        pick = pick_strikes(calls, price, "call", width)
        if not pick:
            return None
        lo, hi = pick
        debit = round(lo["mid"] - hi["mid"], 2)
        if debit <= 0:
            return None
        legs = {"long_call": lo["strike"], "short_call": hi["strike"]}
        max_loss = debit * 100
        max_profit = ((hi["strike"] - lo["strike"]) - debit) * 100
        breakeven = lo["strike"] + debit
    elif strategy == "Bull Put Credit Spread":
        pick = pick_strikes(puts, price, "put", width)
        if not pick:
            return None
        lo, hi = pick  # lo = at-the-money put, hi = lower strike put
        credit = round(lo["mid"] - hi["mid"], 2)
        if credit <= 0:
            return None
        legs = {"short_put": lo["strike"], "long_put": hi["strike"]}
        max_profit = credit * 100
        max_loss = ((lo["strike"] - hi["strike"]) - credit) * 100
        breakeven = lo["strike"] - credit
    elif strategy == "Bear Put Debit Spread":
        pick = pick_strikes(puts, price, "put", width)
        if not pick:
            return None
        lo, hi = pick
        debit = round(lo["mid"] - hi["mid"], 2)
        if debit <= 0:
            return None
        legs = {"long_put": lo["strike"], "short_put": hi["strike"]}
        max_loss = debit * 100
        max_profit = ((lo["strike"] - hi["strike"]) - debit) * 100
        breakeven = lo["strike"] - debit
    elif strategy == "Bear Call Credit Spread":
        pick = pick_strikes(calls, price, "call", width)
        if not pick:
            return None
        lo, hi = pick
        credit = round(hi["mid"] - lo["mid"], 2)
        if credit <= 0:
            return None
        legs = {"short_call": lo["strike"], "long_call": hi["strike"]}
        max_profit = credit * 100
        max_loss = ((hi["strike"] - lo["strike"]) - credit) * 100
        breakeven = lo["strike"] + credit
    elif strategy == "Long Call":
        row = min(calls, key=lambda r: abs(r["strike"] - price)) if calls else None
        if not row:
            return None
        debit = row["mid"]
        legs = {"long_call": row["strike"]}
        max_loss = debit * 100
        max_profit = None
        breakeven = row["strike"] + debit
    elif strategy == "Long Put":
        row = min(puts, key=lambda r: abs(r["strike"] - price)) if puts else None
        if not row:
            return None
        debit = row["mid"]
        legs = {"long_put": row["strike"]}
        max_loss = debit * 100
        max_profit = None
        breakeven = row["strike"] - debit
    else:  # Iron Condor
        cp = pick_strikes(calls, price, "call", width)
        pp = pick_strikes(puts, price, "put", width)
        if not cp or not pp:
            return None
        cs, cl = cp
        ps, pl = pp
        credit = round((cs["mid"] - cl["mid"]) + (ps["mid"] - pl["mid"]), 2)
        if credit <= 0:
            return None
        legs = {
            "short_call": cs["strike"], "long_call": cl["strike"],
            "short_put": ps["strike"], "long_put": pl["strike"],
        }
        max_profit = credit * 100
        max_loss = ((cl["strike"] - cs["strike"]) - credit) * 100
        breakeven = f"{ps['strike'] - credit:.2f} / {cs['strike'] + credit:.2f}"

    rationale = []
    if high_iv:
        rationale.append(f"IV {atm_iv:.1f}% vs HV30 {hv30:.1f}% — premium is rich (IV/HV {iv_hv:.2f})")
    elif low_iv:
        rationale.append(f"IV {atm_iv:.1f}% vs HV30 {hv30:.1f}% — premium is cheap (IV/HV {iv_hv:.2f})")
    else:
        rationale.append(f"IV {atm_iv:.1f}% roughly in line with HV30 {hv30:.1f}%")
    rationale.append(f"{trend} on the daily; underlying ${price:.2f}")

    return {
        "ticker": sig["ticker"],
        "name": sig.get("name", sig["ticker"]),
        "strategy": strategy,
        "trend": trend,
        "underlying_price": price,
        "expiration": opt["expiration"],
        "dte": opt["dte"],
        "atm_iv": round(atm_iv, 1),
        "hv30": round(hv30, 1),
        "iv_hv_ratio": round(iv_hv, 2),
        "legs": legs,
        "net_debit": debit,
        "net_credit": credit,
        "max_profit": round(max_profit, 2) if max_profit is not None else None,
        "max_loss": round(max_loss, 2) if max_loss is not None else None,
        "breakeven": round(breakeven, 2) if isinstance(breakeven, (int, float)) else breakeven,
        "profit_target": "50% of max profit",
        "stop_loss": ("1.75x credit" if credit else "-40% of debit"),
        "time_exit": f"Close/roll at 3 DTE (exp {opt['expiration']})",
        "rationale": rationale,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def load_config():
    global MIN_DTE, MAX_DTE, MIN_OI, MIN_VOL, MAX_SPREAD_PCT
    path = os.path.join(DATA_DIR, "..", "watchlist.json")
    path = os.path.normpath(path)
    tickers = list(DEFAULT_UNIVERSE)
    extra = []
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            extra = cfg.get("watchlist", {}).get("tickers", []) or []
            conf = cfg.get("config", {}) or {}
            MIN_DTE = int(conf.get("min_dte", MIN_DTE))
            MAX_DTE = int(conf.get("max_dte", MAX_DTE))
            MIN_OI = int(conf.get("min_open_interest", MIN_OI))
            MIN_VOL = int(conf.get("min_volume", MIN_VOL))
            MAX_SPREAD_PCT = float(conf.get("max_bid_ask_spread_pct", MAX_SPREAD_PCT))
        except Exception as e:
            logger.warning(f"config read failed: {e}")
    for t in extra:
        t = str(t).upper().strip()
        if t and t not in tickers:
            tickers.append(t)
    return tickers


def fetch_history(symbol: str) -> Optional[pd.DataFrame]:
    for attempt in range(3):
        try:
            h = yf.Ticker(symbol).history(period="1y", interval="1d")
            if not h.empty:
                return h
            return None
        except Exception as e:
            if attempt == 2:
                logger.warning(f"history {symbol}: {e}")
                return None
            time.sleep(1.5 * (2 ** attempt))
    return None


def main():
    logger.info("Starting market data pipeline")
    universe = load_config()
    logger.info(f"Universe: {len(universe)} tickers")

    # Benchmarks
    benchmarks = []
    spy_close = None
    for sym in BENCHMARK_SYMBOLS:
        h = fetch_history(sym)
        if h is None or h.empty:
            continue
        close = h["Close"].dropna()
        if len(close) < 2:
            continue
        if sym == "SPY":
            spy_close = close
        change_1d = float(((close.iloc[-1] / close.iloc[-2]) - 1) * 100)
        change_1w = pct_return(close, 5)
        benchmarks.append({
            "symbol": sym,
            "price": round(float(close.iloc[-1]), 2),
            "change_1d": round(change_1d, 2),
            "change_1w": round(change_1w, 2),
        })
        time.sleep(0.3)

    signals = []
    setups = []
    news_feed = []

    for i, sym in enumerate(universe, 1):
        logger.info(f"[{i}/{len(universe)}] {sym}")
        hist = fetch_history(sym)
        if hist is None or len(hist) < 60:
            continue
        try:
            news = fetch_news(sym, limit=3)
            earnings = fetch_earnings_date(sym)
            sig = build_equity_signal(sym, hist, spy_close, news, earnings)
            if not sig:
                continue
            signals.append(sig)

            for n in news:
                news_feed.append({"ticker": sym, **n})

            hv30 = calculate_hv30(hist["Close"].dropna())
            opt = fetch_options_data(sym, sig["price"])
            if opt:
                setup = generate_options_setup(sig, opt, hv30)
                if setup:
                    setups.append(setup)
            time.sleep(0.4)
        except Exception as e:
            logger.warning(f"process {sym}: {e}")
            continue

    signals.sort(key=lambda x: x["score"], reverse=True)
    setups.sort(key=lambda x: x.get("iv_hv_ratio", 0), reverse=True)

    now = datetime.now().astimezone().isoformat()

    write_json(os.path.join(DATA_DIR, "daily_signals.json"), {
        "last_updated": now,
        "universe_size": len(universe),
        "coverage": len(signals),
        "signals": signals,
    })
    write_json(os.path.join(DATA_DIR, "options_setups.json"), {
        "last_updated": now,
        "count": len(setups),
        "setups": setups,
    })
    write_json(os.path.join(DATA_DIR, "market_overview.json"), {
        "last_updated": now,
        "benchmarks": benchmarks,
        "breadth": summarize_breadth(signals),
    })
    write_json(os.path.join(DATA_DIR, "news_feed.json"), {
        "last_updated": now,
        "items": news_feed[:60],
    })

    logger.info(f"Done. signals={len(signals)} setups={len(setups)} news={len(news_feed)}")


def summarize_breadth(signals: List[Dict]) -> Dict:
    if not signals:
        return {}
    counts = {}
    for s in signals:
        counts[s["signal"]] = counts.get(s["signal"], 0) + 1
    above_50 = sum(1 for s in signals if s["price"] > s["sma_50"])
    return {
        "counts": counts,
        "pct_above_sma50": round(above_50 / len(signals) * 100, 1),
        "avg_score": round(float(np.mean([s["score"] for s in signals])), 2),
    }


def write_json(path: str, payload) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    logger.info(f"wrote {os.path.basename(path)} ({os.path.getsize(path)} bytes)")


if __name__ == "__main__":
    main()
