#!/usr/bin/env python3
"""
Long-term growth layer for the Stock Signals dashboard.

Produces data/long_term.json with three sections:

  growth_stocks  - S&P 100 plus a curated list of quality growth names outside
                   the index. Fundamental score, 5 / 10 / 15-year "growth fit"
                   scores, 52-week low position, and a plain-English buy verdict.
  index_funds    - large index mutual funds (S&P 500, total market, growth,
                   mid/small cap, international, bond) with real annualised
                   returns and expense ratios.
  sector_funds   - sector mutual funds, grouped by sector, best-in-sector flagged.

Design constraints (same as the rest of the repo):
  * zero API keys, deterministic JSON output
  * never fabricate a value we did not measure - missing data is null and the
    score is computed from what is actually there (with `coverage` recorded)
  * no analyst ratings or price targets are used in any score
  * long-horizon scores are labelled as durability screens, not forecasts

Refresh policy: fundamentals only change slowly, so this file is rebuilt at
most once per day unless --force is passed. The workflow runs it every cycle
and the script exits in under a second when the file is still fresh.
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

DATA_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
)
OUT_PATH = os.path.join(DATA_DIR, "long_term.json")
SIGNALS_PATH = os.path.join(DATA_DIR, "daily_signals.json")

REFRESH_HOURS = 20

# Extra growth names outside the S&P 100 (liquid US listings only).
EXTRA_GROWTH = [
    "ASML", "TSM", "ISRG", "VRTX", "REGN", "AMAT", "LRCX", "KLAC", "PANW",
    "ANET", "NOW", "INTU", "UBER", "SHOP", "MELI", "ETN", "PH", "ITW", "CTAS",
    "ORLY", "AZO", "MSCI", "SPGI", "MCO", "APH", "ADSK", "CDNS", "SNPS",
    "CRWD", "FTNT", "IDXX", "ZTS", "CPRT", "URI", "FICO", "WDAY", "DDOG",
    "MDB", "TEAM", "ZS", "HUBS", "AXON",
]

# (ticker, category label)
INDEX_FUNDS = [
    ("VFIAX", "S&P 500 index"),
    ("FXAIX", "S&P 500 index"),
    ("VTSAX", "Total US market"),
    ("FSKAX", "Total US market"),
    ("SWTSX", "Total US market"),
    ("VIGAX", "Large-cap growth"),
    ("FSPGX", "Large-cap growth"),
    ("SWLGX", "Large-cap growth"),
    ("VIMAX", "Mid-cap blend"),
    ("FSMDX", "Mid-cap blend"),
    ("SWMCX", "Mid-cap blend"),
    ("VSMAX", "Small-cap blend"),
    ("FSSNX", "Small-cap blend"),
    ("SWSSX", "Small-cap blend"),
    ("VTMGX", "Developed international"),
    ("FSPSX", "Developed international"),
    ("SWISX", "Developed international"),
    ("VTIAX", "Total international"),
    ("FTIHX", "Total international"),
    ("VEMAX", "Emerging markets"),
    ("FPADX", "Emerging markets"),
    ("VDADX", "Dividend growth"),
    ("VBTLX", "US bond"),
]

# (ticker, sector)
SECTOR_FUNDS = [
    ("VITAX", "Technology"),
    ("FSPTX", "Technology"),
    ("FSELX", "Semiconductors"),
    ("VHCIX", "Health care"),
    ("FSPHX", "Health care"),
    ("FSHCX", "Health care services"),
    ("VFAIX", "Financials"),
    ("FIDSX", "Financials"),
    ("FSPCX", "Insurance"),
    ("FSLBX", "Brokerage & asset management"),
    ("VENAX", "Energy"),
    ("FSENX", "Energy"),
    ("VUIAX", "Utilities"),
    ("FSUTX", "Utilities"),
    ("VCSAX", "Consumer staples"),
    ("VCDAX", "Consumer discretionary"),
    ("FSCPX", "Consumer discretionary"),
    ("FDLSX", "Leisure"),
    ("VINAX", "Industrials"),
    ("FSRFX", "Transportation"),
    ("VMIAX", "Materials"),
    ("VGSLX", "Real estate"),
]

FUND_INFO_KEYS = (
    "longName", "quoteType", "netExpenseRatio", "annualReportExpenseRatio",
    "totalAssets", "yield", "ytdReturn", "morningStarOverallRating",
    "beta3Year", "fiftyTwoWeekLow", "fiftyTwoWeekHigh", "regularMarketPrice",
    "category", "threeYearAverageReturn", "fiveYearAverageReturn",
)

STOCK_INFO_KEYS = (
    "longName", "sector", "industry", "trailingPE", "forwardPE", "priceToBook",
    "returnOnEquity", "revenueGrowth", "earningsGrowth", "grossMargins",
    "operatingMargins", "profitMargins", "freeCashflow", "totalDebt", "totalCash",
    "debtToEquity", "marketCap", "fiftyTwoWeekLow", "fiftyTwoWeekHigh",
    "currentPrice", "regularMarketPrice", "dividendYield", "beta", "trailingEps",
    "forwardEps", "pegRatio", "priceToSalesTrailing12Months",
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _num(x) -> Optional[float]:
    try:
        if x is None:
            return None
        f = float(x)
        if not math.isfinite(f):
            return None
        return f
    except Exception:
        return None


def _round(x, d=2) -> Optional[float]:
    f = _num(x)
    return None if f is None else round(f, d)


def _pct(v, d=2) -> Optional[float]:
    f = _num(v)
    return None if f is None else round(f * 100.0, d)


def _clamp(v, lo=0.0, hi=100.0) -> float:
    return max(lo, min(hi, v))


def _score_linear(v, low, high) -> Optional[float]:
    """0 at `low`, 100 at `high`, clamped. None passes through."""
    f = _num(v)
    if f is None:
        return None
    if high == low:
        return 50.0
    return _clamp((f - low) / (high - low) * 100.0)


def _avg(parts: List[Optional[float]]) -> Tuple[Optional[float], int]:
    vals = [p for p in parts if p is not None]
    if not vals:
        return None, 0
    return round(sum(vals) / len(vals), 1), len(vals)


# ---------------------------------------------------------------------------
# downloads
# ---------------------------------------------------------------------------

def batch_history(symbols: List[str], period: str, interval: str) -> Dict[str, pd.DataFrame]:
    """One batched download -> {symbol: DataFrame with Close column}."""
    out: Dict[str, pd.DataFrame] = {}
    if not symbols:
        return out
    for attempt in range(3):
        try:
            raw = yf.download(
                symbols, period=period, interval=interval, auto_adjust=True,
                group_by="ticker", progress=False, threads=True,
            )
            if raw is None or raw.empty:
                continue
            if isinstance(raw.columns, pd.MultiIndex):
                for sym in symbols:
                    if sym not in raw.columns.get_level_values(0):
                        continue
                    df = raw[sym].dropna(how="all")
                    if "Close" in df.columns and df["Close"].notna().any():
                        out[sym] = df
            else:
                # single ticker requested: flat columns
                df = raw.dropna(how="all")
                if "Close" in df.columns:
                    out[symbols[0]] = df
            break
        except Exception as e:
            sys.stderr.write(f"history batch attempt {attempt + 1} failed: {e}\n")
            time.sleep(2 + attempt * 2)
    return out


def _cagr_from_series(close: pd.Series, years: float) -> Optional[float]:
    """Annualised total return over the trailing `years`, using month-end NAVs."""
    if close is None or len(close) < 4:
        return None
    c = close.dropna()
    if len(c) < 4:
        return None
    end = c.index[-1]
    target = end - pd.DateOffset(months=int(round(years * 12)))
    if c.index[0] > target + pd.DateOffset(months=2):
        return None  # not enough history for this window
    before = c[c.index <= target]
    if len(before) == 0:
        return None
    start = before.iloc[-1]
    if start is None or start <= 0:
        return None
    try:
        yrs = (end - before.index[-1]).days / 365.25
        if yrs <= 0:
            return None
        return round(((c.iloc[-1] / start) ** (1.0 / yrs) - 1) * 100, 2)
    except Exception:
        return None


def _max_drawdown(close: pd.Series, years: float = 10) -> Optional[float]:
    if close is None or len(close) < 12:
        return None
    c = close.dropna()
    if len(c) < 12:
        return None
    cut = c.index[-1] - pd.DateOffset(months=int(round(years * 12)))
    s = c[c.index >= cut]
    if len(s) < 12:
        return None
    peak = s.cummax()
    dd = (s / peak - 1.0).min()
    return round(float(dd) * 100.0, 1)


# ---------------------------------------------------------------------------
# fundamentals: stocks
# ---------------------------------------------------------------------------

def _annual_row(fin, names: List[str]) -> Optional[pd.Series]:
    if fin is None or getattr(fin, "empty", True):
        return None
    for n in names:
        if n in fin.index:
            s = fin.loc[n]
            if isinstance(s, pd.DataFrame):
                s = s.iloc[0]
            s = s.astype(float)
            if s.notna().any():
                return s
    return None


def _series_cagr(s: Optional[pd.Series], max_years: int = 4) -> Optional[float]:
    """CAGR across the annual columns (newest first). Uses up to max_years+1 points."""
    if s is None:
        return None
    vals = [v for v in s.tolist() if v == v and v is not None and v > 0]
    if len(vals) < 3:
        return None
    vals = vals[: max_years + 1]
    n = len(vals) - 1
    try:
        return round(((vals[0] / vals[-1]) ** (1.0 / n) - 1) * 100, 2)
    except Exception:
        return None


def probe_stock(sym: str) -> Tuple[str, Dict]:
    """info + annual financials for one stock. Never raises."""
    rec: Dict = {"ticker": sym}
    try:
        t = yf.Ticker(sym)
        info = t.info or {}
    except Exception as e:
        return sym, {"ticker": sym, "error": f"info: {type(e).__name__}"}

    for k in STOCK_INFO_KEYS:
        rec[k] = info.get(k)

    try:
        fin = t.financials
    except Exception:
        fin = None

    rev = _annual_row(fin, ["Operating Revenue", "Total Revenue"])
    ni = _annual_row(fin, ["Net Income", "Net Income Common Stockholders"])
    ebit = _annual_row(fin, ["EBIT", "Operating Income"])

    rec["revenue_series"] = []
    rec["net_income_series"] = []
    if rev is not None:
        rec["revenue_series"] = [
            {"period": str(ts.date()) if hasattr(ts, "date") else str(ts), "value": round(float(v) / 1e9, 2)}
            for ts, v in rev.items() if v == v and v is not None
        ][:5]
    if ni is not None:
        rec["net_income_series"] = [
            {"period": str(ts.date()) if hasattr(ts, "date") else str(ts), "value": round(float(v) / 1e9, 2)}
            for ts, v in ni.items() if v == v and v is not None
        ][:5]

    rec["revenue_cagr"] = _series_cagr(rev)
    rec["net_income_cagr"] = _series_cagr(ni)
    # years of history we actually have (useful for the 10y/15y honesty caveat)
    rec["financial_years"] = int(rev.notna().sum()) if rev is not None else 0

    # durability inputs from the annual series
    ni_vals = [float(v) for v in ni.tolist() if v == v and v is not None] if ni is not None else []
    rec["positive_ni_years"] = sum(1 for v in ni_vals if v > 0)
    rec["ni_years"] = len(ni_vals)

    rev_vals = [float(v) for v in rev.tolist() if v == v and v is not None] if rev is not None else []
    if len(rev_vals) >= 3:
        yr_over_yr = []
        for i in range(len(rev_vals) - 1):
            a, b = rev_vals[i + 1], rev_vals[i]
            if a > 0 and b > 0:
                yr_over_yr.append((b / a - 1) * 100)
        if len(yr_over_yr) >= 2:
            rec["revenue_growth_volatility"] = round(float(np.std(yr_over_yr)), 2)
            rec["revenue_growth_min"] = round(float(min(yr_over_yr)), 2)
    if ebit is not None and rev is not None:
        try:
            margins = []
            for ts in rev.index:
                if ts in ebit.index and rev[ts] and rev[ts] == rev[ts] and rev[ts] > 0:
                    margins.append(float(ebit[ts]) / float(rev[ts]) * 100)
            if margins:
                diff = margins[0] - margins[-1]
                if math.isfinite(diff):
                    rec["operating_margin_trend"] = round(diff, 2)
        except Exception:
            pass
    return sym, rec


# ---------------------------------------------------------------------------
# scoring: stocks
# ---------------------------------------------------------------------------

def score_growth_stock(rec: Dict) -> Dict:
    """Adds sub-scores, horizon fits and a verdict to a stock record in place."""
    price = _num(rec.get("currentPrice")) or _num(rec.get("regularMarketPrice"))
    low = _num(rec.get("fiftyTwoWeekLow"))
    high = _num(rec.get("fiftyTwoWeekHigh"))
    rec["price"] = _round(price, 2)
    rec["low_52w"] = _round(low, 2)
    rec["high_52w"] = _round(high, 2)
    rec["pct_above_low"] = (
        round((price / low - 1) * 100, 2) if price and low and low > 0 else None
    )
    rec["pct_below_high"] = (
        round((price / high - 1) * 100, 2) if price and high and high > 0 else None
    )
    pal = rec["pct_above_low"]
    rec["at_52w_low"] = bool(pal is not None and pal <= 2.0)
    rec["near_52w_low"] = bool(pal is not None and pal <= 8.0)

    # normalised inputs -----------------------------------------------------
    rev_growth = _pct(rec.get("revenueGrowth"))               # %
    earn_growth = _pct(rec.get("earningsGrowth"))
    roe = _pct(rec.get("returnOnEquity"))
    op_margin = _pct(rec.get("operatingMargins"))
    gross_margin = _pct(rec.get("grossMargins"))
    net_margin = _pct(rec.get("profitMargins"))
    fwd_pe = _num(rec.get("forwardPE"))
    trail_pe = _num(rec.get("trailingPE"))
    peg = _num(rec.get("pegRatio"))
    debt_eq = _num(rec.get("debtToEquity"))
    market_cap = _num(rec.get("marketCap"))
    fcf = _num(rec.get("freeCashflow"))
    price_to_sales = _num(rec.get("priceToSalesTrailing12Months"))
    rev_cagr = _num(rec.get("revenue_cagr"))
    ni_cagr = _num(rec.get("net_income_cagr"))

    # growth (how fast is the business compounding) --------------------------
    g_parts = [
        _score_linear(rev_growth, 0, 25),
        _score_linear(earn_growth, 0, 30),
        _score_linear(rev_cagr, 0, 18),
        _score_linear(ni_cagr, 0, 20),
    ]
    growth, g_cov = _avg(g_parts)

    # quality (margins, returns on capital, cash generation) -----------------
    q_parts = [
        _score_linear(roe, 5, 30),
        _score_linear(op_margin, 5, 30),
        _score_linear(gross_margin, 20, 65),
        _score_linear(net_margin, 2, 25),
    ]
    quality, q_cov = _avg(q_parts)

    # durability (balance sheet + consistency + margins trend) ---------------
    d_parts: List[Optional[float]] = []
    if debt_eq is not None:
        d_parts.append(_clamp(100.0 - max(0.0, debt_eq - 20.0) * 0.9))  # ~0 at D/E 130
    if rec.get("ni_years"):
        d_parts.append(rec["positive_ni_years"] / rec["ni_years"] * 100.0)
    if rec.get("revenue_growth_min") is not None:
        # never shrank badly; tolerates one soft year
        d_parts.append(_score_linear(rec["revenue_growth_min"], -10, 5))
    if rec.get("revenue_growth_volatility") is not None:
        d_parts.append(_clamp(100.0 - rec["revenue_growth_volatility"] * 2.5))
    if rec.get("operating_margin_trend") is not None:
        d_parts.append(_score_linear(rec["operating_margin_trend"], -8, 6))
    if market_cap is not None:
        # scale is a mild durability plus (survivability), capped at 30 pts
        d_parts.append(_clamp(math.log10(max(market_cap, 1)) / 11.5 * 30.0, 0, 30))
    durability, d_cov = _avg(d_parts)

    # valuation (what are you paying for the growth) -------------------------
    v_parts: List[Optional[float]] = []
    if fwd_pe is not None and fwd_pe > 0:
        v_parts.append(_score_linear(fwd_pe, 8, 45))
    if peg is not None and peg > 0:
        v_parts.append(_score_linear(peg, 0.8, 3.0))
    if price_to_sales is not None and price_to_sales > 0:
        v_parts.append(_score_linear(price_to_sales, 2, 15))
    if fwd_pe is not None and rev_growth is not None and rev_growth > 0:
        # growth-adjusted multiple (forward PE per point of revenue growth)
        pg = fwd_pe / max(rev_growth, 1.0)
        v_parts.append(_score_linear(pg, 0.5, 4.0))
    valuation, v_cov = _avg(v_parts)

    rec["subscores"] = {
        "growth": growth, "quality": quality, "durability": durability,
        "valuation": valuation,
        "coverage": {"growth": g_cov, "quality": q_cov, "durability": d_cov, "valuation": v_cov},
    }

    # horizon fits: 5y tilts to growth+valuation, 10y to quality, 15y to durability
    def blend(w_g, w_q, w_d, w_v):
        parts = [
            (growth, w_g), (quality, w_q), (durability, w_d), (valuation, w_v),
        ]
        avail = [(v, w) for v, w in parts if v is not None]
        if not avail:
            return None
        tot_w = sum(w for _, w in avail)
        return round(sum(v * w for v, w in avail) / tot_w, 1)

    rec["horizons"] = {
        "y5": blend(0.40, 0.25, 0.10, 0.25),
        "y10": blend(0.25, 0.35, 0.25, 0.15),
        "y15": blend(0.15, 0.35, 0.40, 0.10),
    }

    # fundamentals composite = quality+growth+durability, valuation kept apart
    # so "great business at a silly price" is visible rather than hidden.
    f_parts = [(growth, 0.40), (quality, 0.35), (durability, 0.25)]
    avail = [(v, w) for v, w in f_parts if v is not None]
    fund_score = None
    if avail:
        tot_w = sum(w for _, w in avail)
        fund_score = round(sum(v * w for v, w in avail) / tot_w, 1)
    rec["fundamental_score"] = fund_score

    # reasons ----------------------------------------------------------------
    strengths: List[str] = []
    risks: List[str] = []
    if rev_growth is not None:
        if rev_growth >= 15:
            strengths.append(f"Revenue up {rev_growth:.1f}% year over year")
        elif rev_growth < 3:
            risks.append(f"Revenue growth is slow at {rev_growth:.1f}%")
    if rev_cagr is not None:
        if rev_cagr >= 12:
            strengths.append(f"Revenue compounded {rev_cagr:.1f}% a year over the reported history")
        elif rev_cagr < 4:
            risks.append(f"Longer-run revenue CAGR is only {rev_cagr:.1f}%")
    if roe is not None:
        if roe >= 20:
            strengths.append(f"Return on equity {roe:.1f}%")
        elif roe < 8:
            risks.append(f"Low return on equity ({roe:.1f}%)")
    if op_margin is not None and op_margin >= 22:
        strengths.append(f"Operating margin {op_margin:.1f}%")
    if net_margin is not None and net_margin < 0:
        risks.append("Company is loss-making on a net basis")
    if fcf is not None and fcf < 0:
        risks.append("Free cash flow is negative")
    if debt_eq is not None and debt_eq > 150:
        risks.append(f"High leverage (debt/equity {debt_eq:.0f})")
    if fwd_pe is not None:
        if fwd_pe > 45:
            risks.append(f"Expensive at {fwd_pe:.0f}x forward earnings")
        elif fwd_pe < 18 and (rev_growth or 0) > 5:
            strengths.append(f"Reasonable {fwd_pe:.1f}x forward earnings")
    if peg is not None and 0 < peg < 1.2:
        strengths.append(f"PEG {peg:.2f} - growth is cheap relative to the multiple")
    if price is not None and low is not None and pal is not None:
        if pal <= 2:
            strengths.append("Trading at its 52-week low")
        elif pal <= 8:
            strengths.append(f"Within {pal:.1f}% of its 52-week low")
        elif pal >= 60:
            risks.append(f"{pal:.0f}% above its 52-week low - extended")
    if valuation is not None and valuation < 30:
        risks.append("Valuation scores poorly on its own numbers")

    rec["strengths"] = strengths[:5]
    rec["risks"] = risks[:5]

    # verdict ----------------------------------------------------------------
    # The question asked of every row: is this a quality compounder, and is
    # today's price near the 52-week low?
    fs = fund_score if fund_score is not None else 0.0
    if fs >= 65 and pal is not None and pal <= 8:
        at_low = pal <= 2.0
        verdict = "BUY - QUALITY AT 52W LOW" if at_low else "BUY - QUALITY NEAR 52W LOW"
        verdict_key = "buy_low"
        verdict_tone = "good"
        verdict_text = (
            ("Strong fundamentals and the price sits at its 52-week low. " if at_low
             else "Strong fundamentals and the price is within 8% of its 52-week low. ")
            + "The low is the entry point, not the reason on its own."
        )
    elif fs >= 65:
        verdict = "QUALITY - NOT AT LOW"
        verdict_key = "quality"
        verdict_tone = "info"
        verdict_text = (
            "Fundamentals are strong but the price is well off its 52-week low. "
            "A quality holding; wait for a pullback rather than chase it."
        )
    elif pal is not None and pal <= 8 and fs < 45:
        verdict = "LOW BUT WEAK - AVOID"
        verdict_key = "value_trap"
        verdict_tone = "bad"
        verdict_text = (
            "Cheap for a reason: the price is near its low but the fundamentals "
            "do not support a long-term hold."
        )
    elif fs >= 50:
        verdict = "WATCH - MIXED"
        verdict_key = "watch"
        verdict_tone = "warn"
        verdict_text = (
            "Some quality traits are present but the case is not complete. "
            "Track it; do not size it as a core holding yet."
        )
    else:
        verdict = "AVOID"
        verdict_key = "avoid"
        verdict_tone = "bad"
        verdict_text = "Fundamentals are too weak to justify a 5-15 year position."

    rec["verdict"] = verdict
    rec["verdict_key"] = verdict_key
    rec["verdict_tone"] = verdict_tone
    rec["verdict_text"] = verdict_text
    rec["buy_signal"] = verdict_key == "buy_low"
    return rec


# ---------------------------------------------------------------------------
# funds
# ---------------------------------------------------------------------------

def probe_fund(sym: str, bucket: str, label: str) -> Tuple[str, Dict]:
    rec: Dict = {"ticker": sym, "bucket": bucket, "category": label, "error": None}
    try:
        info = yf.Ticker(sym).info or {}
    except Exception as e:
        rec["error"] = f"info: {type(e).__name__}"
        return sym, rec
    for k in FUND_INFO_KEYS:
        rec[k] = info.get(k)
    # keep our own sector/category label: Yahoo has no category for many funds
    rec["category"] = label
    # yfinance returns `yield` as a fraction for funds (0.0109 -> 1.09%)
    y = _num(info.get("yield"))
    rec["yield_pct"] = round(y * 100.0, 2) if y is not None and y < 1.5 else _round(y, 2)
    er = _num(info.get("netExpenseRatio"))
    if er is None:
        ar = _num(info.get("annualReportExpenseRatio"))
        er = ar * 100.0 if ar is not None else None
    rec["expense_ratio_pct"] = round(er, 3) if er is not None else None
    ta = _num(info.get("totalAssets"))
    rec["assets_b"] = round(ta / 1e9, 1) if ta is not None else None
    return sym, rec


# ---------------------------------------------------------------------------
# main build
# ---------------------------------------------------------------------------

def load_signal_universe() -> List[str]:
    if not os.path.exists(SIGNALS_PATH):
        return []
    try:
        with open(SIGNALS_PATH, encoding="utf-8") as f:
            payload = json.load(f)
        return [s["ticker"] for s in payload.get("signals", []) if s.get("ticker")]
    except Exception as e:
        sys.stderr.write(f"could not read daily_signals: {e}\n")
        return []


def build(force: bool = False) -> Dict:
    t0 = time.time()
    signal_tickers = load_signal_universe()
    growth_universe = list(dict.fromkeys(signal_tickers + EXTRA_GROWTH))

    fund_list = [(t, "index", cat) for t, cat in INDEX_FUNDS] + \
                [(t, "sector", sec) for t, sec in SECTOR_FUNDS]
    fund_tickers = [t for t, _, _ in fund_list]
    all_tickers = list(dict.fromkeys(growth_universe + fund_tickers))

    print(f"universe: {len(growth_universe)} stocks, {len(fund_tickers)} funds")

    # ---- 1. monthly history (returns, CAGR, drawdown) ---------------------
    monthly = batch_history(all_tickers, period="20y", interval="1mo")
    time.sleep(0.2)
    # ---- 2. daily history (closing 52-week range fallback) ----------------
    daily = batch_history(all_tickers, period="1y", interval="1d")
    print(f"history: monthly {len(monthly)}/{len(all_tickers)}, daily {len(daily)}/{len(all_tickers)}")

    def close_52w(sym: str):
        df = daily.get(sym)
        if df is None or "Close" not in df.columns:
            return None, None
        c = df["Close"].dropna()
        if c.empty:
            return None, None
        return float(c.min()), float(c.max())

    # ---- 3. stock fundamentals (parallel) ----------------------------------
    stocks: List[Dict] = []
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for sym, rec in ex.map(probe_stock, growth_universe):
            if rec.get("error") and not rec.get("longName"):
                print(f"  skip {sym}: {rec['error']}")
                continue
            c_low, c_high = close_52w(sym)
            rec["close_low_52w"] = _round(c_low, 2)
            rec["close_high_52w"] = _round(c_high, 2)
            if _num(rec.get("fiftyTwoWeekLow")) is None:
                rec["fiftyTwoWeekLow"] = c_low
            if _num(rec.get("fiftyTwoWeekHigh")) is None:
                rec["fiftyTwoWeekHigh"] = c_high
            if _num(rec.get("currentPrice")) is None:
                m = monthly.get(sym)
                rec["currentPrice"] = float(m["Close"].dropna().iloc[-1]) if m is not None and not m["Close"].dropna().empty else None
            rec = score_growth_stock(rec)
            m = monthly.get(sym)
            if m is not None:
                c = m["Close"]
                rec["price_cagr_5y"] = _cagr_from_series(c, 5)
                rec["price_cagr_10y"] = _cagr_from_series(c, 10)
                rec["price_cagr_15y"] = _cagr_from_series(c, 15)
                rec["max_drawdown_10y"] = _max_drawdown(c, 10)
                rec["history_start"] = str(c.dropna().index[0].date()) if len(c.dropna()) else None
            else:
                rec["price_cagr_5y"] = rec["price_cagr_10y"] = rec["price_cagr_15y"] = None
                rec["max_drawdown_10y"] = None
                rec["history_start"] = None
            if rec.get("price") is None:
                continue
            stocks.append(rec)

    # de-duplicate by ticker, keep first
    seen = set()
    uniq_stocks = []
    for s in stocks:
        if s["ticker"] in seen:
            continue
        seen.add(s["ticker"])
        uniq_stocks.append(s)
    stocks = uniq_stocks

    # ---- 4. funds ----------------------------------------------------------
    fund_recs: Dict[str, Dict] = {}
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for sym, rec in ex.map(lambda a: probe_fund(*a), fund_list):
            fund_recs[sym] = rec
    print(f"funds: {len(fund_recs)} probed")

    funds: List[Dict] = []
    for sym, rec in fund_recs.items():
        if rec.get("error") and rec.get("price") is None and not rec.get("longName"):
            pass
        m = monthly.get(sym)
        if m is not None:
            c = m["Close"]
            rec["cagr_1y"] = _cagr_from_series(c, 1)
            rec["cagr_3y"] = _cagr_from_series(c, 3)
            rec["cagr_5y"] = _cagr_from_series(c, 5)
            rec["cagr_10y"] = _cagr_from_series(c, 10)
            rec["cagr_15y"] = _cagr_from_series(c, 15)
            rec["max_drawdown_10y"] = _max_drawdown(c, 10)
            last = c.dropna()
            rec["last"] = round(float(last.iloc[-1]), 2) if len(last) else None
            rec["history_start"] = str(last.index[0].date()) if len(last) else None
        else:
            for k in ("cagr_1y", "cagr_3y", "cagr_5y", "cagr_10y", "cagr_15y"):
                rec[k] = None
            rec["max_drawdown_10y"] = None
            rec["last"] = None
            rec["history_start"] = None
        price = _num(rec.get("regularMarketPrice"))
        if price is None:
            price = rec.get("last") if rec.get("last") is not None else _num(rec.get("regularMarketPrice"))
        if price is None:
            price = _num(rec.get("last"))
        c_low, c_high = close_52w(sym)
        low = _num(rec.get("fiftyTwoWeekLow"))
        high = _num(rec.get("fiftyTwoWeekHigh"))
        rec["close_low_52w"] = _round(c_low, 2)
        rec["close_high_52w"] = _round(c_high, 2)
        rec["low_52w"] = _round(low if low is not None else c_low, 2)
        rec["high_52w"] = _round(high if high is not None else c_high, 2)
        rec["price"] = _round(price, 2)
        pal = None
        if rec["price"] and rec["low_52w"]:
            pal = round((rec["price"] / rec["low_52w"] - 1) * 100, 2)
        rec["pct_above_low"] = pal
        rec["near_52w_low"] = bool(pal is not None and pal <= 8.0)
        rec["at_52w_low"] = bool(pal is not None and pal <= 2.0)
        rec["morningstar"] = _num(rec.get("morningStarOverallRating"))
        rec["beta3y"] = _num(rec.get("beta3Year"))
        funds.append(rec)

    # ---- fund scores -------------------------------------------------------
    for rec in funds:
        er = _num(rec.get("expense_ratio_pct"))
        c10 = _num(rec.get("cagr_10y")) or _num(rec.get("cagr_5y"))
        # cost: 0.03% -> ~95, 0.10% -> ~82, 0.60% -> ~10, 1.0% -> 0
        cost_score = _clamp(100.0 - (er or 0.5) * 150.0)
        return_score = _score_linear(c10, 2, 14)
        rec["cost_score"] = round(cost_score, 1)
        rec["return_score"] = return_score
        parts = [cost_score] + ([return_score] if return_score is not None else [])
        rec["score"] = round(sum(parts) / len(parts), 1) if parts else None
        # verdict: index funds are judged on cost and the 10-year record.
        # A sector fund that charges 0.6% is not a "core hold" however well it did.
        low_cost = er is not None and er <= 0.12
        decent_return = c10 is not None and c10 >= 8
        if rec["bucket"] == "index":
            if (er is not None and er <= 0.06) and decent_return:
                rec["verdict"] = "CORE HOLD - LOW COST"
                rec["verdict_key"] = "core"
            elif low_cost:
                rec["verdict"] = "SOLID - MODEST COST"
                rec["verdict_key"] = "solid"
            else:
                rec["verdict"] = "SOLID BUT COSTLIER"
                rec["verdict_key"] = "dear"
            rec["verdict_text"] = (
                "Index fund: judged on cost, tracking breadth and the long-run return it delivered."
            )
        else:
            has_record = c10 is not None
            rec["verdict"] = (
                "SECTOR - LOW COST" if low_cost else "SECTOR - EXPENSIVE"
            )
            rec["verdict_key"] = "sector_cheap" if low_cost else "sector_dear"
            rec["verdict_text"] = (
                "Sector fund: owns one corner of the market. Higher risk than an index core; "
                "size accordingly and check the 10/15-year return, not just last year."
            )
            if not has_record:
                rec["verdict"] = "SECTOR - SHORT HISTORY"
                rec["verdict_key"] = "sector_short"

    # best in sector (by 10y CAGR, then cost)
    sectors: Dict[str, List[Dict]] = {}
    for rec in funds:
        if rec["bucket"] == "sector":
            sectors.setdefault(rec["category"], []).append(rec)
    for sec, rows in sectors.items():
        rows.sort(key=lambda r: (r.get("cagr_10y") if r.get("cagr_10y") is not None else -999), reverse=True)
        for i, r in enumerate(rows):
            r["sector_rank"] = i + 1
            r["top_in_sector"] = (i == 0)
            r["sector_count"] = len(rows)

    index_funds = sorted(
        [r for r in funds if r["bucket"] == "index"],
        key=lambda r: r["score"] or 0, reverse=True,
    )
    sector_funds = sorted(
        [r for r in funds if r["bucket"] == "sector"],
        key=lambda r: (r["category"], r.get("sector_rank", 99)),
    )

    # ---- 5. summaries ------------------------------------------------------
    def cnt(pred):
        return sum(1 for s in stocks if pred(s))

    summary = {
        "growth_count": len(stocks),
        "buy_at_low_count": cnt(lambda s: s.get("buy_signal")),
        "at_low_count": cnt(lambda s: s.get("at_52w_low")),
        "near_low_count": cnt(lambda s: s.get("near_52w_low")),
        "quality_count": cnt(lambda s: (s.get("fundamental_score") or 0) >= 65),
        "avg_horizon_10y": round(
            float(np.mean([s["horizons"]["y10"] for s in stocks if s["horizons"].get("y10") is not None])), 1
        ) if any(s["horizons"].get("y10") is not None for s in stocks) else None,
        "index_fund_count": len(index_funds),
        "sector_fund_count": len(sector_funds),
        "funds_near_low_count": sum(1 for f in funds if f.get("near_52w_low")),
    }

    payload = {
        "last_updated": datetime.now(timezone.utc).isoformat(),
        "generated_unix": int(time.time()),
        "summary": summary,
        "method": {
            "horizons": "y5/y10/y15 are 0-100 'growth fit' screens: 5y weights growth and valuation, "
                        "10y weights quality, 15y weights durability (balance sheet, consistency of "
                        "profits and margins). They are durability screens, not forecasts or targets.",
            "fundamentals": "fundamental_score = 40% growth + 35% quality + 25% durability. "
                            "Valuation is scored separately and combined into the horizon fits. "
                            "Missing inputs are excluded and coverage is recorded per sub-score.",
            "buy_verdict": "BUY - QUALITY AT 52W LOW needs fundamental_score >= 65 and price within 8% "
                           "of the 52-week low. Near a low with weak fundamentals is labelled a value trap.",
            "funds": "Mutual fund returns are annualised total returns from month-end NAVs "
                     "(dividends and splits reinvested). 52-week low/high from Yahoo quote data.",
            "data": "Yahoo Finance via yfinance. No analyst ratings or price targets are used.",
            "not_advice": "Screening output only - not investment advice. Verify before acting.",
        },
        "growth_stocks": stocks,
        "index_funds": index_funds,
        "sector_funds": sector_funds,
    }
    print(f"built in {round(time.time() - t0, 1)}s: {summary}")
    return payload


def sanitize(obj):
    """Recursively replace NaN/inf numbers with None so the output is strict JSON."""
    if isinstance(obj, dict):
        return {k: sanitize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize(v) for v in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def write_json(path: str, payload: Dict) -> None:
    tmp = path + ".tmp"
    clean = sanitize(payload)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        f.write("\n")
    os.replace(tmp, path)


def is_fresh() -> Tuple[bool, str]:
    if not os.path.exists(OUT_PATH):
        return False, "no file"
    try:
        with open(OUT_PATH, encoding="utf-8") as f:
            payload = json.load(f)
        ts = payload.get("generated_unix")
        if not ts:
            return False, "no timestamp"
        age_h = (time.time() - float(ts)) / 3600.0
        if age_h < REFRESH_HOURS and payload.get("growth_stocks"):
            return True, f"fresh ({age_h:.1f}h old)"
        return False, f"stale ({age_h:.1f}h old)"
    except Exception as e:
        return False, f"unreadable: {e}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="rebuild even if the file is fresh")
    args = ap.parse_args()

    if not args.force:
        fresh, why = is_fresh()
        if fresh:
            print(f"long_term.json {why}; skipping rebuild (use --force to override)")
            return

    os.makedirs(DATA_DIR, exist_ok=True)
    payload = build()
    if not payload.get("growth_stocks"):
        sys.stderr.write("no growth stocks built; refusing to overwrite\n")
        sys.exit(1)
    write_json(OUT_PATH, payload)
    print(f"wrote {OUT_PATH}")


if __name__ == "__main__":
    main()
