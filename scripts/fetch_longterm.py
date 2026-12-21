#!/usr/bin/env python3
"""
Long-term growth layer for the Stock Signals dashboard.

Produces data/long_term.json with three sections:

  growth_stocks  - S&P 100 plus a curated list of quality growth names outside
                   the index. Fundamental score (growth / quality / durability /
                   valuation), 5 / 10 / 15-year "growth fit" scores, 52-week low
                   position, an owner-earnings DCF margin of safety, and a
                   plain-English buy verdict.
  index_funds    - large index mutual funds (S&P 500, total market, growth,
                   mid/small cap, international, bond) with real annualised
                   returns, volatility, drawdown, Calmar and expense ratio.
  sector_funds   - sector mutual funds, grouped by sector, best-in-sector marked.

Design constraints (same as the rest of the repo):
  * zero API keys, deterministic JSON output (sort_keys, indent=2, allow_nan=False)
  * never fabricate a value we did not measure - missing data is null and the
    score is computed from what is actually there (with `coverage` recorded)
  * no analyst ratings or price targets are used in any score
  * long-horizon scores and the DCF are labelled as screens, not forecasts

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

# Sectors where capital-return / leverage ratios do not mean what they mean
# for an industrial: banks fund loans with deposits, REITs carry mortgage debt.
FINANCIAL_SECTORS = {"Financial Services", "Financials", "Banks", "Insurance"}
EXCLUDED_ROIC_SECTORS = FINANCIAL_SECTORS | {"Real Estate", "REITs"}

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
    "currency", "financialCurrency",
)

# ---------------------------------------------------------------------------
# currency handling
# ---------------------------------------------------------------------------
# Yahoo reports the quote (price, market cap) in `currency` but the financial
# statements in `financialCurrency`. For a US listing of a foreign issuer
# (TSM: USD quote, TWD statements) mixing them turns every per-share value,
# FCF yield and DCF into nonsense. Convert statement amounts into the quote
# currency before any ratio is computed.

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
    """0 at `low`, 100 at `high`, clamped. None passes through.

    Bounds may be reversed (high < low) to score a metric where smaller is
    better, e.g. _score_linear(forward_pe, 45, 8) -> 100 at 8x, 0 at 45x.
    """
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


def _annualized_vol(close: pd.Series, years: float = 10, periods_per_year: int = 12) -> Optional[float]:
    """Annualised volatility of periodic returns over the trailing `years`."""
    if close is None:
        return None
    c = close.dropna()
    if len(c) < 14:
        return None
    cut = c.index[-1] - pd.DateOffset(months=int(round(years * 12)))
    s = c[c.index >= cut]
    if len(s) < 12:
        return None
    rets = s.pct_change().dropna()
    if len(rets) < 10:
        return None
    v = float(rets.std(ddof=1)) * math.sqrt(periods_per_year) * 100.0
    return round(v, 2) if math.isfinite(v) else None


def compute_hv30(close: pd.Series) -> Optional[float]:
    """30-trading-day historical volatility, annualised, in percent."""
    if close is None:
        return None
    c = close.dropna().astype(float)
    if len(c) < 32:
        return None
    tail = c.iloc[-31:]
    rets = np.log(tail / tail.shift(1)).dropna()
    if len(rets) < 15:
        return None
    v = float(rets.std(ddof=1)) * math.sqrt(252) * 100.0
    return round(v, 2) if math.isfinite(v) else None


# ---------------------------------------------------------------------------
# annual statement access
# ---------------------------------------------------------------------------

def _annual_row(df, names: List[str]) -> Optional[pd.Series]:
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


def _v(s: Optional[pd.Series], i: int = 0) -> Optional[float]:
    """Value at position i (0 = most recent annual column)."""
    if s is None:
        return None
    try:
        if i >= len(s):
            return None
        val = s.iloc[i]
    except Exception:
        return None
    return _num(val)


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


def _share_cagr(shares: Optional[pd.Series], max_years: int = 4) -> Optional[float]:
    """Annual CAGR of the share count. Positive = dilution, negative = buybacks."""
    if shares is None:
        return None
    vals = [v for v in shares.tolist() if v == v and v is not None and v > 0]
    if len(vals) < 2:
        return None
    vals = vals[: max_years + 1]
    n = len(vals) - 1
    try:
        c = ((vals[0] / vals[-1]) ** (1.0 / n) - 1) * 100.0
        return round(c, 2) if math.isfinite(c) else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# fundamentals: stocks
# ---------------------------------------------------------------------------

def probe_stock(sym: str) -> Tuple[str, Dict]:
    """info + annual statements for one stock. Never raises."""
    try:
        t = yf.Ticker(sym)
        info = t.info or {}
    except Exception as e:
        return sym, {"ticker": sym, "error": f"info: {type(e).__name__}"}

    rec: Dict = {"ticker": sym}
    for k in STOCK_INFO_KEYS:
        rec[k] = info.get(k)

    try:
        fin = t.financials
    except Exception:
        fin = None
    try:
        bs = t.balance_sheet
    except Exception:
        bs = None
    try:
        cf = t.cashflow
    except Exception:
        cf = None

    rec["statements_available"] = {
        "financials": fin is not None and not getattr(fin, "empty", True),
        "balance_sheet": bs is not None and not getattr(bs, "empty", True),
        "cashflow": cf is not None and not getattr(cf, "empty", True),
    }

    # ---- rows -------------------------------------------------------------
    rev = _annual_row(fin, ["Operating Revenue", "Total Revenue"])
    ni = _annual_row(fin, ["Net Income", "Net Income Common Stockholders"])
    ebit = _annual_row(fin, ["EBIT", "Operating Income"])
    tax = _annual_row(fin, ["Tax Provision", "Tax Provision"])
    pretax = _annual_row(fin, ["Pretax Income"])
    gross = _annual_row(fin, ["Gross Profit"])
    interest_exp = _annual_row(fin, ["Interest Expense", "Interest Expense Non Operating"])
    diluted_avg = _annual_row(fin, ["Diluted Average Shares", "Basic Average Shares"])

    total_assets = _annual_row(bs, ["Total Assets"])
    cur_assets = _annual_row(bs, ["Current Assets"])
    cur_liab = _annual_row(bs, ["Current Liabilities"])
    lt_debt = _annual_row(bs, ["Long Term Debt", "Long Term Debt And Capital Lease Obligation"])
    total_debt_s = _annual_row(bs, ["Total Debt"])
    equity = _annual_row(bs, ["Stockholders Equity", "Common Stock Equity"])
    invested_capital_s = _annual_row(bs, ["Invested Capital"])
    cash_s = _annual_row(bs, ["Cash And Cash Equivalents",
                              "Cash Cash Equivalents And Short Term Investments",
                              "Cash Financial"])
    ordinary_shares = _annual_row(bs, ["Ordinary Shares Number", "Share Issued"])

    ocf = _annual_row(cf, ["Operating Cash Flow"])
    fcf_annual = _annual_row(cf, ["Free Cash Flow"])
    capex = _annual_row(cf, ["Capital Expenditure"])

    # ---- currency normalisation ------------------------------------------
    # Statements are reported in `financialCurrency`; the quote, market cap
    # and 52-week range are in `currency`. Convert statement money amounts into
    # the quote currency so per-share values (DCF, FCF yield, net debt) are
    # comparable. If no FX rate is available, flag the record and let scoring
    # skip the DCF rather than publish a mixed-currency number.
    quote_cur = (rec.get("currency") or "USD")
    fin_cur = (rec.get("financialCurrency") or quote_cur)
    rec["currency"] = quote_cur
    rec["financial_currency"] = fin_cur
    rec["currency_mismatch"] = False
    rec["fx_fin_to_quote"] = 1.0
    if str(fin_cur).upper() != str(quote_cur).upper():
        fx = _fx_rate(fin_cur, quote_cur)
        if fx is None:
            rec["currency_mismatch"] = True
            sys.stderr.write(f"  {sym}: no FX rate {fin_cur}->{quote_cur}; DCF will be skipped\n")
        else:
            rec["fx_fin_to_quote"] = round(fx, 6)

            def _conv(row):
                return None if row is None else row * fx

            rev = _conv(rev)
            ni = _conv(ni)
            ebit = _conv(ebit)
            tax = _conv(tax)
            pretax = _conv(pretax)
            gross = _conv(gross)
            interest_exp = _conv(interest_exp)
            total_assets = _conv(total_assets)
            cur_assets = _conv(cur_assets)
            cur_liab = _conv(cur_liab)
            lt_debt = _conv(lt_debt)
            total_debt_s = _conv(total_debt_s)
            equity = _conv(equity)
            invested_capital_s = _conv(invested_capital_s)
            cash_s = _conv(cash_s)
            ocf = _conv(ocf)
            fcf_annual = _conv(fcf_annual)
            capex = _conv(capex)

    # ---- series for the UI + cagr ----------------------------------------
    def to_series(row: Optional[pd.Series], divisor: float = 1e9) -> List[Dict]:
        if row is None:
            return []
        out = []
        for ts, v in row.items():
            f = _num(v)
            if f is None:
                continue
            out.append({
                "period": str(ts.date()) if hasattr(ts, "date") else str(ts),
                "value": round(f / divisor, 3),
            })
        return out[:5]

    rec["revenue_series"] = to_series(rev)
    rec["net_income_series"] = to_series(ni)
    rec["fcf_series"] = to_series(fcf_annual)

    rec["revenue_cagr"] = _series_cagr(rev)
    rec["net_income_cagr"] = _series_cagr(ni)
    rec["fcf_cagr"] = _series_cagr(fcf_annual) if (fcf_annual is not None and fcf_annual.min() > 0) else None
    rec["financial_years"] = int(rev.notna().sum()) if rev is not None else 0

    # ---- consistency inputs ----------------------------------------------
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
                if ts in ebit.index:
                    r = _num(rev[ts])
                    e = _num(ebit[ts])
                    if r and r > 0 and e is not None:
                        margins.append(e / r * 100)
            if margins:
                diff = margins[0] - margins[-1]
                if math.isfinite(diff):
                    rec["operating_margin_trend"] = round(diff, 2)
        except Exception:
            pass

    # ---- sector flags ------------------------------------------------------
    sector = rec.get("sector") or ""
    is_financial = sector in FINANCIAL_SECTORS
    rec["is_financial"] = bool(is_financial)

    # ---- ROIC -------------------------------------------------------------
    # NOPAT / Invested Capital. Skip for banks and REITs where the denominator
    # is not an operating asset base.
    roic = None
    if sector not in EXCLUDED_ROIC_SECTORS:
        e0 = _v(ebit, 0)
        tax0 = _v(tax, 0)
        pretax0 = _v(pretax, 0)
        eff = 0.21
        if tax0 is not None and pretax0 is not None and pretax0 > 0:
            eff = _clamp(tax0 / pretax0, 0.10, 0.35)
        ic = _v(invested_capital_s, 0)
        if ic is None or ic <= 0:
            td = _v(total_debt_s, 0)
            eq = _v(equity, 0)
            c0 = _v(cash_s, 0)
            if td is not None and eq is not None:
                ic = td + eq - (c0 or 0.0)
        if e0 is not None and ic is not None and ic > 0:
            nopat = e0 * (1.0 - eff)
            roic = round(nopat / ic * 100.0, 2)
    rec["roic_pct"] = roic
    rec["effective_tax_rate"] = None
    try:
        t0, p0 = _v(tax, 0), _v(pretax, 0)
        if t0 is not None and p0 is not None and p0 > 0:
            rec["effective_tax_rate"] = round(_clamp(t0 / p0, 0.10, 0.35), 3)
    except Exception:
        pass

    # ---- cash flow quality ------------------------------------------------
    market_cap = _num(rec.get("marketCap"))
    price = _num(rec.get("currentPrice")) or _num(rec.get("regularMarketPrice"))
    # Prefer the audited annual cash-flow statement over Yahoo's `freeCashflow`
    # info field, which is frequently wrong or stale (MSFT: $3.0B vs $67.0B).
    trailing_fcf = _v(fcf_annual, 0)
    rec["fcf_source"] = "cashflow_statement"
    if trailing_fcf is None:
        trailing_fcf = _num(rec.get("freeCashflow"))
        if trailing_fcf is not None and rec.get("currency_mismatch"):
            trailing_fcf = None
        elif trailing_fcf is not None:
            trailing_fcf = trailing_fcf * float(rec.get("fx_fin_to_quote") or 1.0)
        rec["fcf_source"] = "info_field" if trailing_fcf is not None else None
    rev0 = _v(rev, 0)
    ni0 = _v(ni, 0)
    if rec.get("currency_mismatch"):
        # No FX rate: statements and quote are in different currencies, so any
        # ratio that divides one by the other would be meaningless.
        rec["fcf_yield_pct"] = None
        rec["fcf_margin_pct"] = None
        rec["cash_conversion_pct"] = None
        trailing_fcf = None
    else:
        rec["fcf_yield_pct"] = (round(trailing_fcf / market_cap * 100.0, 2)
                                if trailing_fcf is not None and market_cap and market_cap > 0 else None)
        rec["fcf_margin_pct"] = (round(trailing_fcf / rev0 * 100.0, 2)
                                 if trailing_fcf is not None and rev0 and rev0 > 0 else None)
        rec["cash_conversion_pct"] = (round(trailing_fcf / ni0 * 100.0, 1)
                                      if trailing_fcf is not None and ni0 and ni0 > 0 else None)
    if is_financial:
        # A bank's "free cash flow" moves with loan book growth, not earnings
        # power. Report it as unavailable rather than printing a misleading
        # -19% yield for a profitable bank.
        rec["fcf_yield_pct"] = None
        rec["fcf_margin_pct"] = None
        rec["cash_conversion_pct"] = None
        trailing_fcf = None

    # ---- share count / dilution -------------------------------------------
    share_series = diluted_avg if diluted_avg is not None else ordinary_shares
    rec["share_cagr_pct"] = _share_cagr(share_series)
    rec["share_source"] = ("diluted_average_shares" if diluted_avg is not None
                           else ("ordinary_shares" if ordinary_shares is not None else None))
    shares_latest = _v(share_series, 0)
    implied_shares = (market_cap / price) if (market_cap and price and price > 0) else None
    if shares_latest is None and implied_shares is not None:
        shares_latest = implied_shares
    elif shares_latest is not None and implied_shares:
        # An ADR/ADS ratio (TSM: 1 ADS = 5 ordinary shares) makes the
        # statement share count a multiple of the tradable share count. The
        # price is per listed share/ADS, so per-share maths (DCF intrinsic)
        # must divide by the market-implied count, not the ordinary count.
        ratio = shares_latest / implied_shares
        if ratio > 1.25 or ratio < 0.8:
            rec["shares_statement"] = round(float(shares_latest), 0)
            rec["shares_adjusted_for_listing"] = True
            shares_latest = implied_shares
        else:
            rec["shares_adjusted_for_listing"] = False
    else:
        rec["shares_adjusted_for_listing"] = False
    rec["shares_outstanding"] = round(float(shares_latest), 0) if shares_latest else None

    # ---- leverage & safety ------------------------------------------------
    total_debt = _v(total_debt_s, 0)
    cash = _v(cash_s, 0)
    net_debt = None
    if total_debt is not None and not rec.get("currency_mismatch"):
        net_debt = total_debt - (cash or 0.0)
    rec["net_debt_b"] = round(net_debt / 1e9, 2) if net_debt is not None else None

    net_debt_to_fcf = None
    if not is_financial and net_debt is not None and trailing_fcf and trailing_fcf > 0:
        ndf = net_debt / trailing_fcf
        net_debt_to_fcf = round(max(ndf, -50.0), 2) if math.isfinite(ndf) else None
    rec["net_debt_to_fcf"] = net_debt_to_fcf

    interest_coverage = None
    if not is_financial:
        e0 = _v(ebit, 0)
        ie = _v(interest_exp, 0)
        if e0 is not None and ie is not None and abs(ie) > 0:
            icov = e0 / abs(ie)
            interest_coverage = round(min(icov, 999.0), 1) if math.isfinite(icov) else None
    rec["interest_coverage"] = interest_coverage

    # ---- Piotroski F-score (9 checks, max tracked so gaps are honest) ------
    checks: List[Tuple[str, Optional[bool]]] = []
    a0, a1 = _v(total_assets, 0), _v(total_assets, 1)
    # 1. positive net income
    checks.append(("ni_positive", (ni0 > 0) if ni0 is not None else None))
    # 2. positive operating cash flow
    ocf0 = _v(ocf, 0)
    checks.append(("ocf_positive", (ocf0 > 0) if ocf0 is not None else None))
    # 3. ROA improving
    ni1 = _v(ni, 1)
    if a0 and a1 and a0 > 0 and a1 > 0 and ni0 is not None and ni1 is not None:
        checks.append(("roa_up", (ni0 / a0) > (ni1 / a1)))
    else:
        checks.append(("roa_up", None))
    # 4. accruals: OCF > net income
    checks.append(("ocf_gt_ni", (ocf0 > ni0) if ocf0 is not None and ni0 is not None else None))
    # 5. long-term leverage falling
    ltd0, ltd1 = _v(lt_debt, 0), _v(lt_debt, 1)
    if ltd0 is not None and ltd1 is not None and a0 and a1 and a0 > 0 and a1 > 0:
        checks.append(("leverage_down", (ltd0 / a0) < (ltd1 / a1)))
    else:
        checks.append(("leverage_down", None))
    # 6. current ratio rising
    ca0, ca1 = _v(cur_assets, 0), _v(cur_assets, 1)
    cl0, cl1 = _v(cur_liab, 0), _v(cur_liab, 1)
    if None not in (ca0, ca1, cl0, cl1) and cl0 > 0 and cl1 > 0:
        checks.append(("current_ratio_up", (ca0 / cl0) > (ca1 / cl1)))
    else:
        checks.append(("current_ratio_up", None))
    # 7. no material share dilution (>1% increase fails)
    sh0 = _v(share_series, 0)
    sh1 = _v(share_series, 1)
    if sh0 is not None and sh1 is not None and sh1 > 0:
        checks.append(("no_dilution", (sh0 / sh1 - 1.0) <= 0.01))
    else:
        checks.append(("no_dilution", None))
    # 8. gross margin rising
    gp0, gp1 = _v(gross, 0), _v(gross, 1)
    rv0, rv1 = _v(rev, 0), _v(rev, 1)
    if None not in (gp0, gp1, rv0, rv1) and rv0 > 0 and rv1 > 0:
        checks.append(("gross_margin_up", (gp0 / rv0) > (gp1 / rv1)))
    else:
        checks.append(("gross_margin_up", None))
    # 9. asset turnover rising
    if rv0 is not None and rv1 is not None and a0 and a1 and a0 > 0 and a1 > 0:
        checks.append(("asset_turnover_up", (rv0 / a0) > (rv1 / a1)))
    else:
        checks.append(("asset_turnover_up", None))

    valid = [c for c in checks if c[1] is not None]
    rec["piotroski_score"] = int(sum(1 for _, ok in valid if ok))
    rec["piotroski_max"] = int(len(valid))
    rec["piotroski_checks"] = {k: ok for k, ok in checks}

    # ---- DCF (owner earnings, 10% hurdle) ----------------------------------
    rec["dcf"] = None
    rec["margin_of_safety_pct"] = None
    if (not is_financial) and (not rec.get("currency_mismatch")) and trailing_fcf is not None and trailing_fcf > 0 and shares_latest and shares_latest > 0 and price and price > 0:
        fcf_vals = [float(v) for v in fcf_annual.tolist()
                    if v == v and v is not None and v > 0] if fcf_annual is not None else []
        if fcf_vals:
            fcf_vals = fcf_vals[:5]
            base_fcf = float(np.median(fcf_vals))
        else:
            base_fcf = float(trailing_fcf)
        rg = _num(rec.get("revenue_cagr"))
        if rg is None:
            rg = _pct(rec.get("revenueGrowth"))
        if rg is None:
            rg = 3.0
        g1 = max(2.0, min(15.0, min(rg, 15.0)))
        disc = 10.0
        g_term = 3.0

        fcf = base_fcf
        pv_sum = 0.0
        for t in range(1, 11):
            if t <= 5:
                g = g1
            else:
                g = g1 + (g_term - g1) * (t - 5) / 5.0
            fcf = fcf * (1.0 + g / 100.0)
            pv_sum += fcf / ((1.0 + disc / 100.0) ** t)
        fcf10 = fcf
        tv = fcf10 * (1.0 + g_term / 100.0) / (disc / 100.0 - g_term / 100.0)
        pv_tv = tv / ((1.0 + disc / 100.0) ** 10)
        ev = pv_sum + pv_tv
        equity_val = ev - (total_debt or 0.0) + (cash or 0.0)
        intrinsic = equity_val / shares_latest
        if math.isfinite(intrinsic) and intrinsic > 0:
            mos = (intrinsic / price - 1.0) * 100.0
            rec["dcf"] = {
                "intrinsic_value": round(intrinsic, 2),
                "margin_of_safety_pct": round(mos, 1),
                "base_fcf_b": round(base_fcf / 1e9, 2),
                "growth_used_pct": round(g1, 1),
                "discount_rate_pct": disc,
                "terminal_growth_pct": g_term,
                "note": "Illustrative 10% hurdle-rate DCF - not a price target",
            }
            rec["margin_of_safety_pct"] = round(mos, 1)

    return sym, rec


# ---------------------------------------------------------------------------
# scoring: stocks
# ---------------------------------------------------------------------------

def score_growth_stock(rec: Dict, hv30_pct: Optional[float] = None) -> Dict:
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
    peg = _num(rec.get("pegRatio"))
    debt_eq = _num(rec.get("debtToEquity"))
    market_cap = _num(rec.get("marketCap"))
    price_to_book = _num(rec.get("priceToBook"))
    price_to_sales = _num(rec.get("priceToSalesTrailing12Months"))
    rev_cagr = _num(rec.get("revenue_cagr"))
    ni_cagr = _num(rec.get("net_income_cagr"))

    roic = _num(rec.get("roic_pct"))
    fcf_yield = _num(rec.get("fcf_yield_pct"))
    fcf_margin = _num(rec.get("fcf_margin_pct"))
    cash_conv = _num(rec.get("cash_conversion_pct"))
    share_capr = _num(rec.get("share_cagr_pct"))
    ndf = _num(rec.get("net_debt_to_fcf"))
    icov = _num(rec.get("interest_coverage"))
    piotroski = rec.get("piotroski_score")
    piotroski_max = rec.get("piotroski_max") or 0
    is_financial = bool(rec.get("is_financial"))

    # growth (how fast is the business compounding) --------------------------
    g_parts = [
        _score_linear(rev_growth, 0, 25),
        _score_linear(earn_growth, 0, 30),
        _score_linear(rev_cagr, 0, 18),
        _score_linear(ni_cagr, 0, 20),
    ]
    growth, g_cov = _avg(g_parts)

    # quality (returns on capital, margins, cash conversion) -----------------
    # ROIC is the preferred capital-return measure; ROE is the fallback when
    # ROIC is intentionally skipped (banks, REITs).
    roic_part = _score_linear(roic, 3, 25) if roic is not None else _score_linear(roe, 5, 30)
    q_parts: List[Optional[float]] = [
        roic_part,
        _score_linear(op_margin, 5, 30),
        _score_linear(gross_margin, 20, 65),
        _score_linear(fcf_margin, 3, 30),
        _score_linear(cash_conv, 60, 130),
    ]
    if is_financial:
        # no FCF-margin / cash-conversion read across a bank's balance sheet
        q_parts.append(_score_linear(net_margin, 10, 35))
    quality, q_cov = _avg(q_parts)

    # durability (balance sheet, consistency, capital allocation) ------------
    d_parts: List[Optional[float]] = []
    if not is_financial:
        if ndf is not None:
            # net cash (<= 0) is a full pass; 6x FCF is the fail line
            d_parts.append(100.0 if ndf <= 0 else _clamp(100.0 - ndf / 6.0 * 100.0))
        if icov is not None:
            d_parts.append(_score_linear(icov, 2, 10))
    else:
        # Banks: judge on ROE, net margin, price-to-book and profit consistency
        d_parts.append(_score_linear(roe, 8, 18))
        d_parts.append(_score_linear(net_margin, 10, 35))
        d_parts.append(_score_linear(price_to_book, 3.0, 0.8))
    if rec.get("ni_years"):
        d_parts.append(rec["positive_ni_years"] / rec["ni_years"] * 100.0)
    if rec.get("revenue_growth_min") is not None:
        d_parts.append(_score_linear(rec["revenue_growth_min"], -10, 5))
    if rec.get("revenue_growth_volatility") is not None:
        d_parts.append(_clamp(100.0 - rec["revenue_growth_volatility"] * 2.5))
    if rec.get("operating_margin_trend") is not None:
        d_parts.append(_score_linear(rec["operating_margin_trend"], -8, 6))
    # share count: buybacks (negative CAGR) rewarded, >2%/yr dilution penalized
    if share_capr is not None:
        if share_capr <= 0:
            d_parts.append(_clamp(75.0 + min(abs(share_capr) * 8.0, 25.0)))
        else:
            d_parts.append(_clamp(75.0 - share_capr * 25.0))
    if piotroski_max > 0:
        d_parts.append(round(piotroski / piotroski_max * 100.0, 1))
    durability, d_cov = _avg(d_parts)
    # Scale is a small additive bonus, never part of the average: a mega-cap
    # should not have its durability diluted by the scale term.
    scale_bonus = 0.0
    if market_cap is not None and durability is not None:
        scale_bonus = round(_score_linear(math.log10(max(market_cap, 1)), 9.5, 11.5) / 100.0 * 5.0, 2)
        durability = round(_clamp(durability + scale_bonus), 1)
    rec["scale_bonus"] = scale_bonus

    # valuation (cheaper scores HIGHER - bounds are reversed on purpose) -----
    v_parts: List[Optional[float]] = []
    if fwd_pe is not None and fwd_pe > 0:
        v_parts.append(_score_linear(fwd_pe, 45, 8))
    if peg is not None and peg > 0:
        v_parts.append(_score_linear(peg, 3.0, 0.8))
    if price_to_sales is not None and price_to_sales > 0:
        v_parts.append(_score_linear(price_to_sales, 15, 2))
    if fwd_pe is not None and rev_growth is not None and rev_growth > 0:
        # growth-adjusted multiple (forward PE per point of revenue growth)
        pg = fwd_pe / max(rev_growth, 1.0)
        v_parts.append(_score_linear(pg, 4.0, 0.5))
    if fcf_yield is not None:
        v_parts.append(_score_linear(fcf_yield, 0, 6))
    if is_financial and price_to_book is not None and price_to_book > 0:
        v_parts.append(_score_linear(price_to_book, 3.0, 0.8))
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
    if roic is not None:
        if roic >= 15:
            strengths.append(f"ROIC {roic:.1f}% - strong returns on invested capital")
        elif roic < 6:
            risks.append(f"ROIC is weak at {roic:.1f}%")
    elif roe is not None:
        if roe >= 15:
            strengths.append(f"Return on equity {roe:.1f}%")
        elif roe < 8:
            risks.append(f"Low return on equity ({roe:.1f}%)")
    if fcf_margin is not None:
        if fcf_margin >= 20:
            strengths.append(f"FCF margin {fcf_margin:.1f}% - cash-generative model")
        elif fcf_margin < 0:
            risks.append("Free cash flow margin is negative")
    if cash_conv is not None and cash_conv < 70 and (ni0 := _num(rec.get("net_income_cagr"))) is not None:
        risks.append(f"Cash conversion only {cash_conv:.0f}% of net income")
    if share_capr is not None:
        if share_capr < -1.0:
            strengths.append(f"Share count shrinking {abs(share_capr):.1f}%/yr - buybacks")
        elif share_capr > 2.0:
            risks.append(f"Share dilution {share_capr:.1f}%/yr")
    if icov is not None and icov < 3:
        risks.append(f"Interest coverage thin at {icov:.1f}x")
    if ndf is not None and ndf > 4:
        risks.append(f"Net debt {ndf:.1f}x free cash flow")
    if piotroski_max >= 6 and piotroski <= 3:
        risks.append(f"Piotroski F-score {piotroski}/{piotroski_max} - weak accounting momentum")
    if piotroski_max >= 6 and piotroski >= 7:
        strengths.append(f"Piotroski F-score {piotroski}/{piotroski_max}")
    mos = _num(rec.get("margin_of_safety_pct"))
    if mos is not None:
        if mos >= 15:
            strengths.append(f"{mos:.0f}% below the 10% hurdle-rate DCF value")
        elif mos <= -20:
            risks.append(f"Expensive vs DCF: {abs(mos):.0f}% above intrinsic value")
    if op_margin is not None and op_margin >= 22:
        strengths.append(f"Operating margin {op_margin:.1f}%")
    if net_margin is not None and net_margin < 0:
        risks.append("Company is loss-making on a net basis")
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

    rec["strengths"] = strengths[:5]
    rec["risks"] = risks[:5]

    # covered-call compatibility (from daily history computed by caller) ------
    lot_cost = round(price * 100.0, 2) if price else None
    rec["lot_cost"] = lot_cost
    rec["hv30_pct"] = _round(hv30_pct, 1)
    rec["cc_ready"] = bool(
        fund_score is not None and fund_score >= 60
        and hv30_pct is not None and hv30_pct >= 25
        and lot_cost is not None and lot_cost <= 50000
    )

    # verdict ----------------------------------------------------------------
    fs = fund_score if fund_score is not None else 0.0
    val = valuation if valuation is not None else 0.0

    if fs >= 65 and ((mos is not None and mos >= 15) or val >= 65 or (pal is not None and pal <= 8)):
        reasons = []
        if mos is not None and mos >= 15:
            reasons.append(f"{mos:.0f}% discount to the 10% hurdle-rate DCF value")
        if val >= 65:
            reasons.append(f"cheap on multiples (valuation {val:.0f}/100)")
        if pal is not None and pal <= 8:
            reasons.append(("at its 52-week low" if pal <= 2 else f"within {pal:.1f}% of its 52-week low"))
        verdict = "BUY - UNDERVALUED QUALITY"
        verdict_key = "buy_value"
        verdict_tone = "good"
        verdict_text = (
            "Strong fundamentals and the entry is supported by "
            + "; ".join(reasons) + ". The price support is the entry point, not the thesis on its own."
        )
    elif fs >= 65:
        verdict = "QUALITY - FAIR / WAIT"
        verdict_key = "quality"
        verdict_tone = "info"
        verdict_text = (
            "Fundamentals are strong but the price is stretched: valuation scores "
            f"{val:.0f}/100 and the stock is not near its 52-week low. A quality holding; "
            "wait for a better entry rather than chase it."
        )
    elif pal is not None and pal <= 10 and fs < 48:
        verdict = "LOW BUT WEAK - VALUE TRAP"
        verdict_key = "value_trap"
        verdict_tone = "bad"
        verdict_text = (
            "Near its 52-week low but the fundamentals do not support a long-term hold. "
            "Cheap for a reason."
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
    rec["buy_signal"] = verdict_key == "buy_value"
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

    # ---- 1. monthly history (returns, CAGR, drawdown, volatility) ---------
    monthly = batch_history(all_tickers, period="20y", interval="1mo")
    time.sleep(0.2)
    # ---- 2. daily history (closing 52-week range fallback, HV30) -----------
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
            hv30 = None
            d = daily.get(sym)
            if d is not None and "Close" in d.columns:
                hv30 = compute_hv30(d["Close"])
            rec = score_growth_stock(rec, hv30_pct=hv30)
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
        m = monthly.get(sym)
        if m is not None:
            c = m["Close"]
            rec["cagr_1y"] = _cagr_from_series(c, 1)
            rec["cagr_3y"] = _cagr_from_series(c, 3)
            rec["cagr_5y"] = _cagr_from_series(c, 5)
            rec["cagr_10y"] = _cagr_from_series(c, 10)
            rec["cagr_15y"] = _cagr_from_series(c, 15)
            rec["max_drawdown_10y"] = _max_drawdown(c, 10)
            rec["vol_10y_pct"] = _annualized_vol(c, 10)
            last = c.dropna()
            rec["last"] = round(float(last.iloc[-1]), 2) if len(last) else None
            rec["history_start"] = str(last.index[0].date()) if len(last) else None
        else:
            for k in ("cagr_1y", "cagr_3y", "cagr_5y", "cagr_10y", "cagr_15y",
                      "max_drawdown_10y", "vol_10y_pct"):
                rec[k] = None
            rec["last"] = None
            rec["history_start"] = None
        price = _num(rec.get("regularMarketPrice"))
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
        # Calmar: annualised return per unit of worst peak-to-trough loss
        c10 = _num(rec.get("cagr_10y")) or _num(rec.get("cagr_5y"))
        dd = _num(rec.get("max_drawdown_10y"))
        rec["calmar"] = (round(c10 / abs(dd), 2)
                         if c10 is not None and dd not in (None, 0) else None)
        funds.append(rec)

    # ---- fund scores -------------------------------------------------------
    for rec in funds:
        er = _num(rec.get("expense_ratio_pct"))
        c10 = _num(rec.get("cagr_10y")) or _num(rec.get("cagr_5y"))
        yld = _num(rec.get("yield_pct"))
        dd = _num(rec.get("max_drawdown_10y"))
        calmar = _num(rec.get("calmar"))
        is_bond = rec.get("category") == "US bond"

        # cost: 0.03% -> ~95, 0.10% -> ~82, 0.60% -> ~10, 1.0% -> 0
        cost_score = _clamp(100.0 - (er or 0.5) * 150.0)
        rec["cost_score"] = round(cost_score, 1)

        if is_bond:
            # Bond funds are not judged on equity return bands. Expense ratio,
            # yield, and drawdown stability are the meaningful axes.
            rec["return_score"] = None
            stability = _score_linear(abs(dd), 25, 3) if dd is not None else None
            yield_score = _score_linear(yld, 1.0, 4.5) if yld is not None else None
            rec["stability_score"] = stability
            rec["yield_score"] = yield_score
            parts = [p for p in (cost_score, stability, yield_score) if p is not None]
            rec["score"] = round(sum(parts) / len(parts), 1) if parts else None
        else:
            return_score = _score_linear(c10, 2, 14)
            calmar_score = _score_linear(calmar, 0.3, 1.2) if calmar is not None else None
            rec["return_score"] = return_score
            rec["calmar_score"] = calmar_score
            parts = [p for p in (cost_score, return_score, calmar_score) if p is not None]
            rec["score"] = round(sum(parts) / len(parts), 1) if parts else None

        # verdict
        low_cost = er is not None and er <= 0.12
        decent_return = c10 is not None and c10 >= 8
        if rec["bucket"] == "index":
            if is_bond:
                rec["verdict"] = "BOND CORE - LOW COST" if low_cost else "BOND - COSTLY"
                rec["verdict_key"] = "core" if low_cost else "dear"
            elif (er is not None and er <= 0.06) and decent_return:
                rec["verdict"] = "CORE HOLD - LOW COST"
                rec["verdict_key"] = "core"
            elif low_cost:
                rec["verdict"] = "SOLID - MODEST COST"
                rec["verdict_key"] = "solid"
            else:
                rec["verdict"] = "SOLID BUT COSTLIER"
                rec["verdict_key"] = "dear"
            rec["verdict_text"] = (
                "Index fund: judged on cost, 10-year return, drawdown and Calmar."
            )
        else:
            has_record = c10 is not None
            rec["verdict"] = "SECTOR - LOW COST" if low_cost else "SECTOR - EXPENSIVE"
            rec["verdict_key"] = "sector_cheap" if low_cost else "sector_dear"
            rec["verdict_text"] = (
                "Sector fund: owns one corner of the market. Higher risk than an index core; "
                "size accordingly and check the 10/15-year return, not just last year."
            )
            if not has_record:
                rec["verdict"] = "SECTOR - SHORT HISTORY"
                rec["verdict_key"] = "sector_short"

    # best in sector (by 10y CAGR)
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
        "buy_count": cnt(lambda s: s.get("verdict_key") == "buy_value"),
        "at_low_count": cnt(lambda s: s.get("at_52w_low")),
        "near_low_count": cnt(lambda s: s.get("near_52w_low")),
        "quality_count": cnt(lambda s: (s.get("fundamental_score") or 0) >= 65),
        "quality_wait_count": cnt(lambda s: s.get("verdict_key") == "quality"),
        "value_trap_count": cnt(lambda s: s.get("verdict_key") == "value_trap"),
        "cc_ready_count": cnt(lambda s: s.get("cc_ready")),
        "dcf_covered_count": cnt(lambda s: s.get("dcf") is not None),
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
                            "Valuation is scored separately (cheaper = higher) and folded into the horizon fits. "
                            "Missing inputs are excluded and coverage is recorded per sub-score.",
            "quality": "ROIC (NOPAT / invested capital, effective tax clamped 10-35%) replaces ROE for "
                       "non-financials; banks and REITs fall back to ROE and margins.",
            "durability": "Net Debt / FCF (net cash = full pass, 6x = fail), interest coverage (2x-10x), "
                          "profitable-year share, revenue stability, margin trend, share-count CAGR "
                          "(buybacks rewarded, dilution penalized) and the Piotroski F-score ratio. "
                          "A 0-5 point scale bonus is added after averaging.",
            "dcf": "Owner-earnings DCF: median positive annual FCF, 10% discount rate, 10-year two-stage "
                   "growth (stage 1 capped at 15%, fading to 3% terminal), equity value = EV - debt + cash. "
                   "Illustrative only - not a price target.",
            "buy_verdict": "BUY - UNDERVALUED QUALITY needs fundamental_score >= 65 and at least one of: "
                           "DCF margin of safety >= 15%, valuation sub-score >= 65, or price within 8% of "
                           "the 52-week low. Near a low with weak fundamentals is labelled a value trap.",
            "funds": "Mutual fund returns are annualised total returns from month-end NAVs "
                     "(dividends and splits reinvested). Calmar = 10y CAGR / |max 10y drawdown|. "
                     "Bond funds are scored on cost, yield and drawdown stability, not equity return bands.",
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
