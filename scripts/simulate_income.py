#!/usr/bin/env python3
"""
Monthly $10k income simulator.

Simulates a rules-based equity strategy that deploys a fresh $10,000 of
capital every calendar month, geared 2x (so $20,000 gross, up to 4 positions
of $5,000 each). Profits are withdrawn at month-end; the capital base never
compounds. Every position is logged with its entry, exit, the exact rule that
triggered the entry and the exit, the volume checks it passed, and its net P&L
after slippage and margin interest.

Three strategy families are simulated with identical cost and liquidity
assumptions so the comparison is like-for-like:
  - pullback  : buy a dip in a long-term uptrend (default)
  - momentum  : trend-following breakout continuation
  - relstr    : relative strength vs the S&P 500

Output: data/income_sim.json

Nothing here is a forecast. It is a walk-forward replay of daily bars: a
signal is computed from bars strictly before the month starts, entries fill
at the first session's open of the new month, and exits are evaluated bar by
bar using that day's high/low/close.

Liquidity is enforced, not assumed:
  - 20-day average volume >= 1,000,000 shares and >= $40M traded per day
  - entry-day volume must be >= 50% of its 20-day average (you cannot buy
    into a dead session), and the position is capped at 2% of average daily
    volume so the order could actually be worked
  - exit-day volume is measured too and flagged when thin
  - one position per sector, price >= $25, ATR% <= 5.0

Costs charged on every trade: 0.10% slippage each side, 8% p.a. margin
interest on the borrowed half of each position (calendar days held). No
commission (most US brokers are zero-commission on equities).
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

# ---------------------------------------------------------------------------
# Assumptions (single source of truth, exported to the UI)
# ---------------------------------------------------------------------------
CFG = {
    "monthly_capital": 10000.0,
    "leverage": 2.0,
    "gross_exposure": 20000.0,
    "max_positions": 4,
    "position_notional": 5000.0,
    "margin_rate_pct": 8.0,
    "slippage_pct": 0.10,
    "max_sector_positions": 1,
    "min_price": 25.0,
    "min_adv_shares": 1_000_000,
    "min_adv_dollars": 40_000_000,
    "entry_day_min_vol_ratio": 0.5,
    "max_participation_pct": 2.0,
    "max_atr_pct": 5.0,
    "stop_pct": 5.0,
    "target_pct": 8.0,
    "max_hold_sessions": 15,
    "signal_lookback_sessions": 20,
    "volume_ratio_window": 60,
    "sma_trend_fast": 50,
    "sma_trend_slow": 200,
    "sma_exit": 10,
    "sma_pullback": 20,
}

# The strategies. All share entry/exit/cost rules; only the entry screen differs.
STRATEGIES = {
    "pullback": {
        "name": "Pullback in an Uptrend",
        "short": "Buy a dip inside a long-term uptrend.",
        "rank": "deepest pullback first",
        "rules": [
            "Price is above its 200-day average — the long-term trend is intact.",
            "Price is below its 20-day average: the stock has cooled off, not broken.",
            "20-day change is between -6% and -1% (a dip, not a collapse).",
            "RSI(14) is between 38 and 55 — washed out but not in free-fall.",
            "5-day volume is at least 1.0x the prior 55-day average — buyers are returning.",
            "Ranked by the depth of the pullback (deepest first), best 4, one per sector.",
        ],
    },
    "momentum": {
        "name": "Trend Momentum",
        "short": "Buy strength in stocks already trending up.",
        "rank": "strongest 20-day momentum first",
        "rules": [
            "Price is above its 50-day average, which is above its 200-day average.",
            "20-day price change is at least +4%.",
            "RSI(14) is between 45 and 75 — buying strength without chasing exhaustion.",
            "5-day volume is at least 1.15x the prior 55-day average.",
            "Ranked by 20-day price change, best 4, one per sector.",
        ],
    },
    "relstr": {
        "name": "Relative Strength vs S&P 500",
        "short": "Buy the leaders beating the market.",
        "rank": "largest 20-day outperformance first",
        "rules": [
            "Price is above its 50-day average, which is above its 200-day average.",
            "20-day gain beats the S&P 500's 20-day gain by at least 3 percentage points.",
            "20-day change is positive.",
            "RSI(14) is between 45 and 75.",
            "5-day volume is at least 1.10x the prior 55-day average.",
            "Ranked by 20-day outperformance vs SPY, best 4, one per sector.",
        ],
    },
}

EXIT_RULE_TEXT = [
    "Stop loss: -5% from the entry fill, filled at the stop or at the open if the stock gaps below it.",
    "Profit target: +8% from the entry fill, filled at the target or at the open if the stock gaps above it.",
    "Trend break: a close below the 10-day average exits at that day's close.",
    "Time exit: after 15 trading sessions, exit at that day's close.",
    "Month-end: every position is flattened at the last session's close so the $10k is free for the next month.",
    "If the stop and the target are both touched in one session, the stop is assumed to fill first (conservative).",
]

BENCHMARK = "SPY"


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


def source_stamp() -> dict:
    try:
        sig = json.load(open(os.path.join(DATA_DIR, "daily_signals.json"), "r", encoding="utf-8"))
        return {"daily_signals_last_updated": sig.get("last_updated"), "profiles": sig.get("profiles", {})}
    except Exception:
        return {}


def last_completed_date(now_et: datetime) -> date:
    """Drop today's bar while the US session is still running (or before settle)."""
    d = now_et.date()
    if now_et.weekday() < 5 and (now_et.hour, now_et.minute) < (16, 10):
        d = d - timedelta(days=1)
    return d


def download_bars(tickers: list[str]) -> dict[str, pd.DataFrame]:
    """4 years of daily OHLCV so 2025 and 2026 both have a 200-day warm-up."""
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


def month_bounds(year: int, month: int, last_data: date) -> tuple[pd.Timestamp, pd.Timestamp, bool]:
    start = pd.Timestamp(date(year, month, 1))
    if month == 12:
        end_cal = pd.Timestamp(date(year, 12, 31))
    else:
        end_cal = pd.Timestamp(date(year, month + 1, 1)) - pd.Timedelta(days=1)
    provisional = last_data < end_cal.date()
    end = pd.Timestamp(min(end_cal.date(), last_data))
    return start, end, provisional


# ---------------------------------------------------------------------------
# Screening
# ---------------------------------------------------------------------------
def build_screen_table(bars: dict[str, pd.DataFrame], m_start: pd.Timestamp) -> list[dict]:
    """Indicators as of the last close strictly before the month starts."""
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
        vol5 = float(hist["Volume"].iloc[-5:].mean())
        vol55 = float(hist["Volume"].iloc[-60:-5].mean())
        vol_ratio = vol5 / vol55 if vol55 > 0 else 0.0
        r = float(rsi(close).iloc[-1])
        atr_pct = float(atr(hist).iloc[-1] / price * 100) if price else 99.0
        rows.append(
            {
                "ticker": t,
                "price": price,
                "sma20": sma20,
                "sma50": sma50,
                "sma200": sma200,
                "mom20_pct": round(mom20 * 100, 2),
                "rsi": round(r, 1),
                "volume_ratio": round(vol_ratio, 2),
                "atr_pct": round(atr_pct, 2),
                "adv20_shares": adv20,
                "adv20_dollars": adv20_dollars,
                "rel20_pp": None,
            }
        )
    return rows


def spy_20d_return(spy: pd.DataFrame, m_start: pd.Timestamp) -> float:
    hist = spy[spy.index < m_start]
    if len(hist) < 22:
        return 0.0
    c = hist["Close"]
    return float(c.iloc[-1] / c.iloc[-21] - 1)


def passes_liquidity(row: dict) -> bool:
    return (
        row["price"] >= CFG["min_price"]
        and row["adv20_shares"] >= CFG["min_adv_shares"]
        and row["adv20_dollars"] >= CFG["min_adv_dollars"]
        and row["atr_pct"] <= CFG["max_atr_pct"]
    )


def liquidity_fail_reasons(row: dict) -> list[str]:
    out = []
    if row["price"] < CFG["min_price"]:
        out.append(f"price ${row['price']:.2f} below ${CFG['min_price']:.0f}")
    if row["adv20_shares"] < CFG["min_adv_shares"]:
        out.append(f"20-day volume {row['adv20_shares']/1e6:.2f}M shares below 1M")
    if row["adv20_dollars"] < CFG["min_adv_dollars"]:
        out.append(f"20-day turnover ${row['adv20_dollars']/1e6:.0f}M below $40M")
    if row["atr_pct"] > CFG["max_atr_pct"]:
        out.append(f"daily swing {row['atr_pct']:.1f}% above 5.0%")
    return out


def screen_strategy(kind: str, rows: list[dict], spy_mom20: float) -> list[dict]:
    """Return candidates sorted best-first with the logic that selected them."""
    cands = []
    for row in rows:
        if not passes_liquidity(row):
            continue
        r = row["rsi"]
        mom = row["mom20_pct"]
        price, sma50, sma200 = row["price"], row["sma50"], row["sma200"]
        if kind == "pullback":
            ok = (
                price > sma200
                and price < row["sma20"]
                and -6.0 <= mom <= -1.0
                and 38 <= r <= 55
                and row["volume_ratio"] >= 1.0
            )
            if not ok:
                continue
            key = -mom  # deepest dip first
            row["rel20_pp"] = round(mom - spy_mom20 * 100, 2)
        elif kind == "momentum":
            ok = (
                price > sma50 > sma200
                and mom >= 4.0
                and 45 <= r <= 75
                and row["volume_ratio"] >= 1.15
            )
            if not ok:
                continue
            key = mom
            row["rel20_pp"] = round(mom - spy_mom20 * 100, 2)
        elif kind == "relstr":
            rel_pp = mom - spy_mom20 * 100
            ok = (
                price > sma50 > sma200
                and rel_pp >= 3.0
                and mom > 0
                and 45 <= r <= 75
                and row["volume_ratio"] >= 1.10
            )
            if not ok:
                continue
            key = rel_pp
            row["rel20_pp"] = round(rel_pp, 2)
        else:
            raise ValueError(kind)
        cands.append({**row, "_key": key})
    cands.sort(key=lambda x: -x["_key"])
    return cands


def logic_text(kind: str, c: dict, spy_mom20: float, rank: int, total: int) -> str:
    if kind == "pullback":
        return (
            f"Uptrend intact: ${c['price']:.2f} is above its 200-day average ${c['sma200']:.2f}. "
            f"It has slipped {abs(c['mom20_pct']):.1f}% over 20 sessions and sits below its "
            f"20-day average ${c['sma20']:.2f} — a pullback, not a breakdown. RSI {c['rsi']:.1f} "
            f"is cooled but not washed out, and 5-day volume is {c['volume_ratio']:.2f}x its "
            f"60-day norm, so buyers are stepping back in. Ranked #{rank} of {total} candidates "
            f"by pullback depth."
        )
    if kind == "momentum":
        return (
            f"Trend stacked: ${c['price']:.2f} > 50-day ${c['sma50']:.2f} > 200-day "
            f"${c['sma200']:.2f}. Up {c['mom20_pct']:.1f}% in 20 sessions, RSI {c['rsi']:.1f} "
            f"in the healthy 45–75 zone, and 5-day volume {c['volume_ratio']:.2f}x normal. "
            f"Ranked #{rank} of {total} by 20-day momentum."
        )
    return (
        f"Market leader: up {c['mom20_pct']:.1f}% in 20 sessions while SPY moved "
        f"{spy_mom20*100:+.1f}% — {c['rel20_pp']:+.1f} points of outperformance. "
        f"${c['price']:.2f} > 50-day ${c['sma50']:.2f} > 200-day ${c['sma200']:.2f}, "
        f"RSI {c['rsi']:.1f}, 5-day volume {c['volume_ratio']:.2f}x normal. "
        f"Ranked #{rank} of {total} by relative strength."
    )


# ---------------------------------------------------------------------------
# Trade simulation
# ---------------------------------------------------------------------------
def simulate_trade(
    kind: str,
    cand: dict,
    df: pd.DataFrame,
    m_start: pd.Timestamp,
    m_end: pd.Timestamp,
    provisional: bool,
    rank: int,
    total: int,
    spy_mom20: float,
    sector: str,
) -> dict | None:
    in_m = df[(df.index >= m_start) & (df.index <= m_end)]
    if in_m.empty:
        return None
    entry_row = in_m.iloc[0]
    entry_open = float(entry_row["Open"])
    adv20 = cand["adv20_shares"]
    entry_vol = float(entry_row["Volume"])

    # --- volume gate at entry: you cannot buy into a dead session -----------
    if adv20 <= 0 or entry_vol < CFG["entry_day_min_vol_ratio"] * adv20:
        return {
            "skipped": True,
            "ticker": cand["ticker"],
            "reason": (
                f"Entry-day volume {entry_vol/1e6:.2f}M was only "
                f"{(entry_vol/adv20 if adv20 else 0)*100:.0f}% of its 20-day average "
                f"{adv20/1e6:.2f}M — too thin to fill honestly."
            ),
            "rank": rank,
        }

    slip = CFG["slippage_pct"] / 100.0
    entry = entry_open * (1 + slip)
    target_notional = CFG["position_notional"]
    shares = int(target_notional // entry)
    # --- participation cap: never more than 2% of an average day's volume ----
    cap = int(CFG["max_participation_pct"] / 100.0 * adv20)
    cap_binding = shares > cap
    shares = min(shares, cap)
    if shares <= 0:
        return {
            "skipped": True,
            "ticker": cand["ticker"],
            "reason": "Position size rounded to zero shares after the volume cap.",
            "rank": rank,
        }

    notional = shares * entry
    stop = entry * (1 - CFG["stop_pct"] / 100.0)
    target = entry * (1 + CFG["target_pct"] / 100.0)

    exit_raw = exit_date = exit_reason = exit_vol = None
    exit_status = "closed"
    hold = 0
    # Evaluate the entry session too (a same-day stop/target is possible).
    rows = list(in_m.iterrows())
    for i, (d, row) in enumerate(rows):
        low, high, close, opn = float(row["Low"]), float(row["High"]), float(row["Close"]), float(row["Open"])
        if i == 0:
            # On the entry bar, only a move after the open counts; use the same
            # high/low check but never fill the stop better than the open.
            pass
        if low <= stop:
            exit_raw, exit_date, exit_reason = min(stop, opn), d, "Stop loss (−5%)"
            exit_vol = float(row["Volume"])
            hold = i
            break
        if high >= target:
            exit_raw, exit_date, exit_reason = max(target, opn), d, "Profit target (+8%)"
            exit_vol = float(row["Volume"])
            hold = i
            break
        # trend-break exit: close below the 10-day average (computed on data
        # available up to and including this session)
        hist = df[df.index <= d]["Close"].tail(CFG["sma_exit"])
        if len(hist) >= CFG["sma_exit"] and close < float(hist.mean()):
            exit_raw, exit_date, exit_reason = close, d, "Trend break (close below 10-day average)"
            exit_vol = float(row["Volume"])
            hold = i
            break
        if i + 1 >= CFG["max_hold_sessions"]:
            exit_raw, exit_date, exit_reason = close, d, "Time exit (15 sessions)"
            exit_vol = float(row["Volume"])
            hold = i
            break
        hold = i

    if exit_raw is None:
        last_d, last = rows[-1]
        last_close = float(last["Close"])
        if provisional:
            exit_raw, exit_date = last_close, last_d
            exit_reason = f"Marked to market at the {last_d.date()} close — month still in progress"
            exit_vol = float(last["Volume"])
            exit_status = "open"
            hold = len(rows) - 1
        else:
            exit_raw, exit_date = last_close, last_d
            exit_reason = "Month-end flatten"
            exit_vol = float(last["Volume"])
            hold = len(rows) - 1

    exit_net = float(exit_raw) * (1 - slip)
    # Costs are reported separately from gross P&L so the arithmetic is visible:
    #   net = gross - slippage - margin interest.
    gross_pl = (float(exit_raw) - entry_open) * shares
    slip_cost = ((entry - entry_open) + (float(exit_raw) - exit_net)) * shares
    days_held = max(1, (pd.Timestamp(exit_date) - pd.Timestamp(rows[0][0])).days)
    # $10k equity geared 2x: half of every $5k position is borrowed on margin.
    borrowed = notional * (1.0 - 1.0 / CFG["leverage"])
    interest = borrowed * CFG["margin_rate_pct"] / 100.0 * days_held / 365.0
    net_pl = gross_pl - slip_cost - interest

    exit_vol_ratio = round(exit_vol / adv20, 2) if adv20 else None
    adv20_dollars = float(cand["adv20_dollars"])

    return {
        "skipped": False,
        "ticker": cand["ticker"],
        "sector": sector,
        "status": exit_status,
        "entry_date": str(pd.Timestamp(rows[0][0]).date()),
        "entry_underlying": round(entry_open, 2),
        "entry_price": round(entry, 4),
        "shares": shares,
        "notional": round(notional, 2),
        "stop_price": round(stop, 2),
        "target_price": round(target, 2),
        "exit_date": str(pd.Timestamp(exit_date).date()),
        "exit_underlying": round(float(exit_raw), 2),
        "exit_price": round(exit_net, 4),
        "hold_sessions": int(hold + 1),
        "calendar_days": int(days_held),
        "exit_reason": exit_reason,
        "gross_pl": round(gross_pl, 2),
        "slippage_cost": round(slip_cost, 2),
        "margin_interest": round(interest, 2),
        "net_pl": round(net_pl, 2),
        "return_on_notional_pct": round(net_pl / notional * 100, 2) if notional else 0.0,
        "return_on_equity_pct": round(net_pl / CFG["position_notional"] * 100, 2),
        "rank": rank,
        "candidates_total": total,
        "signal": {
            "price": round(cand["price"], 2),
            "sma20": round(cand["sma20"], 2),
            "sma50": round(cand["sma50"], 2),
            "sma200": round(cand["sma200"], 2),
            "mom20_pct": cand["mom20_pct"],
            "rel20_pp": cand["rel20_pp"],
            "rsi": cand["rsi"],
            "volume_ratio": cand["volume_ratio"],
            "atr_pct": cand["atr_pct"],
        },
        "volume": {
            "adv20_shares": int(adv20),
            "adv20_dollars": int(adv20_dollars),
            "entry_day_volume": int(entry_vol),
            "entry_day_vol_ratio": round(entry_vol / adv20, 2) if adv20 else None,
            "participation_pct": round(shares / adv20 * 100, 4) if adv20 else None,
            "participation_cap_binding": bool(cap_binding),
            "exit_day_volume": int(exit_vol) if exit_vol else None,
            "exit_day_vol_ratio": exit_vol_ratio,
            "exit_volume_thin": bool(exit_vol_ratio is not None and exit_vol_ratio < CFG["entry_day_min_vol_ratio"]),
        },
        "logic": logic_text(kind, cand, spy_mom20, rank, total),
    }


def simulate_month(
    kind: str,
    bars: dict[str, pd.DataFrame],
    spy: pd.DataFrame,
    sectors: dict,
    year: int,
    month: int,
    last_data: date,
) -> dict:
    m_start, m_end, provisional = month_bounds(year, month, last_data)
    month_key = f"{year}-{month:02d}"
    label = m_start.strftime("%B %Y")
    rows = build_screen_table(bars, m_start)
    spy_mom20 = spy_20d_return(spy, m_start)
    cands = screen_strategy(kind, rows, spy_mom20)

    positions = []
    skipped = []
    sector_counts: dict[str, int] = {}
    for idx, cand in enumerate(cands):
        if len(positions) >= CFG["max_positions"]:
            break
        sector = sectors.get(cand["ticker"], "Unknown")
        if sector_counts.get(sector, 0) >= CFG["max_sector_positions"]:
            skipped.append(
                {
                    "ticker": cand["ticker"],
                    "rank": idx + 1,
                    "reason": f"Sector limit: already hold {sector_counts[sector]} {sector} name this month.",
                }
            )
            continue
        trade = simulate_trade(
            kind=kind,
            cand=cand,
            df=bars[cand["ticker"]],
            m_start=m_start,
            m_end=m_end,
            provisional=provisional,
            rank=idx + 1,
            total=len(cands),
            spy_mom20=spy_mom20,
            sector=sector,
        )
        if trade is None:
            continue
        if trade.get("skipped"):
            skipped.append(trade)
            continue
        sector_counts[sector] = sector_counts.get(sector, 0) + 1
        positions.append(trade)

    # benchmark: $10k of SPY bought at the first session's open, sold at the
    # last session's close of the same month (no costs, no gates).
    spy_m = spy[(spy.index >= m_start) & (spy.index <= m_end)]
    if len(spy_m) >= 2:
        spy_open = float(spy_m.iloc[0]["Open"])
        spy_close = float(spy_m.iloc[-1]["Close"])
        spy_ret = spy_close / spy_open - 1
    else:
        spy_ret = 0.0
    spy_pl = CFG["monthly_capital"] * spy_ret

    net_pl = sum(p["net_pl"] for p in positions)
    gross_deployed = sum(p["notional"] for p in positions)

    month_rec = {
        "month": month_key,
        "label": label,
        "provisional": provisional,
        "data_through": str(m_end.date()),
        "candidate_count": len(cands),
        "liquidity_screen": {
            "universe": len(rows),
            "passed_liquidity": sum(1 for r in rows if passes_liquidity(r)),
            "failed_liquidity": sum(1 for r in rows if not passes_liquidity(r)),
        },
        "skipped": skipped,
        "positions": positions,
        "capital": CFG["monthly_capital"],
        "gross_deployed": round(gross_deployed, 2),
        "cash_unused": round(CFG["gross_exposure"] - gross_deployed, 2),
        "net_pl": round(net_pl, 2),
        "return_pct": round(net_pl / CFG["monthly_capital"] * 100, 2),
        "spy_return_pct": round(spy_ret * 100, 2),
        "spy_10k_pl": round(spy_pl, 2),
        "no_trade_reason": (
            None if positions
            else (
                "No stock passed every entry filter at the prior month-end screen."
                if len(cands) == 0
                else "Candidates existed, but none could be filled (see skipped)."
            )
        ),
    }
    return month_rec


def simulate_year(kind: str, bars: dict, spy: pd.DataFrame, sectors: dict, year: int, last_data: date) -> dict:
    months = []
    cumulative = 0.0
    for m in range(1, 13):
        m_start = pd.Timestamp(date(year, m, 1))
        if m_start.date() > last_data:
            break
        rec = simulate_month(kind, bars, spy, sectors, year, m, last_data)
        cumulative += rec["net_pl"]
        rec["cumulative_pl"] = round(cumulative, 2)
        months.append(rec)

    all_pos = [p for mo in months for p in mo["positions"]]
    closed = [p for p in all_pos if p["status"] == "closed"]
    open_pos = [p for p in all_pos if p["status"] == "open"]
    wins = [p for p in closed if p["net_pl"] > 0]
    losses = [p for p in closed if p["net_pl"] <= 0]
    month_nets = [mo["net_pl"] for mo in months]
    trading_months = [mo for mo in months if mo["positions"]]
    winning_months = [mo for mo in months if mo["net_pl"] > 0]
    losing_months = [mo for mo in months if mo["net_pl"] < 0]
    best = max(months, key=lambda mo: mo["net_pl"]) if months else None
    worst = min(months, key=lambda mo: mo["net_pl"]) if months else None
    deployed = CFG["monthly_capital"] * len(months)

    spy_monthly_pl = sum(mo["spy_10k_pl"] for mo in months)
    realized = sum(p["net_pl"] for p in closed)
    unrealized = sum(p["net_pl"] for p in open_pos)

    return {
        "year": str(year),
        "provisional": any(mo["provisional"] for mo in months),
        "months_simulated": len(months),
        "month_list": [mo["month"] for mo in months],
        "summary": {
            "months_simulated": len(months),
            "capital_deployed": round(deployed, 2),
            "net_pl": round(sum(month_nets), 2),
            "realized_pl": round(realized, 2),
            "unrealized_pl": round(unrealized, 2),
            "return_on_stake_pct": round(sum(month_nets) / CFG["monthly_capital"] * 100, 2),
            "return_on_deployed_pct": round(sum(month_nets) / deployed * 100, 2) if deployed else 0.0,
            "avg_month_pl": round(sum(month_nets) / len(months), 2) if months else 0.0,
            "trades": len(all_pos),
            "closed_trades": len(closed),
            "open_trades": len(open_pos),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": round(len(wins) / len(closed) * 100, 1) if closed else 0.0,
            "months_traded": len(trading_months),
            "winning_months": len(winning_months),
            "losing_months": len(losing_months),
            "flat_months": len(months) - len(winning_months) - len(losing_months),
            "best_month": {"month": best["month"], "label": best["label"], "net_pl": best["net_pl"]} if best else None,
            "worst_month": {"month": worst["month"], "label": worst["label"], "net_pl": worst["net_pl"]} if worst else None,
            "margin_interest_total": round(sum(p["margin_interest"] for p in all_pos), 2),
            "slippage_total": round(sum(p["slippage_cost"] for p in all_pos), 2),
            "avg_holding_sessions": round(float(np.mean([p["hold_sessions"] for p in all_pos])), 1) if all_pos else 0.0,
            "spy_monthly_10k_pl": round(spy_monthly_pl, 2),
            "spy_yearly_return_pct": round(_spy_year_return(spy, year, last_data) * 100, 2),
            "skipped_candidates": sum(len(mo["skipped"]) for mo in months),
        },
        "months": months,
    }


def _spy_year_return(spy: pd.DataFrame, year: int, last_data: date) -> float:
    start = pd.Timestamp(date(year - 1, 12, 31))
    end = pd.Timestamp(min(date(year, 12, 31), last_data))
    s = spy[(spy.index <= start)]
    e = spy[(spy.index <= end)]
    if s.empty or e.empty:
        return 0.0
    return float(e["Close"].iloc[-1] / s["Close"].iloc[-1] - 1)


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

    # truncate everything at the last fully completed session
    bars = {t: d[d.index.date <= last_data] for t, d in raw.items()}
    spy = spy_raw[spy_raw.index.date <= last_data]

    years = sorted({last_data.year - 1, last_data.year})
    out = {
        "generated": datetime.now(ZoneInfo("UTC")).isoformat(),
        "as_of": str(last_data),
        "timezone_note": "Daily bars through the last completed US session; today's partial bar is excluded.",
        "universe_size": len(bars),
        "universe_source": "Same 100-stock S&P 100 list as the Buy/Sell Ratings tab.",
        "years": [str(y) for y in years],
        "default_year": str(last_data.year),
        "default_strategy": "pullback",
        "config": CFG,
        "exit_rules": EXIT_RULE_TEXT,
        "strategies": {},
        "disclaimer": (
            "Walk-forward simulation on real daily prices, not a forecast or investment advice. "
            "A fresh $10,000 is deployed each month with 2x leverage; profits are withdrawn, "
            "not compounded. Results depend on the historical window and the rules chosen; "
            "the same rules lost money in some periods. Slippage and margin interest are "
            "charged on every trade, but taxes, fees and borrow availability are not modelled."
        ),
        "data_source": "Yahoo Finance daily OHLCV via yfinance (auto-adjusted).",
    }

    meta = source_stamp()
    out["signals_last_updated"] = meta.get("daily_signals_last_updated")

    for kind, spec in STRATEGIES.items():
        entry = {
            "key": kind,
            "name": spec["name"],
            "short": spec["short"],
            "rank": spec["rank"],
            "rules": spec["rules"],
            "years": {},
        }
        for y in years:
            res = simulate_year(kind, bars, spy, sectors, y, last_data)
            entry["years"][str(y)] = res
            s = res["summary"]
            log(
                f"{kind:8s} {y}: net {s['net_pl']:+,.0f}  trades {s['trades']}  "
                f"win-months {s['winning_months']}/{len(res['months'])}  "
                f"SPY-10k {s['spy_monthly_10k_pl']:+,.0f}"
            )
        out["strategies"][kind] = entry

    # sanity: no position may exceed the participation cap or the position notional,
    # and net P&L must equal gross minus the reported costs.
    for kind, spec in out["strategies"].items():
        for y, res in spec["years"].items():
            for mo in res["months"]:
                for p in mo["positions"]:
                    assert p["shares"] <= math.floor(CFG["position_notional"] / p["entry_price"]) + 0, p
                    assert p["shares"] <= int(CFG["max_participation_pct"] / 100.0 * p["volume"]["adv20_shares"]), p
                    check = p["gross_pl"] - p["slippage_cost"] - p["margin_interest"]
                    assert abs(check - p["net_pl"]) < 0.02, (p["ticker"], check, p["net_pl"])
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
