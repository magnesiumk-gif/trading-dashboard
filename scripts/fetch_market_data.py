#!/usr/bin/env python3
"""
Market data pipeline for the Stock Signals dashboard.

Design constraints:
  * zero API keys, no database, static JSON consumed by GitHub Pages
  * deterministic math, deterministic JSON output
  * honest reporting: never fabricate a value we did not measure

Flow:
  1. one batched yf.download for every OHLCV series we need
  2. weekly-cached sector map (data/sectors.json)
  3. market regime from SPY vs SMA50 and ^VIX
  4. per-ticker scoring from the cached bars (no extra network)
  5. options chains only for high-conviction candidates, with:
       - 30% slippage haircut from mid
       - return-on-risk floor
       - earnings / ex-dividend guards
       - regime gate
       - per-sector concentration cap
  6. deterministic JSON writes
"""

import json
import logging
import math
import os
import time
from datetime import datetime as _dt

try:
    from zoneinfo import ZoneInfo as _ZoneInfo
except ImportError:  # pragma: no cover - Python < 3.9
    _ZoneInfo = None
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests
import yfinance as yf

from scoring import score_with_audit
import equity_accuracy as eqacc

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

DATA_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
)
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

# ---------------------------------------------------------------------------
# Runtime configuration (overridable from watchlist.json -> config)
# ---------------------------------------------------------------------------

CFG = {
    "min_dte": 7,
    "max_dte": 45,
    "min_open_interest": 250,      # legacy chain-level OI floor
    "min_volume": 50,              # legacy chain-level volume floor
    "max_bid_ask_spread_pct": 10.0,  # legacy chain-level spread cap
    # --- per-leg liquidity gate (authoritative) ---
    "min_leg_volume": 100,         # full-session floor per leg
    "min_leg_oi": 500,             # when open interest is reported
    "min_chain_volume": 1000,      # calls + puts volume for the expiration
    "max_leg_spread_pct": 8.0,     # tighter than the 10% chain cap
    "slippage_pct_from_mid": 0.30,
    "min_credit_ror": 0.25,
    "max_setups_per_sector": 2,
    "block_earnings_inside_dte": True,
    "max_options_candidates": 28,
    "max_cc_only_candidates": 10,
    "max_news_tickers": 22,
    # --- multi-horizon windows (DTE bands) ---
    "horizon_short_min_dte": 7,
    "horizon_short_max_dte": 14,
    "horizon_medium_min_dte": 31,
    "horizon_medium_max_dte": 45,
    "horizon_long_min_dte": 180,
    "horizon_long_max_dte": 365,
    # --- delta targets ---
    "cc_short_delta_lo": 0.15,
    "cc_short_delta_hi": 0.25,
    "cc_medium_delta_lo": 0.20,
    "cc_medium_delta_hi": 0.30,
    "leaps_delta_lo": 0.75,
    "leaps_delta_hi": 0.85,
    # --- horizon-specific liquidity ---
    "max_leg_spread_pct_long": 10.0,
    "max_leg_spread_pct_short": 8.0,
    "max_leg_spread_pct_medium": 8.0,
    # --- earnings workflow ---
    "earnings_blackout_days": 7,
    "pre_earnings_exit_trading_days": 2,
    "post_earnings_reentry_window_days": 5,
}

HORIZONS = ("short", "medium", "long")

HORIZON_LABEL = {
    "short": "Short (7-14d)",
    "medium": "Medium (31-45d)",
    "long": "Long (180-365d)",
}

SECTOR_CACHE_TTL_DAYS = 7
HTTP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
NASDAQ_HEADERS = {
    "User-Agent": HTTP_UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com/",
}

# Nasdaq's calendar endpoint is slow to first byte (sometimes >15s). Per the
# spec the request must be bounded, and the fallback scan must be bounded too:
# scanning dozens of dates at seconds each would stall the whole pipeline.
NASDAQ_TIMEOUT_S = 8
NASDAQ_MAX_FALLBACK_DATES = 3
NASDAQ_DISABLED = False   # flipped off for the rest of the run after 2 failures


# ---------------------------------------------------------------------------
# Indicators (unchanged math)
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
    return float(macd_line.iloc[-1]), float(signal_line.iloc[-1]), float(histogram.iloc[-1])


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
    upper, mid, lower = (sma + sd * nstd).iloc[-1], sma.iloc[-1], (sma - sd * nstd).iloc[-1]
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
    ma_spread = abs(sma20 - sma50) / sma50 if sma50 else 1.0
    if ma_spread < 0.025 and 42 <= rsi <= 60:
        return "Range / Mean-Reverting"
    if atr_pct < 2.0 and abs(slope14) / price < 0.002:
        return "Volatility Squeeze"
    if price > sma50:
        return "Uptrend (developing)"
    return "Downtrend (developing)"


# ---------------------------------------------------------------------------
# Deterministic JSON
# ---------------------------------------------------------------------------

def write_json(path: str, payload) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)
    logger.info(f"wrote {os.path.basename(path)} ({os.path.getsize(path)} bytes)")


def read_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning(f"could not read {os.path.basename(path)}: {e}")
        return default


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def load_config() -> List[str]:
    path = os.path.normpath(os.path.join(DATA_DIR, "..", "watchlist.json"))
    tickers = list(DEFAULT_UNIVERSE)
    extra: List[str] = []
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            extra = cfg.get("watchlist", {}).get("tickers", []) or []
            conf = cfg.get("config", {}) or {}
            for key in ("min_dte", "max_dte", "min_open_interest", "min_volume",
                        "min_leg_volume", "min_leg_oi", "min_chain_volume",
                        "max_options_candidates", "max_news_tickers",
                        # multi-horizon DTE bands
                        "horizon_short_min_dte", "horizon_short_max_dte",
                        "horizon_medium_min_dte", "horizon_medium_max_dte",
                        "horizon_long_min_dte", "horizon_long_max_dte",
                        # earnings workflow
                        "earnings_blackout_days", "pre_earnings_exit_trading_days",
                        "post_earnings_reentry_window_days"):
                if key in conf:
                    CFG[key] = int(conf[key])
            for key in ("max_bid_ask_spread_pct", "max_leg_spread_pct",
                        "max_leg_spread_pct_long", "max_leg_spread_pct_short",
                        "max_leg_spread_pct_medium",
                        # delta targets
                        "cc_short_delta_lo", "cc_short_delta_hi",
                        "cc_medium_delta_lo", "cc_medium_delta_hi",
                        "leaps_delta_lo", "leaps_delta_hi"):
                if key in conf:
                    CFG[key] = float(conf[key])
            if "slippage_pct_from_mid" in conf:
                CFG["slippage_pct_from_mid"] = float(conf["slippage_pct_from_mid"])
            if "min_credit_ror" in conf:
                CFG["min_credit_ror"] = float(conf["min_credit_ror"])
            if "max_setups_per_sector" in conf:
                CFG["max_setups_per_sector"] = int(conf["max_setups_per_sector"])
            if "block_earnings_inside_dte" in conf:
                CFG["block_earnings_inside_dte"] = bool(conf["block_earnings_inside_dte"])
        except Exception as e:
            logger.warning(f"config read failed: {e}")
    for t in extra:
        t = str(t).upper().strip()
        if t and t not in tickers:
            tickers.append(t)
    return tickers


# ---------------------------------------------------------------------------
# Part 1: batched OHLCV download
# ---------------------------------------------------------------------------

def batch_download(tickers: List[str]) -> Dict[str, pd.DataFrame]:
    """One request for every OHLCV series. Returns {symbol: daily DataFrame}."""
    syms = list(dict.fromkeys(list(tickers) + list(BENCHMARK_SYMBOLS)))
    logger.info(f"batch download: {len(syms)} symbols")
    try:
        raw = yf.download(
            syms,
            period="2y",
            group_by="ticker",
            auto_adjust=False,
            threads=True,
            progress=False,
        )
    except Exception as e:
        logger.error(f"batch download failed: {e}")
        return {}

    if raw is None or raw.empty:
        logger.error("batch download returned nothing")
        return {}

    out: Dict[str, pd.DataFrame] = {}

    if isinstance(raw.columns, pd.MultiIndex):
        available = set(raw.columns.get_level_values(0))
        for sym in syms:
            if sym not in available:
                continue
            try:
                sub = raw[sym].copy()
            except Exception:
                continue
            if sub is None or sub.empty:
                continue
            sub = sub.dropna(subset=["Close"]) if "Close" in sub.columns else sub
            if len(sub) >= 210:
                out[sym] = sub
            else:
                logger.debug(f"{sym}: only {len(sub)} bars, dropped")
    else:
        # single-symbol frame
        sub = raw.copy()
        if "Close" in sub.columns:
            sub = sub.dropna(subset=["Close"])
            if len(sub) >= 210 and syms:
                out[syms[0]] = sub

    logger.info(f"batch download: {len(out)}/{len(syms)} symbols usable (>=210 bars)")
    return out


# ---------------------------------------------------------------------------
# Part 1b: weekly sector / ex-dividend cache
# ---------------------------------------------------------------------------

def _cache_is_stale(updated_iso: Optional[str], days: int = SECTOR_CACHE_TTL_DAYS) -> bool:
    if not updated_iso:
        return True
    try:
        u = datetime.fromisoformat(updated_iso)
        if u.tzinfo is None:
            u = u.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - u).days >= days
    except Exception:
        return True


def _extract_ceo(info: Dict) -> Optional[str]:
    """
    Pick the chief executive from Yahoo's companyOfficers list.

    Prefer an entry whose title mentions CEO / Chief Executive; otherwise fall
    back to the first listed officer. Yahoo prefixes names with honorifics
    ("Mr. Jen-Hsun Huang") and sometimes doubles spaces, so both are cleaned.
    """
    officers = info.get("companyOfficers") or []
    chosen = None
    for o in officers:
        title = (o.get("title") or "").lower()
        if "ceo" in title or "chief executive" in title:
            chosen = o
            break
    if chosen is None and officers:
        chosen = officers[0]
    if not chosen:
        return None
    name = (chosen.get("name") or "").strip()
    if not name:
        return None
    # strip honorific prefixes
    for pre in ("Mr. ", "Ms. ", "Mrs. ", "Dr. ", "Prof. "):
        if name.startswith(pre):
            name = name[len(pre):]
    # collapse repeated whitespace (Yahoo inserts double spaces)
    name = " ".join(name.split())
    return name or None


def _clean_description(text: Optional[str], limit: int = 1600) -> Optional[str]:
    """Normalise whitespace and cap runaway summaries."""
    if not text:
        return None
    t = " ".join(str(text).split())
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0] + "…"
    return t or None


def build_profile(ticker: str, info: Dict, founded_map: Dict[str, str]) -> Dict:
    """The company-profile block shown in the detail drawer."""
    return {
        "description": _clean_description(info.get("longBusinessSummary")),
        "industry": info.get("industry") or None,
        "employees": info.get("fullTimeEmployees"),
        "city": info.get("city") or None,
        "state": info.get("state") or None,
        "country": info.get("country") or None,
        "website": info.get("website") or None,
        "ceo": _extract_ceo(info),
        "founded": str(founded_map.get(ticker)) if founded_map.get(ticker) else None,
    }


def load_founded_map() -> Dict[str, str]:
    """Static founding years (harvested once; immutable)."""
    data = read_json(os.path.join(DATA_DIR, "company_founded.json"), {})
    return data if isinstance(data, dict) else {}


def refresh_sectors(tickers: List[str]) -> Dict:
    """Load data/sectors.json; refresh only missing/stale entries."""
    path = os.path.join(DATA_DIR, "sectors.json")
    cache = read_json(path, {"updated": None, "sectors": {}, "ex_div": {},
                             "profiles": {}})
    cache.setdefault("sectors", {})
    cache.setdefault("ex_div", {})
    cache.setdefault("profiles", {})

    stale = _cache_is_stale(cache.get("updated"))
    # A ticker needs a refresh if its sector OR its profile is missing, so an
    # older cache (written before profiles existed) fills in on the next run.
    missing = [t for t in tickers
               if t not in cache["sectors"] or t not in cache["profiles"]]
    need = list(missing)
    if stale:
        need = [t for t in tickers if t not in need] + need

    if need:
        logger.info(
            f"sector cache: refreshing {len(need)} tickers "
            f"(stale={stale}, missing={len(missing)})"
        )
        from concurrent.futures import ThreadPoolExecutor, as_completed

        founded_map = load_founded_map()

        def _one(t: str):
            try:
                info = yf.Ticker(t).info
                sector = info.get("sector") or "Unknown"
                exd = info.get("exDividendDate")
                exd_str = None
                if exd:
                    try:
                        exd_str = datetime.fromtimestamp(
                            int(exd), tz=timezone.utc
                        ).strftime("%Y-%m-%d")
                    except Exception:
                        exd_str = None
                profile = build_profile(t, info, founded_map)
                return t, sector, exd_str, profile
            except Exception:
                return t, "Unknown", None, None

        done = 0
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(_one, t) for t in need]
            for fut in as_completed(futures):
                t, sector, exd_str, profile = fut.result()
                cache["sectors"][t] = sector
                if exd_str:
                    cache["ex_div"][t] = exd_str
                if profile:
                    cache["profiles"][t] = profile
                done += 1
                if done % 25 == 0:
                    logger.info(f"  sectors ...{done}/{len(need)}")

        cache["updated"] = datetime.now(timezone.utc).isoformat()
        write_json(path, cache)
    else:
        logger.info("sector cache: fresh, no refresh needed")

    for t in tickers:
        cache["sectors"].setdefault(t, "Unknown")
    return cache


# ---------------------------------------------------------------------------
# Part 2: market regime
# ---------------------------------------------------------------------------

def compute_regime(bars: Dict[str, pd.DataFrame]) -> Dict:
    spy = bars.get("SPY")
    vix_bars = bars.get("^VIX")
    if spy is None or vix_bars is None or len(spy) < 50:
        return {
            "label": "CAUTION",
            "spy_price": None,
            "spy_sma50": None,
            "vix": None,
            "rule_effect": "Regime unavailable (insufficient benchmark data) — standard rules apply.",
            "verified": False,
        }

    spy_close = spy["Close"].dropna()
    spy_price = float(spy_close.iloc[-1])
    spy_sma50 = float(spy_close.rolling(50).mean().iloc[-1])
    vix_close = vix_bars["Close"].dropna()
    vix = float(vix_close.iloc[-1])

    if spy_price > spy_sma50 and vix < 20:
        label = "RISK_ON"
        effect = "Standard rules. Full options set available."
    elif spy_price > spy_sma50 and 20 <= vix <= 28:
        label = "CAUTION"
        effect = (
            f"Tighter gate: bullish credit spreads require score >= 2.25 "
            f"(standard is 1.75)."
        )
    else:
        label = "RISK_OFF"
        effect = (
            "Defensive: bull put credit spreads and long calls suppressed "
            "unless score >= 3.5 (high-conviction override)."
        )

    return {
        "label": label,
        "spy_price": round(spy_price, 2),
        "spy_sma50": round(spy_sma50, 2),
        "vix": round(vix, 2),
        "rule_effect": effect,
        "verified": True,
    }


# ---------------------------------------------------------------------------
# Black-Scholes (pure math; no SciPy)
# ---------------------------------------------------------------------------

BS_RISK_FREE_RATE = 0.045


def _norm_cdf(x: float) -> float:
    """Standard normal CDF via math.erf — accurate to ~1e-15."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs_d1_d2(spot: float, strike: float, t_years: float, iv: float, r: float):
    """
    Returns (d1, d2), or None when the inputs make the model meaningless.

    Guards zero/negative spot or strike, non-positive time, and non-positive
    vol. A degenerate input must return None rather than emit a confident
    number that the UI would then present as fact.
    """
    if spot <= 0 or strike <= 0 or t_years <= 0 or iv <= 0:
        return None
    try:
        vol_t = iv * math.sqrt(t_years)
        if vol_t <= 0:
            return None
        d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / vol_t
        d2 = d1 - vol_t
        return d1, d2
    except (ValueError, ZeroDivisionError):
        return None


def bs_delta(spot: float, strike: float, t_years: float, iv: float,
             is_call: bool, r: float = BS_RISK_FREE_RATE):
    """Black-Scholes delta. Call: N(d1). Put: N(d1) - 1."""
    pair = _bs_d1_d2(spot, strike, t_years, iv, r)
    if pair is None:
        return None
    d1, _ = pair
    nd1 = _norm_cdf(d1)
    return nd1 if is_call else nd1 - 1.0


def bs_prob_above(spot: float, target_price: float, t_years: float,
                  iv: float, r: float = BS_RISK_FREE_RATE):
    """
    Risk-neutral probability the underlying finishes ABOVE target_price — N(d2).

    Returns a float in [0, 1], or None only when the inputs are degenerate.
    """
    if target_price is None:
        return None
    if target_price <= 0:
        return 1.0        # price cannot finish below zero
    if spot <= 0 or t_years <= 0 or iv <= 0:
        return None
    try:
        vol_t = iv * math.sqrt(t_years)
        if vol_t <= 0:
            return None
        d2 = (math.log(spot / target_price) + (r - 0.5 * iv * iv) * t_years) / vol_t
        return _norm_cdf(d2)
    except (ValueError, ZeroDivisionError):
        return None


def pick_by_delta(rows: List[Dict], spot: float, t_years: float, iv_pct: float,
                  is_call: bool, lo: float, hi: float):
    """
    Pick the listed strike whose |delta| falls inside [lo, hi] and sits closest
    to the middle of that band.

    Returns None when no strike qualifies. The caller must NOT fall back to an
    arbitrary strike: the delta band is the entire reason for the strategy, so
    silently substituting a wrong-delta strike would misrepresent the trade.
    """
    if not rows or spot <= 0 or t_years <= 0 or iv_pct <= 0:
        return None
    target = (lo + hi) / 2.0
    best, best_gap = None, None
    for r in rows:
        try:
            k = float(r["strike"])
        except (KeyError, TypeError, ValueError):
            continue
        d = bs_delta(spot, k, t_years, iv_pct / 100.0, is_call)
        if d is None:
            continue
        mag = abs(d)
        if not (lo <= mag <= hi):
            continue
        gap = abs(mag - target)
        if best_gap is None or gap < best_gap:
            best, best_gap = r, gap
    return best


# ---------------------------------------------------------------------------
# Options chain
# ---------------------------------------------------------------------------

def _now_et() -> "_dt":
    """Current time in US Eastern. Falls back to UTC-offset guess if tz data is absent."""
    if _ZoneInfo is not None:
        try:
            return _dt.now(_ZoneInfo("America/New_York"))
        except Exception:
            pass
    return _dt.utcnow()


def horizon_dte_band(horizon: str):
    """(min_dte, max_dte) for a horizon name."""
    if horizon == "short":
        return CFG["horizon_short_min_dte"], CFG["horizon_short_max_dte"]
    if horizon == "long":
        return CFG["horizon_long_min_dte"], CFG["horizon_long_max_dte"]
    return CFG["horizon_medium_min_dte"], CFG["horizon_medium_max_dte"]


def horizon_spread_cap(horizon: str) -> float:
    """Long LEAPS are naturally wider; short/medium are held to 8%."""
    if horizon == "long":
        return float(CFG["max_leg_spread_pct_long"])
    if horizon == "short":
        return float(CFG["max_leg_spread_pct_short"])
    return float(CFG["max_leg_spread_pct_medium"])


def effective_min_volume(now_et=None) -> int:
    """
    Volume floor scaled to how much of the session has elapsed.

    Full-session Yahoo volume accrues through the day, so a fixed 100-contract
    floor would reject every strike at 09:45 and wave through genuinely dead
    strikes at 15:00. The floor tracks market hours instead:

        09:30-10:30 ET  25% of the floor (min 20)
        10:30-12:00 ET  50% of the floor (min 40)
        12:00-16:00 ET  the full floor
        outside 09:30-16:00 ET  the full floor

    Anything outside the session (pre-open, after close, weekends) carries a
    COMPLETE prior-session volume figure, so it is held to the full floor rather
    than the early-session discount.
    """
    base = int(CFG["min_leg_volume"])
    et = now_et or _now_et()
    mins = et.hour * 60 + et.minute

    open_m, t1030, t1200, close_m = 9 * 60 + 30, 10 * 60 + 30, 12 * 60, 16 * 60

    if open_m <= mins < t1030:
        return max(20, int(base * 0.25))
    if t1030 <= mins < t1200:
        return max(40, int(base * 0.50))
    return base


def _row_ok(row, min_oi: float = None, min_leg_volume: float = None,
            max_spread_pct: float = None, now_et=None) -> bool:
    """
    Per-leg liquidity gate.

    A strike must have genuinely traded TODAY. Open interest alone is not
    evidence of a fill — it can sit untouched for weeks — so a high-OI strike
    with zero volume is still rejected. The single exception is a strike that
    has traded at double the full-session floor, which covers freshly listed
    high-activity strikes whose Yahoo OI has not updated yet.
    """
    min_oi = CFG["min_leg_oi"] if min_oi is None else min_oi
    max_spread_pct = CFG["max_leg_spread_pct"] if max_spread_pct is None else max_spread_pct
    floor = effective_min_volume(now_et) if min_leg_volume is None else int(min_leg_volume)

    bid = row.get("bid")
    ask = row.get("ask")
    if bid is None or ask is None or pd.isna(bid) or pd.isna(ask):
        return False
    if float(bid) <= 0 or float(ask) <= 0:
        return False
    if float(ask) < float(bid):
        return False

    # --- spread ---
    mid = (float(bid) + float(ask)) / 2.0
    if mid <= 0:
        return False
    spread_pct = (float(ask) - float(bid)) / mid * 100.0
    if spread_pct > max_spread_pct:
        return False

    # --- volume: must be a real number and clear the time-scaled floor ---
    vol = row.get("volume")
    if vol is None or pd.isna(vol):
        return False
    vol_val = float(vol)
    if vol_val <= 0 or vol_val < floor:
        return False

    # --- open interest: enforced when Yahoo actually reports it ---
    oi = row.get("openInterest")
    if oi is not None and not pd.isna(oi):
        oi_val = float(oi)
        if oi_val < min_oi:
            # allow only genuine fresh activity, not a stale empty strike
            if vol_val < int(CFG["min_leg_volume"]) * 2:
                return False

    return True


def fetch_horizon_chain(ticker_symbol: str, underlying_price: float,
                        horizon: str = "medium",
                        stats: Optional[Dict] = None) -> Optional[Dict]:
    """
    Fetch ONE usable expiration inside `horizon`'s DTE band.

    `stats`, when supplied, is incremented with a reason key so the caller can
    distinguish "no chain at all" from "chain exists but is too illiquid".
    Collapsing those would hide what the liquidity filter is actually doing.
    """
    def _bump(key: str) -> None:
        if stats is not None:
            stats[key] = stats.get(key, 0) + 1

    lo_dte, hi_dte = horizon_dte_band(horizon)
    spread_cap = horizon_spread_cap(horizon)

    try:
        ticker = yf.Ticker(ticker_symbol)
        expirations = ticker.options
        if not expirations:
            _bump("no_chain")
            return None

        today = datetime.now()
        candidates: List[Tuple[str, int]] = []
        for exp_str in expirations:
            try:
                dte = (datetime.strptime(exp_str, "%Y-%m-%d") - today).days
            except ValueError:
                continue
            if lo_dte <= dte <= hi_dte:
                candidates.append((exp_str, dte))

        if not candidates:
            _bump("no_expiry_in_band")
            return None

        # Nearest expiry in the band first: fewer days of decay to fight.
        candidates.sort(key=lambda x: x[1])

        for exp_str, dte in candidates[:4]:
            try:
                chain = ticker.option_chain(exp_str)
            except Exception:
                continue
            calls, puts = chain.calls.copy(), chain.puts.copy()
            if calls.empty and puts.empty:
                continue

            # ---- chain-level volume -------------------------------------
            chain_volume = 0
            for frame in (calls, puts):
                if frame is None or frame.empty or "volume" not in frame.columns:
                    continue
                vols = pd.to_numeric(frame["volume"], errors="coerce")
                chain_volume += int(vols.fillna(0).sum())

            if chain_volume < int(CFG["min_chain_volume"]):
                logger.debug(
                    f"{ticker_symbol} {horizon} {exp_str}: chain volume "
                    f"{chain_volume} < {CFG['min_chain_volume']}"
                )
                _bump("liquidity")
                continue

            floor = effective_min_volume()
            crows = [r for _, r in calls.iterrows()
                     if _row_ok(r, max_spread_pct=spread_cap, min_leg_volume=floor)]
            prows = [r for _, r in puts.iterrows()
                     if _row_ok(r, max_spread_pct=spread_cap, min_leg_volume=floor)]
            if not crows and not prows:
                _bump("liquidity")
                continue

            atm_iv = None
            for rows in (crows, prows):
                if rows:
                    best = min(rows, key=lambda r: abs(float(r["strike"]) - underlying_price))
                    iv = best.get("impliedVolatility")
                    if iv is not None and not pd.isna(iv):
                        atm_iv = float(iv) * 100.0
                        break
            if atm_iv is None:
                _bump("no_iv")
                continue

            def pack(rows):
                out = []
                for r in rows:
                    iv = r.get("impliedVolatility")
                    oi = r.get("openInterest")
                    vol = r.get("volume")
                    out.append({
                        "strike": float(r["strike"]),
                        "bid": float(r["bid"]),
                        "ask": float(r["ask"]),
                        "mid": float((r["bid"] + r["ask"]) / 2.0),
                        "volume": None if pd.isna(vol) else float(vol),
                        "open_interest": None if pd.isna(oi) else float(oi),
                        "iv": float(iv) * 100.0 if iv is not None and not pd.isna(iv) else None,
                        "contract_symbol": str(r.get("contractSymbol") or ""),
                    })
                return sorted(out, key=lambda x: x["strike"])

            return {
                "horizon": horizon,
                "expiration": exp_str,
                "dte": dte,
                "calls": pack(crows),
                "puts": pack(prows),
                "atm_iv": atm_iv,
                "chain_volume": chain_volume,
            }

        _bump("liquidity")
        return None
    except Exception as e:
        logger.warning(f"options {ticker_symbol} [{horizon}]: {e}")
        _bump("no_chain")
        return None


def fetch_options_data(ticker_symbol: str, underlying_price: float,
                       stats: Optional[Dict] = None) -> Optional[Dict]:
    """Backwards-compatible wrapper: the medium-horizon chain."""
    return fetch_horizon_chain(ticker_symbol, underlying_price, "medium", stats)


# ---------------------------------------------------------------------------
# Part 3: dual-source earnings + ex-dividend
# ---------------------------------------------------------------------------

_NASDAQ_CAL_CACHE: Dict[str, Dict[str, str]] = {}
_EARNINGS_CACHE: Dict[str, Dict] = {}
_NASDAQ_FAILURES = 0
_NASDAQ_TRIPPED = False


def _nasdaq_unavailable() -> bool:
    """True once Nasdaq has failed enough times to stop retrying this run."""
    return _NASDAQ_TRIPPED


def _record_nasdaq_failure() -> None:
    global _NASDAQ_FAILURES, _NASDAQ_TRIPPED
    _NASDAQ_FAILURES += 1
    if _NASDAQ_FAILURES >= 2 and not _NASDAQ_TRIPPED:
        _NASDAQ_TRIPPED = True
        logger.info(
            "nasdaq calendar unreachable — earnings verified against Yahoo only "
            "for the rest of this run"
        )


def _nasdaq_calendar(date_str: str) -> Dict[str, str]:
    """{SYMBOL: date} for one calendar date. Cached; failures return {}."""
    if date_str in _NASDAQ_CAL_CACHE:
        return _NASDAQ_CAL_CACHE[date_str]
    result: Dict[str, str] = {}
    try:
        r = requests.get(
            f"https://api.nasdaq.com/api/calendar/earnings?date={date_str}",
            headers=NASDAQ_HEADERS,
            timeout=NASDAQ_TIMEOUT_S,
        )
        if r.ok:
            rows = (r.json().get("data") or {}).get("rows") or []
            for row in rows:
                sym = str(row.get("symbol") or "").upper()
                if sym:
                    result[sym] = date_str
    except Exception as e:
        logger.debug(f"nasdaq calendar {date_str}: {type(e).__name__}")
        _record_nasdaq_failure()
    _NASDAQ_CAL_CACHE[date_str] = result
    return result


def _yahoo_calendar(ticker_symbol: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (next_earnings_date, ex_dividend_date) as YYYY-MM-DD strings."""
    try:
        cal = yf.Ticker(ticker_symbol).calendar
        if not cal:
            return None, None

        earnings = None
        exdiv = None
        if isinstance(cal, dict):
            ed = cal.get("Earnings Date")
            xd = cal.get("Ex-Dividend Date")
        else:
            try:
                ed = cal.loc["Earnings Date"].iloc[0]
            except Exception:
                ed = None
            try:
                xd = cal.loc["Ex-Dividend Date"].iloc[0]
            except Exception:
                xd = None

        if isinstance(ed, (list, tuple)):
            ed = ed[0] if ed else None
        if ed is not None:
            if hasattr(ed, "strftime"):
                earnings = ed.strftime("%Y-%m-%d")
            else:
                earnings = str(ed)[:10]

        if xd is not None:
            if hasattr(xd, "strftime"):
                exdiv = xd.strftime("%Y-%m-%d")
            else:
                exdiv = str(xd)[:10]
        return earnings, exdiv
    except Exception:
        return None, None


def fetch_earnings_info(ticker_symbol: str, cached_exdiv: Optional[str] = None) -> Dict:
    """Dual-source earnings date with an explicit provenance label."""
    if ticker_symbol in _EARNINGS_CACHE:
        return _EARNINGS_CACHE[ticker_symbol]

    yahoo_date, yahoo_exdiv = _yahoo_calendar(ticker_symbol)
    exdiv = yahoo_exdiv or cached_exdiv

    source = "unverified"
    earnings_date = None

    if yahoo_date:
        earnings_date = yahoo_date
        source = "yahoo"
        # cross-check the same date against Nasdaq's public calendar
        nasdaq = _nasdaq_calendar(yahoo_date)
        if ticker_symbol.upper() in nasdaq:
            source = "yahoo+nasdaq"
    else:
        # Only fall back to Nasdaq when Yahoo has nothing, and only for a
        # handful of upcoming sessions. Yahoo's calendar already covers the
        # overwhelming majority of names; this is a cross-check, not a crawler.
        today = datetime.now().date()
        if not _nasdaq_unavailable():
            for offset in range(1, NASDAQ_MAX_FALLBACK_DATES + 1):
                d = (today + timedelta(days=offset)).isoformat()
                nasdaq = _nasdaq_calendar(d)
                if ticker_symbol.upper() in nasdaq:
                    earnings_date = d
                    source = "nasdaq"
                    break

    # ---- most recent PAST earnings date -------------------------------
    # Needed for the post-earnings re-entry window. get_earnings_dates returns
    # history, which `calendar` does not.
    last_earnings = None
    try:
        hist = yf.Ticker(ticker_symbol).get_earnings_dates(limit=12)
        if hist is not None and not hist.empty:
            today = datetime.now().date()
            past = sorted(
                d.date() for d in hist.index
                if hasattr(d, "date") and d.date() < today
            )
            if past:
                last_earnings = past[-1].isoformat()
    except Exception as e:
        logger.debug(f"past earnings {ticker_symbol}: {type(e).__name__}")

    info = {
        "next_earnings_date": earnings_date,
        "earnings_source": source,
        "ex_dividend_date": exdiv,
        "last_earnings_date": last_earnings,
    }
    _EARNINGS_CACHE[ticker_symbol] = info
    return info


# ---------------------------------------------------------------------------
# Part 4: slippage haircut helpers
# ---------------------------------------------------------------------------

def fill_sell(row: Dict) -> float:
    """Realistic fill when writing (selling) a leg: 30% from mid toward the bid."""
    mid = (row["bid"] + row["ask"]) / 2.0
    return round(mid - CFG["slippage_pct_from_mid"] * (mid - row["bid"]), 4)


def fill_buy(row: Dict) -> float:
    """Realistic fill when buying a leg: 30% from mid toward the ask."""
    mid = (row["bid"] + row["ask"]) / 2.0
    return round(mid + CFG["slippage_pct_from_mid"] * (row["ask"] - mid), 4)


def mid_price(row: Dict) -> float:
    return round((row["bid"] + row["ask"]) / 2.0, 4)


def _spread_pct(row: Dict) -> float:
    mid = (row["bid"] + row["ask"]) / 2.0
    if mid <= 0:
        return 999.0
    return (row["ask"] - row["bid"]) / mid * 100.0


# ---------------------------------------------------------------------------
# Options strategy construction
# ---------------------------------------------------------------------------

def pick_strikes(rows: List[Dict], underlying: float, side: str, width: float):
    if not rows:
        return None
    atm_row = min(rows, key=lambda r: abs(r["strike"] - underlying))
    if side == "call":
        long_row = atm_row
        candidates = [r for r in rows if r["strike"] >= long_row["strike"] + width * 0.6]
        short_row = min(candidates, key=lambda r: r["strike"]) if candidates else None
    else:
        long_row = atm_row
        candidates = [r for r in rows if r["strike"] <= long_row["strike"] - width * 0.6]
        short_row = max(candidates, key=lambda r: r["strike"]) if candidates else None
    if short_row is None:
        return None
    return long_row, short_row


def pick_credit_short(rows: List[Dict], underlying: float, side: str,
                      pct_min: float = 0.02, pct_max: float = 0.05):
    """
    Pick a short strike that is genuinely OTM.

    side="put"  -> short put must sit BELOW the underlying (2%-5% OTM).
    side="call" -> short call must sit ABOVE the underlying (2%-5% OTM).

    Returns None when no listed strike falls in the OTM band. A short strike
    at or through the money is not a credit spread worth publishing.
    """
    if not rows:
        return None

    if side == "put":
        lower = underlying * (1.0 - pct_max)
        upper = underlying * (1.0 - pct_min)
        band = [r for r in rows if lower <= r["strike"] <= upper and r["strike"] < underlying]
        if band:
            return max(band, key=lambda r: r["strike"])   # nearest to the top of the band
        below = [r for r in rows if r["strike"] < underlying]
        return max(below, key=lambda r: r["strike"]) if below else None

    upper = underlying * (1.0 + pct_max)
    lower = underlying * (1.0 + pct_min)
    band = [r for r in rows if lower <= r["strike"] <= upper and r["strike"] > underlying]
    if band:
        return min(band, key=lambda r: r["strike"])
    above = [r for r in rows if r["strike"] > underlying]
    return min(above, key=lambda r: r["strike"]) if above else None


def pick_credit_long(rows: List[Dict], short_row: Dict, side: str, width: float):
    """Wing strike further OTM than the short, at least `width` away."""
    if side == "put":
        cands = [r for r in rows if r["strike"] <= short_row["strike"] - width]
        return max(cands, key=lambda r: r["strike"]) if cands else None
    cands = [r for r in rows if r["strike"] >= short_row["strike"] + width]
    return min(cands, key=lambda r: r["strike"]) if cands else None


def pick_iron_condor(calls: List[Dict], puts: List[Dict], underlying: float,
                     atr: float, width: float):
    """
    Symmetric-ish condor with strictly ordered strikes and equal wings.

      long_put < short_put < underlying < short_call < long_call
      both shorts >= max(atr, 3% of price) away
      (short_put - long_put) == (long_call - short_call)

    Returns (sp, lp, sc, lc) rows or None.
    """
    if not calls or not puts:
        return None

    min_dist = max(atr, underlying * 0.03)

    put_band = [r for r in puts if r["strike"] <= underlying - min_dist]
    call_band = [r for r in calls if r["strike"] >= underlying + min_dist]
    if not put_band or not call_band:
        return None

    short_put = max(put_band, key=lambda r: r["strike"])
    short_call = min(call_band, key=lambda r: r["strike"])

    # Equal wings: use the tighter of the two natural widths so both exist.
    put_wing = short_put["strike"] - min(r["strike"] for r in puts)
    call_wing = max(r["strike"] for r in calls) - short_call["strike"]
    wing = min(put_wing, call_wing, width)
    if wing <= 0:
        return None

    long_put_cands = [r for r in puts if abs((short_put["strike"] - r["strike"]) - wing) < 1e-9]
    long_call_cands = [r for r in calls if abs((r["strike"] - short_call["strike"]) - wing) < 1e-9]
    if not long_put_cands or not long_call_cands:
        return None

    long_put = long_put_cands[0]
    long_call = long_call_cands[0]

    # Final ordering assertion — never publish a malformed condor.
    if not (long_put["strike"] < short_put["strike"] < underlying
            < short_call["strike"] < long_call["strike"]):
        return None
    if abs((short_put["strike"] - long_put["strike"])
           - (long_call["strike"] - short_call["strike"])) > 1e-9:
        return None

    return short_put, long_put, short_call, long_call


def _leg_detail(row: Dict, side: str) -> Dict:
    """side is 'sell' or 'buy'."""
    fill = fill_sell(row) if side == "sell" else fill_buy(row)
    bid, ask = float(row["bid"]), float(row["ask"])
    mid = (bid + ask) / 2.0
    spread_pct = ((ask - bid) / mid * 100.0) if mid > 0 else None

    vol = row.get("volume")
    oi = row.get("open_interest", row.get("openInterest"))

    return {
        "strike": row["strike"],
        "contract_symbol": row.get("contract_symbol", ""),
        "bid": bid,
        "ask": ask,
        "mid": mid_price(row),
        "fill": fill,
        "side": side,
        "volume": int(vol) if vol is not None and not pd.isna(vol) else None,
        "open_interest": int(oi) if oi is not None and not pd.isna(oi) else None,
        "spread_pct": round(spread_pct, 1) if spread_pct is not None else None,
    }


def _is_weekday(d) -> bool:
    return d.weekday() < 5


def _as_date(value):
    """Coerce a date/datetime/ISO string to a date, or None."""
    if value is None:
        return None
    if hasattr(value, "date") and not isinstance(value, datetime):
        try:
            return value.date()
        except Exception:
            pass
    if isinstance(value, datetime):
        return value.date()
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def trading_days_until(target_date, from_date=None) -> Optional[int]:
    """
    Whole weekdays from `from_date` to `target_date` (0 if target <= start).

    Weekdays only — US market holidays are NOT modelled. That can overstate the
    count by one around a holiday, so the earnings rules keep a calendar-day
    backstop rather than relying on this alone.
    """
    target = _as_date(target_date)
    start = _as_date(from_date) or datetime.now().date()
    if target is None:
        return None
    if target <= start:
        return 0
    days = 0
    cur = start
    while cur < target:
        cur = cur + timedelta(days=1)
        if _is_weekday(cur):
            days += 1
    return days


def subtract_trading_days(target_date, n: int):
    """Go back `n` weekdays from target_date."""
    cur = _as_date(target_date)
    if cur is None:
        return None
    moved = 0
    while moved < n:
        cur = cur - timedelta(days=1)
        if _is_weekday(cur):
            moved += 1
    return cur


def compute_pop_pct(strategy: str, spot: float, dte: int, iv_pct: float,
                    breakeven, short_call_strike: Optional[float] = None,
                    leg_iv_pct: Optional[float] = None) -> Optional[float]:
    """
    Black-Scholes probability of profit, rounded to 1 decimal.

    Derived from the HAIRCUT breakeven (not mid), so the number reflects the
    price you would actually need to beat after crossing the spread.

    The value is an estimate from Yahoo's implied-volatility model, not a
    measured frequency. The UI labels it "Est. PoP (BS)" for that reason.
    """
    if dte is None or dte <= 0 or iv_pct is None or iv_pct <= 0:
        return None
    t = dte / 365.0
    iv = iv_pct / 100.0

    bullish = {"Bull Put Credit Spread", "Bull Call Debit Spread", "Long Call"}
    bearish = {"Bear Call Credit Spread", "Bear Put Debit Spread", "Long Put"}

    if strategy in bullish:
        if not isinstance(breakeven, (int, float)):
            return None
        p = bs_prob_above(spot, float(breakeven), t, iv)
        return None if p is None else round(p * 100.0, 1)

    if strategy in bearish:
        if not isinstance(breakeven, (int, float)):
            return None
        p = bs_prob_above(spot, float(breakeven), t, iv)
        return None if p is None else round((1.0 - p) * 100.0, 1)

    if strategy == "Iron Condor":
        # breakeven is stored as "lower / upper"
        if not isinstance(breakeven, str) or "/" not in breakeven:
            return None
        try:
            lower_s, upper_s = breakeven.split("/")
            lower_be, upper_be = float(lower_s.strip()), float(upper_s.strip())
        except ValueError:
            return None
        p_low = bs_prob_above(spot, lower_be, t, iv)
        p_high = bs_prob_above(spot, upper_be, t, iv)
        if p_low is None or p_high is None:
            return None
        return round((p_low - p_high) * 100.0, 1)

    if strategy == "Covered Call":
        # Probability the call expires OTM: keep the shares AND the premium.
        if short_call_strike is None:
            return None
        use_iv = (leg_iv_pct if leg_iv_pct else iv_pct) / 100.0
        p = bs_prob_above(spot, float(short_call_strike), t, use_iv)
        return None if p is None else round((1.0 - p) * 100.0, 1)

    return None


def target_price_fields(strategy: str, is_credit: bool, entry: float,
                        max_profit: Optional[float], max_loss: float) -> Tuple[Optional[float], Optional[float]]:
    """
    Exact per-share PER-OPTION price at which to close for target / stop.

    Credit trades: you paid out nothing to open; you buy back to close.
        target = entry - 50% of the credit   (keep half the premium)
        stop   = entry * 1.75                (lose 1.75x the credit)
    Debit trades: you paid `entry`; you sell to close.
        target = entry * 1.50                (+50% of the debit)
        stop   = entry * 0.60                (-40% of the debit)

    Returned as the per-contract price you would trade at, so the UI can show
    an exact number rather than a percentage.
    """
    if entry is None or entry <= 0:
        return None, None

    if is_credit:
        target = round(entry * 0.50, 4)   # buy back for half the credit
        stop = round(entry * 1.75, 4)     # buy back at 1.75x the credit
    else:
        target = round(entry * 1.50, 4)
        stop = round(entry * 0.60, 4)
    return target, stop


def covered_call_metrics(spot: float, premium_fill: float, short_strike: float,
                         dte: int) -> Dict:
    """
    Covered-call economics per 100-share lot.

    upside_buffer_pct: how far the stock can rise before you stop participating.
    return_if_called_pct: total return (premium + strike appreciation) if called.
    annualized_yield_pct: premium yield scaled to a year, NOT counting upside.
    """
    lot_cost = round(spot * 100.0, 2)
    premium_dollars = round(premium_fill * 100.0, 2)

    buffer_pct = ((short_strike - spot) / spot * 100.0) if spot > 0 else None
    premium_yield = (premium_fill / spot * 100.0) if spot > 0 else None

    if_called_gain = (short_strike - spot + premium_fill)
    return_if_called_pct = (if_called_gain / spot * 100.0) if spot > 0 else None

    annualized = None
    if premium_yield is not None and dte and dte > 0:
        annualized = premium_yield * (365.0 / dte)

    return {
        "lot_cost": lot_cost,
        "premium_dollars": premium_dollars,
        "annualized_yield_pct": round(annualized, 1) if annualized is not None else None,
        "upside_buffer_pct": round(buffer_pct, 2) if buffer_pct is not None else None,
        "return_if_called_pct": round(return_if_called_pct, 2) if return_if_called_pct is not None else None,
    }


def build_liquidity_summary(details: Dict[str, Dict], chain_volume) -> Dict:
    """
    Summarise the WEAKEST leg, because a spread is only as fillable as its
    worst leg. One dead leg makes the whole structure untradeable at a fair
    price, so we report minima rather than averages.
    """
    vols, ois, spreads = [], [], []
    oi_missing = False
    for d in details.values():
        if d.get("volume") is not None:
            vols.append(d["volume"])
        if d.get("open_interest") is not None:
            ois.append(d["open_interest"])
        else:
            oi_missing = True
        if d.get("spread_pct") is not None:
            spreads.append(d["spread_pct"])

    min_vol = min(vols) if vols else None
    # Conservative on purpose: a leg with unknown OI might be the real
    # bottleneck, so report unknown rather than the best of what we can see.
    min_oi = None if (oi_missing or not ois) else min(ois)
    max_spread = max(spreads) if spreads else None

    if min_vol is not None and max_spread is not None:
        if min_vol >= 250 and max_spread <= 5.0:
            grade = "HIGH"
        elif min_vol >= 100 and max_spread <= 8.0:
            grade = "MODERATE"
        else:
            grade = "THIN"
    else:
        grade = "THIN"

    return {
        "min_leg_volume": min_vol,
        "min_leg_oi": min_oi,
        "max_leg_spread_pct": max_spread,
        "chain_volume": int(chain_volume) if chain_volume is not None else None,
        "grade": grade,
    }


def build_setup(sig: Dict, opt: Dict, hv30: float, regime: Dict,
                earnings_info: Dict, sector: str,
                horizon: str = "medium",
                force_strategy: Optional[str] = None) -> Optional[Dict]:
    trend = sig["trend"]
    price = sig["price"]
    score = sig["score"]
    atm_iv = opt["atm_iv"]
    calls, puts = opt["calls"], opt["puts"]
    iv_hv = (atm_iv / hv30) if hv30 else 1.0
    high_iv = iv_hv >= 1.10
    low_iv = iv_hv <= 0.95
    atr = sig["atr"] or price * 0.02
    width = max(round(atr * 1.5), round(price * 0.01)) or 5.0

    strategy = None

    if force_strategy:
        strategy = force_strategy
    elif horizon == "long":
        # LEAPS. Only high-conviction bullish names get a long-dated position:
        # a 6-12 month bet on a mediocre signal is just a slow way to be wrong.
        # When IV is rich, a debit spread beats a naked long call because it
        # sells back some of that expensive long-dated premium.
        if score >= 1.75:
            strategy = "Bull Call Debit Spread" if high_iv else "Long Call"
    elif trend in ("Strong Uptrend", "Uptrend (developing)"):
        strategy = "Bull Put Credit Spread" if high_iv else "Bull Call Debit Spread"
    elif trend == "Pullback in Uptrend":
        strategy = "Bull Put Credit Spread" if high_iv else "Long Call"
    elif trend in ("Breakdown", "Downtrend"):
        strategy = "Bear Call Credit Spread" if high_iv else "Bear Put Debit Spread"
    elif trend == "Range / Mean-Reverting":
        strategy = "Iron Condor" if high_iv else "Bull Call Debit Spread"
    elif trend == "Volatility Squeeze":
        # A squeeze only pays off when premium is cheap AND the score is
        # directional enough to bet on. Otherwise skip entirely.
        if iv_hv <= 0.95 and abs(score) >= 0.75:
            strategy = "Long Call" if score > 0 else "Long Put"
    if not strategy:
        return None

    # ---- long-term quality gate ----------------------------------------
    # LEAPS and Covered Calls are positions you may hold for months, so a weak
    # business is not a candidate however good the chart looks. The gate only
    # applies when long_term.json supplied a score; without it nothing changes.
    fund = sig.get("fundamentals") or {}
    fscore = fund.get("fundamental_score")
    if fscore is not None and (horizon == "long" or strategy == "Covered Call"):
        if float(fscore) < 55.0:
            return {"__suppressed__": "quality", "ticker": sig["ticker"],
                    "strategy": strategy}

    # ---- Part 2: regime gate -------------------------------------------
    label = regime.get("label", "RISK_ON")
    suppressed_regime = False
    if label == "RISK_OFF":
        if strategy in ("Bull Put Credit Spread", "Long Call") and score < 3.5:
            suppressed_regime = True
    elif label == "CAUTION":
        if strategy == "Bull Put Credit Spread" and score < 2.25:
            suppressed_regime = True
    if suppressed_regime:
        return {"__suppressed__": "regime", "ticker": sig["ticker"], "strategy": strategy}

    # ---- build legs with haircut fills ---------------------------------
    legs: Dict[str, float] = {}
    contracts: Dict[str, str] = {}
    details: Dict[str, Dict] = {}
    credit = debit = None
    max_profit = max_loss = None
    breakeven = None
    is_credit = strategy in (
        "Bull Put Credit Spread", "Bear Call Credit Spread",
        "Iron Condor", "Covered Call",
    )

    if strategy == "Bull Call Debit Spread":
        pick = pick_strikes(calls, price, "call", width)
        if not pick:
            return None
        lo, hi = pick
        d_long = _leg_detail(lo, "buy")
        d_short = _leg_detail(hi, "sell")
        debit = round(d_long["fill"] - d_short["fill"], 4)
        if debit <= 0:
            return None
        legs = {"long_call": lo["strike"], "short_call": hi["strike"]}
        contracts = {"long_call": lo.get("contract_symbol", ""),
                     "short_call": hi.get("contract_symbol", "")}
        details = {"long_call": d_long, "short_call": d_short}
        max_loss = debit * 100
        max_profit = ((hi["strike"] - lo["strike"]) - debit) * 100
        breakeven = lo["strike"] + debit

    elif strategy == "Bull Put Credit Spread":
        short_row = pick_credit_short(puts, price, "put")
        if not short_row:
            return None
        long_row = pick_credit_long(puts, short_row, "put", width)
        if not long_row:
            return None
        # Enforce long_put < short_put < underlying_price
        if not (long_row["strike"] < short_row["strike"] < price):
            return None
        d_short = _leg_detail(short_row, "sell")
        d_long = _leg_detail(long_row, "buy")
        credit = round(d_short["fill"] - d_long["fill"], 4)
        if credit <= 0:
            return None
        legs = {"short_put": short_row["strike"], "long_put": long_row["strike"]}
        contracts = {"short_put": short_row.get("contract_symbol", ""),
                     "long_put": long_row.get("contract_symbol", "")}
        details = {"short_put": d_short, "long_put": d_long}
        max_profit = credit * 100
        max_loss = ((short_row["strike"] - long_row["strike"]) - credit) * 100
        breakeven = short_row["strike"] - credit

    elif strategy == "Bear Put Debit Spread":
        pick = pick_strikes(puts, price, "put", width)
        if not pick:
            return None
        lo, hi = pick
        d_long = _leg_detail(lo, "buy")
        d_short = _leg_detail(hi, "sell")
        debit = round(d_long["fill"] - d_short["fill"], 4)
        if debit <= 0:
            return None
        legs = {"long_put": lo["strike"], "short_put": hi["strike"]}
        contracts = {"long_put": lo.get("contract_symbol", ""),
                     "short_put": hi.get("contract_symbol", "")}
        details = {"long_put": d_long, "short_put": d_short}
        max_loss = debit * 100
        max_profit = ((lo["strike"] - hi["strike"]) - debit) * 100
        breakeven = lo["strike"] - debit

    elif strategy == "Bear Call Credit Spread":
        short_row = pick_credit_short(calls, price, "call")
        if not short_row:
            return None
        long_row = pick_credit_long(calls, short_row, "call", width)
        if not long_row:
            return None
        # Enforce underlying_price < short_call < long_call
        if not (price < short_row["strike"] < long_row["strike"]):
            return None
        d_short = _leg_detail(short_row, "sell")
        d_long = _leg_detail(long_row, "buy")
        credit = round(d_short["fill"] - d_long["fill"], 4)
        if credit <= 0:
            return None
        legs = {"short_call": short_row["strike"], "long_call": long_row["strike"]}
        contracts = {"short_call": short_row.get("contract_symbol", ""),
                     "long_call": long_row.get("contract_symbol", "")}
        details = {"short_call": d_short, "long_call": d_long}
        max_profit = credit * 100
        max_loss = ((long_row["strike"] - short_row["strike"]) - credit) * 100
        breakeven = short_row["strike"] + credit

    elif strategy == "Long Call":
        t_years = (opt["dte"] / 365.0) if opt.get("dte") else 0.0
        row = None
        if horizon == "long":
            # LEAPS: deep ITM, targeting 0.75-0.85 delta. If no listed strike
            # lands in the band, refuse rather than substitute a wrong delta.
            row = pick_by_delta(
                calls, price, t_years, atm_iv, True,
                CFG["leaps_delta_lo"], CFG["leaps_delta_hi"])
        if row is None and horizon != "long":
            row = min(calls, key=lambda r: abs(r["strike"] - price)) if calls else None
        if not row:
            return None
        d_long = _leg_detail(row, "buy")
        debit = d_long["fill"]
        if debit <= 0:
            return None
        legs = {"long_call": row["strike"]}
        contracts = {"long_call": row.get("contract_symbol", "")}
        details = {"long_call": d_long}
        # Long options have no defined max profit; report None rather than a lie.
        max_profit = None
        max_loss = debit * 100
        breakeven = row["strike"] + debit

    elif strategy == "Long Put":
        row = min(puts, key=lambda r: abs(r["strike"] - price)) if puts else None
        if not row:
            return None
        d_long = _leg_detail(row, "buy")
        debit = d_long["fill"]
        if debit <= 0:
            return None
        legs = {"long_put": row["strike"]}
        contracts = {"long_put": row.get("contract_symbol", "")}
        details = {"long_put": d_long}
        max_loss = debit * 100
        breakeven = row["strike"] - debit

    elif strategy == "Covered Call":
        # One short OTM call against 100 owned shares. Credit strategy.
        t_years = (opt["dte"] / 365.0) if opt.get("dte") else 0.0
        lo = CFG["cc_short_delta_lo"] if horizon == "short" else CFG["cc_medium_delta_lo"]
        hi = CFG["cc_short_delta_hi"] if horizon == "short" else CFG["cc_medium_delta_hi"]
        row = pick_by_delta(calls, price, t_years, atm_iv, True, lo, hi)
        if row is None:
            return None
        # Must be genuinely OTM, otherwise this is not a covered call.
        if float(row["strike"]) <= price:
            return None
        d_short = _leg_detail(row, "sell")
        credit = d_short["fill"]
        if credit <= 0:
            return None
        legs = {"short_call": row["strike"]}
        contracts = {"short_call": row.get("contract_symbol", "")}
        details = {"short_call": d_short}
        max_profit = credit * 100
        # Downside is the full share value less the premium collected.
        max_loss = (price - credit) * 100
        breakeven = price - credit

    else:  # Iron Condor
        ic = pick_iron_condor(calls, puts, price, atr, width)
        if not ic:
            return None
        ps, pl, cs, cl = ic
        d_sc = _leg_detail(cs, "sell")
        d_lc = _leg_detail(cl, "buy")
        d_sp = _leg_detail(ps, "sell")
        d_lp = _leg_detail(pl, "buy")
        credit = round((d_sc["fill"] - d_lc["fill"]) + (d_sp["fill"] - d_lp["fill"]), 4)
        if credit <= 0:
            return None
        legs = {
            "short_call": cs["strike"], "long_call": cl["strike"],
            "short_put": ps["strike"], "long_put": pl["strike"],
        }
        contracts = {
            "short_call": cs.get("contract_symbol", ""),
            "long_call": cl.get("contract_symbol", ""),
            "short_put": ps.get("contract_symbol", ""),
            "long_put": pl.get("contract_symbol", ""),
        }
        details = {"short_call": d_sc, "long_call": d_lc,
                   "short_put": d_sp, "long_put": d_lp}
        call_width = cl["strike"] - cs["strike"]
        put_width = ps["strike"] - pl["strike"]
        if abs(call_width - put_width) > 1e-9:
            return None
        max_profit = credit * 100
        max_loss = (max(call_width, put_width) - credit) * 100
        breakeven = f"{ps['strike'] - credit:.2f} / {cs['strike'] + credit:.2f}"

    # ---- Part 4: sanity + return-on-risk floor -------------------------
    if max_loss is None or max_loss <= 0:
        return None
    if is_credit and (credit is None or credit <= 0):
        return None

    ror = None
    if max_profit is not None and max_loss > 0:
        ror = round(max_profit / max_loss, 4)

    # Covered Calls are exempt: their max_loss is the whole share position, so
    # a premium-selling RoR floor would reject every one of them. The relevant
    # economics (annualized yield, upside buffer, return if called) are reported
    # separately instead of being judged by a spread-shaped rule.
    if is_credit and strategy != "Covered Call":
        if ror is None or ror < CFG["min_credit_ror"]:
            return {"__suppressed__": "ror", "ticker": sig["ticker"], "strategy": strategy}

    # ---- Part 3: earnings workflow (pre-earnings close / re-entry) ------
    today = datetime.now().date()
    try:
        exp_date = datetime.strptime(opt["expiration"], "%Y-%m-%d").date()
    except ValueError:
        exp_date = today

    earnings_warning = False
    pre_earnings_exit_date = None
    earnings_note = None
    post_earnings_reentry = False
    reentry_note = None

    next_earnings = earnings_info.get("next_earnings_date")
    ed = _as_date(next_earnings)

    if horizon in ("short", "medium") and ed is not None:
        days_to_earnings = (ed - today).days

        # 1) Hard blackout: earnings inside 7 calendar days means the event risk
        #    dominates the premium, so no new short/medium position.
        if 0 <= days_to_earnings <= int(CFG["earnings_blackout_days"]):
            return {"__suppressed__": "earnings", "ticker": sig["ticker"],
                    "strategy": strategy}

        # 2) Earnings before expiry (and outside the blackout): schedule an exit
        #    two trading days before the report, so the position is never held
        #    through the gap.
        if today < ed <= exp_date:
            if CFG.get("block_earnings_inside_dte"):
                return {"__suppressed__": "earnings", "ticker": sig["ticker"],
                        "strategy": strategy}
            try:
                exit_day = subtract_trading_days(
                    ed, int(CFG["pre_earnings_exit_trading_days"]))
                pre_earnings_exit_date = exit_day.isoformat()
                earnings_warning = True
            except Exception:
                earnings_warning = True

    elif horizon == "long" and ed is not None:
        # Long-dated positions are held through earnings on purpose: the thesis
        # is 6-12 months, and a single quarter should not force an exit.
        earnings_note = (
            f"Long-term hold — earnings on {ed.isoformat()} (hold through or hedge)"
        )

    # 3) Post-earnings re-entry: the most recent report was 1-5 trading days
    #    ago, so IV has reset and the event risk is behind us.
    last_ed = _as_date(earnings_info.get("last_earnings_date"))
    if last_ed is not None and last_ed < today:
        elapsed = trading_days_until(today, last_ed)
        window = int(CFG["post_earnings_reentry_window_days"])
        if elapsed is not None and 1 <= elapsed <= window:
            post_earnings_reentry = True
            reentry_note = (
                f"Post-earnings window open (reported {last_ed.isoformat()}) — IV reset"
            )

    ex_div_warning = None
    ex_div = earnings_info.get("ex_dividend_date")
    has_short_call = strategy in ("Bear Call Credit Spread", "Iron Condor", "Covered Call")
    if has_short_call and ex_div:
        try:
            xd = datetime.strptime(ex_div, "%Y-%m-%d").date()
            if today <= xd < exp_date:
                ex_div_warning = f"Ex-div {ex_div} before expiry — early assignment risk"
        except ValueError:
            pass

    # ---- transparency metrics ------------------------------------------
    spreads = [_spread_pct({"bid": d["bid"], "ask": d["ask"]}) for d in details.values()]
    avg_spread = round(float(np.mean(spreads)), 2) if spreads else 999.0

    rationale: List[str] = []
    if high_iv:
        rationale.append(
            f"Implied volatility {atm_iv:.1f}% vs recent actual {hv30:.1f}% — "
            f"options are priced richly (ratio {iv_hv:.2f})"
        )
    elif low_iv:
        rationale.append(
            f"Implied volatility {atm_iv:.1f}% vs recent actual {hv30:.1f}% — "
            f"options are cheap (ratio {iv_hv:.2f})"
        )
    else:
        rationale.append(
            f"Implied volatility {atm_iv:.1f}% roughly matches recent actual {hv30:.1f}%"
        )
    rationale.append(f"{trend} on the daily chart; underlying ${price:.2f}")
    rationale.append(
        f"Fills assume a 30% slippage haircut from mid — not optimistic pricing."
    )

    mid_net = None
    if is_credit:
        mid_net = round(sum(
            mid_price({"bid": d["bid"], "ask": d["ask"]}) * (1 if d["side"] == "sell" else -1)
            for d in details.values()
        ), 4)
    else:
        mid_net = round(sum(
            mid_price({"bid": d["bid"], "ask": d["ask"]}) * (1 if d["side"] == "buy" else -1)
            for d in details.values()
        ), 4)

    liquidity = build_liquidity_summary(details, opt.get("chain_volume"))

    # ---- Part 1: probability of profit from the HAIRCUT breakeven --------
    short_call_strike = legs.get("short_call")
    short_call_iv = None
    if short_call_strike is not None:
        # Use the short call leg's own IV when we have it.
        sc = details.get("short_call") or {}
        if sc:
            for r in opt.get("calls", []):
                if r.get("contract_symbol") == sc.get("contract_symbol") and r.get("iv"):
                    short_call_iv = r["iv"]
                    break

    pop_pct = compute_pop_pct(
        strategy=strategy,
        spot=price,
        dte=opt.get("dte"),
        iv_pct=atm_iv,
        breakeven=breakeven,
        short_call_strike=short_call_strike,
        leg_iv_pct=short_call_iv,
    )

    # ---- Part 2: exact exit fills --------------------------------------
    entry_price = credit if is_credit else debit
    target_px, stop_px = target_price_fields(
        strategy, is_credit, entry_price, max_profit, max_loss)

    # ---- Part 2: Covered Call economics --------------------------------
    cc_metrics = None
    if strategy == "Covered Call" and short_call_strike is not None:
        cc_metrics = covered_call_metrics(
            price, float(credit or 0.0), float(short_call_strike), opt.get("dte"))

    # ---- Part 3: horizon-aware time exit -------------------------------
    if pre_earnings_exit_date:
        time_exit = (
            f"CLOSE BEFORE EARNINGS by {pre_earnings_exit_date} "
            f"(or 3 DTE, exp {opt['expiration']})"
        )
    elif horizon == "long":
        time_exit = f"Hold to expiry {opt['expiration']} or roll"
    else:
        time_exit = f"Close/roll at 3 DTE (exp {opt['expiration']})"

    return {
        "ticker": sig["ticker"],
        "name": sig.get("name", sig["ticker"]),
        "sector": sector,
        "liquidity": liquidity,
        "strategy": strategy,
        "horizon": horizon,
        "horizon_label": HORIZON_LABEL.get(horizon, horizon),
        "trend": trend,
        "is_credit": is_credit,
        "signal_date": today.isoformat(),
        "underlying_price": price,
        "expiration": opt["expiration"],
        "dte": opt["dte"],
        "atm_iv": round(atm_iv, 1),
        "hv30": round(hv30, 1),
        "iv_hv_ratio": round(iv_hv, 2),
        "legs": legs,
        "contracts": contracts,
        "leg_details": details,
        "entry_fill": credit if is_credit else debit,
        "entry_price": round(float(entry_price), 4) if entry_price else None,
        "net_credit": credit,
        "net_debit": debit,
        "mid_price": mid_net,
        "pop_pct": pop_pct,
        "profit_target_price": target_px,
        "stop_loss_price": stop_px,
        "max_profit": round(max_profit, 2) if max_profit is not None else None,
        "max_loss": round(max_loss, 2),
        "est_max_profit": round(max_profit, 2) if max_profit is not None else None,
        "est_max_loss": round(max_loss, 2),
        "breakeven": round(breakeven, 2) if isinstance(breakeven, (int, float)) else breakeven,
        "ror": ror,
        "avg_spread_pct": avg_spread,
        "score": score,
        "fundamental_score": fscore,
        "long_term_verdict": fund.get("verdict_key"),
        "long_term_verdict_text": fund.get("verdict"),
        "roic_pct": fund.get("roic_pct"),
        "fcf_yield_pct": fund.get("fcf_yield_pct"),
        "earnings_date": next_earnings,
        "earnings_source": earnings_info.get("earnings_source", "unverified"),
        "earnings_warning": earnings_warning,
        "pre_earnings_exit_date": pre_earnings_exit_date,
        "earnings_note": earnings_note,
        "post_earnings_reentry": post_earnings_reentry,
        "reentry_note": reentry_note,
        "ex_div_warning": ex_div_warning,
        "regime_at_entry": label,
        "profit_target": "50% of max profit" if is_credit else "+50% of debit",
        "stop_loss": "1.75x credit" if is_credit else "-40% of debit",
        "time_exit": time_exit,
        "covered_call": cc_metrics,
        "rationale": rationale,
    }


# ---------------------------------------------------------------------------
# Equity signal
# ---------------------------------------------------------------------------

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
    why = [f["reason"] for f in factors if f["points"] != 0 or f["name"] == "Trend"]

    # Price projection. Only directional ratings get one: WATCH and NEUTRAL
    # make no directional claim, so a target would be invented.
    direction = None
    if signal in ("STRONG BUY", "ACCUMULATE"):
        direction = "up"
        entry_low = round(price - atr * 0.5, 2)
        entry_high = round(price + atr * 0.2, 2)
        stop_loss = round(price - atr * 2.0, 2)
        target = round(price + atr * 3.0, 2)
    elif signal in ("TRIM / SELL", "AVOID"):
        direction = "down"
        entry_low = round(price - atr * 0.2, 2)
        entry_high = round(price + atr * 0.5, 2)
        stop_loss = round(price + atr * 2.0, 2)
        target = round(price - atr * 3.0, 2)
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
        "direction": direction,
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
        "sparkline_dates": [
            d.strftime("%Y-%m-%d") for d in close.tail(60).index
        ],
    }


# ---------------------------------------------------------------------------
# News
# ---------------------------------------------------------------------------

def fetch_news(ticker_symbol: str, limit: int = 4) -> List[Dict]:
    headers = {"User-Agent": HTTP_UA}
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
# Main
# ---------------------------------------------------------------------------

def summarize_breadth(signals: List[Dict]) -> Dict:
    if not signals:
        return {}
    counts: Dict[str, int] = {}
    for s in signals:
        counts[s["signal"]] = counts.get(s["signal"], 0) + 1
    above_50 = sum(1 for s in signals if s["price"] > s["sma_50"])
    return {
        "counts": counts,
        "pct_above_sma50": round(above_50 / len(signals) * 100, 1),
        "avg_score": round(float(np.mean([s["score"] for s in signals])), 2),
    }


def apply_sector_cap(setups: List[Dict]) -> Tuple[List[Dict], int]:
    """
    Dedupe per (ticker, horizon), then keep at most N distinct underlyings per
    sector.

    Why dedupe first: multi-horizon lets one ticker emit several setups (e.g. a
    medium spread plus a medium covered call). Counting each as a separate
    sector exposure would let a single liquid name consume the whole sector
    budget and crowd every other name out of the published list.

    Why a distinct-ticker cap: the cap exists for diversification. Holding a
    spread and a covered call on the same stock is one stock position, not two.

    Tie-breakers past |score| are about fillability: tighter worst-leg spread
    first, then deeper weakest-leg volume.
    """
    def rank_key(s: Dict):
        liq = s.get("liquidity") or {}
        spread = liq.get("max_leg_spread_pct")
        vol = liq.get("min_leg_volume")
        return (
            -abs(s.get("score", 0)),
            spread if spread is not None else 999.0,   # tighter spread wins
            -(vol if vol is not None else -1),          # higher volume wins
        )

    # --- 1. best setup per (ticker, horizon) ---
    def dedupe_key(s_: Dict) -> Tuple:
        """
        Covered calls are a separate instrument from spreads, so they must not
        be collapsed into the same slot — otherwise the dedicated Covered Calls
        filter would lose every entry to a co-existing spread.
        """
        return (
            s_.get("ticker"),
            s_.get("horizon") or "medium",
            s_.get("strategy") == "Covered Call",
        )

    best_by_key: Dict[Tuple, Dict] = {}
    dropped_dupes = 0
    for s_ in sorted(setups, key=rank_key):
        key = dedupe_key(s_)
        if key in best_by_key:
            dropped_dupes += 1
            continue
        best_by_key[key] = s_

    deduped = sorted(best_by_key.values(), key=rank_key)

    # --- 2. admit distinct tickers per sector, keep ALL their horizons ---
    cap = CFG["max_setups_per_sector"]
    admitted_tickers: Dict[str, set] = {}
    kept: List[Dict] = []
    dropped = dropped_dupes

    for s_ in deduped:
        sector = s_.get("sector") or "Unknown"
        ticker = s_.get("ticker")
        bucket = admitted_tickers.setdefault(sector, set())

        if ticker in bucket:
            # Ticker already admitted for this sector: every horizon is fine.
            kept.append(s_)
            continue

        if len(bucket) >= cap:
            dropped += 1
            continue

        bucket.add(ticker)
        kept.append(s_)

    if dropped_dupes:
        logger.info(f"sector cap: dropped {dropped_dupes} duplicate ticker+horizon setups")

    return kept, dropped


def main() -> None:
    logger.info("Starting market data pipeline")
    universe = load_config()
    logger.info(f"Universe: {len(universe)} tickers")

    bars = batch_download(universe)
    if not bars:
        logger.error("no bars downloaded; aborting without writing stale data")
        return

    # benchmarks from the same batch
    benchmarks = []
    spy_close = None
    for sym in BENCHMARK_SYMBOLS:
        b = bars.get(sym)
        if b is None:
            continue
        close = b["Close"].dropna()
        if len(close) < 2:
            continue
        if sym == "SPY":
            spy_close = close
        benchmarks.append({
            "symbol": sym,
            "price": round(float(close.iloc[-1]), 2),
            "change_1d": round(float(((close.iloc[-1] / close.iloc[-2]) - 1) * 100), 2),
            "change_1w": round(pct_return(close, 5), 2),
        })

    regime = compute_regime(bars)
    logger.info(f"regime: {regime['label']} (SPY {regime['spy_price']} vs "
                f"SMA50 {regime['spy_sma50']}, VIX {regime['vix']})")

    sectors = refresh_sectors(universe)

    # ---- equity signals from cached bars (no network) -------------------
    signals: List[Dict] = []
    usable = [t for t in universe if t in bars]
    for i, sym in enumerate(usable, 1):
        try:
            sig = build_equity_signal(sym, bars[sym], spy_close, [], None)
            if sig:
                signals.append(sig)
        except Exception as e:
            logger.warning(f"signal {sym}: {e}")
        if i % 25 == 0:
            logger.info(f"scored ...{i}/{len(usable)}")

    signals.sort(key=lambda x: x["score"], reverse=True)

    # ---- join company profiles onto each signal -------------------------
    profiles = sectors.get("profiles", {}) or {}
    sector_map = sectors.get("sectors", {}) or {}
    joined = 0
    for sig in signals:
        prof = profiles.get(sig["ticker"])
        if prof:
            prof = dict(prof)          # never mutate the cache dict
            prof["sector"] = sector_map.get(sig["ticker"]) or prof.get("sector")
            sig["profile"] = prof
            joined += 1
    logger.info(f"signals built: {len(signals)} (profiles joined: {joined})")

    # ---- long-term quality bridge --------------------------------------
    # long_term.json is produced by fetch_longterm.py. When it exists, attach a
    # compact fundamentals summary to every signal so options and LEAPS can be
    # gated on business quality rather than price action alone.
    lt_map: Dict[str, Dict] = {}
    lt_path = os.path.join(DATA_DIR, "long_term.json")
    if os.path.exists(lt_path):
        try:
            lt_doc = read_json(lt_path, {})
            for row in (lt_doc.get("growth_stocks") or []):
                tk = row.get("ticker")
                if tk:
                    lt_map[tk] = row
            logger.info(f"long_term quality map: {len(lt_map)} tickers")
        except Exception as e:
            logger.warning(f"long_term.json unreadable: {e}")
    else:
        logger.info("long_term.json absent; quality gate inactive this run")

    def lt_compact(ticker: str) -> Optional[Dict]:
        row = lt_map.get(ticker)
        if not row:
            return None
        return {
            "fundamental_score": row.get("fundamental_score"),
            "verdict_key": row.get("verdict_key"),
            "verdict": row.get("verdict"),
            "roic_pct": row.get("roic_pct"),
            "fcf_yield_pct": row.get("fcf_yield_pct"),
            "piotroski_score": row.get("piotroski_score"),
            "piotroski_max": row.get("piotroski_max"),
            "margin_of_safety_pct": row.get("margin_of_safety_pct"),
        }

    for sig in signals:
        fund = lt_compact(sig["ticker"])
        if fund:
            sig["fundamentals"] = fund

    # ---- news only for the most interesting names ----------------------
    news_feed: List[Dict] = []
    for sig in signals[:CFG["max_news_tickers"]]:
        news = fetch_news(sig["ticker"], limit=3)
        sig["news"] = news
        for n in news:
            news_feed.append({"ticker": sig["ticker"], **n})
        time.sleep(0.12)

    # ---- options candidates -------------------------------------------
    candidates = [s for s in signals if abs(s["score"]) >= 1.75]
    # Sort by conviction BEFORE slicing. `signals` is sorted descending by raw
    # score, so without this the slice is all bullish and high-conviction
    # bearish setups never reach the options stage.
    candidates.sort(key=lambda s: abs(s["score"]), reverse=True)
    candidates = candidates[:CFG["max_options_candidates"]]
    logger.info(f"options candidates: {len(candidates)}")

    # ---- covered-call quality bridge ----------------------------------
    # Covered Calls earn income from a stock you are happy to own, so the
    # candidate filter is different from the directional one: a WATCH/NEUTRAL
    # quality name (high IV, solid fundamentals, score > -0.75) is a legitimate
    # covered call even though its directional score never reaches 1.75.
    cc_only_candidates: List[Dict] = []
    if lt_map:
        already = {s["ticker"] for s in candidates}
        for s in signals:
            if s["ticker"] in already:
                continue
            fund = s.get("fundamentals") or {}
            fscore = fund.get("fundamental_score")
            if fscore is None or fscore < 60:
                continue
            if s.get("score", 0) <= -0.75:
                continue
            # HV30 from the daily bars already in memory - no extra request
            df = bars.get(s["ticker"])
            hv = calculate_hv30(df["Close"].dropna()) if df is not None else None
            if hv is None or hv < 22.0:
                continue
            cc_only_candidates.append(s)
        cc_only_candidates.sort(key=lambda s: (s.get("fundamentals") or {}).get("fundamental_score") or 0,
                                reverse=True)
        cc_only_candidates = cc_only_candidates[:CFG.get("max_cc_only_candidates", 10)]
    logger.info(
        f"covered-call-only quality candidates: {len(cc_only_candidates)}"
        + (f" ({', '.join(s['ticker'] for s in cc_only_candidates)})" if cc_only_candidates else "")
    )

    setups: List[Dict] = []
    suppressed = {"regime": 0, "earnings": 0, "ror": 0,
                  "no_chain": 0, "liquidity": 0}
    chain_stats: Dict[str, int] = {}

    for i, sig in enumerate(candidates, 1):
        sym = sig["ticker"]
        try:
            earnings_info = fetch_earnings_info(
                sym, sectors.get("ex_div", {}).get(sym)
            )
            hv30 = calculate_hv30(bars[sym]["Close"].dropna())
            sector = sectors["sectors"].get(sym, "Unknown")

            # One chain per horizon: the DTE bands do not overlap.
            for horizon in HORIZONS:
                before = dict(chain_stats)
                opt = fetch_horizon_chain(sym, sig["price"], horizon, stats=chain_stats)
                if not opt:
                    gained_liq = (chain_stats.get("liquidity", 0)
                                  > before.get("liquidity", 0))
                    if gained_liq:
                        suppressed["liquidity"] += 1
                    else:
                        suppressed["no_chain"] += 1
                    continue

                # Cover the horizon's primary strategy.
                setup = build_setup(sig, opt, hv30, regime, earnings_info,
                                    sector, horizon=horizon)
                if setup is None:
                    suppressed["no_chain"] += 1
                elif "__suppressed__" in setup:
                    key = setup["__suppressed__"]
                    suppressed[key] = suppressed.get(key, 0) + 1
                else:
                    setups.append(setup)

                # Covered Calls only exist for short and medium horizons, and
                # only where the stock is a plausible hold (bullish or neutral,
                # never on a breakdown where you would be catching a falling knife).
                if horizon in ("short", "medium") and sig["score"] > -0.75:
                    cc = build_setup(sig, opt, hv30, regime, earnings_info,
                                     sector, horizon=horizon,
                                     force_strategy="Covered Call")
                    if cc is not None and "__suppressed__" not in cc:
                        setups.append(cc)

                time.sleep(0.2)
            time.sleep(0.25)
        except Exception as e:
            logger.warning(f"options {sym}: {e}")
        if i % 10 == 0:
            logger.info(f"options ...{i}/{len(candidates)}")

    # ---- covered-call-only pass: quality WATCH/NEUTRAL names ------------
    # These tickers never cleared the directional bar but are exactly the kind
    # of stock you would be happy to own and write calls against. Only the
    # Covered Call strategy is evaluated - no directional spreads or LEAPS.
    for j, sig in enumerate(cc_only_candidates, 1):
        sym = sig["ticker"]
        try:
            earnings_info = fetch_earnings_info(sym, sectors.get("ex_div", {}).get(sym))
            hv30 = calculate_hv30(bars[sym]["Close"].dropna())
            sector = sectors["sectors"].get(sym, "Unknown")
            for horizon in ("short", "medium"):
                opt = fetch_horizon_chain(sym, sig["price"], horizon, stats=chain_stats)
                if not opt:
                    continue
                cc = build_setup(sig, opt, hv30, regime, earnings_info,
                                 sector, horizon=horizon,
                                 force_strategy="Covered Call")
                if cc is not None and "__suppressed__" not in cc:
                    setups.append(cc)
                time.sleep(0.2)
            time.sleep(0.25)
        except Exception as e:
            logger.warning(f"cc-only {sym}: {e}")
        if j % 5 == 0:
            logger.info(f"cc-only ...{j}/{len(cc_only_candidates)}")

    capped, dropped_sector = apply_sector_cap(setups)
    logger.info(
        f"setups: {len(setups)} built -> {len(capped)} after sector cap "
        f"(dropped {dropped_sector})"
    )

    # ---- equity accuracy: live ledger + causal walk-forward ------------
    equity_block = None
    try:
        ledger_path = os.path.join(DATA_DIR, "prediction_ledger.json")
        pred_ledger = read_json(ledger_path, {"entries": [], "first_run": None})
        pred_ledger = eqacc.update_live_ledger(bars, spy_close, signals, pred_ledger)
        write_json(ledger_path, pred_ledger)

        logger.info("running walk-forward replay")
        walk = eqacc.compute_walk_forward(bars, spy_close, usable)
        equity_block = eqacc.summarize(walk, pred_ledger)

        # Join a compact per-ticker summary onto each signal for the UI.
        by_ticker = equity_block.get("by_ticker", {})
        for sig in signals:
            d = by_ticker.get(sig["ticker"], {}).get("display")
            if d:
                sig["accuracy"] = {
                    "label": d.get("label"),
                    "hit_rate_pct": d.get("hit_rate_pct"),
                    "n": d.get("n"),
                    "source": d.get("source"),
                }
        logger.info(
            f"equity accuracy: {len(equity_block.get('by_ticker', {}))} tickers, "
            f"{len(equity_block.get('overall', {}))} rating buckets"
        )
    except Exception as e:
        logger.exception(f"equity accuracy failed (non-fatal): {e}")

    now = datetime.now(timezone.utc).astimezone().isoformat()

    write_json(os.path.join(DATA_DIR, "daily_signals.json"), {
        "last_updated": now,
        "universe_size": len(universe),
        "coverage": len(signals),
        "signals": signals,
        "profiles": sectors.get("profiles", {}) or {},
    })
    write_json(os.path.join(DATA_DIR, "options_setups.json"), {
        "last_updated": now,
        "count": len(capped),
        "candidates_evaluated": len(candidates),
        "cc_only_candidates_evaluated": len(cc_only_candidates),
        "suppressed_by_regime": suppressed.get("regime", 0),
        "suppressed_by_earnings": suppressed.get("earnings", 0),
        "suppressed_by_ror": suppressed.get("ror", 0),
        "suppressed_by_liquidity": suppressed.get("liquidity", 0),
        "suppressed_by_quality": suppressed.get("quality", 0),
        "liquidity_thresholds": {
            "min_leg_volume": CFG["min_leg_volume"],
            "min_leg_oi": CFG["min_leg_oi"],
            "min_chain_volume": CFG["min_chain_volume"],
            "max_leg_spread_pct": CFG["max_leg_spread_pct"],
            "effective_min_volume_now": effective_min_volume(),
        },
        "dropped_by_sector_cap": dropped_sector,
        "regime": regime.get("label"),
        "slippage_pct_from_mid": CFG["slippage_pct_from_mid"],
        "min_credit_ror": CFG["min_credit_ror"],
        "setups": capped,
    })
    write_json(os.path.join(DATA_DIR, "market_overview.json"), {
        "last_updated": now,
        "benchmarks": benchmarks,
        "breadth": summarize_breadth(signals),
        "regime": regime,
    })
    write_json(os.path.join(DATA_DIR, "news_feed.json"), {
        "last_updated": now,
        "items": news_feed[:60],
    })

    # accuracy.json is co-owned: evaluate_accuracy.py writes options_performance,
    # this script writes the equity blocks. Load-merge so neither stomps the other.
    if equity_block is not None:
        accuracy_path = os.path.join(DATA_DIR, "accuracy.json")
        accuracy = read_json(accuracy_path, {})
        accuracy["equity"] = {
            "overall": equity_block["overall"],
            "by_ticker": equity_block["by_ticker"],
            "projections": equity_block.get("projections", []),
            "method": equity_block["method"],
            "updated": equity_block["updated"],
        }
        accuracy["last_updated"] = now
        write_json(accuracy_path, accuracy)

    logger.info(
        f"Done. signals={len(signals)} setups={len(capped)} news={len(news_feed)} "
        f"suppressed regime={suppressed.get('regime',0)} "
        f"earnings={suppressed.get('earnings',0)} ror={suppressed.get('ror',0)} "
        f"liquidity={suppressed.get('liquidity',0)}"
    )


if __name__ == "__main__":
    main()
