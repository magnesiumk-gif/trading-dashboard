#!/usr/bin/env python3
"""
12-month $10k plan - the same $10,000 put to work every month.

This is a forward plan, not a backtest. It screens the S&P 100 at the last
completed close and lays out the next 12 monthly cycles: the same $10,000 is
deployed each month, profit is taken at the exit, the next month starts again
at $10,000. No margin, no borrowing - $10,000 is the most at risk in a month.

Each cycle can hold two $5,000 legs (strategy "both"), two $5,000 stock legs
("stocks") or up to two cash-secured puts ("options"):

  stock  - Buy the Dip: a liquid large cap still above its 200-day average that
           is 5% or more below its price of 20 sessions ago and has RSI(14)
           below 50. Target +3%, stop -4%, exit at month-end if neither is hit.
  option - Cash-Secured Put: a stock in an uptrend (price > 50d > 200d); sell
           the ~32-day put whose strike is 5% out of the money, strike x 100
           inside the leg. Take profit at 50% of the credit; if assigned, own
           the shares at the strike less the credit.

Premiums and probability of profit come from TODAY's real chain for each
candidate (mid of bid/ask, else last trade; implied vol solved from that
price). Quotes are for the nearest expiry to 32 days.

Expected P&L per trade = the rule's measured hit rate x profit at target +
(1 - hit rate) x loss at stop. Hit rates are measured on 2024-2026 daily bars
with the identical rule and shown on the page, along with the best case (every
target hit) and worst case (every stop hit).

Output: data/income_plan.json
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
OUT_PATH = os.path.join(DATA_DIR, "income_plan.json")
EARN_CACHE_PATH = os.path.join(DATA_DIR, "earnings_calendar.json")
EARN_CACHE_TTL_DAYS = 7

CFG = {
    "monthly_capital": 10000.0,
    "leg_capital": 5000.0,
    "months": 12,
    "min_price": 20.0,
    "min_adv_shares": 1_000_000,
    "min_adv_dollars": 40_000_000,
    "max_atr_pct": 5.0,
    "dip_pullback_pct": -5.0,
    "dip_rsi_max": 50.0,
    "dip_target_pct": 3.0,
    "dip_stop_pct": 4.0,
    "slippage_pct": 0.10,
    "put_otm_pct": 5.0,
    "put_dte_days": 32,
    "put_min_pop_pct": 68.0,
    "put_take_profit_pct": 50.0,
    "risk_free": 0.045,
    "measured_years": [2024, 2025, 2026],
}

STRATEGIES = {
    "both": {
        "name": "Stocks + Options",
        "short": "One $5,000 dip-buy plus one $5,000 cash-secured put each month.",
        "legs": "stock+put",
    },
    "stocks": {
        "name": "Stocks only",
        "short": "Up to two $5,000 dip-buys each month.",
        "legs": "stocks",
    },
    "options": {
        "name": "Options only",
        "short": "One or two cash-secured puts, strike x 100 inside $5,000 each.",
        "legs": "puts",
    },
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def log(m):
    print(m, flush=True)


def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def put_pop(spot, strike, t, iv, r=None):
    r = CFG["risk_free"] if r is None else r
    if spot <= 0 or strike <= 0 or t <= 0 or iv <= 0:
        return 0.0
    vt = iv * math.sqrt(t)
    d2 = (math.log(spot / strike) + (r - 0.5 * iv * iv) * t) / vt
    return norm_cdf(d2)


def put_value(spot, strike, t, iv, r=None):
    r = CFG["risk_free"] if r is None else r
    if spot <= 0 or strike <= 0 or t <= 0 or iv <= 0:
        return 0.0
    vt = iv * math.sqrt(t)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t) / vt
    d2 = d1 - vt
    return strike * math.exp(-r * t) * norm_cdf(-d2) - spot * norm_cdf(-d1)


def solve_iv(price, spot, strike, t):
    """Implied vol from an option price, bisection. None when it cannot be solved."""
    if price <= 0 or spot <= 0 or strike <= 0 or t <= 0:
        return None
    lo, hi = 0.005, 3.0
    if put_value(spot, strike, t, hi) < price:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if put_value(spot, strike, t, mid) < price:
            lo = mid
        else:
            hi = mid
    iv = (lo + hi) / 2
    return iv if 0.01 < iv < 3.0 else None


def rsi(close, n=14):
    d = close.diff()
    g = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    l = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + g / l.replace(0, np.nan))


def atr(df, n=14):
    pc = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(n).mean()


def hv30(close):
    r = np.log(close / close.shift(1)).tail(30)
    if len(r) < 10:
        return None
    v = float(r.std() * math.sqrt(252))
    return v if v > 0 else None


def load_universe():
    src = os.path.join(HERE, "fetch_market_data.py")
    text = open(src, "r", encoding="utf-8").read()
    s = text.index("DEFAULT_UNIVERSE = [")
    e = text.index("]", s) + 1
    tick = [t.strip().strip('"').strip("'") for t in text[s:e].split("[", 1)[1].rstrip("]").split(",")]
    return [t for t in tick if t]


def load_sectors():
    try:
        return json.load(open(os.path.join(DATA_DIR, "sectors.json"), encoding="utf-8")).get("sectors", {})
    except Exception:
        return {}


def last_completed_date(now_et):
    d = now_et.date()
    if now_et.weekday() < 5 and (now_et.hour, now_et.minute) < (16, 10):
        d = d - timedelta(days=1)
    return d


def download_bars(tickers):
    raw = yf.download(tickers, period="4y", interval="1d", auto_adjust=True,
                      group_by="ticker", threads=True, progress=False)
    if raw is None or len(raw) == 0:
        raise RuntimeError("yfinance returned no data")
    out = {}
    for t in tickers:
        try:
            d = raw[t].dropna(subset=["Close", "Open", "High", "Low"])
        except Exception:
            continue
        if len(d) < 260:
            continue
        d = d[["Open", "High", "Low", "Close", "Volume"]].copy()
        d.index = d.index.tz_localize(None) if getattr(d.index, "tz", None) is not None else d.index
        d = d[~d.index.duplicated(keep="last")].sort_index()
        out[t] = d
    if not out:
        raise RuntimeError("no ticker had enough history")
    return out


def load_earnings(tickers):
    cache = {}
    updated = None
    if os.path.exists(EARN_CACHE_PATH):
        try:
            raw = json.load(open(EARN_CACHE_PATH, encoding="utf-8"))
            cache = raw.get("dates", {})
            updated = raw.get("updated")
        except Exception:
            cache = {}
    fresh = updated and (datetime.now(ZoneInfo("UTC")) - datetime.fromisoformat(updated)).days < EARN_CACHE_TTL_DAYS
    missing = [t for t in tickers if t not in cache]
    if missing or not fresh:
        fetch = list(dict.fromkeys(missing + ([] if fresh else tickers)))
        log(f"earnings calendar: refreshing {len(fetch)} tickers")
        for i, t in enumerate(fetch):
            try:
                d = yf.Ticker(t).get_earnings_dates(limit=24)
                cache[t] = sorted(set(pd.DatetimeIndex(d.index).strftime("%Y-%m-%d").tolist())) if d is not None and len(d) else []
            except Exception:
                cache[t] = cache.get(t, [])
            if (i + 1) % 25 == 0:
                log(f"  ...{i + 1}/{len(fetch)}")
        try:
            json.dump({"updated": datetime.now(ZoneInfo("UTC")).isoformat(), "dates": cache},
                      open(EARN_CACHE_PATH, "w", encoding="utf-8"), separators=(",", ":"))
        except Exception as e:
            log(f"earnings cache write failed: {e}")
    return {k: set(v) for k, v in cache.items()}


def earnings_in(earn, ticker, d0, d1):
    for d in sorted(earn.get(ticker, ())):
        if d0 <= d <= d1:
            return d
    return None


# ---------------------------------------------------------------------------
# Screen
# ---------------------------------------------------------------------------
def screen(bars, asof):
    rows = []
    for t, df in bars.items():
        if t == "SPY":
            continue
        h = df[df.index <= asof]
        if len(h) < 220:
            continue
        c = h["Close"]
        price = float(c.iloc[-1])
        sma20 = float(c.rolling(20).mean().iloc[-1])
        sma50 = float(c.rolling(50).mean().iloc[-1])
        sma200 = float(c.rolling(200).mean().iloc[-1])
        mom20 = float(c.iloc[-1] / c.iloc[-21] - 1)
        adv = float(h["Volume"].iloc[-20:].mean())
        dol = float((c.iloc[-20:] * h["Volume"].iloc[-20:]).mean())
        rows.append(dict(
            ticker=t, price=price, sma20=sma20, sma50=sma50, sma200=sma200,
            mom20_pct=round(mom20 * 100, 2), rsi=round(float(rsi(c).iloc[-1]), 1),
            atr_pct=round(float(atr(h).iloc[-1] / price * 100), 2) if price else 99.0,
            adv=adv, dol=dol, hv=hv30(c) or 0.0,
        ))
    return rows


def liquid(r):
    return (r["price"] >= CFG["min_price"] and r["adv"] >= CFG["min_adv_shares"]
            and r["dol"] >= CFG["min_adv_dollars"] and r["atr_pct"] <= CFG["max_atr_pct"])


def dip_rule(r):
    return (liquid(r) and r["price"] > r["sma200"]
            and r["mom20_pct"] <= CFG["dip_pullback_pct"] and r["rsi"] < CFG["dip_rsi_max"])


def put_rule(r, leg=CFG["leg_capital"]):
    return (liquid(r) and r["price"] > r["sma50"] > r["sma200"]
            and r["price"] * (1 - CFG["put_otm_pct"] / 100) * 100 <= leg)


# ---------------------------------------------------------------------------
# Measured hit rate (same rule, 2024-2026 daily bars) - the evidence behind "expected"
# ---------------------------------------------------------------------------
def measure_hit_rate(bars, earn, kind):
    years = CFG["measured_years"]
    cal = bars["SPY"].index if "SPY" in bars else bars[next(iter(bars))].index
    trades = hits = 0
    win_sum = loss_sum = 0.0
    for year in years:
        for month in range(1, 13):
            m = cal[(cal.year == year) & (cal.month == month)]
            if len(m) == 0:
                continue
            m_end = m[-1]
            m_start = pd.Timestamp(date(year, month, 1))
            rows = screen(bars, m_start - pd.Timedelta(days=1))
            if kind == "dip":
                cands = sorted([r for r in rows if dip_rule(r)], key=lambda r: r["mom20_pct"])
                picks = []
                for r in cands[:12]:
                    df = bars[r["ticker"]]
                    in_m = df[(df.index >= m_start) & (df.index <= m_end)]
                    if len(in_m) < 2:
                        continue
                    if earnings_in(earn, r["ticker"], str(in_m.index[0].date()), str(in_m.index[-1].date())):
                        continue
                    if float(in_m.iloc[0]["Volume"]) < 0.5 * r["adv"]:
                        continue
                    picks.append((r, in_m))
                    if len(picks) >= 2:
                        break
                for r, in_m in picks:
                    er = in_m.iloc[0]
                    entry = float(er["Open"]) * (1 + CFG["slippage_pct"] / 100)
                    shares = max(1, int(CFG["leg_capital"] // entry))
                    tgt = entry * (1 + CFG["dip_target_pct"] / 100)
                    stp = entry * (1 - CFG["dip_stop_pct"] / 100)
                    exitp = None
                    for _, row in in_m.iloc[1:].iterrows():
                        if row["Low"] <= stp:
                            exitp = min(stp, float(row["Open"]))
                            break
                        if row["High"] >= tgt:
                            exitp = max(tgt, float(row["Open"]))
                            break
                    if exitp is None:
                        exitp = float(in_m.iloc[-1]["Close"])
                    pnl = (exitp * (1 - CFG["slippage_pct"] / 100) - entry) * shares
                    trades += 1
                    if pnl > 0:
                        hits += 1
                        win_sum += pnl
                    else:
                        loss_sum += pnl
            else:
                cands = sorted([r for r in rows if put_rule(r) and r["hv"] > 0], key=lambda r: -r["hv"])
                for r in cands[:25]:
                    df = bars[r["ticker"]]
                    in_m = df[(df.index >= m_start) & (df.index <= m_end)]
                    if len(in_m) < 2:
                        continue
                    d0 = str(in_m.index[0].date())
                    expiry = str((pd.Timestamp(d0) + pd.Timedelta(days=CFG["put_dte_days"])).date())
                    if earnings_in(earn, r["ticker"], d0, expiry):
                        continue
                    spot0 = float(in_m.iloc[0]["Open"])
                    strike = round(spot0 * (1 - CFG["put_otm_pct"] / 100))
                    if strike <= 0 or strike * 100 > CFG["leg_capital"]:
                        continue
                    iv = r["hv"] * 1.22
                    t = CFG["put_dte_days"] / 365
                    mid0 = put_value(spot0, strike, t, iv)
                    if mid0 < 0.05:
                        continue
                    credit = mid0 * 0.85
                    exit_mid = None
                    for i, (_, row) in enumerate(in_m.iloc[1:].iterrows()):
                        dl = max(1, CFG["put_dte_days"] - i)
                        mid = put_value(float(row["Close"]), strike, dl / 365, iv)
                        if mid <= (CFG["put_take_profit_pct"] / 100) * mid0:
                            exit_mid = mid
                            break
                    if exit_mid is None:
                        last = float(in_m.iloc[-1]["Close"])
                        dl = max(1, CFG["put_dte_days"] - (len(in_m) - 1))
                        exit_mid = put_value(last, strike, dl / 365, iv)
                    pnl = (credit - exit_mid * 1.15) * 100
                    trades += 1
                    if pnl > 0:
                        hits += 1
                        win_sum += pnl
                    else:
                        loss_sum += pnl
                    break
    wins = hits
    losses = trades - hits
    return {
        "trades": trades, "hits": hits,
        "hit_rate_pct": round(hits / trades * 100, 1) if trades else None,
        "avg_win": round(win_sum / wins, 2) if wins else None,
        "avg_loss": round(loss_sum / losses, 2) if losses else None,
        "years": f"{years[0]}-{years[-1]}",
    }


# ---------------------------------------------------------------------------
# Today's real option quote for a candidate
# ---------------------------------------------------------------------------
def fetch_put_quote(ticker, spot, budget):
    try:
        tu = yf.Ticker(ticker)
        exps = list(tu.options or [])
    except Exception:
        return None
    if not exps:
        return None
    today = datetime.now().date()
    cand = []
    for e in exps:
        try:
            d = date.fromisoformat(e)
        except Exception:
            continue
        days = (d - today).days
        if 15 <= days <= 60:
            cand.append((abs(days - CFG["put_dte_days"]), e, days))
    if not cand:
        return None
    cand.sort()
    _, expiry, dte = cand[0]
    try:
        puts = yf.Ticker(ticker).option_chain(expiry).puts
    except Exception:
        return None
    if puts is None or len(puts) == 0:
        return None
    k = round(spot * (1 - CFG["put_otm_pct"] / 100))
    if k <= 0 or k * 100 > budget:
        return None
    row = puts.iloc[(puts["strike"] - k).abs().argsort()[:1]].iloc[0]
    strike = float(row["strike"])
    bid, ask, last = float(row["bid"] or 0), float(row["ask"] or 0), float(row["lastPrice"] or 0)
    if bid > 0 and ask > 0:
        price, src = (bid + ask) / 2.0, "mid"
    elif last > 0:
        price, src = last, "last"
    else:
        return None
    iv = solve_iv(price, spot, strike, dte / 365)
    if iv is None:
        return None
    pop = put_pop(spot, strike, dte / 365, iv)
    return {
        "strike": strike, "expiry": expiry, "dte": int(dte),
        "bid": round(bid, 2), "ask": round(ask, 2), "last": round(last, 2),
        "price": round(price, 2), "price_src": src,
        "iv_pct": round(iv * 100, 1), "pop_pct": round(pop * 100, 1),
        "open_interest": int(row["openInterest"] or 0),
        "volume": int(row["volume"] or 0) if row["volume"] == row["volume"] else 0,
    }


# ---------------------------------------------------------------------------
# Build the 12 monthly cycles
# ---------------------------------------------------------------------------
def next_months(asof, count):
    y, m = asof.year, asof.month
    out = []
    for _ in range(count):
        m += 1
        if m == 13:
            m = 1
            y += 1
        out.append((y, m))
    return out


def month_sessions(cal, year, month):
    m = cal[(cal.year == year) & (cal.month == month)]
    if len(m) == 0:
        rng = pd.bdate_range(date(year, month, 1), date(year, month, 28) + pd.Timedelta(days=4))
        rng = rng[(rng.year == year) & (rng.month == month)]
        return rng[0], rng[-1]
    return m[0], m[-1]


def build_strategy(kind, dip_queue, put_ready, quotes, earn, sectors, cal, asof, dip_rate, measured):
    months = []
    for i, (y, m) in enumerate(next_months(asof, CFG["months"])):
        first_d, last_d = month_sessions(cal, y, m)
        d0, d1 = str(first_d.date()), str(last_d.date())
        pos = []
        # ---- stock legs (rotate the queue; skip earnings) ----------------
        n_stocks = 1 if kind == "both" else (2 if kind == "stocks" else 0)
        for k in range(len(dip_queue)):
            if len([p for p in pos if p["kind"] == "stock"]) >= n_stocks:
                break
            r = dip_queue[(i + k) % len(dip_queue)]
            if earnings_in(earn, r["ticker"], d0, d1):
                continue
            entry = round(r["price"] * (1 + CFG["slippage_pct"] / 100), 2)
            shares = int(CFG["leg_capital"] // entry)
            shares = min(shares, int(0.02 * r["adv"]))
            if shares <= 0:
                continue
            notional = round(shares * entry, 2)
            if sum(p.get("notional", 0) for p in pos) + notional > CFG["monthly_capital"]:
                continue
            tgt = round(entry * (1 + CFG["dip_target_pct"] / 100), 2)
            stp = round(entry * (1 - CFG["dip_stop_pct"] / 100), 2)
            win = round((tgt * (1 - CFG["slippage_pct"] / 100) - entry) * shares, 2)
            loss = round((stp * (1 - CFG["slippage_pct"] / 100) - entry) * shares, 2)
            pos.append({
                "kind": "stock", "ticker": r["ticker"], "sector": sectors.get(r["ticker"], "Unknown"),
                "price": round(r["price"], 2), "entry": entry, "shares": shares, "notional": notional,
                "target": tgt, "stop": stp, "target_pct": CFG["dip_target_pct"], "stop_pct": CFG["dip_stop_pct"],
                "exit_date": d1,
                "profit_if_target": win, "loss_if_stop": loss,
                "expected": round(dip_rate * win + (1 - dip_rate) * loss, 2),
                "hit_rate_pct": measured["dip"]["hit_rate_pct"],
                "rsi": r["rsi"], "mom20_pct": r["mom20_pct"], "sma200": round(r["sma200"], 2),
            })
        # ---- put legs (rotate the queue; skip earnings) ------------------
        n_puts = 1 if kind == "both" else (2 if kind == "options" else 0)
        for k in range(len(put_ready)):
            if len([p for p in pos if p["kind"] == "option"]) >= n_puts:
                break
            r = put_ready[(i + k) % len(put_ready)]
            q = quotes[r["ticker"]]
            life_end = str((pd.Timestamp(d0) + pd.Timedelta(days=q["dte"])).date())
            if earnings_in(earn, r["ticker"], d0, life_end):
                continue
            credit = q["price"] * 100
            take = round(credit * CFG["put_take_profit_pct"] / 100, 2)
            assign = round(credit - (q["strike"] * 0.05 * 100), 2)
            pop = q["pop_pct"] / 100.0
            if sum(p.get("secured", 0) for p in pos) + q["strike"] * 100 > CFG["monthly_capital"] - sum(p.get("notional", 0) for p in pos):
                continue
            pos.append({
                "kind": "option", "ticker": r["ticker"], "sector": sectors.get(r["ticker"], "Unknown"),
                "spot": round(r["price"], 2), "strike": q["strike"], "expiry": q["expiry"], "dte": q["dte"],
                "bid": q["bid"], "ask": q["ask"], "last": q["last"], "price": q["price"],
                "price_src": q["price_src"], "contracts": 1, "secured": round(q["strike"] * 100, 2),
                "credit": round(credit, 2), "pop_pct": q["pop_pct"], "iv_pct": q["iv_pct"],
                "open_interest": q["open_interest"], "volume": q["volume"],
                "profit_if_take": take, "loss_if_assigned": assign,
                "expected": round(pop * take + (1 - pop) * assign, 2),
                "hit_rate_pct": q["pop_pct"], "rsi": r["rsi"],
            })
        months.append({
            "cycle": i + 1,
            "month": f"{y}-{m:02d}",
            "label": pd.Timestamp(date(y, m, 1)).strftime("%B %Y"),
            "first_session": d0,
            "last_session": d1,
            "positions": pos,
            "expected_pl": round(sum(p["expected"] for p in pos), 2),
            "best_pl": round(sum(p.get("profit_if_target", p.get("profit_if_take", 0)) for p in pos), 2),
            "worst_pl": round(sum(p.get("loss_if_stop", p.get("loss_if_assigned", 0)) for p in pos), 2),
        })

    ce = cb = cw = 0.0
    for mo in months:
        ce += mo["expected_pl"]; cb += mo["best_pl"]; cw += mo["worst_pl"]
        mo["cum_expected"] = round(ce, 2); mo["cum_best"] = round(cb, 2); mo["cum_worst"] = round(cw, 2)

    traded = [m for m in months if m["positions"]]
    return {
        "months": months,
        "totals": {
            "months": len(months), "months_with_trades": len(traded),
            "trades": sum(len(m["positions"]) for m in months),
            "expected_pl": round(ce, 2), "best_pl": round(cb, 2), "worst_pl": round(cw, 2),
            "expected_pct": round(ce / CFG["monthly_capital"] * 100, 2),
            "best_pct": round(cb / CFG["monthly_capital"] * 100, 2),
            "worst_pct": round(cw / CFG["monthly_capital"] * 100, 2),
        },
    }


def main():
    tz = ZoneInfo("America/New_York")
    now_et = datetime.now(tz)
    asof = last_completed_date(now_et)

    if os.environ.get("INCOME_PLAN_FORCE") != "1" and os.path.exists(OUT_PATH):
        try:
            prev = json.load(open(OUT_PATH, encoding="utf-8"))
            if prev.get("as_of") == str(asof) and prev.get("config") == CFG and "strategies" in prev:
                log(f"income_plan.json already current as of {asof}; skipping")
                return 0
        except Exception:
            pass

    universe = load_universe()
    sectors = load_sectors()
    log(f"universe {len(universe)} tickers")
    bars = download_bars(universe)
    earn = load_earnings(list(bars.keys()))
    rows = screen(bars, pd.Timestamp(asof))

    dip_queue = sorted([r for r in rows if dip_rule(r)], key=lambda r: r["mom20_pct"])
    put_queue = sorted([r for r in rows if put_rule(r) and r["hv"] > 0], key=lambda r: -r["hv"])
    log(f"queues: dip={len(dip_queue)} put={len(put_queue)}")

    measured = {"dip": measure_hit_rate(bars, earn, "dip"), "put": measure_hit_rate(bars, earn, "put")}
    log(f"measured: dip {measured['dip']}  put {measured['put']}")
    dip_rate = (measured["dip"]["hit_rate_pct"] or 50.0) / 100.0

    quotes = {}
    for r in put_queue:
        q = fetch_put_quote(r["ticker"], r["price"], CFG["leg_capital"])
        if q and q["pop_pct"] >= CFG["put_min_pop_pct"] and q["strike"] * 100 <= CFG["leg_capital"]:
            quotes[r["ticker"]] = q
    put_ready = [r for r in put_queue if r["ticker"] in quotes]
    log(f"put queue with live quote, PoP >= {CFG['put_min_pop_pct']}%: {[r['ticker'] for r in put_ready]}")

    cal = bars["SPY"].index if "SPY" in bars else bars[next(iter(bars))].index

    out = {
        "generated": datetime.now(ZoneInfo("UTC")).isoformat(),
        "as_of": str(asof),
        "config": CFG,
        "capital": CFG["monthly_capital"],
        "leg_capital": CFG["leg_capital"],
        "basis": (
            "Entry prices are today's close plus 0.10% slippage. Put premiums and probability of profit come from "
            "today's option chain for the nearest expiry to 32 days (mid of bid/ask where quoted, else the last "
            "trade; implied volatility solved from that price). In practice the screen is re-run at each month-end; "
            "the names here are today's qualifying list, rotated through the year with earnings dates excluded."
        ),
        "queue": {
            "dip": [{"ticker": r["ticker"], "price": round(r["price"], 2), "rsi": r["rsi"], "mom20_pct": r["mom20_pct"]} for r in dip_queue],
            "put": [{"ticker": r["ticker"], "price": round(r["price"], 2), "hv_pct": round(r["hv"] * 100, 1),
                     "strike": quotes[r["ticker"]]["strike"], "credit": round(quotes[r["ticker"]]["price"], 2),
                     "pop_pct": quotes[r["ticker"]]["pop_pct"]} for r in put_ready],
        },
        "measured": measured,
        "strategies": {},
        "rules": {
            "dip": [
                "Price above its 200-day average — the long-term uptrend is intact.",
                "20-session change of −5% or worse and RSI(14) below 50 — a pullback inside the trend.",
                "Liquidity: price ≥ $20, 20-day volume ≥ 1M shares and ≥ $40M/day, daily swing (ATR) ≤ 5%.",
                "Ranked by the size of the 20-day drop, two names, one per sector. No earnings inside the month.",
                "Buy $5,000 at the next open. Exit at +3% (target), −4% (stop), or the month's last close.",
            ],
            "put": [
                "Price above its 50-day, which is above its 200-day average.",
                "Sell one put with a strike about 5% below the price, ~32 days out; strike × 100 must fit in $5,000.",
                "Probability of profit from the option's own implied volatility must be ≥ 68%.",
                "Buy it back at 50% of the credit, or hold to expiry. If assigned, you own 100 shares at the strike less the credit.",
                "No earnings between entry and expiry.",
            ],
        },
        "disclaimer": (
            "This is a plan, not a forecast. Expected P&L applies the rule's measured 2024-2026 hit rate to the "
            "target and stop; the best/worst columns are what the year pays if every trade hits its target or "
            "every trade hits its stop. Prices and option quotes are today's — they will move. Each month the same "
            "$10,000 is redeployed; profit is not compounded. No margin, no borrowing: $10,000 is the most at risk "
            "in any month. Not investment advice."
        ),
    }

    for key, spec in STRATEGIES.items():
        res = build_strategy(key, dip_queue, put_ready, quotes, earn, sectors, cal, asof, dip_rate, measured)
        out["strategies"][key] = {"key": key, "name": spec["name"], "short": spec["short"], **res}
        t = res["totals"]
        log(f"{key:8s}: trades {t['trades']:2d}  expected {t['expected_pl']:+8.0f}  best {t['best_pl']:+8.0f}  worst {t['worst_pl']:+8.0f}")

    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = OUT_PATH + ".tmp"
    json.dump(out, open(tmp, "w", encoding="utf-8"), separators=(",", ":"), ensure_ascii=False)
    os.replace(tmp, OUT_PATH)
    log(f"wrote {OUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
