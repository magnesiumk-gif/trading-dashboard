"""Rewrite reason bodies in plain English, keeping exact measured values."""
import io

p = "scripts/scoring.py"
s = io.open(p, encoding="utf-8").read()

def sub(old, new, label, count=1):
    global s
    assert old in s, f"NOT FOUND: {label}"
    c = s.count(old)
    assert c == count, f"COUNT {c} != {count}: {label}"
    s = s.replace(old, new, count)
    print(f"  ok: {label}")

# ---- momentum band ----
sub(
'''        p, reason = 1.0, (f"RSI {rsi:.1f} is in the 55–70 momentum band: buyers in control "
                          f"without the exhaustion that comes above 70.")''',
'''        p, reason = 1.0, (f"A momentum reading of {rsi:.1f} (0–100) sits in the healthy "
                          f"55–70 zone: buyers are in control without the exhaustion that "
                          f"sets in above 70.")''',
"momentum 55-70"
)

sub(
'''        p, reason = 0.25, (f"RSI {rsi:.1f} is strong but stretched. Momentum is real, "
                           f"though entries here carry reversal risk.")''',
'''        p, reason = 0.25, (f"A momentum reading of {rsi:.1f} is strong but stretched. "
                           f"The move is real, though buying here carries reversal risk.")''',
"momentum 70-80"
)

sub(
'''        p, reason = -0.75, (f"RSI {rsi:.1f} is above 80 — statistically overbought. "
                            f"Chasing here means buying someone else's exit.")''',
'''        p, reason = -0.75, (f"A momentum reading of {rsi:.1f} is above 80 — historically "
                            f"overbought. Buying here usually means buying someone else's exit.")''',
"momentum >80"
)

sub(
'''        p, reason = 0.0, (f"RSI {rsi:.1f} is neutral. Neither momentum nor oversold.")''',
'''        p, reason = 0.0, (f"A momentum reading of {rsi:.1f} is neutral — neither pushing "
                          f"higher nor washed out.")''',
"momentum neutral"
)

sub(
'''        p, reason = -0.5, (f"RSI {rsi:.1f} shows weak momentum. Buyers are absent, "
                           f"not merely quiet.")''',
'''        p, reason = -0.5, (f"A momentum reading of {rsi:.1f} is weak. Buyers are absent, "
                           f"not merely quiet.")''',
"momentum 30-40"
)

sub(
'''        p, reason = -1.0, (f"RSI {rsi:.1f} is deeply oversold. Falling knives keep falling; "
                           f"oversold is a condition, not a buy signal.")''',
'''        p, reason = -1.0, (f"A momentum reading of {rsi:.1f} is deeply oversold. Falling "
                           f"prices often keep falling; oversold is a condition, not a "
                           f"buy signal.")''',
"momentum <30"
)

# ---- MACD ----
sub(
'''        reason = (f"MACD histogram is +{macd_hist:.3f}, meaning the 12-period EMA is "
                  f"accelerating away from the 26-period EMA. Momentum is building.")''',
'''        reason = (f"The short-term trend is pulling away from the longer-term trend by "
                  f"+{macd_hist:.3f}. In plain terms, the move is speeding up.")''',
"macd positive"
)

sub(
'''        reason = (f"MACD histogram is {macd_hist:.3f}, meaning short-term momentum is "
                  f"decaying relative to the longer average.")''',
'''        reason = (f"The short-term trend is falling behind the longer-term trend "
                  f"({macd_hist:.3f}). The move is losing steam.")''',
"macd negative"
)

# ---- ATR ----
sub(
'''        p, reason = -0.5, (f"ATR is {atr_pct:.2f}% of price. Daily swings that wide force "
                           f"smaller position sizes and widen stop distance, so the same "
                           f"thesis carries more risk.")''',
'''        p, reason = -0.5, (f"This stock typically moves {atr_pct:.2f}% a day. Swings that "
                           f"wide force smaller position sizes and wider stop distances, so "
                           f"the same idea carries more risk.")''',
"atr high"
)

sub(
'''        p, reason = 0.0, (f"ATR {atr_pct:.2f}% of price — normal range, no sizing penalty.")''',
'''        p, reason = 0.0, (f"This stock typically moves {atr_pct:.2f}% a day — a normal "
                          f"range, so no size reduction is needed.")''',
"atr normal"
)

# ---- trend structure: drop "SMA" wording ----
sub(
'''        reason = (f"Price {price:.2f} sits above SMA20 {sma20:.2f}, which sits above "
                  f"SMA50 {sma50:.2f} and SMA200 {sma200:.2f}. All three averages are "
                  f"stacked in ascending order, so every timeframe is trending the same way.")''',
'''        reason = (f"The price ({price:.2f}) is above its 20-day average ({sma20:.2f}), which "
                  f"is above its 50-day ({sma50:.2f}) and 200-day ({sma200:.2f}) averages. All "
                  f"three are stacked in order, so short, medium and long term agree.")''',
"trend strong"
)

sub(
'''        reason = (f"Price {price:.2f} is above SMA50 {sma50:.2f} but the averages are not "
                  f"yet fully stacked. Trend is constructive, not confirmed.")''',
'''        reason = (f"The price ({price:.2f}) is above its 50-day average ({sma50:.2f}), but "
                  f"the averages are not yet in order. Constructive, not confirmed.")''',
"trend developing"
)

sub(
'''        reason = (f"Price {price:.2f} pulled below SMA20 {sma20:.2f} while holding above "
                  f"SMA200 {sma200:.2f}. Long-term structure intact, short-term cooling.")''',
'''        reason = (f"The price ({price:.2f}) has dipped below its 20-day average ({sma20:.2f}) "
                  f"while staying above its 200-day ({sma200:.2f}). Long-term structure intact, "
                  f"short-term cooling off.")''',
"trend pullback"
)

sub(
'''        reason = (f"SMA20 {sma20:.2f} and SMA50 {sma50:.2f} are within 2.5% of each other "
                  f"and RSI {rsi:.1f} is mid-range. No directional edge either way.")''',
'''        reason = (f"The 20-day average ({sma20:.2f}) and 50-day average ({sma50:.2f}) are "
                  f"within 2.5% of each other and momentum is mid-range at {rsi:.1f}. No clear "
                  f"directional edge either way.")''',
"trend range"
)

sub(
'''        reason = (f"ATR {atr_pct:.2f}% is compressed and the 14-session slope is flat. "
                  f"Energy is coiling; direction unresolved.")''',
'''        reason = (f"Daily movement is compressed at {atr_pct:.2f}% and the two-week trend "
                  f"line is flat. Energy is building, but direction is unresolved.")''',
"trend squeeze"
)

sub(
'''        reason = (f"Price {price:.2f} is below SMA20 {sma20:.2f} and SMA50 {sma50:.2f}. "
                  f"Sellers control the intermediate timeframe.")''',
'''        reason = (f"The price ({price:.2f}) is below both its 20-day ({sma20:.2f}) and 50-day "
                  f"({sma50:.2f}) averages. Sellers control the medium term.")''',
"trend down"
)

sub(
'''        reason = (f"Price {price:.2f} is below SMA20 {sma20:.2f}, SMA50 {sma50:.2f} and "
                  f"SMA200 {sma200:.2f} simultaneously. That is a full structural breakdown, "
                  f"not a dip.")''',
'''        reason = (f"The price ({price:.2f}) is below its 20-day ({sma20:.2f}), 50-day "
                  f"({sma50:.2f}) and 200-day ({sma200:.2f}) averages all at once. That is a "
                  f"full breakdown, not a dip.")''',
"trend breakdown"
)

# ---- relative strength wording ----
sub(
'''        p, reason = 1.0, (f"Up {rel_1m:.1f} percentage points versus SPY over 21 sessions. "
                          f"Capital is actively rotating into this name.")''',
'''        p, reason = 1.0, (f"Beating the S&P 500 by {rel_1m:.1f} percentage points over the "
                          f"past month. Money is actively rotating into this stock.")''',
"rs strong"
)

sub(
'''        p, reason = 0.5, (f"Beating SPY by {rel_1m:.1f} points over a month — mild "
                          f"outperformance.")''',
'''        p, reason = 0.5, (f"Beating the S&P 500 by {rel_1m:.1f} points over the past month — "
                          f"mild but real outperformance.")''',
"rs mild"
)

sub(
'''        p, reason = -1.0, (f"Lagging SPY by {abs(rel_1m):.1f} points over a month. "
                           f"Relative weakness of that size is a distribution tell.")''',
'''        p, reason = -1.0, (f"Lagging the S&P 500 by {abs(rel_1m):.1f} points over the past "
                           f"month. Weakness that large usually means holders are selling.")''',
"rs weak"
)

sub(
'''        p, reason = -0.5, (f"Trailing SPY by {abs(rel_1m):.1f} points over a month.")''',
'''        p, reason = -0.5, (f"Trailing the S&P 500 by {abs(rel_1m):.1f} points over the past "
                           f"month.")''',
"rs trailing"
)

sub(
'''        p, reason = 0.0, (f"Roughly in line with SPY ({rel_1m:+.1f} points). No relative edge.")''',
'''        p, reason = 0.0, (f"Roughly in line with the S&P 500 ({rel_1m:+.1f} points). No "
                          f"relative edge.")''',
"rs inline"
)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("scoring reasons rewritten")
