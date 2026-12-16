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
from datetime import datetime, timezone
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

        # Same projection rule the live pipeline publishes (3 ATR target).
        bullish_dir = signal in BULLISH
        tgt = round(float(price + a * 3.0) if bullish_dir
                    else float(price - a * 3.0), 2)

        rec = {
            "ticker": ticker,
            "signal": signal,
            "score": round(float(score), 2),
            "entry_date": entry_date,
            "entry_price": round(float(price), 2),
            "target_price": tgt,
            "direction": "up" if bullish_dir else "down",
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
            # Target touched inside the window? Uses the intraday high/low.
            try:
                hi = float(high.iloc[t + 1:idx + 1].max())
                lo = float(low.iloc[t + 1:idx + 1].min())
                rec[f"target_hit_{h}d"] = (bool(hi >= tgt) if bullish_dir
                                           else bool(lo <= tgt))
            except Exception:
                pass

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
        ledger["first_run"] = datetime.now(timezone.utc).isoformat()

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
        # The projection the site actually published (may be 0 for a rating
        # that makes no directional claim).
        tgt = sig.get("target") or 0.0
        stp = sig.get("stop_loss") or 0.0
        ledger["entries"].append({
            "ticker": ticker,
            "signal": sig["signal"],
            "score": sig.get("score"),
            "signal_date": signal_date,
            "entry_price": round(float(sig["price"]), 2),
            "target_price": round(float(tgt), 2) if tgt else None,
            "stop_price": round(float(stp), 2) if stp else None,
            "direction": (sig.get("direction") or
                          ("up" if sig["signal"] in BULLISH else "down")),
            "marks": [],
            "spy_entry_price": round(spy_entry, 2) if spy_entry else None,
            **{k: None for h in HORIZONS for k in (
                f"return_{h}d_pct", f"spy_return_{h}d_pct", f"excess_{h}d_pct",
                f"hit_{h}d", f"beat_spy_{h}d", f"relative_hit_{h}d")},
        })
        existing.add(key)
        added += 1
    logger.info(f"live ledger: {added} new directional ratings logged")

    # ---- 1a. backfill projection for entries logged before it existed ----
    # Older entries were recorded when only the direction was tracked. We can
    # reconstruct the exact target the site would have published, because the
    # rule is deterministic (3×ATR) and we still hold the bar history.
    backfilled = 0
    for entry in ledger["entries"]:
        if entry.get("target_price"):
            continue
        ticker = entry.get("ticker")
        df = bars.get(ticker)
        if df is None or df.empty:
            continue
        close = df["Close"].astype(float)
        dates = [ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime")
                 else str(ts)[:10] for ts in close.index]
        sd = entry.get("signal_date")
        if sd not in dates:
            continue
        idx = dates.index(sd)
        if idx < 15:
            continue
        # ATR at the signal bar, using only data up to that bar.
        hi = df["High"].astype(float).iloc[max(0, idx - 13):idx + 1]
        lo = df["Low"].astype(float).iloc[max(0, idx - 13):idx + 1]
        cl = close.iloc[max(0, idx - 13):idx + 1]
        tr = pd.concat([hi - lo, (hi - cl.shift()).abs(), (lo - cl.shift()).abs()],
                       axis=1).max(axis=1)
        atr = float(tr.mean())
        if not atr or atr != atr:
            continue

        entry_px = float(entry.get("entry_price") or close.iloc[idx])
        direction = entry.get("direction") or ("up" if entry.get("signal") in BULLISH else "down")
        if direction == "up":
            tgt = entry_px + atr * 3.0
            stp = entry_px - atr * 2.0
        else:
            tgt = entry_px - atr * 3.0
            stp = entry_px + atr * 2.0

        entry["target_price"] = round(tgt, 2)
        entry["stop_price"] = round(stp, 2)
        entry["direction"] = direction
        entry["backfilled"] = True
        backfilled += 1

    if backfilled:
        logger.info(f"live ledger: backfilled {backfilled} targets from bar history")

    # ---- 1b. daily reality mark: one per trading day per open entry ------
    # Anchor on the latest bar actually present in the data, NOT the wall clock:
    # evening EST, weekend and holiday runs would otherwise look for "today"
    # in a series that stops at the last close and record nothing.
    marked = 0
    latest_dates = []
    for entry in ledger["entries"]:
        if entry.get("hit_21d") is not None:
            continue  # fully resolved, no longer tracked daily
        tgt = entry.get("target_price")
        if not tgt:
            continue  # no projection to measure against
        df = bars.get(entry.get("ticker"))
        if df is None or df.empty:
            continue
        close = df["Close"].astype(float)
        dates = [ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime")
                 else str(ts)[:10] for ts in close.index]
        if not dates:
            continue
        latest_bar = dates[-1]
        latest_dates.append(latest_bar)
        entry_px = float(entry.get("entry_price") or 0)
        if not entry_px:
            continue

        direction = entry.get("direction") or "up"
        if direction == "up":
            total = tgt - entry_px
        else:
            total = entry_px - tgt
        if not total:
            continue

        # Rebuild the full daily series from the signal date forward, so older
        # entries show their whole real-price history (not just today).
        sd = entry.get("signal_date")
        start = dates.index(sd) if sd in dates else max(0, len(dates) - 30)
        marks = []
        for i in range(start, len(dates)):
            px = float(close.iloc[i])
            if px != px:
                continue
            moved = (px - entry_px) if direction == "up" else (entry_px - px)
            marks.append({
                "date": dates[i],
                "price": round(px, 2),
                "pct_to_target": round(moved / total * 100.0, 1),
                "reached_target": bool(moved >= total),
            })
        entry["marks"] = marks[-30:]
        marked += 1

    latest_bar_label = max(latest_dates) if latest_dates else datetime.now(timezone.utc).date().isoformat()
    logger.info(f"live ledger: {marked} daily marks recorded against bar {latest_bar_label}")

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

            # Did price actually TOUCH the published target inside the window?
            # Uses the high/low path, not just the close at the horizon.
            tgt = entry.get("target_price")
            if tgt:
                window = slice(t + 1, idx + 1)
                try:
                    hi = float(df["High"].astype(float).iloc[window].max())
                    lo = float(df["Low"].astype(float).iloc[window].min())
                    direction = entry.get("direction") or "up"
                    if direction == "up":
                        entry[f"target_hit_{h}d"] = bool(hi >= float(tgt))
                    else:
                        entry[f"target_hit_{h}d"] = bool(lo <= float(tgt))
                except Exception:
                    pass

            if entry.get(key) is not None:
                changed = True
        if changed:
            resolved += 1

    ledger["last_run"] = datetime.now(timezone.utc).isoformat()
    logger.info(f"live ledger: {resolved} entries updated, "
                f"{len(ledger['entries'])} total")
    return ledger


# ---------------------------------------------------------------------------
# Part 3c — aggregation
# ---------------------------------------------------------------------------

def _stats(preds: List[Dict], horizon: int) -> Dict:
    kh = f"hit_{horizon}d"
    kr = f"return_{horizon}d_pct"
    krel = f"relative_hit_{horizon}d"
    ktgt = f"target_hit_{horizon}d"

    resolved = [p for p in preds if p.get(kh) is not None]
    n = len(resolved)
    if n == 0:
        return {"n": 0, "hits": 0, "hit_rate_pct": None,
                "avg_return_pct": None, "rel_hits": 0, "rel_hit_rate_pct": None,
                "target_n": 0, "target_hits": 0, "target_hit_rate_pct": None}

    hits = sum(1 for p in resolved if p.get(kh))
    rets = [p[kr] for p in resolved if p.get(kr) is not None]
    rel_hits = sum(1 for p in resolved if p.get(krel))

    # Target-based stats: among predictions that published a target.
    with_target = [p for p in resolved if p.get(ktgt) is not None]
    target_hits = sum(1 for p in with_target if p.get(ktgt))

    return {
        "n": n,
        "hits": hits,
        "hit_rate_pct": round(hits / n * 100.0, 1),
        "avg_return_pct": round(sum(rets) / len(rets), 2) if rets else None,
        "rel_hits": rel_hits,
        "rel_hit_rate_pct": round(rel_hits / n * 100.0, 1),
        "target_n": len(with_target),
        "target_hits": target_hits,
        "target_hit_rate_pct": (round(target_hits / len(with_target) * 100.0, 1)
                                if with_target else None),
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

    # ---- projections: the daily "recommendation vs reality" table -------
    projections = []
    for e in live_entries:
        tgt = e.get("target_price")
        entry_px = e.get("entry_price")
        if not tgt or not entry_px:
            continue
        marks = e.get("marks") or []
        last = marks[-1] if marks else None
        direction = e.get("direction") or "up"

        # progress toward target: +100 means target reached, 0 at entry
        progress = None
        if last and last.get("price") is not None:
            total = (tgt - entry_px) if direction == "up" else (entry_px - tgt)
            moved = ((last["price"] - entry_px) if direction == "up"
                     else (entry_px - last["price"]))
            if total:
                progress = round(moved / total * 100.0, 1)

        projections.append({
            "ticker": e.get("ticker"),
            "signal": e.get("signal"),
            "signal_date": e.get("signal_date"),
            "entry_price": entry_px,
            "target_price": tgt,
            "stop_price": e.get("stop_price"),
            "direction": direction,
            "last_price": last.get("price") if last else None,
            "last_date": last.get("date") if last else None,
            "pct_to_target": progress,
            "reached_target": bool(last.get("reached_target")) if last else False,
            "target_hit_5d": e.get("target_hit_5d"),
            "target_hit_21d": e.get("target_hit_21d"),
            "hit_5d": e.get("hit_5d"),
            "hit_21d": e.get("hit_21d"),
            "return_5d_pct": e.get("return_5d_pct"),
            "return_21d_pct": e.get("return_21d_pct"),
            "marks": marks[-30:],
        })

    projections.sort(key=lambda x: (x.get("signal_date") or ""), reverse=True)

    return {
        "overall": overall,
        "by_ticker": by_ticker,
        "projections": projections,
        "method": (
            "Walk-forward replays every 5th bar from index 200; indicators at bar t "
            "use bars 0..t only, outcomes read at t+5 and t+21. Live entries are "
            "logged once per trading day and resolved against actual closes. "
            "Headline accuracy is directional hit rate at 5 trading days. "
            "Projections compare the published target price (+/- 3 ATR) against "
            "the real price path: pct_to_target is progress (100 = target reached), "
            "target_hit_5d/21d mark whether the target was touched within the window."
        ),
        "updated": datetime.now(timezone.utc).astimezone().isoformat(),
    }
