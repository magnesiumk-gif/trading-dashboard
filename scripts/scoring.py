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
        reason = (f"The price ({price:.2f}) is above its 20-day average ({sma20:.2f}), which "
                  f"is above its 50-day ({sma50:.2f}) and 200-day ({sma200:.2f}) averages. All "
                  f"three are stacked in order, so short, medium and long term agree.")
    elif trend == "Uptrend (developing)":
        reason = (f"The price ({price:.2f}) is above its 50-day average ({sma50:.2f}), but "
                  f"the averages are not yet in order. Constructive, not confirmed.")
    elif trend == "Pullback in Uptrend":
        reason = (f"The price ({price:.2f}) has dipped below its 20-day average ({sma20:.2f}) "
                  f"while staying above its 200-day ({sma200:.2f}). Long-term structure intact, "
                  f"short-term cooling off.")
    elif trend == "Range / Mean-Reverting":
        reason = (f"The 20-day average ({sma20:.2f}) and 50-day average ({sma50:.2f}) are "
                  f"within 2.5% of each other and momentum is mid-range at {rsi:.1f}. No clear "
                  f"directional edge either way.")
    elif trend == "Volatility Squeeze":
        reason = (f"Daily movement is compressed at {atr_pct:.2f}% and the two-week trend "
                  f"line is flat. Energy is building, but direction is unresolved.")
    elif trend in ("Downtrend", "Downtrend (developing)"):
        reason = (f"The price ({price:.2f}) is below both its 20-day ({sma20:.2f}) and 50-day "
                  f"({sma50:.2f}) averages. Sellers control the medium term.")
    else:  # Breakdown
        reason = (f"The price ({price:.2f}) is below its 20-day ({sma20:.2f}), 50-day "
                  f"({sma50:.2f}) and 200-day ({sma200:.2f}) averages all at once. That is a "
                  f"full breakdown, not a dip.")

    factors.append(_factor("Trend", trend, "20 > 50 > 200 day averages", trend_points, reason))

    # --- 2. RSI regime (max ±1.0)
    if 55 <= rsi <= 70:
        p, reason = 1.0, (f"A momentum reading of {rsi:.1f} (0–100) sits in the healthy "
                          f"55–70 zone: buyers are in control without the exhaustion that "
                          f"sets in above 70.")
    elif 70 < rsi <= 80:
        p, reason = 0.25, (f"A momentum reading of {rsi:.1f} is strong but stretched. "
                           f"The move is real, though buying here carries reversal risk.")
    elif rsi > 80:
        p, reason = -0.75, (f"A momentum reading of {rsi:.1f} is above 80 — historically "
                            f"overbought. Buying here usually means buying someone else's exit.")
    elif 40 <= rsi < 55:
        p, reason = 0.0, (f"A momentum reading of {rsi:.1f} is neutral — neither pushing "
                          f"higher nor washed out.")
    elif 30 <= rsi < 40:
        p, reason = -0.5, (f"A momentum reading of {rsi:.1f} is weak. Buyers are absent, "
                           f"not merely quiet.")
    else:
        p, reason = -1.0, (f"A momentum reading of {rsi:.1f} is deeply oversold. Falling "
                           f"prices often keep falling; oversold is a condition, not a "
                           f"buy signal.")
    factors.append(_factor("Momentum", round(rsi, 1), "55–70 preferred", p, reason))

    # --- 3. MACD (max ±0.75)
    if macd_hist > 0:
        p = 0.75
        reason = (f"The short-term trend is pulling away from the longer-term trend by "
                  f"+{macd_hist:.3f}. In plain terms, the move is speeding up.")
    else:
        p = -0.75
        reason = (f"The short-term trend is falling behind the longer-term trend "
                  f"({macd_hist:.3f}). The move is losing steam.")
    factors.append(_factor("Trend acceleration", round(macd_hist, 3), "> 0", p, reason))

    # --- 4. Relative strength vs SPY, 1 month (max ±1.0)
    if rel_1m >= 5:
        p, reason = 1.0, (f"Beating the S&P 500 by {rel_1m:.1f} percentage points over the "
                          f"past month. Money is actively rotating into this stock.")
    elif rel_1m >= 1:
        p, reason = 0.5, (f"Beating the S&P 500 by {rel_1m:.1f} points over the past month — "
                          f"mild but real outperformance.")
    elif rel_1m <= -5:
        p, reason = -1.0, (f"Lagging the S&P 500 by {abs(rel_1m):.1f} points over the past "
                           f"month. Weakness that large usually means holders are selling.")
    elif rel_1m <= -1:
        p, reason = -0.5, (f"Trailing the S&P 500 by {abs(rel_1m):.1f} points over the past "
                           f"month.")
    else:
        p, reason = 0.0, (f"Roughly in line with the S&P 500 ({rel_1m:+.1f} points). No "
                          f"relative edge.")
    factors.append(_factor("Strength vs market", round(rel_1m, 2), "> +1.0", p, reason))

    # --- 5. Volume confirmation (max ±0.5)
    if rvol >= 1.5 and slope14 > 0:
        p, reason = 0.5, (f"Trading volume is {rvol:.2f} times its normal level while the "
                     f"two-week trend is up. Rising price on heavy volume means real buyers "
                     f"are showing up, not just drift.")
    elif rvol >= 1.5 and slope14 < 0:
        p, reason = -0.5, (f"Trading volume is {rvol:.2f} times normal, but the two-week trend is "
                     f"down. Heavy volume into falling prices usually means large holders "
                     f"are selling out.")
    elif rvol <= 0.6:
        p, reason = -0.25, (f"Trading volume is only {rvol:.2f} times normal. Very little "
                     f"conviction behind the current move.")
    else:
        p, reason = 0.0, (f"Trading volume is {rvol:.2f} times normal — unremarkable.")
    factors.append(_factor("Volume", round(rvol, 2), "≥ 1.5x with positive slope", p, reason))

    # --- 6. Volatility penalty (max -0.5)
    if atr_pct > 5.0:
        p, reason = -0.5, (f"This stock typically moves {atr_pct:.2f}% a day. Swings that "
                           f"wide force smaller position sizes and wider stop distances, so "
                           f"the same idea carries more risk.")
    else:
        p, reason = 0.0, (f"This stock typically moves {atr_pct:.2f}% a day — a normal "
                          f"range, so no size reduction is needed.")
    factors.append(_factor("Daily swing size", round(atr_pct, 2), "≤ 5.0%", p, reason))

    total = sum(f["points"] for f in factors)
    return round(total, 2), factors
