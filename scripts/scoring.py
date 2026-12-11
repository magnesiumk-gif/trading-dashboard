#!/usr/bin/env python3
"""
Scoring engine with an explicit audit trail.

Every point awarded or deducted is recorded as a factor with the measured
value, the threshold it crossed, and a plain-English reason. Nothing here
consumes analyst ratings, price targets, or third-party opinion — the
justification is derived solely from price, volume, and volatility series
that this pipeline computes itself.
"""

from typing import Dict, List, Tuple


def _factor(name: str, value, threshold: str, points: float, reason: str) -> Dict:
    return {
        "name": name,
        "value": value,
        "threshold": threshold,
        "points": round(points, 2),
        "reason": reason,
    }


def score_with_audit(price, sma20, sma50, sma200, rsi, macd_hist, rvol,
                     atr_pct, slope14, rel_1m, trend) -> Tuple[float, List[Dict]]:
    """Return (total_score, factors). Score range roughly -5.0 .. +5.0."""
    factors: List[Dict] = []

    # --- 1. Trend structure (max ±2.0)
    trend_points = {
        "Strong Uptrend": 2.0,
        "Uptrend (developing)": 1.0,
        "Pullback in Uptrend": 1.0,
        "Range / Mean-Reverting": 0.0,
        "Volatility Squeeze": 0.0,
        "Downtrend (developing)": -1.0,
        "Downtrend": -1.5,
        "Breakdown": -2.0,
    }.get(trend, 0.0)

    if trend == "Strong Uptrend":
        reason = (f"Price {price:.2f} sits above SMA20 {sma20:.2f}, which sits above "
                  f"SMA50 {sma50:.2f} and SMA200 {sma200:.2f}. All three averages are "
                  f"stacked in ascending order, so every timeframe is trending the same way.")
    elif trend == "Uptrend (developing)":
        reason = (f"Price {price:.2f} is above SMA50 {sma50:.2f} but the averages are not "
                  f"yet fully stacked. Trend is constructive, not confirmed.")
    elif trend == "Pullback in Uptrend":
        reason = (f"Price {price:.2f} pulled below SMA20 {sma20:.2f} while holding above "
                  f"SMA200 {sma200:.2f}. Long-term structure intact, short-term cooling.")
    elif trend == "Range / Mean-Reverting":
        reason = (f"SMA20 {sma20:.2f} and SMA50 {sma50:.2f} are within 2.5% of each other "
                  f"and RSI {rsi:.1f} is mid-range. No directional edge either way.")
    elif trend == "Volatility Squeeze":
        reason = (f"ATR {atr_pct:.2f}% is compressed and the 14-session slope is flat. "
                  f"Energy is coiling; direction unresolved.")
    elif trend in ("Downtrend", "Downtrend (developing)"):
        reason = (f"Price {price:.2f} is below SMA20 {sma20:.2f} and SMA50 {sma50:.2f}. "
                  f"Sellers control the intermediate timeframe.")
    else:  # Breakdown
        reason = (f"Price {price:.2f} is below SMA20 {sma20:.2f}, SMA50 {sma50:.2f} and "
                  f"SMA200 {sma200:.2f} simultaneously. That is a full structural breakdown, "
                  f"not a dip.")

    factors.append(_factor("Trend structure", trend, "ordered SMA stack", trend_points, reason))

    # --- 2. RSI regime (max ±1.0)
    if 55 <= rsi <= 70:
        p, reason = 1.0, (f"RSI {rsi:.1f} is in the 55–70 momentum band: buyers in control "
                          f"without the exhaustion that comes above 70.")
    elif 70 < rsi <= 80:
        p, reason = 0.25, (f"RSI {rsi:.1f} is strong but stretched. Momentum is real, "
                           f"though entries here carry reversal risk.")
    elif rsi > 80:
        p, reason = -0.75, (f"RSI {rsi:.1f} is above 80 — statistically overbought. "
                            f"Chasing here means buying someone else's exit.")
    elif 40 <= rsi < 55:
        p, reason = 0.0, (f"RSI {rsi:.1f} is neutral. Neither momentum nor oversold.")
    elif 30 <= rsi < 40:
        p, reason = -0.5, (f"RSI {rsi:.1f} shows weak momentum. Buyers are absent, "
                           f"not merely quiet.")
    else:
        p, reason = -1.0, (f"RSI {rsi:.1f} is deeply oversold. Falling knives keep falling; "
                           f"oversold is a condition, not a buy signal.")
    factors.append(_factor("RSI-14", round(rsi, 1), "55–70 preferred", p, reason))

    # --- 3. MACD (max ±0.75)
    if macd_hist > 0:
        p = 0.75
        reason = (f"MACD histogram is +{macd_hist:.3f}, meaning the 12-period EMA is "
                  f"accelerating away from the 26-period EMA. Momentum is building.")
    else:
        p = -0.75
        reason = (f"MACD histogram is {macd_hist:.3f}, meaning short-term momentum is "
                  f"decaying relative to the longer average.")
    factors.append(_factor("MACD histogram", round(macd_hist, 3), "> 0", p, reason))

    # --- 4. Relative strength vs SPY, 1 month (max ±1.0)
    if rel_1m >= 5:
        p, reason = 1.0, (f"Up {rel_1m:.1f} percentage points versus SPY over 21 sessions. "
                          f"Capital is actively rotating into this name.")
    elif rel_1m >= 1:
        p, reason = 0.5, (f"Beating SPY by {rel_1m:.1f} points over a month — mild "
                          f"outperformance.")
    elif rel_1m <= -5:
        p, reason = -1.0, (f"Lagging SPY by {abs(rel_1m):.1f} points over a month. "
                           f"Relative weakness of that size is a distribution tell.")
    elif rel_1m <= -1:
        p, reason = -0.5, (f"Trailing SPY by {abs(rel_1m):.1f} points over a month.")
    else:
        p, reason = 0.0, (f"Roughly in line with SPY ({rel_1m:+.1f} points). No relative edge.")
    factors.append(_factor("Relative strength vs SPY (1M)", round(rel_1m, 2), "> +1.0", p, reason))

    # --- 5. Volume confirmation (max ±0.5)
    if rvol >= 1.5 and slope14 > 0:
        p, reason = 0.5, (f"Volume is {rvol:.2f}x its 20-session average while the 14-session "
                          f"regression slope is positive. Rising price on expanding volume is "
                          f"participatory, not drift.")
    elif rvol >= 1.5 and slope14 < 0:
        p, reason = -0.5, (f"Volume is {rvol:.2f}x average but the 14-session slope is negative. "
                           f"Heavy volume into falling prices is distribution.")
    elif rvol <= 0.6:
        p, reason = -0.25, (f"Volume is only {rvol:.2f}x average — no conviction behind "
                            f"the current move.")
    else:
        p, reason = 0.0, (f"Volume {rvol:.2f}x average, unremarkable.")
    factors.append(_factor("Volume / slope", round(rvol, 2), "≥ 1.5x with positive slope", p, reason))

    # --- 6. Volatility penalty (max -0.5)
    if atr_pct > 5.0:
        p, reason = -0.5, (f"ATR is {atr_pct:.2f}% of price. Daily swings that wide force "
                           f"smaller position sizes and widen stop distance, so the same "
                           f"thesis carries more risk.")
    else:
        p, reason = 0.0, (f"ATR {atr_pct:.2f}% of price — normal range, no sizing penalty.")
    factors.append(_factor("Volatility (ATR%)", round(atr_pct, 2), "≤ 5.0%", p, reason))

    total = sum(f["points"] for f in factors)
    return round(total, 2), factors
