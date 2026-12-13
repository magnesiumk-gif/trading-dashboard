#!/usr/bin/env python3
"""
Per-stock equity accuracy: live tracking + causal walk-forward replay.

Two independent measurements, never blended:

1. LIVE TRACKING (`data/prediction_ledger.json`)
   Once per trading day, every directional rating (STRONG BUY, ACCUMULATE,
   TRIM / SELL, AVOID) is logged with its entry price and SPY's. Later runs
   resolve it against actual closes 5 and 21 trading days out.

2. HISTORICAL WALK-FORWARD (no lookahead)
   For each ticker, replay every 5th bar from index 200 to len-22. Indicators
   at bar t use ONLY bars 0..t; the outcome is read at t+5 and t+21. This is
   what the model would have said with the data available at the time, so it
   cannot be contaminated by knowing the future.

Every prediction records BOTH:
  hit_5d         — did the direction call come true? (the headline accuracy)
  relative_hit_5d— did it beat SPY (bullish) / lag SPY (bearish)? the relative call
`beat_spy_5d` is kept literally (ticker return > SPY return) for transparency.

Only code in this module touches scoring; it calls the same
`scoring.score_with_audit` used by the live pipeline, so live and historical
numbers are produced by identical logic.
"""

import logging
import os
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from scoring import score_with_audit

logger = logging.getLogger(__name__)

DIRECTIONAL = ("STRONG BUY", "ACCUMULATE", "TRIM / SELL", "AVOID")
BULLISH = ("STRONG BUY", "ACCUMULATE")

WALK_START_IDX = 200
WALK_STEP = 5
HORIZONS = (5, 21)


# ---------------------------------------------------------------------------
# Small causal helpers (they only ever look backwards)
# ---------------------------------------------------------------------------

def _rsi_series(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(window=period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _atr_series(high, low, close, period: int = 14) -> pd.Series:
    tr1 = high - low
    tr2 = (high - close.shift()).abs()
    tr3 = (low - close.shift()).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.rolling(window=period).mean()


def _macd_hist_series(close: pd.Series, fast=12, slow=26, signal=9) -> pd.Series:
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    macd = ema_fast - ema_slow
    sig = macd.ewm(span=signal, adjust=False).mean()
    return macd - sig


def _slope(close: pd.Series, t: int, period: int = 14) -> float:
    """Least-squares slope of the trailing `period` bars ending at t."""
    if t + 1 < period:
        return 0.0
    window = close.iloc[t + 1 - period: t + 1].values
    if len(window) < period or np.isnan(window).any():
        return 0.0
    return float(np.polyfit(np.arange(len(window)), window, 1)[0])


def _classify(price, sma20, sma50, sma200, rsi, macd_hist, atr_pct, slope14) -> str:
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


def _signal_from_score(score: float) -> str:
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


# ---------------------------------------------------------------------------
# SPY context as a date-keyed map (avoids calendar mismatch across tickers)
# ---------------------------------------------------------------------------

def _spy_maps(spy_close: Optional[pd.Series]) -> Tuple[Dict[str, float], Dict[str, float]]:
    """{"YYYY-MM-DD": close} and {"YYYY-MM-DD": 21-day return %}."""
    if spy_close is None or len(spy_close) < 25:
        return {}, {}
    close_map: Dict[str, float] = {}
    ret21_map: Dict[str, float] = {}
    ret21 = spy_close.pct_change(21) * 100.0
    for ts, val in spy_close.items():
        d = ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts)[:10]
        if pd.notna(val):
            close_map[d] = float(val)
        rv = ret21.get(ts)
        if rv is not None and pd.notna(rv):
            ret21_map[d] = float(rv)
    return close_map, ret21_map


def _spy_on_or_after(close_map: Dict[str, float], target: str) -> Optional[float]:
    """Nearest SPY close on/after a date (tickers can halt on different days)."""
    if target in close_map:
        return close_map[target]
    later = [d for d in close_map if d >= target]
    if not later:
        return None
    return close_map[min(later)]


def _spy_exact(close_map: Dict[str, float], target: str) -> Optional[float]:
    if target in close_map:
        return close_map[target]
    earlier = [d for d in close_map if d <= target]
    if not earlier:
        return None
    return close_map[max(earlier)]


# ---------------------------------------------------------------------------
# Outcome evaluation
# ---------------------------------------------------------------------------

def _evaluate(signal: str, entry: float, exit_px: Optional[float],
              spy_entry: Optional[float], spy_exit: Optional[float],
              horizon: int) -> Dict:
    """Build the outcome fields for one horizon."""
    out = {
        f"return_{horizon}d_pct": None,
        f"spy_return_{horizon}d_pct": None,
        f"excess_{horizon}d_pct": None,
        f"hit_{horizon}d": None,
        f"beat_spy_{horizon}d": None,
        f"relative_hit_{horizon}d": None,
    }
    if exit_px is None or not entry:
        return out

    ret = (exit_px / entry - 1.0) * 100.0
    out[f"return_{horizon}d_pct"] = round(ret, 2)

    bullish = signal in BULLISH
    out[f"hit_{horizon}d"] = bool(ret > 0) if bullish else bool(ret < 0)

    if spy_entry and spy_exit:
        spy_ret = (spy_exit / spy_entry - 1.0) * 100.0
        excess = ret - spy_ret
        out[f"spy_return_{horizon}d_pct"] = round(spy_ret, 2)
        out[f"excess_{horizon}d_pct"] = round(excess, 2)
        out[f"beat_spy_{horizon}d"] = bool(excess > 0)
        # The relative call: bullish should outperform, bearish should lag.
        out[f"relative_hit_{horizon}d"] = bool(excess > 0) if bullish else bool(excess < 0)

    return out


# ---------------------------------------------------------------------------
# Part 3b — causal walk-forward replay
# ---------------------------------------------------------------------------

def walk_forward_ticker(ticker: str, df: pd.DataFrame,
                        spy_close_map: Dict[str, float],
                        spy_ret21_map: Dict[str, float]) -> List[Dict]:
    """Replay this ticker every 5th bar. Indicators at t use bars 0..t only."""
    if df is None or len(df) < WALK_START_IDX + 25:
        return []

    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    volume = df["Volume"].astype(float)

    if close.isna().all():
        return []

    # Precompute full trailing series once. Every value at index t depends only
    # on bars <= t, so indexing at t is identical to recomputing on bars 0..t —
    # just far cheaper across thousands of windows.
    sma20 = close.rolling(20).mean()
    sma50 = close.rolling(50).mean()
    sma200 = close.rolling(200).mean()
    rsi = _rsi_series(close)
    macd_hist = _macd_hist_series(close)
    atr = _atr_series(high, low, close)
    vol_avg20 = volume.rolling(20).mean()

    dates = [ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts)[:10]
             for ts in close.index]

    records: List[Dict] = []
    n = len(close)

    for t in range(WALK_START_IDX, n - 21, WALK_STEP):
        price = close.iloc[t]
        if pd.isna(price) or price <= 0:
            continue
        s20, s50 = sma20.iloc[t], sma50.iloc[t]
        s200 = sma200.iloc[t] if not pd.isna(sma200.iloc[t]) else close.iloc[: t + 1].mean()
        r = rsi.iloc[t]
        mh = macd_hist.iloc[t]
        a = atr.iloc[t]
        if pd.isna(s20) or pd.isna(s50) or pd.isna(r) or pd.isna(mh) or pd.isna(a):
            continue

        atr_pct = (a / price) * 100.0 if price else 0.0
        slope14 = _slope(close, t, 14)

        va = vol_avg20.iloc[t]
        rvol = float(volume.iloc[t] / va) if (va and not pd.isna(va) and va > 0) else 1.0

        perf_1m = ((price / close.iloc[t - 21]) - 1.0) * 100.0 if t >= 21 and close.iloc[t - 21] else 0.0
        spy_1m = spy_ret21_map.get(dates[t], 0.0)
        rel_1m = perf_1m - spy_1m

        trend = _classify(price, s20, s50, s200, r, mh, atr_pct, slope14)
        score, _factors = score_with_audit(
            price, s20, s50, s200, r, mh, rvol, atr_pct, slope14, rel_1m, trend)
        signal = _signal_from_score(score)

        if signal not in DIRECTIONAL:
            continue

        entry_date = dates[t]
        spy_entry = _spy_exact(spy_close_map, entry_date)

        rec = {
            "ticker": ticker,
            "signal": signal,
            "score": round(float(score), 2),
            "entry_date": entry_date,
            "entry_price": round(float(price), 2),
            "spy_entry_price": round(spy_entry, 2) if spy_entry else None,
        }

        for h in HORIZONS:
            idx = t + h
            if idx >= n:
                continue
            exit_px = close.iloc[idx]
            exit_date = dates[idx]
            spy_exit = _spy_on_or_after(spy_close_map, exit_date)
            rec.update(_evaluate(signal, float(price), float(exit_px) if pd.notna(exit_px) else None,
                                 spy_entry, spy_exit, h))

        records.append(rec)

    return records


def compute_walk_forward(bars: Dict[str, pd.DataFrame],
                         spy_close: Optional[pd.Series],
                         tickers: List[str]) -> Dict[str, List[Dict]]:
    spy_close_map, spy_ret21_map = _spy_maps(spy_close)
    out: Dict[str, List[Dict]] = {}
    for i, t in enumerate(tickers, 1):
        df = bars.get(t)
        if df is None:
            continue
        try:
            recs = walk_forward_ticker(t, df, spy_close_map, spy_ret21_map)
            if recs:
                out[t] = recs
        except Exception as e:
            logger.warning(f"walk-forward {t}: {e}")
        if i % 25 == 0:
            logger.info(f"  walk-forward ...{i}/{len(tickers)}")
    logger.info(f"walk-forward complete: {len(out)} tickers, "
                f"{sum(len(v) for v in out.values())} windows")
    return out


# ---------------------------------------------------------------------------
# Part 3a — live prediction ledger
# ---------------------------------------------------------------------------

def update_live_ledger(bars: Dict[str, pd.DataFrame], spy_close: Optional[pd.Series],
                       signals: List[Dict], ledger: Dict) -> Dict:
    """Log today's directional ratings (deduped) and resolve matured entries."""
    ledger.setdefault("entries", [])
    if ledger.get("first_run") is None:
        ledger["first_run"] = datetime.utcnow().isoformat()

    spy_close_map, _ = _spy_maps(spy_close)

    existing = {(e.get("ticker"), e.get("signal_date")) for e in ledger["entries"]}

    # ---- 1. log new directional ratings ---------------------------------
    added = 0
    for sig in signals:
        if sig.get("signal") not in DIRECTIONAL:
            continue
        ticker = sig["ticker"]
        df = bars.get(ticker)
        if df is None or df.empty:
            continue
        bar_date = df.index[-1]
        signal_date = bar_date.strftime("%Y-%m-%d") if hasattr(bar_date, "strftime") else str(bar_date)[:10]

        key = (ticker, signal_date)
        if key in existing:
            continue

        spy_entry = _spy_exact(spy_close_map, signal_date)
        ledger["entries"].append({
            "ticker": ticker,
            "signal": sig["signal"],
            "score": sig.get("score"),
            "signal_date": signal_date,
            "entry_price": round(float(sig["price"]), 2),
            "spy_entry_price": round(spy_entry, 2) if spy_entry else None,
            **{k: None for h in HORIZONS for k in (
                f"return_{h}d_pct", f"spy_return_{h}d_pct", f"excess_{h}d_pct",
                f"hit_{h}d", f"beat_spy_{h}d", f"relative_hit_{h}d")},
        })
        existing.add(key)
        added += 1
    logger.info(f"live ledger: {added} new directional ratings logged")

    # ---- 2. resolve matured entries using the bars we already hold -------
    resolved = 0
    for entry in ledger["entries"]:
        ticker = entry.get("ticker")
        df = bars.get(ticker)
        if df is None or df.empty:
            continue
        close = df["Close"].astype(float)
        dates = [ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts)[:10]
                 for ts in close.index]

        signal_date = entry.get("signal_date")
        if signal_date not in dates:
            # Signal bar no longer in the 2y window (or halted): leave as is.
            continue
        t = dates.index(signal_date)

        changed = False
        for h in HORIZONS:
            key = f"hit_{h}d"
            if entry.get(key) is not None:
                continue  # already resolved
            idx = t + h
            if idx >= len(close):
                continue  # not enough forward data yet
            exit_px = close.iloc[idx]
            if pd.isna(exit_px):
                continue
            exit_date = dates[idx]
            spy_entry = entry.get("spy_entry_price")
            spy_exit = _spy_on_or_after(spy_close_map, exit_date)
            entry.update(_evaluate(
                entry["signal"], float(entry["entry_price"]), float(exit_px),
                spy_entry, spy_exit, h))
            if entry.get(key) is not None:
                changed = True
        if changed:
            resolved += 1

    ledger["last_run"] = datetime.utcnow().isoformat()
    logger.info(f"live ledger: {resolved} entries updated, "
                f"{len(ledger['entries'])} total")
    return ledger


# ---------------------------------------------------------------------------
# Part 3c — aggregation
# ---------------------------------------------------------------------------

def _stats(preds: List[Dict], horizon: int) -> Dict:
    kh, kr, krel = f"hit_{horizon}d", f"return_{horizon}d_pct", f"relative_hit_{horizon}d"
    resolved = [p for p in preds if p.get(kh) is not None]
    n = len(resolved)
    if n == 0:
        return {"n": 0, "hits": 0, "hit_rate_pct": None,
                "avg_return_pct": None, "rel_hits": 0, "rel_hit_rate_pct": None}
    hits = sum(1 for p in resolved if p.get(kh))
    rets = [p[kr] for p in resolved if p.get(kr) is not None]
    rel_hits = sum(1 for p in resolved if p.get(krel))
    return {
        "n": n,
        "hits": hits,
        "hit_rate_pct": round(hits / n * 100.0, 1),
        "avg_return_pct": round(sum(rets) / len(rets), 2) if rets else None,
        "rel_hits": rel_hits,
        "rel_hit_rate_pct": round(rel_hits / n * 100.0, 1),
    }


def _bucket(preds: List[Dict]) -> Dict:
    return {"5d": _stats(preds, 5), "21d": _stats(preds, 21), "total_predictions": len(preds)}


def _display(live_bucket: Dict, hist_bucket: Dict) -> Dict:
    """live once it has >=10 resolved 5d samples; else historical; else UNVERIFIED."""
    n_live = live_bucket["5d"]["n"]
    n_hist = hist_bucket["5d"]["n"]

    if n_live >= 10:
        src, b = "live", live_bucket
    elif n_hist >= 5:
        src, b = "historical", hist_bucket
    else:
        if n_live + n_hist < 5:
            return {"source": "UNVERIFIED", "n": n_live + n_hist,
                    "hit_rate_pct": None, "horizon": "5d",
                    "label": "UNVERIFIED", "live_n": n_live, "historical_n": n_hist}
        src, b = "historical", hist_bucket

    rate = b["5d"]["hit_rate_pct"]
    return {
        "source": src,
        "n": b["5d"]["n"],
        "hit_rate_pct": rate,
        "horizon": "5d",
        "label": f"Acc {rate:.0f}% ({b['5d']['n']})" if rate is not None else "Acc —",
        "live_n": n_live,
        "historical_n": n_hist,
    }


def summarize(walk_forward: Dict[str, List[Dict]], ledger: Dict) -> Dict:
    """Build overall + by_ticker blocks for data/accuracy.json."""
    live_entries = [e for e in ledger.get("entries", [])]

    # ---- overall, grouped by rating ------------------------------------
    all_signals = sorted(set([p["signal"] for p in live_entries]
                             + [p["signal"] for recs in walk_forward.values() for p in recs]))

    overall = {}
    for sig in all_signals:
        live_preds = [p for p in live_entries if p.get("signal") == sig]
        hist_preds = [p for recs in walk_forward.values() for p in recs if p.get("signal") == sig]
        lb, hb = _bucket(live_preds), _bucket(hist_preds)
        overall[sig] = {"live": lb, "historical": hb, "display": _display(lb, hb)}

    # ---- by ticker -----------------------------------------------------
    all_tickers = sorted(set([p["ticker"] for p in live_entries] + list(walk_forward.keys())))
    by_ticker = {}
    for tk in all_tickers:
        live_preds = [p for p in live_entries if p.get("ticker") == tk]
        hist_preds = walk_forward.get(tk, [])
        lb, hb = _bucket(live_preds), _bucket(hist_preds)
        by_ticker[tk] = {"live": lb, "historical": hb, "display": _display(lb, hb)}

    return {
        "overall": overall,
        "by_ticker": by_ticker,
        "method": (
            "Walk-forward replays every 5th bar from index 200; indicators at bar t "
            "use bars 0..t only, outcomes read at t+5 and t+21. Live entries are "
            "logged once per trading day and resolved against actual closes. "
            "Headline accuracy is directional hit rate at 5 trading days."
        ),
        "updated": datetime.utcnow().astimezone().isoformat(),
    }
