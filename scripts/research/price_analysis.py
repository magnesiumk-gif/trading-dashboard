"""
Price-series analytics for the research modules.

Everything here is derived from the ticker's own daily OHLCV bars - no
external data, no analyst inputs, no fabrication. When a reading cannot be
computed (too few bars, missing volume), the field is None and the caller
shows a dash.
"""

import math
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# small numeric helpers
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


def _score_linear(v, low, high) -> Optional[float]:
    f = _num(v)
    if f is None:
        return None
    if high == low:
        return 50.0
    return _clamp((f - low) / (high - low) * 100.0, 0.0, 100.0)


# ---------------------------------------------------------------------------
# indicators
# ---------------------------------------------------------------------------

def sma(s: pd.Series, n: int) -> Optional[pd.Series]:
    if s is None or len(s) < n:
        return None
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> Optional[pd.Series]:
    if s is None or len(s) < n:
        return None
    return s.ewm(span=n, adjust=False).mean()


def rsi(close: pd.Series, period: int = 14) -> Optional[pd.Series]:
    if close is None or len(close) < period + 2:
        return None
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0).ewm(alpha=1.0 / period, adjust=False).mean()
    loss = (-delta.where(delta < 0, 0.0)).ewm(alpha=1.0 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    out = out.where(loss > 0, 100.0)
    return out


def macd(close: pd.Series, fast=12, slow=26, signal=9):
    if close is None or len(close) < slow + signal + 2:
        return None, None, None
    ef = close.ewm(span=fast, adjust=False).mean()
    es = close.ewm(span=slow, adjust=False).mean()
    line = ef - es
    sig = line.ewm(span=signal, adjust=False).mean()
    hist = line - sig
    return line, sig, hist


def bollinger(close: pd.Series, n=20, k=2.0):
    if close is None or len(close) < n:
        return None
    mid = close.rolling(n, min_periods=n).mean()
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    upper = mid + k * sd
    lower = mid - k * sd
    return upper, mid, lower


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n=14) -> Optional[pd.Series]:
    if high is None or low is None or close is None or len(close) < n + 1:
        return None
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def _last(s: Optional[pd.Series]) -> Optional[float]:
    if s is None:
        return None
    x = s.dropna()
    if x.empty:
        return None
    return _num(x.iloc[-1])


# ---------------------------------------------------------------------------
# trend helpers
# ---------------------------------------------------------------------------

def _trend_of(close: pd.Series) -> str:
    """Very small trend classifier used for weekly/monthly views."""
    c = close.dropna()
    if len(c) < 12:
        return "Insufficient data"
    last = float(c.iloc[-1])
    ma_fast = c.iloc[-6:].mean()
    ma_slow = c.iloc[-12:].mean()
    prior = float(c.iloc[-6])
    if last > ma_fast > ma_slow and last > prior:
        return "Up"
    if last < ma_fast < ma_slow and last < prior:
        return "Down"
    return "Sideways"


def _swing_points(close: pd.Series, left: int = 4, right: int = 4) -> List[Dict]:
    """Local highs/lows using a symmetric window (no look-ahead beyond the window)."""
    out = []
    vals = close.values
    n = len(vals)
    for i in range(left, n - right):
        window = vals[i - left:i + right + 1]
        if vals[i] == window.max():
            out.append({"i": i, "price": float(vals[i]), "kind": "high"})
        elif vals[i] == window.min():
            out.append({"i": i, "price": float(vals[i]), "kind": "low"})
    return out


def _cluster_levels(prices: List[float], tol: float = 0.02) -> List[float]:
    """Merge nearby price levels (within tol) into one, keeping the most-touched."""
    if not prices:
        return []
    prices = sorted(prices)
    groups = [[prices[0]]]
    for p in prices[1:]:
        if abs(p - groups[-1][-1]) / max(groups[-1][-1], 1e-9) <= tol:
            groups[-1].append(p)
        else:
            groups.append([p])
    return [float(np.mean(g)) for g in groups]


# ---------------------------------------------------------------------------
# main technical payload
# ---------------------------------------------------------------------------

def compute_technical(df: pd.DataFrame, spy_close: Optional[pd.Series] = None) -> Dict:
    """Build the technical report card for one ticker from 10 years of daily bars."""
    out: Dict = {}
    if df is None or df.empty or "Close" not in df.columns:
        return {"error": "no data"}

    close_full = df["Close"].dropna()
    if len(close_full) < 30:
        return {"error": "insufficient bars"}

    # Use ~1 year of daily bars for daily indicators; keep all for seasonal work.
    daily = close_full.iloc[-260:]
    high = df["High"].dropna().reindex(daily.index) if "High" in df.columns else None
    low = df["Low"].dropna().reindex(daily.index) if "Low" in df.columns else None
    vol = df["Volume"].dropna().reindex(daily.index) if "Volume" in df.columns else None

    price = float(daily.iloc[-1])

    # ---- moving averages ------------------------------------------------
    ma = {}
    for n in (20, 50, 100, 200):
        s = sma(close_full, n)
        ma[n] = _last(s)
    sma50 = ma.get(50)
    sma200 = ma.get(200)

    # 50/200 cross within the last 60 sessions
    cross = None
    if sma50 is not None and sma200 is not None:
        s50 = sma(close_full, 50)
        s200 = sma(close_full, 200)
        diff = (s50 - s200).dropna()
        if len(diff) > 62:
            recent = diff.iloc[-62:]
            if (recent.iloc[-1] > 0) and (recent <= 0).any():
                cross = "Golden cross (50-day crossed above 200-day)"
            elif (recent.iloc[-1] < 0) and (recent >= 0).any():
                cross = "Death cross (50-day crossed below 200-day)"

    def _ma_signal(level: Optional[float]) -> str:
        if level is None:
            return "n/a"
        pct = (price / level - 1) * 100
        if pct > 1:
            return f"Price {pct:+.1f}% above"
        if pct < -1:
            return f"Price {pct:+.1f}% below"
        return "At the average"

    ma_signal = {}
    for n in (50, 100, 200):
        lvl = ma.get(n)
        ma_signal[f"ma{n}"] = {
            "level": _r(lvl, 2),
            "pct": _r((price / lvl - 1) * 100, 2) if lvl else None,
            "signal": _ma_signal(lvl),
        }

    # ---- RSI --------------------------------------------------------------
    rsi_s = rsi(close_full, 14)
    rsi_val = _last(rsi_s)
    if rsi_val is None:
        rsi_read = "Not enough data"
    elif rsi_val >= 70:
        rsi_read = "Overbought - buyers have run ahead of the trend and a pause is common"
    elif rsi_val >= 60:
        rsi_read = "Strong momentum, not yet overbought"
    elif rsi_val >= 45:
        rsi_read = "Neutral momentum - no clear edge"
    elif rsi_val >= 30:
        rsi_read = "Weak momentum, nearing oversold"
    else:
        rsi_read = "Oversold - sellers are stretched and a bounce is common"

    # ---- MACD -------------------------------------------------------------
    macd_line, macd_sig, macd_hist = macd(close_full)
    m_line, m_sig, m_hist = _last(macd_line), _last(macd_sig), _last(macd_hist)
    if m_hist is None:
        macd_read = "Not enough data"
    else:
        prev_hist = None
        if macd_hist is not None and len(macd_hist.dropna()) > 2:
            prev_hist = float(macd_hist.dropna().iloc[-2])
        if m_line > m_sig:
            macd_read = "MACD above its signal line - momentum is positive"
        else:
            macd_read = "MACD below its signal line - momentum is negative"
        if prev_hist is not None and m_hist > prev_hist > 0:
            macd_read += ", and the gap is widening"
        elif prev_hist is not None and m_hist < prev_hist < 0:
            macd_read += ", and the gap is widening to the downside"

    # ---- Bollinger --------------------------------------------------------
    boll = bollinger(close_full, 20, 2.0)
    b_upper = b_mid = b_lower = pct_b = None
    boll_read = "Not enough data"
    if boll is not None:
        b_upper, b_mid, b_lower = _last(boll[0]), _last(boll[1]), _last(boll[2])
        if b_upper is not None and b_lower is not None and b_upper > b_lower:
            pct_b = (price - b_lower) / (b_upper - b_lower)
            if pct_b > 1:
                boll_read = "Closed above the upper band - stretched to the upside"
            elif pct_b > 0.8:
                boll_read = "Near the upper band - strong, slightly stretched"
            elif pct_b < 0:
                boll_read = "Closed below the lower band - stretched to the downside"
            elif pct_b < 0.2:
                boll_read = "Near the lower band - weak, slightly stretched"
            else:
                boll_read = "Inside the bands - normal range"
            # squeeze detection: band width vs its 6-month median
            width = (boll[0] - boll[2]).dropna()
            if len(width) > 60:
                med = float(width.iloc[-60:].median())
                cur = float(width.iloc[-1])
                if med > 0 and cur < 0.6 * med:
                    boll_read += "; bands are squeezed (a larger move may be coming)"

    # ---- ATR / volatility ---------------------------------------------------
    atr_s = atr(high, low, daily, 14) if high is not None and low is not None else None
    atr_val = _last(atr_s)
    atr_pct = (atr_val / price * 100) if atr_val and price else None
    hv30 = None
    if len(daily) > 32:
        rets = np.log(daily.iloc[-31:] / daily.shift(1).iloc[-31:]).dropna()
        if len(rets) > 10:
            hv30 = float(rets.std(ddof=1)) * math.sqrt(252) * 100

    # ---- support / resistance ----------------------------------------------
    look = daily.iloc[-130:]
    swings = _swing_points(look, 4, 4)
    highs = [s["price"] for s in swings if s["kind"] == "high" and s["price"] > price]
    lows = [s["price"] for s in swings if s["kind"] == "low" and s["price"] < price]
    res_levels = sorted(_cluster_levels(highs, 0.02))[:3]
    sup_levels = sorted(_cluster_levels(lows, 0.02), reverse=True)[:3]
    # add 52-week extremes as fallback levels
    yr_high = float(close_full.iloc[-252:].max()) if len(close_full) >= 252 else float(close_full.max())
    yr_low = float(close_full.iloc[-252:].min()) if len(close_full) >= 252 else float(close_full.min())
    if not res_levels:
        res_levels = [yr_high] if yr_high > price else []
    if not sup_levels:
        sup_levels = [yr_low] if yr_low < price else []

    # ---- volume trend ------------------------------------------------------
    vol_trend = None
    if vol is not None and len(vol) >= 25 and vol.notna().sum() >= 25:
        up = vol[daily.diff() > 0]
        down = vol[daily.diff() < 0]
        if len(up) >= 5 and len(down) >= 5:
            ratio = float(up.mean() / down.mean()) if down.mean() > 0 else None
            vol_trend = _r(ratio, 2)

    # ---- patterns (candidate, never "confirmed") ----------------------------
    patterns: List[Dict] = []
    if cross:
        patterns.append({"name": cross.split(" (")[0], "note": cross, "kind": "trend"})

    # higher highs and higher lows in the last 3 highs/lows
    hl = [s for s in swings if s["kind"] == "high"][-3:]
    ll = [s for s in swings if s["kind"] == "low"][-3:]
    if len(hl) >= 2 and len(ll) >= 2 and hl[-1]["price"] > hl[0]["price"] and ll[-1]["price"] > ll[0]["price"]:
        patterns.append({"name": "Higher highs and higher lows",
                         "note": "Successive swing highs and lows are rising - an uptrend structure",
                         "kind": "trend"})
    if len(hl) >= 2 and len(ll) >= 2 and hl[-1]["price"] < hl[0]["price"] and ll[-1]["price"] < ll[0]["price"]:
        patterns.append({"name": "Lower highs and lower lows",
                         "note": "Successive swing highs and lows are falling - a downtrend structure",
                         "kind": "trend"})
    if len(hl) >= 2 and abs(hl[-1]["price"] - hl[0]["price"]) / max(hl[0]["price"], 1e-9) < 0.02 and len(ll) >= 2:
        patterns.append({"name": "Double top (candidate)",
                         "note": "Two swing highs at roughly the same price - watch the neckline as support",
                         "kind": "reversal"})
    if len(ll) >= 2 and abs(ll[-1]["price"] - ll[0]["price"]) / max(ll[0]["price"], 1e-9) < 0.02 and len(hl) >= 2:
        patterns.append({"name": "Double bottom (candidate)",
                         "note": "Two swing lows at roughly the same price - a base being built",
                         "kind": "reversal"})
    if yr_high > 0 and price >= yr_high * 0.995:
        patterns.append({"name": "At 52-week high", "note": "Price is at or within 0.5% of its 52-week high", "kind": "breakout"})
    if yr_low > 0 and price <= yr_low * 1.005:
        patterns.append({"name": "At 52-week low", "note": "Price is at or within 0.5% of its 52-week low", "kind": "breakdown"})

    # ---- Fibonacci retracement ----------------------------------------------
    six = daily.iloc[-126:] if len(daily) >= 126 else daily
    sh = float(six.max()); sl = float(six.min())
    fib = None
    if sh > sl > 0:
        up_leg = daily.iloc[-1] > daily.iloc[0]  # use direction of the 6m leg
        rng = sh - sl
        levels = []
        for ratio in (0.236, 0.382, 0.5, 0.618, 0.786):
            lvl = (sh - rng * ratio) if up_leg else (sl + rng * ratio)
            levels.append({"ratio": ratio, "price": _r(lvl, 2)})
        zone = None
        for lv in levels:
            p = lv["price"]
            if p is not None and p <= price:
                zone = (p, round(min(p * 1.01, price), 2))
                break
        fib = {"swing_high": _r(sh), "swing_low": _r(sl), "direction": "up" if up_leg else "down",
               "levels": levels, "bounce_zone": [_r(zone[0]), _r(zone[1])] if zone else None}

    # ---- trade plan ---------------------------------------------------------
    entry_low = sup_levels[0] if sup_levels else price * 0.97
    entry_high = price if price > entry_low else entry_low
    stop = entry_low * 0.985 if entry_low else None
    if stop is not None and price and atr_val:
        stop = min(stop, price - 2 * atr_val)
    target = res_levels[0] if res_levels else price * 1.10
    rr = None
    if stop and target and price and price > stop:
        rr = (target - price) / (price - stop)

    # ---- confidence score (composite) ---------------------------------------
    score = 0.0
    score += 1.0 if ma.get(20) and price > ma[20] else -1.0 if ma.get(20) else 0
    score += 1.0 if ma.get(50) and price > ma[50] else -1.0 if ma.get(50) else 0
    score += 1.0 if ma.get(200) and price > ma[200] else -1.0 if ma.get(200) else 0
    if sma50 and sma200 and sma50 > sma200:
        score += 1.0; score -= 1.0 if sma50 < sma200 else 0
    if rsi_val is not None:
        score += 0.5 if 50 <= rsi_val <= 70 else (-0.5 if rsi_val < 40 or rsi_val > 78 else 0)
    if m_hist is not None:
        score += 1.0 if m_hist > 0 else -1.0
    if vol_trend is not None:
        score += 0.5 if vol_trend > 1 else -0.5
    daily_trend = "Up" if (ma.get(50) and price > ma[50] and ma.get(20) and price > ma[20]) else (
        "Down" if (ma.get(50) and price < ma[50] and ma.get(200) and price < ma[200]) else "Sideways")
    weekly_trend = _trend_of(close_full.iloc[-260:].resample("W-FRI").last().dropna() if len(close_full) > 260 else close_full.resample("W-FRI").last().dropna())
    monthly_trend = _trend_of(close_full.resample("ME").last().dropna())
    if weekly_trend == "Up":
        score += 1.0
    elif weekly_trend == "Down":
        score -= 1.0
    if monthly_trend == "Up":
        score += 0.75
    elif monthly_trend == "Down":
        score -= 0.75

    if score >= 4.5:
        conf = "Strong Buy"
    elif score >= 2.0:
        conf = "Buy"
    elif score >= 0.5:
        conf = "Accumulate"
    elif score > -0.5:
        conf = "Neutral"
    elif score > -2.0:
        conf = "Reduce"
    elif score > -4.5:
        conf = "Sell"
    else:
        conf = "Strong Sell"

    # ---- 2-year daily closes for correlation (client-side) -----------------
    tail = close_full.iloc[-252:]
    series = [{"d": str(ts.date()), "c": round(float(px), 2)} for ts, px in tail.items()]

    out.update({
        "price": _r(price),
        "trend": {"daily": daily_trend, "weekly": weekly_trend, "monthly": monthly_trend},
        "ma": {"values": {f"ma{n}": _r(ma.get(n)) for n in (20, 50, 100, 200)},
               "signals": ma_signal, "cross": cross},
        "rsi": {"value": _r(rsi_val, 1), "reading": rsi_read},
        "macd": {"line": _r(m_line, 3), "signal": _r(m_sig, 3), "hist": _r(m_hist, 3), "reading": macd_read},
        "bollinger": {"upper": _r(b_upper), "mid": _r(b_mid), "lower": _r(b_lower),
                      "pct_b": _r(pct_b, 2), "reading": boll_read},
        "atr_pct": _r(atr_pct, 2),
        "hv30": _r(hv30, 1),
        "support_resistance": {"supports": [_r(x) for x in sup_levels],
                               "resistances": [_r(x) for x in res_levels],
                               "high_52w": _r(yr_high), "low_52w": _r(yr_low)},
        "volume_trend": {"ratio": vol_trend,
                         "reading": ("Buying volume heavier than selling" if vol_trend and vol_trend > 1.1
                                     else "Selling volume heavier than buying" if vol_trend and vol_trend < 0.9
                                     else "Volume balanced") if vol_trend is not None else "Volume data unavailable"},
        "patterns": patterns,
        "fib": fib,
        "trade_plan": {"entry_low": _r(entry_low), "entry_high": _r(entry_high),
                       "stop": _r(stop), "target": _r(target), "risk_reward": _r(rr, 2)},
        "confidence": {"score": _r(score, 2), "label": conf},
        "series": series,
    })
    return out


# ---------------------------------------------------------------------------
# seasonality, weekday, event reactions, earnings reaction
# ---------------------------------------------------------------------------

def monthly_return_series(close: pd.Series) -> List[Dict]:
    """Full monthly return history [{d, r}] so the client can slice any lookback."""
    if close is None or len(close) < 60:
        return []
    try:
        m = close.dropna().resample("ME").last()
        rets = m.pct_change().dropna()
        return [{"d": ts.strftime("%Y-%m-%d"), "r": round(float(v) * 100, 3)}
                for ts, v in rets.items()]
    except Exception:
        return []


def daily_return_series(close: pd.Series) -> List[Dict]:
    """Full daily return history [{d, r}] for lookback-bounded weekday stats."""
    if close is None or len(close) < 30:
        return []
    try:
        r = close.dropna().pct_change().dropna()
        return [{"d": ts.strftime("%Y-%m-%d"), "r": round(float(v) * 100, 3)}
                for ts, v in r.items()]
    except Exception:
        return []


def event_day_returns(close: pd.Series, event_dates: List[str]) -> List[Dict]:
    """Per-event reaction [{date, day_pct, next_pct}] for client-side slicing."""
    out: List[Dict] = []
    if close is None or len(close) < 30 or not event_dates:
        return out
    c = close.dropna()
    dates = [ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts)[:10] for ts in c.index]
    for ed in event_dates:
        i = None
        for j, d in enumerate(dates):
            if d >= ed:
                i = j
                break
        if i is None or i < 1 or i >= len(c) - 1:
            continue
        prev = float(c.iloc[i - 1]); cur = float(c.iloc[i]); nxt = float(c.iloc[i + 1])
        out.append({"date": ed,
                    "day_pct": round((cur / prev - 1) * 100, 2),
                    "next_pct": round((nxt / cur - 1) * 100, 2)})
    return out


def weekday_by_year(close: pd.Series) -> List[Dict]:
    """Per-year weekday statistics [{year, day, mean_pct, win_rate_pct, n}]
    so the client can roll up any lookback window (1/3/5/10 years)."""
    if close is None or len(close) < 60:
        return []
    out: List[Dict] = []
    try:
        c = close.dropna()
        rets = c.pct_change().dropna()
        names = ["Mon", "Tue", "Wed", "Thu", "Fri"]
        for yr, grp in rets.groupby(rets.index.year):
            for i, nm in enumerate(names):
                sel = grp[grp.index.weekday == i]
                if len(sel) < 3:
                    continue
                out.append({
                    "year": int(yr), "day": nm,
                    "mean_pct": round(float(sel.mean()) * 100, 3),
                    "win_rate_pct": round(float((sel > 0).mean()) * 100, 1),
                    "n": int(len(sel)),
                })
        return out
    except Exception:
        return out


def monthly_seasonality(close: pd.Series) -> Optional[Dict]:
    """Mean/median/win-rate by calendar month from monthly returns."""
    if close is None or len(close) < 260:
        return None
    m = close.resample("ME").last().dropna()
    if len(m) < 24:
        return None
    rets = m.pct_change().dropna()
    if len(rets) < 24:
        return None
    out = []
    for mo in range(1, 13):
        sel = rets[rets.index.month == mo]
        if len(sel) < 2:
            continue
        out.append({
            "month": mo,
            "mean_pct": round(float(sel.mean()) * 100, 2),
            "median_pct": round(float(sel.median()) * 100, 2),
            "win_rate_pct": round(float((sel > 0).mean()) * 100, 1),
            "years": int(len(sel)),
        })
    if not out:
        return None
    best = max(out, key=lambda x: x["mean_pct"])
    worst = min(out, key=lambda x: x["mean_pct"])
    return {"months": out, "best": best, "worst": worst,
            "note": "Monthly seasonality over the available history; small samples (<=10 years) are noisy."}


def weekday_pattern(close: pd.Series) -> Optional[Dict]:
    if close is None or len(close) < 120:
        return None
    rets = close.pct_change().dropna()
    names = ["Mon", "Tue", "Wed", "Thu", "Fri"]
    out = []
    for i, nm in enumerate(names):
        sel = rets[rets.index.weekday == i]
        if len(sel) < 5:
            continue
        out.append({"day": nm, "mean_pct": round(float(sel.mean()) * 100, 3),
                    "win_rate_pct": round(float((sel > 0).mean()) * 100, 1),
                    "samples": int(len(sel))})
    if not out:
        return None
    return {"days": out, "best": max(out, key=lambda x: x["mean_pct"]),
            "worst": min(out, key=lambda x: x["mean_pct"])}


def event_reactions(close: pd.Series, event_dates: List[str]) -> Optional[Dict]:
    """Average return on the event day and the next session, plus hit rate."""
    if close is None or len(close) < 60 or not event_dates:
        return None
    c = close.dropna()
    idx = c.index
    dates = [ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts)[:10] for ts in idx]
    d2i = {d: i for i, d in enumerate(dates)}
    day_returns = []
    next_returns = []
    for ed in event_dates:
        # first trading day on or after the event date
        i = None
        if ed in d2i:
            i = d2i[ed]
        else:
            for j, d in enumerate(dates):
                if d >= ed:
                    i = j
                    break
        if i is None or i < 1 or i >= len(c) - 1:
            continue
        prev = float(c.iloc[i - 1]); cur = float(c.iloc[i]); nxt = float(c.iloc[i + 1])
        day_returns.append((cur / prev - 1) * 100)
        next_returns.append((nxt / cur - 1) * 100)
    if not day_returns:
        return None
    return {
        "events": len(day_returns),
        "day_mean_pct": round(float(np.mean(day_returns)), 2),
        "day_win_rate_pct": round(float(np.mean([1 if r > 0 else 0 for r in day_returns]) * 100), 1),
        "next_day_mean_pct": round(float(np.mean(next_returns)), 2),
        "next_day_win_rate_pct": round(float(np.mean([1 if r > 0 else 0 for r in next_returns]) * 100), 1),
        "day_abs_avg_pct": round(float(np.mean([abs(r) for r in day_returns])), 2),
    }


def post_earnings_reaction(close: pd.Series, earnings_dates: List[str]) -> List[Dict]:
    """Price reaction (next session %, 5-day %) for a list of earnings dates."""
    out = []
    if close is None or len(close) < 30:
        return out
    c = close.dropna()
    dates = [ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts)[:10] for ts in c.index]
    for ed in earnings_dates:
        i = None
        for j, d in enumerate(dates):
            if d >= ed:
                i = j
                break
        if i is None or i < 1 or i >= len(c) - 1:
            continue
        prev = float(c.iloc[i - 1]); cur = float(c.iloc[i])
        d1 = (cur / prev - 1) * 100
        d5 = None
        if i + 5 < len(c):
            d5 = (float(c.iloc[i + 5]) / prev - 1) * 100
        out.append({"date": ed, "day1_pct": round(d1, 2),
                    "day5_pct": None if d5 is None else round(d5, 2),
                    "direction": "up" if d1 > 0 else "down"})
    return out
