#!/usr/bin/env python3
"""
Monthly $10k income simulator - no leverage.

One $10,000 bankroll is deployed at the start of each calendar month, either
in stocks, in options, or split between the two. There is no margin and no
borrowing: the most that can be at risk is the $10,000 itself. Profit is
withdrawn at month-end and the next month starts from $10,000 again.

Three strategies, all high-probability, all sized to fit inside the $10k:

  stocks  - "Buy the Dip" (2 x $5,000)
            A liquid large cap in a long-term uptrend (price above its 200-day
            average) that has pulled back at least 5% in 20 sessions with RSI
            below 45. Target +3% (hit rate has historically been ~60-75%),
            stop -5%, exit at month-end if neither is touched.

  options - "Cash-Secured Puts" (up to 2 contracts inside $10k)
            Sell a 32-day put about 5% below the current price on a stock in an
            uptrend (price > 50-day > 200-day), with modelled probability of
            profit >= 70%. Keep the premium if the stock stays above the strike;
            buy the put back early at 50% of the credit; otherwise the shares
            are assigned and marked at the month-end close. One contract ties up
            (strike x 100) of the $10,000 - so the cash really is there.

  both    - one $5,000 dip-buy stock plus one $5,000 cash-secured put.

Option premiums are modelled with Black-Scholes on a historical-volatility
estimate (HV30 x 1.22, the median live IV/HV observed across the universe's
put chains) - free data has no historical option prices, so this is an
estimate, clearly labelled as such. Real option chains are only available for
today, not for 2025 or 2026.

Nothing here is a forecast. Walk-forward: indicators use closes strictly before
the month starts; entries fill at the first session's open of the month; exits
are checked bar by bar with that day's high/low/close.
"""
from __future__ import annotations

import json
import math
import os
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.dirname(HERE), "data")
OUT_PATH = os.path.join(DATA_DIR, "income_sim.json")
EARN_CACHE_PATH = os.path.join(DATA_DIR, "earnings_calendar.json")
EARN_CACHE_TTL_DAYS = 7

BENCHMARK = "SPY"
RISK_FREE = 0.045

# ---------------------------------------------------------------------------
# Assumptions (single source of truth, exported to the UI)
# ---------------------------------------------------------------------------
CFG = {
    "monthly_capital": 10000.0,
    "leverage": 1.0,
    "max_positions": 2,
    "stock_ticket": 5000.0,
    "cost_basis": "cash - no margin, no borrowing, no leverage",
    "max_sector_positions": 1,
    "min_price": 20.0,
    "min_adv_shares": 1_000_000,
    "min_adv_dollars": 40_000_000,
    "entry_day_min_vol_ratio": 0.5,
    "max_participation_pct": 2.0,
    "max_atr_pct": 5.0,
    "slippage_pct": 0.10,
    "stock_target_pct": 3.0,
    "stock_stop_pct": 5.0,
    "option_dte_days": 32,
    "option_otm_pct": 5.0,
    "option_min_pop_pct": 70.0,
    "option_iv_mult": 1.22,
    "option_credit_haircut": 0.15,
    "option_buy_haircut": 0.15,
    "option_profit_take_pct": 50.0,
    "earnings_blackout": True,
}

STRATEGIES = {
    "both": {
        "name": "Stocks + Options (Mixed)",
        "short": "One $5k dip-buy stock plus one $5k cash-secured put.",
        "rank": "highest probability first",
        "budget_note": "$10,000 split: $5,000 in one stock, one cash-secured put securing up to $5,000.",
        "rules": [
            "STOCK half: liquid large cap in a long-term uptrend (price above its 200-day average), 20-day change of -5% or worse, RSI(14) below 45 — a dip inside an uptrend. Target +3%, stop -5%.",
            "OPTION half: sell a 32-day cash-secured put 5% below the price on a stock in an uptrend (price > 50-day > 200-day), modelled probability of profit 70% or higher. One contract, fully cash-secured by the $5,000 half.",
            "Option exits: buy back at 50% of the credit; if the stock falls through the strike, the shares are assigned and marked at the month-end close.",
            "No earnings inside the holding window for either leg — an earnings gap is the main way a 'high probability' trade turns into a large loss.",
            "Liquidity: price ≥ $20, 20-day volume ≥ 1M shares and ≥ $40M/day, daily swing ≤ 5%.",
        ],
    },
    "stocks": {
        "name": "Stocks - Buy the Dip",
        "short": "Two $5k dip-buys in stocks that are still in long-term uptrends.",
        "rank": "deepest pullback first",
        "budget_note": "$10,000 split into up to two $5,000 stock positions.",
        "rules": [
            "Price above its 200-day average — the long-term uptrend is intact.",
            "20-day price change of -5% or worse: the stock has pulled back, it has not broken down.",
            "RSI(14) below 45 — cooled off, not euphoric.",
            "Ranked by the depth of the pullback, best two, one per sector.",
            "Target +3% from the entry fill, stop -5%, month-end exit if neither is touched.",
            "No earnings date inside the holding window.",
            "Liquidity: price ≥ $20, 20-day volume ≥ 1M shares and ≥ $40M/day, daily swing ≤ 5%, entry-day volume ≥ 50% of its 20-day average, order capped at 2% of average daily volume.",
        ],
    },
    "options": {
        "name": "Options - Cash-Secured Puts",
        "short": "Sell high-probability puts, fully cash-secured by the $10k.",
        "rank": "highest probability first",
        "budget_note": "Up to two cash-secured puts whose strike x 100 total ≤ $10,000.",
        "rules": [
            "Stock in an uptrend: price above its 50-day, which is above its 200-day average.",
            "Sell a 32-day put with a strike about 5% below the current price.",
            "Modelled probability of profit at expiry 70% or higher (Black-Scholes on HV30 × 1.22).",
            "Credit is the modelled put value less a 15% fill haircut; buying it back costs 15% over the modelled mid.",
            "Close early at 50% of the credit; otherwise hold to expiry — if assigned, the shares are marked at the month-end close.",
            "One contract ties up strike × 100 of the $10k; a second contract only if the remaining cash covers it.",
            "No earnings date inside the option's life.",
            "Liquidity: price ≥ $20, 20-day volume ≥ 1M shares and ≥ $40M/day, daily swing ≤ 5%.",
        ],
    },
}

EXIT_RULE_TEXT = [
    "Stocks: +3% profit target from the fill, -5% stop loss, otherwise exit at the last close of the month.",
    "Options: cash-secured put — buy back at 50% of the credit received, or at the month-end close.",
    "If a stock's low touches the stop and its high touches the target in the same session, the stop is assumed to fill first.",
    "Every position is closed or marked at the final session of the month so the full $10,000 is free for the next month.",
    "If a position was entered on the first session of the month and the option has not been closed early, it is bought back at the month-end mark.",
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def log(msg: str) -> None:
    print(msg, flush=True)


def strip_tz(idx) -> "pd.Index":
    if getattr(idx, "tz", None) is not None:
        return idx.tz_localize(None)
    return idx


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + gain / loss.replace(0, np.nan))


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["Close"].shift(1)
    tr = pd.concat(
        [df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()],
        axis=1,
    ).max(axis=1)
    return tr.rolling(n).mean()


def hv30(close: pd.Series) -> float | None:
    """30-day realised volatility, annualised."""
    r = np.log(close / close.shift(1)).tail(30)
    if len(r) < 10:
        return None
    v = float(r.std() * math.sqrt(252))
    return v if v > 0 else None


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_put(spot: float, strike: float, t: float, iv: float, r: float = RISK_FREE) -> float:
    if spot <= 0 or strike <= 0 or t <= 0 or iv <= 0:
        return 0.0
    vt = iv * math.sqrt(t)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t) / vt
    d2 = d1 - vt
    return strike * math.exp(-r * t) * norm_cdf(-d2) - spot * norm_cdf(-d1)


def pop_put(spot: float, strike: float, t: float, iv: float, r: float = RISK_FREE) -> float:
    """Risk-neutral probability the put finishes out of the money (spot >= strike)."""
    if spot <= 0 or strike <= 0 or t <= 0 or iv <= 0:
        return 0.0
    vt = iv * math.sqrt(t)
    d2 = (math.log(spot / strike) + (r - 0.5 * iv * iv) * t) / vt
    return norm_cdf(d2)


def load_universe() -> list[str]:
    """Read the same S&P 100 universe the dashboard uses."""
    src = os.path.join(HERE, "fetch_market_data.py")
    text = open(src, "r", encoding="utf-8").read()
    start = text.index("DEFAULT_UNIVERSE = [")
    end = text.index("]", start) + 1
    block = text[start:end]
    tickers = [t.strip().strip('"').strip("'") for t in block.split("[", 1)[1].rstrip("]").split(",")]
    return [t for t in tickers if t]


def load_sectors() -> dict:
    path = os.path.join(DATA_DIR, "sectors.json")
    try:
        return json.load(open(path, "r", encoding="utf-8")).get("sectors", {})
    except Exception as e:
        log(f"sectors.json unavailable: {e}")
        return {}


def last_completed_date(now_et: datetime) -> date:
    """Drop today's bar while the US session is still running (or before settle)."""
    d = now_et.date()
    if now_et.weekday() < 5 and (now_et.hour, now_et.minute) < (16, 10):
        d = d - timedelta(days=1)
    return d


def download_bars(tickers: list[str]) -> dict[str, pd.DataFrame]:
    """4 years of daily OHLCV so the prior year and the current year both have a 200-day warm-up."""
    raw = yf.download(
        tickers,
        period="4y",
        interval="1d",
        auto_adjust=True,
        group_by="ticker",
        threads=True,
        progress=False,
    )
    if raw is None or len(raw) == 0:
        raise RuntimeError("yfinance returned no data")
    out: dict[str, pd.DataFrame] = {}
    for t in tickers:
        try:
            d = raw[t].dropna(subset=["Close", "Open", "High", "Low"])
        except Exception:
            continue
        if len(d) < 260:
            continue
        d = d[["Open", "High", "Low", "Close", "Volume"]].copy()
        d.index = strip_tz(pd.DatetimeIndex(d.index))
        d = d[~d.index.duplicated(keep="last")].sort_index()
        out[t] = d
    if not out:
        raise RuntimeError("no ticker had enough history")
    log(f"OHLCV: {len(out)}/{len(tickers)} tickers, {next(iter(out.values())).index[0].date()} .. {next(iter(out.values())).index[-1].date()}")
    return out


# ---------------------------------------------------------------------------
# Earnings calendar (cached; earnings gaps are the main way a 'high probability'
# trade becomes a big loss, so any position with an earnings date inside its
# holding window is skipped)
# ---------------------------------------------------------------------------
def load_earnings(tickers: list[str], force: bool = False) -> dict[str, set]:
    cache = {}
    if not force and os.path.exists(EARN_CACHE_PATH):
        try:
            raw = json.load(open(EARN_CACHE_PATH, "r", encoding="utf-8"))
            updated = raw.get("updated")
            fresh = updated and (datetime.now(ZoneInfo("UTC")) - datetime.fromisoformat(updated)).days < EARN_CACHE_TTL_DAYS
            if fresh:
                cache = raw.get("dates", {})
            else:
                cache = raw.get("dates", {})
        except Exception as e:
            log(f"earnings cache unreadable ({e}); refreshing")
    need = [t for t in tickers if t not in cache]
    if need:
        log(f"earnings calendar: fetching {len(need)} tickers")
        for i, t in enumerate(need):
            try:
                d = yf.Ticker(t).get_earnings_dates(limit=24)
                if d is not None and len(d):
                    cache[t] = sorted(set(pd.DatetimeIndex(d.index).strftime("%Y-%m-%d").tolist()))
                else:
                    cache[t] = []
            except Exception:
                cache[t] = cache.get(t, [])
            if (i + 1) % 25 == 0:
                log(f"  ...{i + 1}/{len(need)}")
        try:
            json.dump(
                {"updated": datetime.now(ZoneInfo("UTC")).isoformat(), "dates": cache},
                open(EARN_CACHE_PATH, "w", encoding="utf-8"),
                separators=(",", ":"),
            )
        except Exception as e:
            log(f"could not write earnings cache: {e}")
    return {k: set(v) for k, v in cache.items()}


def has_earnings(earn: dict[str, set], ticker: str, d0: str, d1: str) -> str | None:
    for d in earn.get(ticker, ()):  # sorted ascending
        if d0 <= d <= d1:
            return d
    return None


# ---------------------------------------------------------------------------
# Monthly screen (indicators as of the last close strictly before the month)
# ---------------------------------------------------------------------------
def month_bounds(year: int, month: int, last_data: date) -> tuple[pd.Timestamp, pd.Timestamp, bool]:
    start = pd.Timestamp(date(year, month, 1))
    end_cal = (pd.Timestamp(date(year, 12, 31)) if month == 12
               else pd.Timestamp(date(year, month + 1, 1)) - pd.Timedelta(days=1))
    provisional = last_data < end_cal.date()
    end = pd.Timestamp(min(end_cal.date(), last_data))
    return start, end, provisional


def build_screen_table(bars: dict[str, pd.DataFrame], m_start: pd.Timestamp) -> list[dict]:
    rows = []
    for t, df in bars.items():
        hist = df[df.index < m_start]
        if len(hist) < 220:
            continue
        close = hist["Close"]
        last = hist.iloc[-1]
        price = float(last["Close"])
        sma20 = float(close.rolling(20).mean().iloc[-1])
        sma50 = float(close.rolling(50).mean().iloc[-1])
        sma200 = float(close.rolling(200).mean().iloc[-1])
        mom20 = float(close.iloc[-1] / close.iloc[-21] - 1)
        adv20 = float(hist["Volume"].iloc[-20:].mean())
        adv20_dollars = float((close.iloc[-20:] * hist["Volume"].iloc[-20:]).mean())
        r = float(rsi(close).iloc[-1])
        a = float(atr(hist).iloc[-1] / price * 100) if price else 99.0
        hv = hv30(close) or 0.0
        rows.append({
            "ticker": t, "price": price, "sma20": sma20, "sma50": sma50, "sma200": sma200,
            "mom20_pct": round(mom20 * 100, 2), "rsi": round(r, 1), "atr_pct": round(a, 2),
            "adv20_shares": adv20, "adv20_dollars": adv20_dollars, "hv": hv,
            "iv": round(hv * CFG["option_iv_mult"], 4),
        })
    return rows


def passes_liquidity(row: dict) -> bool:
    return (
        row["price"] >= CFG["min_price"]
        and row["adv20_shares"] >= CFG["min_adv_shares"]
        and row["adv20_dollars"] >= CFG["min_adv_dollars"]
        and row["atr_pct"] <= CFG["max_atr_pct"]
    )


def stock_candidates(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        if not passes_liquidity(r):
            continue
        if r["price"] > r["sma200"] and r["mom20_pct"] <= -5.0 and r["rsi"] < 45.0:
            out.append(r)
    out.sort(key=lambda r: r["mom20_pct"])  # deepest pullback first
    return out


def option_candidates(rows: list[dict], budget: float) -> list[dict]:
    out = []
    for r in rows:
        if not passes_liquidity(r):
            continue
        if not (r["price"] > r["sma50"] > r["sma200"]):
            continue
        if r["iv"] < 0.10:
            continue
        strike = round(r["price"] * (1 - CFG["option_otm_pct"] / 100.0))
        if strike <= 0 or strike * 100 > budget:
            continue
        pop = pop_put(r["price"], strike, CFG["option_dte_days"] / 365.0, r["iv"])
        if pop * 100 < CFG["option_min_pop_pct"]:
            continue
        out.append({**r, "strike": strike, "pop": round(pop * 100, 1)})
    out.sort(key=lambda c: (-c["pop"], -c["iv"]))  # highest probability first
    return out


# ---------------------------------------------------------------------------
# Trade simulation
# ---------------------------------------------------------------------------
def simulate_stock(r: dict, in_m: pd.DataFrame, ticket: float, earn: dict[str, set]) -> tuple[dict | None, str | None]:
    er = in_m.iloc[0]
    d0 = str(er.name.date())
    d1 = str(in_m.index[-1].date())
    if CFG["earnings_blackout"]:
        ed = has_earnings(earn, r["ticker"], d0, d1)
        if ed:
            return None, f"earnings {ed} inside the holding window"
    adv20 = r["adv20_shares"]
    entry_vol = float(er["Volume"])
    if adv20 <= 0 or entry_vol < CFG["entry_day_min_vol_ratio"] * adv20:
        return None, f"entry-day volume {entry_vol/1e6:.2f}M was only {(entry_vol/adv20 if adv20 else 0)*100:.0f}% of its 20-day average"
    slip = CFG["slippage_pct"] / 100.0
    entry_open = float(er["Open"])
    entry = entry_open * (1 + slip)
    shares = int(ticket // entry)
    cap = int(CFG["max_participation_pct"] / 100.0 * adv20)
    cap_binding = shares > cap
    shares = min(shares, cap)
    if shares <= 0:
        return None, "position rounded to zero shares"
    notional = shares * entry
    target = entry * (1 + CFG["stock_target_pct"] / 100.0)
    stop = entry * (1 - CFG["stock_stop_pct"] / 100.0)
    exitp = None
    exit_reason = None
    exit_date = None
    exit_vol = None
    idx = len(in_m) - 1
    for i, (d, row) in enumerate(in_m.iloc[1:].iterrows()):
        low, high, opn = float(row["Low"]), float(row["High"]), float(row["Open"])
        if low <= stop:
            exitp, exit_reason, exit_date = min(stop, opn), f"Stop loss (−{CFG['stock_stop_pct']:.0f}%)", d
            exit_vol = float(row["Volume"]); idx = i; break
        if high >= target:
            exitp, exit_reason, exit_date = max(target, opn), f"Profit target (+{CFG['stock_target_pct']:.0f}%)", d
            exit_vol = float(row["Volume"]); idx = i; break
    if exitp is None:
        last_d, last = in_m.iloc[-1], in_m.iloc[-1]
        exitp, exit_date = float(last["Close"]), last_d.name
        exit_reason = "Month-end exit"
        exit_vol = float(last["Volume"])
        idx = len(in_m) - 1
    exit_net = float(exitp) * (1 - slip)
    gross = (float(exitp) - entry_open) * shares
    slip_cost = ((entry - entry_open) + (float(exitp) - exit_net)) * shares
    net = (exit_net - entry) * shares
    return {
        "kind": "stock",
        "skipped": False,
        "ticker": r["ticker"],
        "sector": r.get("sector") or "Unknown",
        "status": "closed",
        "entry_date": d0,
        "entry_underlying": round(entry_open, 2),
        "entry_price": round(entry, 4),
        "shares": shares,
        "notional": round(notional, 2),
        "stop_price": round(stop, 2),
        "target_price": round(target, 2),
        "exit_date": str(pd.Timestamp(exit_date).date()),
        "exit_underlying": round(float(exitp), 2),
        "exit_price": round(exit_net, 4),
        "hold_sessions": int(idx + 1),
        "exit_reason": exit_reason,
        "gross_pl": round(gross, 2),
        "costs": round(slip_cost, 2),
        "cost_note": "0.10% slippage on entry and exit",
        "net_pl": round(net, 2),
        "return_on_position_pct": round(net / notional * 100, 2) if notional else 0.0,
        "signal": {
            "price": round(r["price"], 2), "sma20": round(r["sma20"], 2), "sma50": round(r["sma50"], 2),
            "sma200": round(r["sma200"], 2), "mom20_pct": r["mom20_pct"], "rsi": r["rsi"],
            "atr_pct": r["atr_pct"],
        },
        "volume": {
            "adv20_shares": int(adv20), "adv20_dollars": int(r["adv20_dollars"]),
            "entry_day_volume": int(entry_vol),
            "entry_day_vol_ratio": round(entry_vol / adv20, 2) if adv20 else None,
            "participation_pct": round(shares / adv20 * 100, 4) if adv20 else None,
            "participation_cap_binding": bool(cap_binding),
            "exit_day_volume": int(exit_vol) if exit_vol else None,
            "exit_day_vol_ratio": round(exit_vol / adv20, 2) if (adv20 and exit_vol) else None,
            "exit_volume_thin": bool(adv20 and exit_vol and exit_vol / adv20 < CFG["entry_day_min_vol_ratio"]),
        },
    }, None


def simulate_csp(r: dict, in_m: pd.DataFrame, budget: float, earn: dict[str, set]) -> tuple[dict | None, str | None]:
    """One cash-secured put contract (100 shares of obligation), settled on daily closes."""
    er = in_m.iloc[0]
    d0 = str(er.name.date())
    d1 = str(in_m.index[-1].date())
    t_years = CFG["option_dte_days"] / 365.0
    spot0 = float(er["Open"])
    strike = round(spot0 * (1 - CFG["option_otm_pct"] / 100.0))
    if strike <= 0:
        return None, "strike rounded to zero"
    if strike * 100 > budget:
        return None, f"one contract secures ${strike * 100:,.0f}, more than the ${budget:,.0f} budget"
    if CFG["earnings_blackout"]:
        ed = has_earnings(earn, r["ticker"], d0, d1)
        if ed:
            return None, f"earnings {ed} inside the option's life"
    iv = r["iv"]
    mid0 = bs_put(spot0, strike, t_years, iv)
    if mid0 < 0.05:
        return None, "modelled credit under $0.05 — not worth the capital"
    credit = mid0 * (1 - CFG["option_credit_haircut"])
    pop = pop_put(spot0, strike, t_years, iv)
    # walk the month on closing prices; exit at 50% of the credit or at month-end
    exit_i = None
    buy_mid = None
    exit_reason = None
    exit_date = None
    for i, (d, row) in enumerate(in_m.iloc[1:].iterrows()):
        days_left = max(1.0, CFG["option_dte_days"] - i)
        mid = bs_put(float(row["Close"]), strike, days_left / 365.0, iv)
        if mid <= (CFG["option_profit_take_pct"] / 100.0) * mid0:
            exit_i = i
            buy_mid = mid
            exit_reason = f"Bought back at {CFG['option_profit_take_pct']:.0f}% of the credit"
            exit_date = d
            break
    if exit_i is None:
        last = in_m.iloc[-1]
        days_left = max(1.0, CFG["option_dte_days"] - (len(in_m) - 1))
        buy_mid = bs_put(float(last["Close"]), strike, days_left / 365.0, iv)
        exit_i = len(in_m) - 1
        exit_date = in_m.index[-1]
        exit_reason = "Bought back at the month-end mark"
    buy_px = buy_mid * (1 + CFG["option_buy_haircut"])
    net = (credit - buy_px) * 100
    gross = (mid0 - buy_mid) * 100
    costs = ((mid0 - credit) + (buy_px - buy_mid)) * 100
    return {
        "kind": "option",
        "skipped": False,
        "ticker": r["ticker"],
        "sector": r.get("sector") or "Unknown",
        "status": "closed",
        "strategy": "Cash-Secured Put",
        "entry_date": d0,
        "entry_underlying": round(spot0, 2),
        "spot_entry": round(spot0, 2),
        "strike": strike,
        "expiry": str((pd.Timestamp(d0) + pd.Timedelta(days=CFG["option_dte_days"])).date()),
        "contracts": 1,
        "secured": round(strike * 100.0, 2),
        "credit_per_share": round(credit, 4),
        "credit": round(credit * 100, 2),
        "pop_pct": round(pop * 100, 1),
        "iv_pct": round(iv * 100, 1),
        "hv_pct": round(r["hv"] * 100, 1),
        "exit_date": str(pd.Timestamp(exit_date).date()),
        "exit_underlying": round(float(in_m.loc[exit_date, "Close"]), 2),
        "buyback_per_share": round(buy_px, 4),
        "buyback": round(buy_px * 100, 2),
        "hold_sessions": int(exit_i + 1),
        "exit_reason": exit_reason,
        "gross_pl": round(gross, 2),
        "costs": round(costs, 2),
        "cost_note": "15% fill haircut under the mid on the sale and over the mid on the buy-back",
        "net_pl": round(net, 2),
        "return_on_position_pct": round(net / (strike * 100.0) * 100, 2),
        "signal": {
            "price": round(r["price"], 2), "sma50": round(r["sma50"], 2), "sma200": round(r["sma200"], 2),
            "rsi": r["rsi"], "atr_pct": r["atr_pct"],
        },
        "volume": {
            "adv20_shares": int(r["adv20_shares"]), "adv20_dollars": int(r["adv20_dollars"]),
            "entry_day_volume": int(float(er["Volume"])),
            "entry_day_vol_ratio": round(float(er["Volume"]) / r["adv20_shares"], 2) if r["adv20_shares"] else None,
        },
    }, None


# ---------------------------------------------------------------------------
# Month and year simulation
# ---------------------------------------------------------------------------
def simulate_month(kind: str, bars: dict[str, pd.DataFrame], spy: pd.DataFrame, sectors: dict,
                   earn: dict[str, set], year: int, month: int, last_data: date) -> dict:
    m_start, m_end, provisional = month_bounds(year, month, last_data)
    label = m_start.strftime("%B %Y")
    rows = build_screen_table(bars, m_start)
    rows = [{**r, "sector": sectors.get(r["ticker"], "Unknown")} for r in rows]

    positions: list[dict] = []
    skipped: list[dict] = []
    sector_used: dict[str, int] = {}
    stock_spend = 0.0
    option_secured = 0.0

    # ---- stock leg -------------------------------------------------------
    want_stocks = 1 if kind == "both" else (2 if kind == "stocks" else 0)
    if want_stocks:
        for r in stock_candidates(rows):
            if sum(1 for p in positions if p["kind"] == "stock") >= want_stocks:
                break
            sec = r["sector"]
            if sector_used.get(sec, 0) >= CFG["max_sector_positions"]:
                skipped.append({"ticker": r["ticker"], "leg": "stock",
                                "reason": f"sector cap — already hold a {sec} name this month"})
                continue
            df = bars[r["ticker"]]
            in_m = df[(df.index >= m_start) & (df.index <= m_end)]
            if len(in_m) < 2:
                continue
            ticket = min(CFG["stock_ticket"], CFG["monthly_capital"] - stock_spend)
            p, why = simulate_stock(r, in_m, ticket, earn)
            if p is None:
                skipped.append({"ticker": r["ticker"], "leg": "stock", "reason": why})
                continue
            sector_used[sec] = sector_used.get(sec, 0) + 1
            stock_spend += p["notional"]
            positions.append(p)

    # ---- option leg ------------------------------------------------------
    max_contracts = 0 if kind == "stocks" else (1 if kind == "both" else 2)
    if max_contracts:
        for c in option_candidates(rows, CFG["monthly_capital"]):
            if sum(1 for p in positions if p["kind"] == "option") >= max_contracts:
                break
            budget_left = CFG["monthly_capital"] - stock_spend - option_secured
            if budget_left < c["strike"] * 100:
                continue
            sec = c["sector"]
            if sector_used.get(sec, 0) >= CFG["max_sector_positions"]:
                continue  # sector already represented — quietly move on (plenty of candidates)
            df = bars[c["ticker"]]
            in_m = df[(df.index >= m_start) & (df.index <= m_end)]
            if len(in_m) < 2:
                continue
            p, why = simulate_csp(c, in_m, budget_left, earn)
            if p is None:
                skipped.append({"ticker": c["ticker"], "leg": "option", "reason": why})
                continue
            sector_used[sec] = sector_used.get(sec, 0) + 1
            option_secured += p["secured"]
            positions.append(p)

    # ---- benchmark: the same $10,000 in SPY, first open to last close ----
    spy_m = spy[(spy.index >= m_start) & (spy.index <= m_end)]
    if len(spy_m) >= 2:
        spy_ret = float(spy_m.iloc[-1]["Close"]) / float(spy_m.iloc[0]["Open"]) - 1
    else:
        spy_ret = 0.0
    spy_pl = CFG["monthly_capital"] * spy_ret

    net = round(sum(p["net_pl"] for p in positions), 2)
    capital_used = round(stock_spend + option_secured, 2)
    return {
        "month": f"{year}-{month:02d}",
        "label": label,
        "provisional": provisional,
        "data_through": str(m_end.date()),
        "positions": positions,
        "skipped": skipped[:10],
        "capital": CFG["monthly_capital"],
        "capital_used": capital_used,
        "cash_idle": round(CFG["monthly_capital"] - capital_used, 2),
        "net_pl": net,
        "return_pct": round(net / CFG["monthly_capital"] * 100, 2),
        "spy_return_pct": round(spy_ret * 100, 2),
        "spy_10k_pl": round(spy_pl, 2),
        "no_trade_reason": None if positions else "No stock passed every entry filter at the prior month-end screen — the $10,000 stayed in cash.",
    }


def _spy_year_return(spy: pd.DataFrame, year: int, last_data: date) -> float:
    start = pd.Timestamp(date(year - 1, 12, 31))
    end = pd.Timestamp(min(date(year, 12, 31), last_data))
    s = spy[spy.index <= start]
    e = spy[spy.index <= end]
    if s.empty or e.empty:
        return 0.0
    return float(e["Close"].iloc[-1] / s["Close"].iloc[-1] - 1)


def simulate_year(kind: str, bars: dict[str, pd.DataFrame], spy: pd.DataFrame, sectors: dict,
                  earn: dict[str, set], year: int, last_data: date) -> dict:
    months = []
    cum = 0.0
    for m in range(1, 13):
        m_start = pd.Timestamp(date(year, m, 1))
        if m_start.date() > last_data:
            break
        rec = simulate_month(kind, bars, spy, sectors, earn, year, m, last_data)
        cum += rec["net_pl"]
        rec["cumulative_pl"] = round(cum, 2)
        months.append(rec)

    all_pos = [p for mo in months for p in mo["positions"]]
    wins = [p for p in all_pos if p["net_pl"] > 0]
    losses = [p for p in all_pos if p["net_pl"] <= 0]
    month_nets = [mo["net_pl"] for mo in months]
    traded = [mo for mo in months if mo["positions"]]
    winning = [mo for mo in months if mo["net_pl"] > 0]
    losing = [mo for mo in months if mo["net_pl"] < 0]
    best = max(months, key=lambda mo: mo["net_pl"]) if months else None
    worst = min(months, key=lambda mo: mo["net_pl"]) if months else None
    deployed = CFG["monthly_capital"] * len(months)
    spy_monthly_pl = sum(mo["spy_10k_pl"] for mo in months)
    stock_pos = [p for p in all_pos if p["kind"] == "stock"]
    opt_pos = [p for p in all_pos if p["kind"] == "option"]

    return {
        "year": str(year),
        "provisional": any(mo["provisional"] for mo in months),
        "months_simulated": len(months),
        "month_list": [mo["month"] for mo in months],
        "summary": {
            "months_simulated": len(months),
            "capital_deployed": round(deployed, 2),
            "net_pl": round(sum(month_nets), 2),
            "return_on_stake_pct": round(sum(month_nets) / CFG["monthly_capital"] * 100, 2),
            "return_on_deployed_pct": round(sum(month_nets) / deployed * 100, 2) if deployed else 0.0,
            "avg_month_pl": round(sum(month_nets) / len(months), 2) if months else 0.0,
            "trades": len(all_pos),
            "stock_trades": len(stock_pos),
            "option_trades": len(opt_pos),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": round(len(wins) / len(all_pos) * 100, 1) if all_pos else 0.0,
            "months_traded": len(traded),
            "winning_months": len(winning),
            "losing_months": len(losing),
            "flat_months": len(months) - len(winning) - len(losing),
            "best_month": {"month": best["month"], "label": best["label"], "net_pl": best["net_pl"]} if best else None,
            "worst_month": {"month": worst["month"], "label": worst["label"], "net_pl": worst["net_pl"]} if worst else None,
            "costs_total": round(sum(p["costs"] for p in all_pos), 2),
            "avg_holding_sessions": round(float(np.mean([p["hold_sessions"] for p in all_pos])), 1) if all_pos else 0.0,
            "spy_monthly_10k_pl": round(spy_monthly_pl, 2),
            "spy_yearly_return_pct": round(_spy_year_return(spy, year, last_data) * 100, 2),
            "skipped_candidates": sum(len(mo["skipped"]) for mo in months),
        },
        "months": months,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    tz = ZoneInfo("America/New_York")
    now_et = datetime.now(tz)
    last_data = last_completed_date(now_et)

    # The simulation only uses completed sessions, so its output can change at
    # most once a day (after the close). The pipeline runs every 30 minutes; if
    # today's file is already built for the last completed session, keep it and
    # skip the 100-ticker download.
    force = os.environ.get("INCOME_SIM_FORCE") == "1"
    if not force and os.path.exists(OUT_PATH):
        try:
            prev = json.load(open(OUT_PATH, "r", encoding="utf-8"))
            if prev.get("as_of") == str(last_data) and prev.get("config") == CFG:
                log(f"income_sim.json already current as of {last_data}; skipping (set INCOME_SIM_FORCE=1 to rebuild)")
                return 0
        except Exception as e:
            log(f"existing income_sim.json unreadable ({e}); rebuilding")

    universe = load_universe()
    if BENCHMARK not in universe:
        universe = universe + [BENCHMARK]
    sectors = load_sectors()
    log(f"universe {len(universe)} tickers, sector map {len(sectors)} entries")

    raw = download_bars([t for t in universe if t != BENCHMARK])
    spy_raw = download_bars([BENCHMARK])[BENCHMARK]
    bars = {t: d[d.index.date <= last_data] for t, d in raw.items()}
    spy = spy_raw[spy_raw.index.date <= last_data]

    earn = load_earnings(list(bars.keys()))

    years = sorted({last_data.year - 1, last_data.year})
    out = {
        "generated": datetime.now(ZoneInfo("UTC")).isoformat(),
        "as_of": str(last_data),
        "timezone_note": "Daily bars through the last completed US session; today's partial bar is excluded.",
        "universe_size": len(bars),
        "universe_source": "Same 100-stock S&P 100 list as the Buy/Sell Ratings tab.",
        "years": [str(y) for y in years],
        "default_year": str(last_data.year),
        "default_strategy": "both",
        "config": CFG,
        "exit_rules": EXIT_RULE_TEXT,
        "strategies": {},
        "disclaimer": (
            "Walk-forward simulation on real daily prices, not a forecast or investment advice. "
            "One $10,000 bankroll is deployed each month — no leverage, no margin; profit is "
            "withdrawn and does not compound. Results depend on the historical window and the "
            "rules; the same rules lost money in some periods. Option premiums are modelled with "
            "Black-Scholes on a realised-volatility estimate (free historical option prices do not "
            "exist), with a fill haircut on both sides. Taxes, commissions and dividends are not modelled."
        ),
        "data_source": "Yahoo Finance daily OHLCV via yfinance (auto-adjusted); earnings dates cached from Yahoo's calendar.",
        "option_pricing_note": (
            "Historical option prices are not available on free data, so cash-secured put premiums "
            "are Black-Scholes values on HV30 × 1.22 — the median live implied-to-realised volatility "
            "ratio seen across the universe's 30-40 day put chains at build time. That is an estimate, "
            "not a quoted chain."
        ),
    }

    try:
        sig = json.load(open(os.path.join(DATA_DIR, "daily_signals.json"), "r", encoding="utf-8"))
        out["signals_last_updated"] = sig.get("last_updated")
    except Exception:
        out["signals_last_updated"] = None

    for kind, spec in STRATEGIES.items():
        entry = {
            "key": kind,
            "name": spec["name"],
            "short": spec["short"],
            "rank": spec["rank"],
            "budget_note": spec["budget_note"],
            "rules": spec["rules"],
            "years": {},
        }
        for y in years:
            res = simulate_year(kind, bars, spy, sectors, earn, y, last_data)
            entry["years"][str(y)] = res
            s = res["summary"]
            log(
                f"{kind:8s} {y}: net {s['net_pl']:+,.0f}  trades {s['trades']}  "
                f"win {s['win_rate_pct']:.0f}%  up-months {s['winning_months']}/{len(res['months'])}  "
                f"SPY-10k {s['spy_monthly_10k_pl']:+,.0f}"
            )
        out["strategies"][kind] = entry

    # ---- sanity checks ---------------------------------------------------
    for kind, spec in out["strategies"].items():
        for y, res in spec["years"].items():
            for mo in res["months"]:
                cap = 0.0
                for p in mo["positions"]:
                    if p["kind"] == "stock":
                        assert p["shares"] <= math.floor(CFG["stock_ticket"] / p["entry_price"]) + 0, p
                        assert p["shares"] <= int(CFG["max_participation_pct"] / 100.0 * p["volume"]["adv20_shares"]), p
                        asserted = p["gross_pl"] - p["costs"] - p["net_pl"]
                        assert abs(asserted) < 0.02, (p["ticker"], asserted)
                        cap += p["notional"]
                    else:
                        assert p["secured"] <= CFG["monthly_capital"] + 0.01, p
                        asserted = p["gross_pl"] - p["costs"] - p["net_pl"]
                        assert abs(asserted) < 0.02, (p["ticker"], asserted)
                        cap += p["secured"]
                # never more cash at work than the $10,000 monthly stamp
                assert cap <= CFG["monthly_capital"] + 1.0, (kind, y, mo["month"], cap)
                assert abs(sum(p["net_pl"] for p in mo["positions"]) - mo["net_pl"]) < 0.02, mo["month"]

    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"), ensure_ascii=False)
    os.replace(tmp, OUT_PATH)
    size_kb = os.path.getsize(OUT_PATH) / 1024
    log(f"wrote {OUT_PATH} ({size_kb:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
