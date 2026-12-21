#!/usr/bin/env python3
"""
Research data pipeline for the nine institutional-style analysis modules.

Reads the tracked universe (data/long_term.json -> growth_stocks, 142 names),
pulls fundamentals, earnings, insider/institutional activity, options and price
history from Yahoo Finance, and writes a set of compact JSON files under
data/research/:

  fundamentals.json   screener inputs + sector medians, moat, risk, targets
  technical.json      per-ticker technical report (MA/RSI/MACD/BB/support/etc)
  dcf.json            per-ticker DCF base inputs (client-side model runs on these)
  earnings.json       pre-earnings brief: history, estimates, reactions, implied move
  dividends.json      dividend payers: yield, streak, growth, payout, safety score
  sectors.json        sector competitive landscapes (top competitors, moat, SWOT)
  patterns.json       seasonality, weekday, event reactions, insider, short, PEAD
  market.json         macro calendar (FOMC/CPI), ETF stats for the portfolio builder
  returns.json        trailing 1-year daily returns for correlation / stress maths

Design constraints:
  * no API keys; Yahoo Finance (yfinance) only
  * deterministic JSON (sort_keys, indent=2, allow_nan=False via sanitize)
  * never fabricate: unavailable fields are null and labelled in the UI
  * rebuild at most once per day (--force overrides); the workflow runs the
    script each cycle and it exits in <1s when the snapshot is fresh
"""

import argparse
import concurrent.futures as cf
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
DATA_DIR = os.path.join(ROOT, "data")
OUT_DIR = os.path.join(DATA_DIR, "research")
STAGE_DIR = os.path.join(OUT_DIR, "_stage")
WORK_DIR = OUT_DIR  # build() points this at STAGE_DIR until the snapshot validates
LONGTERM_PATH = os.path.join(DATA_DIR, "long_term.json")

sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "research"))

from research import price_analysis as pa
from research import events as ev

REFRESH_HOURS = 20

SECTOR_ETFS = {
    "Technology": "XLK",
    "Financial Services": "XLF",
    "Healthcare": "XLV",
    "Energy": "XLE",
    "Consumer Defensive": "XLP",
    "Consumer Cyclical": "XLY",
    "Industrials": "XLI",
    "Basic Materials": "XLB",
    "Utilities": "XLU",
    "Real Estate": "XLRE",
    "Communication Services": "XLC",
}

PORTFOLIO_ETFS = [
    ("VTI", "US total market", "US equity"),
    ("SPY", "S&P 500", "US equity"),
    ("VOO", "S&P 500 (Vanguard)", "US equity"),
    ("QQQ", "Nasdaq-100", "US equity"),
    ("IWM", "US small cap", "US equity"),
    ("SCHD", "US dividend quality", "US equity"),
    ("VIG", "US dividend growth", "US equity"),
    ("VYM", "US high dividend", "US equity"),
    ("VXUS", "Total international", "International"),
    ("VEA", "Developed markets", "International"),
    ("VWO", "Emerging markets", "International"),
    ("BND", "US aggregate bonds", "Bonds"),
    ("AGG", "US aggregate bonds (iShares)", "Bonds"),
    ("TLT", "US 20+ year treasuries", "Bonds"),
    ("IEF", "US 7-10 year treasuries", "Bonds"),
    ("SHY", "US 1-3 year treasuries", "Bonds"),
    ("SGOV", "0-3 month T-bills", "Cash"),
    ("HYG", "US high yield credit", "Bonds"),
    ("LQD", "US investment grade credit", "Bonds"),
    ("TIP", "US TIPS", "Bonds"),
    ("GLD", "Gold", "Alternatives"),
    ("DBC", "Broad commodities", "Alternatives"),
    ("VNQ", "US real estate", "Alternatives"),
]

INDEX_BENCH = ["SPY", "QQQ", "IWM", "^VIX", "^TNX", "^GSPC", "TLT", "GLD", "BND"]


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _num(x) -> Optional[float]:
    try:
        if x is None:
            return None
        f = float(x)
        return f if math.isfinite(f) else None
    except Exception:
        return None


def _r(x, d=2) -> Optional[float]:
    f = _num(x)
    return None if f is None else round(f, d)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _score(v, low, high) -> Optional[float]:
    f = _num(v)
    if f is None:
        return None
    if high == low:
        return 50.0
    return _clamp((f - low) / (high - low) * 100.0, 0.0, 100.0)


def _avg(parts):
    vals = [p for p in parts if p is not None]
    return (sum(vals) / len(vals)) if vals else None


def sanitize(obj):
    if obj is None or isinstance(obj, (str, int, bool)):
        return obj
    if isinstance(obj, float):
        return float(obj) if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): sanitize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize(v) for v in obj]
    # numpy scalars -> python scalars, recursing (np.float64 is not a float subclass)
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return sanitize(float(obj))
    # pandas / datetime objects -> ISO strings (Timestamps appear from reset_index())
    if isinstance(obj, pd.Timestamp):
        return obj.strftime("%Y-%m-%d") if obj.hour == 0 and obj.minute == 0 else obj.isoformat()
    if hasattr(obj, "isoformat"):
        try:
            return obj.isoformat()
        except Exception:
            pass
    if isinstance(obj, (set,)):
        return [sanitize(v) for v in obj]
    # last resort: stringify rather than crash the whole snapshot
    return str(obj)


def write_json(path: str, payload) -> None:
    tmp = path + ".tmp"
    clean = sanitize(payload)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        f.write("\n")
    os.replace(tmp, path)


def _row(df, names) -> Optional[pd.Series]:
    if df is None or getattr(df, "empty", True):
        return None
    for n in names:
        if n in df.index:
            s = df.loc[n]
            if isinstance(s, pd.DataFrame):
                s = s.iloc[0]
            try:
                s = s.astype(float)
            except Exception:
                continue
            if s.notna().any():
                return s
    return None


def _v(s, i=0):
    if s is None:
        return None
    try:
        if i >= len(s):
            return None
        return _num(s.iloc[i])
    except Exception:
        return None


def _cagr_series(vals: List[float]) -> Optional[float]:
    vals = [v for v in vals if v is not None and v > 0]
    if len(vals) < 3:
        return None
    n = len(vals) - 1
    try:
        return round(((vals[0] / vals[-1]) ** (1.0 / n) - 1) * 100, 2)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# price history
# ---------------------------------------------------------------------------

def _extract(raw, symbols, out):
    """Pull per-symbol DataFrames out of a yf.download result into `out`."""
    if raw is None or raw.empty:
        return 0
    got = 0
    if isinstance(raw.columns, pd.MultiIndex):
        present = set(raw.columns.get_level_values(0))
        for sym in symbols:
            if sym not in present:
                continue
            try:
                df = raw[sym].dropna(how="all")
                if not df.empty:
                    out[sym] = df
                    got += 1
            except Exception:
                continue
    elif len(symbols) == 1:
        df = raw.dropna(how="all")
        if not df.empty:
            out[symbols[0]] = df
            got = 1
    else:
        # flat columns for a multi-symbol request: only safe if one ticker came back
        out[symbols[0]] = raw.dropna(how="all")
        got = 1
    return got


def batch_close(symbols: List[str], period: str, interval: str = "1d", actions: bool = False,
                chunk: int = 40, retries: int = 4) -> Dict[str, pd.DataFrame]:
    """Chunked + retrying yfinance download -> {symbol: DataFrame}.

    Yahoo rate-limits large batched requests (YFRateLimitError / 'Invalid Crumb')
    and can silently return zero rows. Small chunks with exponential backoff and
    a per-symbol retry pass keep the snapshot complete. A symbol that still fails
    is simply absent from the result; the caller's completeness guard decides
    whether the snapshot is good enough to keep.
    """
    out: Dict[str, pd.DataFrame] = {}
    if not symbols:
        return out
    symbols = list(dict.fromkeys(symbols))
    chunks = [symbols[i:i + chunk] for i in range(0, len(symbols), chunk)]

    for ci, batch in enumerate(chunks, 1):
        for attempt in range(retries):
            if all(s in out for s in batch):
                break
            missing = [s for s in batch if s not in out]
            try:
                raw = yf.download(missing, period=period, interval=interval, auto_adjust=True,
                                  group_by="ticker", progress=False, threads=True, actions=actions)
                _extract(raw, missing, out)
            except Exception as e:
                msg = str(e)[:100]
                sys.stderr.write(f"  chunk {ci} attempt {attempt + 1}: {type(e).__name__} {msg}\n")
            still = [s for s in batch if s not in out]
            if not still:
                break
            wait = min(45, 5 * (2 ** attempt))
            if attempt < retries - 1:
                time.sleep(wait)
        still = [s for s in batch if s not in out]
        print(f"  history chunk {ci}/{len(chunks)}: {len(batch) - len(still)}/{len(batch)}"
              + (f" missing {still[:6]}" if still else ""))

    # final single-symbol pass for anything still missing
    for sym in [s for s in symbols if s not in out]:
        for attempt in range(3):
            try:
                df = yf.Ticker(sym).history(period=period, interval=interval, auto_adjust=True, actions=actions)
                if df is not None and not df.empty:
                    out[sym] = df
                    break
            except Exception as e:
                sys.stderr.write(f"  single {sym} attempt {attempt + 1}: {type(e).__name__}\n")
            time.sleep(4 + 4 * attempt)
    return out


def period_drawdown(close: pd.Series, start: str, end: str) -> Optional[float]:
    try:
        s = close.loc[start:end].dropna()
        if len(s) < 10:
            return None
        peak = s.cummax()
        dd = (s / peak - 1).min()
        return round(float(dd) * 100, 1) if math.isfinite(dd) else None
    except Exception:
        return None


def max_drawdown_series(close: pd.Series, years: Optional[float] = None) -> Optional[float]:
    try:
        c = close.dropna()
        if len(c) < 20:
            return None
        if years:
            cut = c.index[-1] - pd.DateOffset(years=int(years))
            c = c[c.index >= cut]
        peak = c.cummax()
        dd = (c / peak - 1).min()
        return round(float(dd) * 100, 1) if math.isfinite(dd) else None
    except Exception:
        return None


def annual_returns(close: pd.Series) -> Dict[str, float]:
    try:
        y = close.dropna().resample("YE").last()
        rets = y.pct_change().dropna()
        return {str(ts.year): round(float(r) * 100, 2) for ts, r in rets.items()}
    except Exception:
        return {}


def ann_vol(close: pd.Series) -> Optional[float]:
    try:
        r = close.dropna().pct_change().dropna()
        if len(r) < 30:
            return None
        v = float(r.std(ddof=1)) * math.sqrt(252) * 100
        return round(v, 2) if math.isfinite(v) else None
    except Exception:
        return None


def cagr_over(close: pd.Series, years: float) -> Optional[float]:
    try:
        c = close.dropna()
        if len(c) < 30:
            return None
        end = c.index[-1]
        target = end - pd.DateOffset(years=int(round(years)))
        before = c[c.index <= target]
        if before.empty:
            return None
        start = float(before.iloc[-1]); fin = float(c.iloc[-1])
        if start <= 0:
            return None
        yrs = (end - before.index[-1]).days / 365.25
        if yrs < 0.5:
            return None
        return round(((fin / start) ** (1.0 / yrs) - 1) * 100, 2)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# per-ticker probe
# ---------------------------------------------------------------------------

INFO_KEYS = (
    "longName", "sector", "industry", "currentPrice", "regularMarketPrice", "marketCap",
    "trailingPE", "forwardPE", "priceToBook", "trailingEps", "forwardEps", "dividendRate",
    "dividendYield", "payoutRatio", "beta", "averageVolume", "averageVolume10days",
    "sharesOutstanding", "floatShares", "heldPercentInstitutions", "heldPercentInsiders",
    "sharesShort", "shortPercentOfFloat", "sharesShortPriorMonth", "shortRatio",
    "targetHighPrice", "targetLowPrice", "targetMeanPrice", "targetMedianPrice",
    "recommendationMean", "recommendationKey", "numberOfAnalystOpinions", "country",
    "totalRevenue", "ebitda", "totalDebt", "totalCash", "freeCashflow", "returnOnEquity",
    "operatingMargins", "profitMargins", "grossMargins", "revenueGrowth", "earningsGrowth",
    "pegRatio", "priceToSalesTrailing12Months", "enterpriseValue", "fiveYearAvgDividendYield",
    "currency", "financialCurrency",
)

_FX_CACHE: Dict[str, Optional[float]] = {}


def _fx_rate(fin_cur: Optional[str], quote_cur: Optional[str]) -> Optional[float]:
    """Multiplier converting one unit of `fin_cur` into `quote_cur`."""
    if not fin_cur or not quote_cur:
        return None
    fin_cur = fin_cur.upper()
    quote_cur = quote_cur.upper()
    if fin_cur == quote_cur:
        return 1.0
    pair = f"{fin_cur}{quote_cur}=X"
    if pair in _FX_CACHE:
        return _FX_CACHE[pair]
    rate = None
    try:
        tk = yf.Ticker(pair)
        try:
            rate = _num(tk.fast_info.last_price)
        except Exception:
            rate = None
        if rate is None:
            h = tk.history(period="5d", interval="1d")
            if h is not None and not h.empty and "Close" in h.columns:
                rate = _num(h["Close"].dropna().iloc[-1])
    except Exception as e:
        sys.stderr.write(f"fx {pair} failed: {type(e).__name__}\n")
        rate = None
    if rate is not None and (not math.isfinite(rate) or rate <= 0):
        rate = None
    _FX_CACHE[pair] = rate
    return rate


def _retry(fn, tries: int = 4, base_wait: float = 3.0):
    """Call fn() with exponential backoff on YFRateLimitError / transient errors."""
    last = None
    for attempt in range(tries):
        try:
            return fn()
        except Exception as e:
            last = e
            msg = str(e)
            rate = ("RateLimit" in type(e).__name__ or "429" in msg or "Too Many" in msg
                    or "Crumb" in msg or "401" in msg)
            if attempt < tries - 1:
                time.sleep(base_wait * (2 ** attempt) if rate else 1.5)
    raise last if last is not None else RuntimeError("retry failed")


def probe_ticker(sym: str) -> Tuple[str, Dict]:
    """Everything the research modules need for one ticker. Never raises.

    Yahoo rate-limits the quoteSummary endpoints (info / financials) under load:
    `info` raises YFRateLimitError and `financials` can silently return an empty
    frame. Every fetch therefore retries with backoff and falls back to an
    equivalent endpoint (income_stmt for financials, fast_info for price).
    """
    rec: Dict = {"ticker": sym, "errors": []}
    t = yf.Ticker(sym)
    try:
        info = _retry(lambda: t.info or {}) or {}
    except Exception as e:
        rec["errors"].append(f"info:{type(e).__name__}")
        info = {}
    for k in INFO_KEYS:
        rec[k] = info.get(k)

    # cheap fallback price if info came back empty
    if not rec.get("currentPrice") and not rec.get("regularMarketPrice"):
        try:
            fi = t.fast_info
            rec["currentPrice"] = _num(fi.get("lastPrice"))
            if not rec.get("marketCap"):
                rec["marketCap"] = _num(fi.get("marketCap"))
        except Exception:
            pass

    # ---- statements ------------------------------------------------------
    # `financials` is the primary source; income_stmt carries the same rows and
    # does not hit the crumb-gated path, so it is the fallback when empty.
    try:
        fin = _retry(lambda: t.financials)
    except Exception:
        fin = None
    if fin is None or getattr(fin, "empty", True):
        try:
            fin = _retry(lambda: t.income_stmt)
        except Exception:
            pass
    try:
        bs = _retry(lambda: t.balance_sheet)
    except Exception:
        bs = None
    try:
        cf = _retry(lambda: t.cashflow)
    except Exception:
        cf = None
    try:
        qfin = t.quarterly_income_stmt
    except Exception:
        qfin = None

    rev = _row(fin, ["Operating Revenue", "Total Revenue"])
    ebit = _row(fin, ["EBIT", "Operating Income"])
    tax = _row(fin, ["Tax Provision"])
    pretax = _row(fin, ["Pretax Income"])
    ni = _row(fin, ["Net Income"])
    gross = _row(fin, ["Gross Profit"])
    rd = _row(fin, ["Research And Development"])
    int_exp = _row(fin, ["Interest Expense", "Interest Expense Non Operating"])
    shares = _row(fin, ["Diluted Average Shares", "Basic Average Shares"])
    tot_assets = _row(bs, ["Total Assets"])
    tot_debt = _row(bs, ["Total Debt"])
    cash = _row(bs, ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"])
    equity = _row(bs, ["Stockholders Equity", "Common Stock Equity"])
    inv_cap = _row(bs, ["Invested Capital"])
    ocf = _row(cf, ["Operating Cash Flow"])
    fcf = _row(cf, ["Free Cash Flow"])
    capex = _row(cf, ["Capital Expenditure"])
    div_paid = _row(cf, ["Cash Dividends Paid", "Common Stock Dividend Paid"])
    buyback = _row(cf, ["Repurchase Of Capital Stock"])

    rev_vals = [float(v) for v in rev.tolist() if v == v and v is not None] if rev is not None else []
    fcf_vals = [float(v) for v in fcf.tolist() if v == v and v is not None] if fcf is not None else []
    ni_vals = [float(v) for v in ni.tolist() if v == v and v is not None] if ni is not None else []
    rd_vals = [float(v) for v in rd.tolist() if v == v and v is not None] if rd is not None else []
    div_vals = [float(v) for v in div_paid.tolist() if v == v and v is not None] if div_paid is not None else []
    bb_vals = [float(v) for v in buyback.tolist() if v == v and v is not None] if buyback is not None else []

    # ---- currency normalisation ------------------------------------------
    # Statements are reported in `financialCurrency`; price/market cap are in
    # `currency`. Convert statement money amounts into the quote currency so
    # per-share and yield maths are comparable. Without an FX rate, drop the
    # statement-derived money values rather than publish mixed-currency ratios.
    quote_cur = rec.get("currency") or "USD"
    fin_cur = rec.get("financialCurrency") or quote_cur
    rec["currency"] = quote_cur
    rec["financial_currency"] = fin_cur
    rec["currency_mismatch"] = False
    rec["fx_fin_to_quote"] = 1.0
    if str(fin_cur).upper() != str(quote_cur).upper():
        fx = _fx_rate(fin_cur, quote_cur)
        if fx is None:
            rec["currency_mismatch"] = True
            rec["errors"].append(f"fx:{fin_cur}->{quote_cur}")
            rev = ebit = tax = pretax = ni = gross = rd = int_exp = None
            tot_assets = tot_debt = cash = equity = inv_cap = None
            ocf = fcf = capex = div_paid = buyback = None
            rev_vals, fcf_vals, ni_vals, rd_vals, div_vals, bb_vals = [], [], [], [], [], []
        else:
            rec["fx_fin_to_quote"] = round(fx, 6)

            def _conv(row):
                return None if row is None else row * fx

            rev, ebit, tax, pretax, ni = _conv(rev), _conv(ebit), _conv(tax), _conv(pretax), _conv(ni)
            gross, rd, int_exp = _conv(gross), _conv(rd), _conv(int_exp)
            tot_assets, tot_debt, cash = _conv(tot_assets), _conv(tot_debt), _conv(cash)
            equity, inv_cap = _conv(equity), _conv(inv_cap)
            ocf, fcf, capex = _conv(ocf), _conv(fcf), _conv(capex)
            div_paid, buyback = _conv(div_paid), _conv(buyback)
            rev_vals = [v * fx for v in rev_vals]
            fcf_vals = [v * fx for v in fcf_vals]
            ni_vals = [v * fx for v in ni_vals]
            rd_vals = [v * fx for v in rd_vals]
            div_vals = [v * fx for v in div_vals]
            bb_vals = [v * fx for v in bb_vals]

    # An ADR/ADS ratio (TSM: 1 ADS = 5 ordinary shares) makes the statement
    # share count a multiple of the tradable count. Price is per listed
    # share/ADS, so per-share maths must use the market-implied count.
    stmt_shares = _v(shares, 0)
    mcap_probe = _num(rec.get("marketCap"))
    price_probe = _num(rec.get("currentPrice")) or _num(rec.get("regularMarketPrice"))
    implied_shares = (mcap_probe / price_probe) if (mcap_probe and price_probe and price_probe > 0) else None
    shares_adjusted = False
    if stmt_shares and implied_shares:
        ratio = stmt_shares / implied_shares
        if ratio > 1.25 or ratio < 0.8:
            shares_adjusted = True
    rec["shares_adjusted_for_listing"] = shares_adjusted
    if stmt_shares is None:
        shares_for_math = implied_shares
    elif shares_adjusted:
        shares_for_math = implied_shares
    else:
        shares_for_math = stmt_shares

    rec["financials"] = {
        "revenue_ttm": _r(rev_vals[0]) if rev_vals else None,
        "revenue_series": [
            {"period": str(ts.date()) if hasattr(ts, "date") else str(ts), "value": _r(v)}
            for ts, v in (rev.items() if rev is not None else [])
            if v == v and v is not None
        ][:5],
        "operating_income": _v(ebit, 0),
        "net_income": _v(ni, 0),
        "net_income_series": [
            {"period": str(ts.date()) if hasattr(ts, "date") else str(ts), "value": _r(v)}
            for ts, v in (ni.items() if ni is not None else [])
            if v == v and v is not None
        ][:5],
        "gross_profit": _v(gross, 0),
        "r_and_d": _v(rd, 0),
        "r_and_d_pct_revenue": (round(_v(rd, 0) / _v(rev, 0) * 100, 2)
                                if _v(rd, 0) is not None and _v(rev, 0) else None),
        "r_and_d_series": [
            {"period": str(ts.date()) if hasattr(ts, "date") else str(ts), "value": _r(v)}
            for ts, v in (rd.items() if rd is not None else [])
            if v == v and v is not None
        ][:5],
        "r_and_d_cagr": _cagr_series([v for v in rd_vals[:5]]),
        "revenue_cagr": _cagr_series([v for v in rev_vals[:5]]),
        "revenue_growth_last": (round((rev_vals[0] / rev_vals[1] - 1) * 100, 2)
                                if len(rev_vals) >= 2 and rev_vals[1] > 0 else None),
        "net_income_cagr": _cagr_series([v for v in ni_vals[:5]]),
        "fcf_ttm": fcf_vals[0] if fcf_vals else None,
        "fcf_median": (float(np.median([v for v in fcf_vals if v > 0])) if any(v > 0 for v in fcf_vals) else None),
        "fcf_series": [
            {"period": str(ts.date()) if hasattr(ts, "date") else str(ts), "value": _r(v)}
            for ts, v in (fcf.items() if fcf is not None else [])
            if v == v and v is not None
        ][:5],
        "operating_cash_flow": _v(ocf, 0),
        "capex": _v(capex, 0),
        "total_debt": _v(tot_debt, 0),
        "cash": _v(cash, 0),
        "net_debt": (round((_v(tot_debt, 0) or 0.0) - (_v(cash, 0) or 0.0), 0)
                     if _v(tot_debt, 0) is not None else None),
        "total_assets": _v(tot_assets, 0),
        "stockholders_equity": _v(equity, 0),
        "invested_capital": _v(inv_cap, 0),
        "interest_expense": _v(int_exp, 0),
        "shares_diluted": shares_for_math,
        "tax_rate": (round(_clamp(_v(tax, 0) / _v(pretax, 0), 0.10, 0.35), 4)
                     if _v(tax, 0) is not None and _v(pretax, 0) and _v(pretax, 0) > 0 else None),
        "dividends_paid": abs(div_vals[0]) if div_vals else None,
        "buybacks": abs(bb_vals[0]) if bb_vals else None,
    }
    # quarterly revenue (company-level; true segment revenue is not in the free feed)
    qrev = _row(qfin, ["Operating Revenue", "Total Revenue"])
    rec["quarterly_revenue"] = [
        {"period": str(ts.date()) if hasattr(ts, "date") else str(ts), "value": _r(v)}
        for ts, v in (qrev.items() if qrev is not None else [])
        if v == v and v is not None
    ][:5]

    # ---- earnings --------------------------------------------------------
    ed = None
    try:
        ed = _retry(lambda: t.earnings_dates)
    except Exception:
        rec["errors"].append("earnings_dates")
    now = pd.Timestamp.now(tz="UTC")
    past, future = [], []
    if ed is not None and not ed.empty:
        ed2 = ed.copy()
        ed2.index = pd.to_datetime(ed2.index)
        for ts, row in ed2.iterrows():
            tz = ts.tz_convert("UTC") if ts.tzinfo is not None else ts.tz_localize("UTC")
            item = {
                "date": tz.strftime("%Y-%m-%d"),
                "ts": tz.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "eps_estimate": _r(row.get("EPS Estimate"), 3),
                "eps_reported": _r(row.get("Reported EPS"), 3),
                "surprise_pct": _r(row.get("Surprise(%)"), 2),
            }
            if tz > now:
                future.append(item)
            elif item["eps_reported"] is not None:
                past.append(item)
        future.sort(key=lambda x: x["ts"])
        past.sort(key=lambda x: x["ts"], reverse=True)
    rec["earnings_dates"] = {"next": future[0] if future else None, "past": past[:6]}

    try:
        est = _retry(lambda: t.earnings_estimate)
        rec["eps_estimate"] = est.reset_index().to_dict(orient="records") if est is not None and not est.empty else None
    except Exception:
        rec["eps_estimate"] = None
    try:
        rest = _retry(lambda: t.revenue_estimate)
        rec["revenue_estimate"] = rest.reset_index().to_dict(orient="records") if rest is not None and not rest.empty else None
    except Exception:
        rec["revenue_estimate"] = None
    try:
        tr = _retry(lambda: t.eps_trend)
        rec["eps_trend"] = tr.reset_index().to_dict(orient="records") if tr is not None and not tr.empty else None
    except Exception:
        rec["eps_trend"] = None
    try:
        eh = _retry(lambda: t.earnings_history)
        rec["earnings_history"] = eh.reset_index().to_dict(orient="records") if eh is not None and not eh.empty else None
    except Exception:
        rec["earnings_history"] = None
    try:
        ge = _retry(lambda: t.growth_estimates)
        rec["growth_estimates"] = ge.reset_index().to_dict(orient="records") if ge is not None and not ge.empty else None
    except Exception:
        rec["growth_estimates"] = None

    # ---- insiders --------------------------------------------------------
    ins = {"buys": 0, "sells": 0, "buy_value": 0.0, "sell_value": 0.0, "other": 0,
           "recent": [], "window_days": 180}
    try:
        it = _retry(lambda: t.insider_transactions)
        if it is not None and not it.empty:
            cut = (datetime.now() - pd.Timedelta(days=180)).strftime("%Y-%m-%d")
            for _, row in it.iterrows():
                sd = str(row.get("Start Date") or "")[:10]
                if sd and sd < cut:
                    continue
                text = str(row.get("Text") or "").lower()
                sh = _num(row.get("Shares")) or 0.0
                val = _num(row.get("Value")) or (sh * 0.0)
                kind = "other"
                if "sale" in text or "sold" in text:
                    kind = "sell"
                    ins["sells"] += 1
                    ins["sell_value"] += val
                elif "purchase" in text or "buy" in text:
                    kind = "buy"
                    ins["buys"] += 1
                    ins["buy_value"] += val
                else:
                    ins["other"] += 1
                if len(ins["recent"]) < 6:
                    ins["recent"].append({
                        "date": sd, "insider": str(row.get("Insider") or "")[:40],
                        "position": str(row.get("Position") or "")[:30],
                        "text": str(row.get("Text") or "")[:120],
                        "shares": _r(sh, 0), "value": _r(val, 0), "kind": kind,
                    })
    except Exception:
        rec["errors"].append("insider")
    ins["net_value"] = round(ins["buy_value"] - ins["sell_value"], 0)
    rec["insider"] = ins

    # ---- institutional ---------------------------------------------------
    inst = {"top": [], "institution_pct": _r((_num(info.get("heldPercentInstitutions")) or 0) * 100, 2) if info.get("heldPercentInstitutions") is not None else None,
            "insider_pct": _r((_num(info.get("heldPercentInsiders")) or 0) * 100, 2) if info.get("heldPercentInsiders") is not None else None,
            "top10_pct_change": None}
    try:
        ih = _retry(lambda: t.institutional_holders)
        if ih is not None and not ih.empty:
            total_w = 0.0; wsum = 0.0
            for _, row in ih.head(10).iterrows():
                held = _num(row.get("pctHeld"))
                chg = _num(row.get("pctChange"))
                sh = _num(row.get("Shares")) or 0.0
                if chg is not None:
                    wsum += chg * sh
                    total_w += sh
                inst["top"].append({
                    "holder": str(row.get("Holder") or "")[:60],
                    "pct_held": _r((held or 0) * 100, 2) if held is not None else None,
                    "pct_change": _r((chg or 0) * 100, 2) if chg is not None else None,
                    "date": str(row.get("Date Reported") or "")[:10],
                })
            if total_w > 0:
                inst["top10_pct_change"] = _r(wsum / total_w, 2)
    except Exception:
        rec["errors"].append("institutional")
    rec["institutional"] = inst

    # ---- short interest --------------------------------------------------
    short_pct = _num(info.get("shortPercentOfFloat"))
    short_ratio = _num(info.get("shortRatio"))
    ss_now = _num(info.get("sharesShort"))
    ss_prior = _num(info.get("sharesShortPriorMonth"))
    rec["short"] = {
        "short_pct_float": _r(short_pct * 100, 2) if short_pct is not None else None,
        "days_to_cover": _r(short_ratio, 2),
        "shares_short": ss_now,
        "shares_short_change_pct": (round((ss_now / ss_prior - 1) * 100, 2)
                                    if ss_now and ss_prior and ss_prior > 0 else None),
    }

    # ---- options (one chain for unusual activity, one for earnings) ------
    rec["options"] = None
    rec["implied_move"] = None
    try:
        exps = list(_retry(lambda: t.options) or [])
    except Exception:
        exps = []
    spot = _num(rec.get("currentPrice")) or _num(rec.get("regularMarketPrice"))
    if exps and spot:
        today = datetime.now().date()
        dtes = []
        for e in exps:
            try:
                dtes.append((e, (datetime.strptime(e, "%Y-%m-%d").date() - today).days))
            except Exception:
                continue
        # chain closest to 21 DTE (7-45 window)
        band = [x for x in dtes if 7 <= x[1] <= 45]
        pick = min(band, key=lambda x: abs(x[1] - 21)) if band else None
        if pick is not None:
            try:
                ch = _retry(lambda: t.option_chain(pick[0]))
                cv = pd.to_numeric(ch.calls.get("volume"), errors="coerce").fillna(0).sum()
                pv = pd.to_numeric(ch.puts.get("volume"), errors="coerce").fillna(0).sum()
                coi = pd.to_numeric(ch.calls.get("openInterest"), errors="coerce").fillna(0).sum()
                poi = pd.to_numeric(ch.puts.get("openInterest"), errors="coerce").fillna(0).sum()
                tot_vol = float(cv + pv); tot_oi = float(coi + poi)
                rec["options"] = {
                    "expiration": pick[0], "dte": pick[1],
                    "call_volume": float(cv), "put_volume": float(pv),
                    "call_put_ratio": round(float(cv / pv), 2) if pv > 0 else None,
                    "vol_oi_ratio": round(tot_vol / tot_oi, 2) if tot_oi > 0 else None,
                    "unusual": bool(tot_oi > 0 and tot_vol / tot_oi >= 0.8),
                }
            except Exception:
                rec["errors"].append("options")
        # implied move from the first expiry on/after the next earnings date
        nxt = (rec.get("earnings_dates") or {}).get("next")
        if nxt:
            ed_date = nxt["date"]
            after = [x for x in dtes if x[0] >= ed_date]
            if after:
                exp_e = min(after, key=lambda x: x[1])
                if exp_e[1] <= 90:
                    try:
                        ch = _retry(lambda: t.option_chain(exp_e[0]))
                        calls = ch.calls.dropna(subset=["strike", "bid", "ask"])
                        puts = ch.puts.dropna(subset=["strike", "bid", "ask"])
                        if not calls.empty and not puts.empty and spot:
                            c_atm = calls.iloc[(calls["strike"] - spot).abs().argsort().iloc[0]]
                            p_atm = puts.iloc[(puts["strike"] - spot).abs().argsort().iloc[0]]
                            straddle = float((c_atm["bid"] + c_atm["ask"]) / 2 + (p_atm["bid"] + p_atm["ask"]) / 2)
                            rec["implied_move"] = {
                                "expiration": exp_e[0], "dte": exp_e[1],
                                "straddle": round(straddle, 2),
                                "implied_move_pct": round(straddle / spot * 100, 2),
                                "call_strike": float(c_atm["strike"]), "put_strike": float(p_atm["strike"]),
                            }
                    except Exception:
                        rec["errors"].append("implied_move")
    return sym, rec


# ---------------------------------------------------------------------------
# scoring helpers
# ---------------------------------------------------------------------------

def moat_rating(s: Dict) -> Dict:
    """Computed moat proxy - never an external rating."""
    roic = _num(s.get("roic_pct"))
    gm = _num(s.get("grossMargins")); gm = gm * 100 if gm is not None and gm <= 1.5 else gm
    nm = _num(s.get("profitMargins")); nm = nm * 100 if nm is not None and nm <= 1.5 else nm
    mcap = _num(s.get("marketCap"))
    rev_vol = _num(s.get("revenue_growth_volatility"))
    parts = [
        (_score(roic, 4, 25), 0.30),
        (_score(gm, 20, 65), 0.25),
        (_score(math.log10(mcap), 9.5, 11.6) if mcap else None, 0.20),
        ((_clamp(100 - rev_vol * 2.5, 0, 100) if rev_vol is not None else None), 0.15),
        (_score(nm, 2, 25), 0.10),
    ]
    avail = [(v, w) for v, w in parts if v is not None]
    if not avail:
        return {"rating": "Unknown", "score": None, "evidence": []}
    tw = sum(w for _, w in avail)
    sc = round(sum(v * w for v, w in avail) / tw, 1)
    rating = "Strong" if sc >= 70 else "Moderate" if sc >= 45 else "Weak"
    ev = []
    if roic is not None:
        ev.append(f"ROIC {roic:.1f}%")
    if gm is not None:
        ev.append(f"Gross margin {gm:.0f}%")
    if mcap:
        ev.append(f"Market cap ${mcap/1e9:,.0f}B")
    if rev_vol is not None:
        ev.append(f"Revenue-growth volatility {rev_vol:.1f}pp")
    return {"rating": rating, "score": sc, "evidence": ev[:4]}


def risk_score(s: Dict) -> Dict:
    beta = _num(s.get("beta"))
    hv = _num(s.get("hv30_pct"))
    dd = _num(s.get("max_drawdown_10y"))
    ndf = _num(s.get("net_debt_to_fcf"))
    mcap = _num(s.get("marketCap"))
    fpe = _num(s.get("forwardPE"))
    parts = []
    reasons = []
    if beta is not None:
        v = _clamp((beta - 0.5) / 1.5 * 10, 1, 10); parts.append((v, 0.20))
        if beta >= 1.4: reasons.append(f"High beta {beta:.2f} - moves more than the market")
    if hv is not None:
        v = _clamp((hv - 15) / 60 * 10, 1, 10); parts.append((v, 0.20))
        if hv >= 45: reasons.append(f"Volatile: 30-day historical volatility {hv:.0f}%")
    if dd is not None:
        v = _clamp((abs(dd) - 15) / 55 * 10, 1, 10); parts.append((v, 0.20))
        if abs(dd) >= 55: reasons.append(f"Deep past drawdown ({dd:.0f}% over 10 years)")
    if ndf is not None:
        v = _clamp(ndf / 6 * 10, 0, 10); parts.append((v, 0.15))
        if ndf >= 4: reasons.append(f"Leverage: net debt {ndf:.1f}x free cash flow")
    if mcap:
        v = _clamp((12 - math.log10(mcap)) / 3 * 10, 1, 10); parts.append((v, 0.10))
        if mcap < 5e10: reasons.append("Smaller company - less liquid and more fragile")
    if fpe is not None and fpe > 0:
        v = _clamp((fpe - 10) / 40 * 10, 1, 10); parts.append((v, 0.15))
        if fpe >= 40: reasons.append(f"Valuation risk: {fpe:.0f}x forward earnings")
    if not parts:
        return {"score": None, "label": "Unknown", "reasons": []}
    tw = sum(w for _, w in parts)
    sc = sum(v * w for v, w in parts) / tw
    sc = round(_clamp(sc, 1, 10), 1)
    label = "Low" if sc <= 3 else "Moderate" if sc <= 5.5 else "Elevated" if sc <= 7.5 else "High"
    return {"score": sc, "label": label, "reasons": reasons[:4]}


def _div_series(df) -> Optional[pd.Series]:
    """Extract the Dividends column from a per-ticker DataFrame, or None."""
    if df is None:
        return None
    try:
        if "Dividends" not in df.columns:
            return None
        return df["Dividends"]
    except Exception:
        return None


def dividend_stats(s: Dict, div_series: Optional[pd.Series], fcf: Optional[float], mcap: Optional[float]) -> Dict:
    """Yield, consecutive growth years, 5y dividend CAGR, payout and a 1-10 safety score."""
    divs = div_series.dropna() if div_series is not None else None
    if divs is not None and len(divs) > 0:
        divs = divs[divs > 0]
    annual = None
    if divs is not None and len(divs) > 0:
        try:
            annual = divs.groupby(divs.index.year).sum()
        except Exception:
            annual = None
    streak = 0
    if annual is not None and len(annual) >= 2:
        vals = annual.values
        for i in range(len(vals) - 1, 0, -1):
            if vals[i] > vals[i - 1]:
                streak += 1
            else:
                break
    cagr5 = None
    if annual is not None and len(annual) >= 6:
        a0 = float(annual.iloc[-6]); a1 = float(annual.iloc[-1])
        if a0 > 0 and a1 > 0:
            cagr5 = round(((a1 / a0) ** (1 / 5) - 1) * 100, 2)

    price = _num(s.get("price")) or _num(s.get("currentPrice"))
    div_rate = _num(s.get("dividendRate"))
    yield_pct = _num(s.get("dividendYield"))
    if yield_pct is not None and yield_pct > 1.5:
        yield_pct = None  # some feeds report a fraction here
    if yield_pct is None and div_rate and price:
        yield_pct = round(div_rate / price * 100, 2)
    payout = _num(s.get("payoutRatio"))
    if payout is not None and payout > 1.5:
        payout = payout / 100.0  # fraction vs percent normalisation
    fcf_payout = None
    if fcf and fcf > 0 and div_rate and _num(s.get("sharesOutstanding")):
        div_total = div_rate * float(s["sharesOutstanding"])
        fcf_payout = round(div_total / fcf * 100, 1)
    # safety score 1-10
    parts = []
    if payout is not None:
        parts.append((_clamp(10 - payout * 10, 1, 10), 0.30))
    if fcf_payout is not None:
        parts.append((_clamp(10 - max(0, fcf_payout - 30) / 10, 1, 10), 0.25))
    parts.append((_clamp(streak / 2.5, 1, 10) if streak >= 0 else 5, 0.25))
    ndf = _num(s.get("net_debt_to_fcf"))
    if ndf is not None:
        parts.append((_clamp(10 - ndf, 1, 10), 0.10))
    roic = _num(s.get("roic_pct"))
    if roic is not None:
        parts.append((_score(roic, 5, 25) / 10, 0.10))
    safety = round(sum(v * w for v, w in parts) / sum(w for _, w in parts), 1) if parts else None
    label = None
    if safety is not None:
        label = "Safe" if safety >= 8 else "Moderate" if safety >= 6 else "Elevated risk" if safety >= 4 else "At risk"
    return {
        "yield_pct": round(yield_pct, 2) if yield_pct is not None else None,
        "annual_dividend": div_rate,
        "payout_ratio_pct": round(payout * 100, 1) if payout is not None else None,
        "fcf_payout_pct": fcf_payout,
        "streak_years": streak,
        "div_cagr_5y_pct": cagr5,
        "safety_score": safety,
        "safety_label": label,
    }


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------

def load_universe() -> List[Dict]:
    with open(LONGTERM_PATH, encoding="utf-8") as f:
        lt = json.load(f)
    return lt.get("growth_stocks") or []


def is_fresh() -> bool:
    stamp = os.path.join(OUT_DIR, "_stamp.json")
    if not os.path.exists(stamp):
        return False
    try:
        with open(stamp, encoding="utf-8") as f:
            d = json.load(f)
        return (time.time() - float(d.get("generated_unix", 0))) / 3600.0 < REFRESH_HOURS
    except Exception:
        return False


def build(limit: Optional[int] = None) -> None:
    global WORK_DIR
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(STAGE_DIR, exist_ok=True)
    WORK_DIR = STAGE_DIR
    stocks = load_universe()
    if limit:
        stocks = stocks[:limit]
    tickers = [s["ticker"] for s in stocks]
    by_ticker = {s["ticker"]: s for s in stocks}
    print(f"universe: {len(tickers)} tickers")

    # ---- 1. price history: 20y daily for stress/seasonality; 1y for returns ---
    hist20 = batch_close(tickers + INDEX_BENCH + list(SECTOR_ETFS.values()), "20y")
    time.sleep(0.3)
    div_hist = batch_close(tickers, "max", actions=True)
    print(f"history: 20y {len(hist20)}, dividends {len(div_hist)}")

    # ---- 2. per-ticker probe (threaded) -------------------------------------
    probes: Dict[str, Dict] = {}
    with cf.ThreadPoolExecutor(max_workers=5) as ex:
        for sym, rec in ex.map(probe_ticker, tickers):
            probes[sym] = rec
    print(f"probes: {len(probes)} in {round(time.time()-t0,1)}s")

    # ---- 3. technical + stress + patterns prep ------------------------------
    technical = {}
    stress = {}
    patterns = {}
    for sym in tickers:
        df = hist20.get(sym)
        if df is not None and "Close" in df.columns:
            tech = pa.compute_technical(df)
        else:
            tech = {"error": "no data"}
        technical[sym] = tech
        if df is not None and "Close" in df.columns:
            c = df["Close"].dropna()
            stress[sym] = {
                "dd_2008": period_drawdown(c, "2007-01-01", "2009-12-31"),
                "dd_2020": period_drawdown(c, "2020-01-01", "2020-12-31"),
                "dd_2022": period_drawdown(c, "2022-01-01", "2022-12-31"),
                "max_dd_10y": max_drawdown_series(c, 10),
            }
        else:
            stress[sym] = {}

    # macro events (once)
    years = [datetime.now().year - 1, datetime.now().year, datetime.now().year + 1]
    macro = ev.fetch_macro_events(years)
    print(f"macro events: fomc {len(macro['fomc'])}, cpi {len(macro['cpi'])}")

    # ---- 4. fundamentals output ---------------------------------------------
    fundamentals = []
    for sym in tickers:
        lt = by_ticker[sym]
        p = probes.get(sym) or {}
        fin = p.get("financials") or {}
        price = _num(p.get("currentPrice")) or _num(p.get("regularMarketPrice")) or _num(lt.get("price"))
        mcap = _num(p.get("marketCap")) or _num(lt.get("marketCap"))
        rec = {
            "ticker": sym,
            "name": p.get("longName") or lt.get("longName") or sym,
            "sector": p.get("sector") or lt.get("sector"),
            "industry": p.get("industry") or lt.get("industry"),
            "country": p.get("country"),
            "price": _r(price),
            "market_cap": mcap,
            "pe": _r(p.get("trailingPE")),
            "fwd_pe": _r(p.get("forwardPE")),
            "pb": _r(p.get("priceToBook")),
            "ps": _r(p.get("priceToSalesTrailing12Months")),
            "peg": _r(p.get("pegRatio")),
            "beta": _r(p.get("beta")),
            "hv30_pct": _r(lt.get("hv30_pct")),
            "max_drawdown_10y": _r(lt.get("max_drawdown_10y")),
            "revenue_cagr": _r(lt.get("revenue_cagr")),
            "net_income_cagr": _r(lt.get("net_income_cagr")),
            "revenue_growth": _r(lt.get("revenueGrowth")),
            "earnings_growth": _r(lt.get("earningsGrowth")),
            "gross_margin": _r((_num(p.get("grossMargins")) or 0) * 100, 2) if p.get("grossMargins") is not None else None,
            "operating_margin": _r((_num(p.get("operatingMargins")) or 0) * 100, 2) if p.get("operatingMargins") is not None else None,
            "profit_margin": _r((_num(p.get("profitMargins")) or 0) * 100, 2) if p.get("profitMargins") is not None else None,
            "roe_pct": _r((_num(p.get("returnOnEquity")) or 0) * 100, 2) if p.get("returnOnEquity") is not None else None,
            "roic_pct": _r(lt.get("roic_pct")),
            "debt_to_equity": _r(p.get("debtToEquity") if p.get("debtToEquity") is not None else lt.get("debtToEquity"), 1),
            "net_debt_to_fcf": _r(lt.get("net_debt_to_fcf")),
            "interest_coverage": _r(lt.get("interest_coverage")),
            "dividend_yield": _r(p.get("dividendRate") / price * 100, 2) if p.get("dividendRate") and price else None,
            "dividend_rate": _r(p.get("dividendRate")),
            "payout_ratio": _r((_num(p.get("payoutRatio")) or 0) * 100, 1) if p.get("payoutRatio") is not None else None,
            "fcf_yield": _r(lt.get("fcf_yield_pct")),
            "fcf_margin": _r(lt.get("fcf_margin_pct")),
            "fundamental_score": lt.get("fundamental_score"),
            "verdict": lt.get("verdict"),
            "verdict_key": lt.get("verdict_key"),
            "horizons": lt.get("horizons"),
            "subscores": lt.get("subscores"),
            "strengths": lt.get("strengths"),
            "risks": lt.get("risks"),
            "share_cagr_pct": _r(lt.get("share_cagr_pct")),
            "piotroski": lt.get("piotroski_score"),
            "piotroski_max": lt.get("piotroski_max"),
            "margin_of_safety_pct": _r(lt.get("margin_of_safety_pct")),
            "dcf_intrinsic": _r((lt.get("dcf") or {}).get("intrinsic_value")),
            "earnings_date": (p.get("earnings_dates") or {}).get("next", {}).get("date") if (p.get("earnings_dates") or {}).get("next") else None,
            "avg_volume": _r(p.get("averageVolume"), 0),
            "dollar_volume": _r((p.get("averageVolume") or 0) * price, 0) if price else None,
            "target_high": _r(p.get("targetHighPrice")),
            "target_low": _r(p.get("targetLowPrice")),
            "target_mean": _r(p.get("targetMeanPrice")),
            "recommendation_mean": _r(p.get("recommendationMean")),
            "recommendation_key": p.get("recommendationKey"),
            "analyst_count": p.get("numberOfAnalystOpinions"),
            "stress": stress.get(sym),
            "insider": p.get("insider"),
            "institutional": p.get("institutional"),
            "short": p.get("short"),
            "options": p.get("options"),
            "r_and_d_pct": fin.get("r_and_d_pct_revenue"),
            "r_and_d_cagr": fin.get("r_and_d_cagr"),
            "buybacks": fin.get("buybacks"),
            "dividends_paid": fin.get("dividends_paid"),
            "revenue_series": fin.get("revenue_series"),
            "net_income_series": fin.get("net_income_series"),
            "fcf_series": fin.get("fcf_series"),
            "quarterly_revenue": p.get("quarterly_revenue"),
            "shares_diluted": fin.get("shares_diluted"),
            "shares_outstanding": _r(p.get("sharesOutstanding"), 0),
            "total_debt": fin.get("total_debt"),
            "cash": fin.get("cash"),
            "net_debt": fin.get("net_debt"),
            "tax_rate": fin.get("tax_rate"),
            "interest_expense": fin.get("interest_expense"),
            "operating_income": fin.get("operating_income"),
            "fcf_ttm": fin.get("fcf_ttm"),
            "fcf_median": fin.get("fcf_median"),
            "revenue_ttm": fin.get("revenue_ttm"),
            "dividend_stats": dividend_stats({**p, "price": price}, _div_series(div_hist.get(sym)), fin.get("fcf_ttm"), mcap),
        }
        rec["moat"] = moat_rating({**lt, **p, "price": price})
        rec["risk"] = risk_score({**lt, **p, "price": price})
        # targets: analyst consensus if present else volatility fallback
        if rec["target_high"] and rec["target_low"]:
            rec["target_source"] = "analyst_consensus"
        else:
            vol = _num(lt.get("hv30_pct")) or 25.0
            rec["target_high"] = _r(price * (1 + vol / 100)) if price else None
            rec["target_low"] = _r(price * (1 - vol / 100)) if price else None
            rec["target_mean"] = _r(price) if price else None
            rec["target_source"] = "volatility_fallback"
        # entry zone / stop from technical trade plan
        tp = (technical.get(sym) or {}).get("trade_plan") or {}
        rec["entry_low"] = tp.get("entry_low"); rec["entry_high"] = tp.get("entry_high")
        rec["stop"] = tp.get("stop"); rec["target"] = tp.get("target"); rec["risk_reward"] = tp.get("risk_reward")
        fundamentals.append(rec)

    # sector medians
    sector_stats = {}
    sectors = sorted({r["sector"] for r in fundamentals if r.get("sector")})
    for sec in sectors:
        rows = [r for r in fundamentals if r.get("sector") == sec]
        def med(field):
            vals = sorted([r[field] for r in rows if isinstance(r.get(field), (int, float))])
            return vals[len(vals) // 2] if vals else None
        sector_stats[sec] = {
            "count": len(rows),
            "pe_median": med("pe"), "fwd_pe_median": med("fwd_pe"),
            "de_median": med("debt_to_equity"), "div_yield_median": med("dividend_yield"),
            "rev_cagr_median": med("revenue_cagr"), "operating_margin_median": med("operating_margin"),
            "roic_median": med("roic_pct"),
        }
    for r in fundamentals:
        st = sector_stats.get(r.get("sector") or "", {})
        r["sector_pe"] = st.get("pe_median")
        r["sector_fwd_pe"] = st.get("fwd_pe_median")
        r["sector_de"] = st.get("de_median")
        r["sector_div_yield"] = st.get("div_yield_median")

    write_json(os.path.join(WORK_DIR, "fundamentals.json"), {
        "generated": datetime.now(timezone.utc).isoformat(),
        "sector_stats": sector_stats,
        "stocks": fundamentals,
    })
    write_json(os.path.join(WORK_DIR, "technical.json"), {
        "generated": datetime.now(timezone.utc).isoformat(),
        "stocks": technical,
    })
    print(f"fundamentals/technical written ({round(time.time()-t0,1)}s)")

    # ---- 5. DCF inputs -------------------------------------------------------
    rf = None
    try:
        tnx = hist20.get("^TNX")
        if tnx is not None and "Close" in tnx.columns:
            rf = _r(float(tnx["Close"].dropna().iloc[-1]), 2)
    except Exception:
        rf = None
    dcf_stocks = {}
    for sym in tickers:
        p = probes.get(sym) or {}
        fin = p.get("financials") or {}
        lt = by_ticker[sym]
        price = _num(p.get("currentPrice")) or _num(p.get("regularMarketPrice")) or _num(lt.get("price"))
        mcap = _num(p.get("marketCap")) or _num(lt.get("marketCap"))
        shares = _num(fin.get("shares_diluted")) or _num(p.get("sharesOutstanding"))
        rev_ttm = _num(fin.get("revenue_ttm")) or _num(p.get("totalRevenue"))
        op_income = _num(fin.get("operating_income"))
        op_margin = (op_income / rev_ttm * 100) if op_income is not None and rev_ttm else _num(lt.get("operatingMargins"))
        fcf_med = _num(fin.get("fcf_median")) or _num(fin.get("fcf_ttm"))
        fcf_ttm = _num(fin.get("fcf_ttm")) or fcf_med
        fcf_margin = (fcf_ttm / rev_ttm * 100) if fcf_ttm is not None and rev_ttm else None
        beta = _num(p.get("beta"))
        cost_debt = None
        if fin.get("interest_expense") and fin.get("total_debt") and float(fin["total_debt"]) > 0:
            cost_debt = _clamp(abs(float(fin["interest_expense"])) / float(fin["total_debt"]) * 100, 2.0, 12.0)
        dcf_stocks[sym] = {
            "name": p.get("longName") or lt.get("longName") or sym,
            "sector": p.get("sector") or lt.get("sector"),
            "price": _r(price),
            "market_cap": mcap,
            "shares": shares,
            "revenue_ttm": _r(rev_ttm),
            "operating_margin": _r(op_margin, 2),
            "fcf_ttm": _r(fcf_ttm),
            "fcf_median": _r(fcf_med),
            "fcf_margin": _r(fcf_margin, 2),
            "revenue_cagr": _r(lt.get("revenue_cagr")),
            "revenue_growth": _r(lt.get("revenueGrowth")),
            "net_debt": _r(fin.get("net_debt")),
            "total_debt": _r(fin.get("total_debt")),
            "cash": _r(fin.get("cash")),
            "beta": _r(beta),
            "tax_rate": _r(fin.get("tax_rate"), 4),
            "interest_expense": _r(fin.get("interest_expense")),
            "cost_of_debt_pct": _r(cost_debt),
            "trailing_pe": _r(p.get("trailingPE")),
            "forward_pe": _r(p.get("forwardPE")),
            "ev_ebitda": None,
            "margin_of_safety_pct": _r(lt.get("margin_of_safety_pct")),
            "is_financial": bool(lt.get("is_financial")),
        }
    write_json(os.path.join(WORK_DIR, "dcf.json"), {
        "generated": datetime.now(timezone.utc).isoformat(),
        "risk_free_rate_pct": rf,
        "default_erp_pct": 4.5,
        "default_terminal_growth_pct": 2.5,
        "default_terminal_multiple": 18.0,
        "stocks": dcf_stocks,
    })

    # ---- 6. earnings briefs ---------------------------------------------------
    earnings_out = {}
    for sym in tickers:
        p = probes.get(sym) or {}
        ed = p.get("earnings_dates") or {}
        past = ed.get("past") or []
        # price reactions for the last 4 reported dates
        reactions = []
        df = hist20.get(sym)
        if df is not None and "Close" in df.columns and past:
            closes = df["Close"].dropna()
            dates = [ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts)[:10] for ts in closes.index]
            for item in past[:4]:
                edate = item["date"]
                i = None
                for j, d in enumerate(dates):
                    if d >= edate:
                        i = j
                        break
                if i is None or i < 1 or i >= len(closes) - 1:
                    continue
                prev = float(closes.iloc[i - 1]); cur = float(closes.iloc[i])
                d5 = (float(closes.iloc[i + 5]) / prev - 1) * 100 if i + 5 < len(closes) else None
                reactions.append({
                    "date": edate,
                    "day1_pct": round((cur / prev - 1) * 100, 2),
                    "day5_pct": None if d5 is None else round(d5, 2),
                    "surprise_pct": item.get("surprise_pct"),
                })
        eps = p.get("eps_estimate")
        rev_est = p.get("revenue_estimate")
        trend = p.get("eps_trend")
        earnings_out[sym] = {
            "name": p.get("longName") or by_ticker[sym].get("longName"),
            "next": ed.get("next"),
            "past": past[:4],
            "reactions": reactions,
            "eps_estimate": eps,
            "revenue_estimate": rev_est,
            "eps_trend": trend,
            "earnings_history": p.get("earnings_history"),
            "growth_estimates": p.get("growth_estimates"),
            "implied_move": p.get("implied_move"),
            "target_high": _r(p.get("targetHighPrice")),
            "target_low": _r(p.get("targetLowPrice")),
            "target_mean": _r(p.get("targetMeanPrice")),
            "recommendation_mean": _r(p.get("recommendationMean")),
            "recommendation_key": p.get("recommendationKey"),
            "analyst_count": p.get("numberOfAnalystOpinions"),
            "quarterly_revenue": p.get("quarterly_revenue"),
            "fundamental_score": by_ticker[sym].get("fundamental_score"),
            "verdict_key": by_ticker[sym].get("verdict_key"),
            "fwd_pe": _r(p.get("forwardPE")),
            "price": _r(p.get("currentPrice") or p.get("regularMarketPrice")),
        }
    write_json(os.path.join(WORK_DIR, "earnings.json"), {
        "generated": datetime.now(timezone.utc).isoformat(),
        "stocks": earnings_out,
    })

    # ---- 7. dividends ---------------------------------------------------------
    payers = []
    for r in fundamentals:
        ds = r.get("dividend_stats") or {}
        if ds.get("yield_pct") is None or ds.get("yield_pct", 0) <= 0:
            continue
        ds = dict(ds)
        ds.update({"ticker": r["ticker"], "name": r["name"], "sector": r["sector"],
                   "price": r["price"], "market_cap": r["market_cap"], "fcf_yield": r.get("fcf_yield"),
                   "roic_pct": r.get("roic_pct"), "fundamental_score": r.get("fundamental_score")})
        payers.append(ds)
    payers.sort(key=lambda x: -(x.get("safety_score") or 0))
    write_json(os.path.join(WORK_DIR, "dividends.json"), {
        "generated": datetime.now(timezone.utc).isoformat(),
        "payers": payers,
    })

    # ---- 8. sector landscapes --------------------------------------------------
    sectors_out = {}
    for sec in sectors:
        rows = [r for r in fundamentals if r.get("sector") == sec]
        rows.sort(key=lambda r: -(r.get("market_cap") or 0))
        top = rows[:7]
        members = []
        for r in top:
            p = probes.get(r["ticker"]) or {}
            fin = p.get("financials") or {}
            members.append({
                "ticker": r["ticker"], "name": r["name"], "market_cap": r["market_cap"],
                "revenue": r.get("revenue_ttm") or (_num((r.get("revenue_series") or [{}])[0].get("value")) if r.get("revenue_series") else None),
                "revenue_cagr": r.get("revenue_cagr"), "revenue_growth": r.get("revenue_growth"),
                "gross_margin": r.get("gross_margin"), "operating_margin": r.get("operating_margin"),
                "profit_margin": r.get("profit_margin"), "roic_pct": r.get("roic_pct"),
                "pe": r.get("pe"), "fwd_pe": r.get("fwd_pe"), "dividend_yield": r.get("dividend_yield"),
                "r_and_d_pct": r.get("r_and_d_pct"), "r_and_d_cagr": r.get("r_and_d_cagr"),
                "share_cagr_pct": r.get("share_cagr_pct"), "beta": r.get("beta"),
                "insider": r.get("insider"),
                "revenue_series": r.get("revenue_series"),
                "fundamental_score": r.get("fundamental_score"),
                "moat": r.get("moat"),
                "esg_note": None,
            })
        # market share trend within the tracked universe
        years = sorted({x["period"][:4] for m in members for x in (m.get("revenue_series") or [])})
        share_trend = {}
        if len(years) >= 2:
            for m in members:
                ser = {x["period"][:4]: x["value"] for x in (m.get("revenue_series") or [])}
                shares = []
                for y in years:
                    tot = sum(({x["period"][:4]: x["value"] for x in (mm.get("revenue_series") or [])}.get(y, 0) or 0) for mm in members)
                    if tot > 0 and y in ser and ser[y] is not None:
                        shares.append(ser[y] / tot * 100)
                if len(shares) >= 2:
                    share_trend[m["ticker"]] = round(shares[-1] - shares[0], 2)
        # moat pillars (proxies)
        for m in members:
            gm = m.get("gross_margin") or 0; om = m.get("operating_margin") or 0
            mc = m.get("market_cap") or 0; rc = m.get("revenue_cagr") or 0
            m["moat_pillars"] = {
                "brand": round(_clamp((gm - 15) / 50 * 100, 0, 100), 0),
                "cost": round(_clamp((om - 3) / 32 * 100, 0, 100), 0),
                "network": round(_clamp((_score(math.log10(mc), 9.5, 11.8) or 0) * 0.6 + _clamp(rc * 4, 0, 100) * 0.4, 0, 100), 0),
                "switching": round(_clamp((gm - 25) / 45 * 100 * 0.6 + _clamp(om * 2.5, 0, 100) * 0.4, 0, 100), 0),
                "note": "Computed proxies from margins, scale and growth - not an analyst moat score",
            }

        # sector threats (data-driven)
        med_fpe = sector_stats[sec].get("fwd_pe_median")
        spy_fpe = None
        threats = []
        if med_fpe and spy_fpe is None:
            # market forward PE from SPY price/earnings is not in our fields; use 21 as a long-run reference
            if med_fpe > 26:
                threats.append(f"Sector trades at {med_fpe:.0f}x forward earnings - multiple compression is the main risk")
        top3 = sum((m.get("market_cap") or 0) for m in members[:3])
        tot = sum((m.get("market_cap") or 0) for m in members)
        if tot > 0 and top3 / tot > 0.55:
            threats.append(f"Concentrated: top 3 names are {top3/tot*100:.0f}% of tracked sector market cap")
        revs = sorted([m.get("revenue_cagr") for m in members if m.get("revenue_cagr") is not None])
        if revs and revs[len(revs)//2] < 6:
            threats.append(f"Median revenue CAGR only {revs[len(revs)//2]:.1f}% - growth is scarce")
        margins = [m.get("operating_margin") for m in members if m.get("operating_margin") is not None]
        if margins and sum(margins)/len(margins) < 12:
            threats.append("Thin operating margins - limited room for cost shocks")
        if not threats:
            threats.append("No single dominant risk is visible in the tracked metrics; monitor earnings and guidance")
        # best pick
        def pick_score(m):
            fs = m.get("fundamental_score")
            return (fs if fs is not None else 50) + (m.get("moat") or {}).get("score", 50) * 0.1
        best = max(members, key=pick_score) if members else None
        # SWOT for top 2
        swot = []
        for m in members[:2]:
            r = next((x for x in rows if x["ticker"] == m["ticker"]), {})
            swot.append({
                "ticker": m["ticker"],
                "strengths": (r.get("strengths") or [])[:3],
                "weaknesses": (r.get("risks") or [])[:3],
                "opportunities": [
                    f"Revenue CAGR {m['revenue_cagr']:.1f}% with {m['operating_margin']:.0f}% operating margin" if m.get("revenue_cagr") is not None and m.get("operating_margin") is not None else "Growth data limited",
                ],
                "threats": threats[:2],
            })
        catalysts = [{"ticker": m["ticker"], "date": next((r.get("earnings_date") for r in rows if r["ticker"] == m["ticker"]), None)}
                     for m in members[:3]]
        sectors_out[sec] = {
            "count": len(rows),
            "members": members,
            "share_trend_pp": share_trend,
            "threats": threats,
            "swot": swot,
            "best_pick": {"ticker": best["ticker"], "name": best["name"],
                          "rationale": f"Highest combined fundamental score ({best.get('fundamental_score')}) and moat proxy ({(best.get('moat') or {}).get('rating')}) in the tracked {sec} universe."} if best else None,
            "catalysts": [c for c in catalysts if c.get("date")],
            "metrics": sector_stats.get(sec),
        }
    write_json(os.path.join(WORK_DIR, "sectors.json"), {
        "generated": datetime.now(timezone.utc).isoformat(),
        "sectors": sectors_out,
        "note": "Coverage is limited to the companies tracked in this dashboard's universe.",
    })

    # ---- 9. patterns ------------------------------------------------------------
    # benchmark returns for sector-rotation correlation
    def aligned_returns(df):
        c = df["Close"].dropna()
        r = c.pct_change().dropna()
        return r.iloc[-252:]

    bench_ret = {}
    for b in ["SPY", "TLT", "GLD", "^GSPC"] + list(SECTOR_ETFS.values()):
        df = hist20.get(b)
        if df is not None and "Close" in df.columns:
            bench_ret[b] = aligned_returns(df)

    patterns_out = {}
    for sym in tickers:
        df = hist20.get(sym)
        if df is None or "Close" not in df.columns:
            patterns_out[sym] = {"error": "no data"}
            continue
        c = df["Close"].dropna()
        season = pa.monthly_seasonality(c)
        weekday = pa.weekday_pattern(c)
        fomc_re = pa.event_reactions(c, macro.get("fomc", []))
        cpi_re = pa.event_reactions(c, macro.get("cpi", []))
        pead = pa.post_earnings_reaction(c, [x["date"] for x in ((probes.get(sym) or {}).get("earnings_dates") or {}).get("past", [])[:4]])
        # correlation to SPY & sector ETF
        r_self = aligned_returns(df)
        corr = {}
        for bname, br in bench_ret.items():
            try:
                joined = pd.concat([r_self, br], axis=1, join="inner").dropna()
                if len(joined) >= 40:
                    corr[bname] = round(float(joined.iloc[:, 0].corr(joined.iloc[:, 1])), 2)
            except Exception:
                pass
        sec_etf = SECTOR_ETFS.get(by_ticker[sym].get("sector"))
        p = probes.get(sym) or {}
        ins = p.get("insider") or {}
        sh = p.get("short") or {}
        # squeeze score 0-100
        sq_parts = []
        spf = sh.get("short_pct_float")
        if spf is not None:
            sq_parts.append(_clamp(spf / 20 * 100, 0, 100))
        dtc = sh.get("days_to_cover")
        if dtc is not None:
            sq_parts.append(_clamp(dtc / 10 * 100, 0, 100))
        if spf is not None:
            sq_parts.append(_clamp((sh.get("shares_short_change_pct") or 0) / 20 * 100 + 50, 0, 100))
        squeeze = round(sum(sq_parts) / len(sq_parts), 0) if sq_parts else None
        # statistical edge notes (t-stats on the seasonality / weekday / event data)
        notes = []
        if season:
            m = season["best"]
            if m and m.get("years", 0) >= 10:
                notes.append({"label": f"Best month: month {m['month']}",
                              "stat": f"mean {m['mean_pct']:+.2f}%, win rate {m['win_rate_pct']:.0f}% over {m['years']} years",
                              "n": m["years"]})
        if weekday:
            d = weekday["best"]
            if d and d.get("samples", 0) >= 20:
                notes.append({"label": f"Best weekday: {d['day']}",
                              "stat": f"mean {d['mean_pct']:+.3f}%, win rate {d['win_rate_pct']:.0f}% over {d['samples']} sessions",
                              "n": d["samples"]})
        if fomc_re and fomc_re.get("events", 0) >= 10:
            notes.append({"label": "FOMC day reaction",
                          "stat": f"mean {fomc_re['day_mean_pct']:+.2f}%, win rate {fomc_re['day_win_rate_pct']:.0f}% over {fomc_re['events']} decisions",
                          "n": fomc_re["events"]})
        if cpi_re and cpi_re.get("events", 0) >= 10:
            notes.append({"label": "CPI day reaction",
                          "stat": f"mean {cpi_re['day_mean_pct']:+.2f}%, win rate {cpi_re['day_win_rate_pct']:.0f}% over {cpi_re['events']} releases",
                          "n": cpi_re["events"]})
        patterns_out[sym] = {
            "seasonality": season,
            "weekday": weekday,
            "fomc": fomc_re,
            "cpi": cpi_re,
            "pead": pead,
            "insider": ins,
            "institutional": p.get("institutional"),
            "short": sh,
            "squeeze_score": squeeze,
            "options": p.get("options"),
            "correlations": {"spy": corr.get("SPY"), "tlt": corr.get("TLT"), "gld": corr.get("GLD"),
                             "sector_etf": corr.get(sec_etf) if sec_etf else None,
                             "sector_etf_ticker": sec_etf},
            "edge_notes": notes,
            "market_cap": by_ticker[sym].get("marketCap"),
            # lookback-capable series (client slices by 1/3/5/10y)
            "monthly_returns": pa.monthly_return_series(c),
            "weekday_by_year": pa.weekday_by_year(c),
            "fomc_days": pa.event_day_returns(c, macro.get("fomc", [])),
            "cpi_days": pa.event_day_returns(c, macro.get("cpi", [])),
        }
    write_json(os.path.join(WORK_DIR, "patterns.json"), {
        "generated": datetime.now(timezone.utc).isoformat(),
        "events": {"fomc": macro.get("fomc"), "cpi": macro.get("cpi")},
        "stocks": patterns_out,
    })

    # ---- 10. market.json: ETFs + macro -------------------------------------------
    etf_tickers = [t for t, _, _ in PORTFOLIO_ETFS]
    hist_etf = batch_close(etf_tickers, "15y")
    etfs = []
    for tkr, name, cat in PORTFOLIO_ETFS:
        df = hist_etf.get(tkr)
        if df is None or "Close" not in df.columns:
            continue
        c = df["Close"].dropna()
        ar = annual_returns(c)
        worst = min(ar.values()) if ar else None
        best = max(ar.values()) if ar else None
        etfs.append({
            "ticker": tkr, "name": name, "category": cat,
            "price": _r(float(c.iloc[-1])),
            "cagr_10y": cagr_over(c, 10) or cagr_over(c, 15) or cagr_over(c, 5),
            "cagr_15y": cagr_over(c, 15),
            "vol_pct": ann_vol(c),
            "max_drawdown_pct": max_drawdown_series(c),
            "worst_year_pct": worst, "best_year_pct": best,
            "annual_returns": ar,
            "years": len(ar),
        })
    write_json(os.path.join(WORK_DIR, "market.json"), {
        "generated": datetime.now(timezone.utc).isoformat(),
        "macro": {"fomc": macro.get("fomc"), "cpi": macro.get("cpi"),
                  "years": years, "complete": macro.get("complete")},
        "sector_etfs": SECTOR_ETFS,
        "risk_free_rate_pct": rf,
        "etfs": etfs,
    })

    # ---- 11. returns.json for correlation ----------------------------------------
    all_ret_tickers = list(dict.fromkeys(tickers + etf_tickers + ["SPY", "TLT", "GLD", "QQQ", "IWM"]))
    ret_map = {}
    dates = None
    for sym in all_ret_tickers:
        df = hist20.get(sym)
        if df is None:
            df = hist_etf.get(sym)
        if df is None or "Close" not in df.columns:
            continue
        c = df["Close"].dropna()
        if len(c) < 60:
            continue
        r = c.pct_change().dropna().iloc[-252:] * 100
        d = [ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts)[:10] for ts in r.index]
        if dates is None:
            dates = d
        ret_map[sym] = {"dates": d, "r": [round(float(x), 3) for x in r.values]}
    # align: store per-ticker dates+values (simple, slightly larger, robust)
    write_json(os.path.join(WORK_DIR, "returns.json"), {
        "generated": datetime.now(timezone.utc).isoformat(),
        "series": ret_map,
    })

    # ---- completeness guard: never promote a degraded snapshot -----------------
    problems = []
    if len(tickers) >= 10:
        tech_ok = sum(1 for v in technical.values() if v and "error" not in v)
        if tech_ok < len(tickers) * 0.8:
            problems.append(f"technical reports {tech_ok}/{len(tickers)}")
        with_rev = sum(1 for r in fundamentals if r.get("revenue_ttm"))
        if with_rev < len(tickers) * 0.8:
            problems.append(f"revenue data {with_rev}/{len(tickers)}")
        with_fcf = sum(1 for r in dcf_stocks.values() if r.get("fcf_ttm"))
        if with_fcf < len(tickers) * 0.6:
            problems.append(f"fcf data {with_fcf}/{len(tickers)}")
        if len(etfs) < 10:
            problems.append(f"etf data {len(etfs)}")
    if problems:
        print("INCOMPLETE SNAPSHOT - keeping previous data: " + ", ".join(problems))
        raise SystemExit(2)

    # A debug run (--limit) must never replace the real snapshot: its files stay
    # in the staging folder for inspection only.
    if limit:
        print(f"debug run (limit={limit}): staging only, live snapshot untouched")
        return

    # promote staging files into OUT_DIR atomically per file
    for name in sorted(os.listdir(STAGE_DIR)):
        if not name.endswith(".json"):
            continue
        os.replace(os.path.join(STAGE_DIR, name), os.path.join(OUT_DIR, name))
    write_json(os.path.join(OUT_DIR, "_stamp.json"), {"generated_unix": int(time.time())})
    print(f"research build complete in {round(time.time()-t0,1)}s")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--limit", type=int, default=None, help="debug: only first N tickers")
    args = ap.parse_args()
    if not args.force and not args.limit and is_fresh():
        print("research snapshot fresh; skipping")
        return
    build(limit=args.limit)


if __name__ == "__main__":
    main()
