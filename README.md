# Stock Signals & Options Ideas

A static dashboard that scores the 100 largest US stocks from −5 (sell) to +5 (buy), explains every point it awards, and publishes plain-English options ideas with realistic fills. No API keys, no database, no server.

**Live:** https://magnesiumk-gif.github.io/trading-dashboard/

---

## What it does

**For each of the S&P 100** it computes trend, momentum, trend acceleration, relative strength versus the S&P 500, volume confirmation, and daily swing size — then explains each score in plain English with the exact number behind it.

**For options** it selects strikes from real live bids and asks, prices them at a realistic fill (not mid), and gates every idea through a market-regime filter, an earnings calendar, an ex-dividend check, a return-on-risk floor, and a per-sector concentration cap.

**Nothing here uses analyst ratings, price targets, or anyone's opinion.** Every number derives from the stock's own price, volume and volatility series.

---

## How to use the site

`guide.html` is the user-facing walkthrough: what the site is for, a suggested reading order, and a section per tab (Buy / Sell Ratings, Options Ideas, My Positions, Charts, Long-Term Growth, $10k Monthly Income, Track Record, Research Lab, News & Method) plus the data sources, refresh schedule and honest limitations. It is linked from the header of `index.html` (the **How to use** button next to refresh) and links back, so it works as a standalone page on GitHub Pages.

To update the guide when a tab changes, edit `guide.html` directly; it has no build step and no shared includes.

## Architecture

```
index.html                      dashboard (single file, no build step)
guide.html                      "How to use this site" walkthrough (standalone static page)
research.js                     Research Lab: 9 institutional-style modules
scripts/fetch_market_data.py    pipeline: OHLCV -> scores -> regime -> setups
scripts/scoring.py              scoring rules + per-factor audit trail
scripts/fetch_quotes.py         near-live price file for the cards
scripts/fetch_longterm.py       5/10/15-year growth screen + mutual funds
scripts/fetch_research.py       research snapshot: technical, earnings, dividends, sectors, patterns
scripts/research/price_analysis.py   indicators, seasonality, event reactions, support/resistance
scripts/research/events.py      FOMC + CPI calendar parser
scripts/evaluate_accuracy.py    options ledger: mark-to-market + track record
scripts/simulate_income.py      monthly $10k (no leverage) stock + cash-secured-put simulation -> data/income_sim.json
scripts/refresh_and_push.py     orchestrates all steps, validates, commits, pushes
.github/workflows/update_data.yml
data/*.json                     generated output
data/research/*.json            research snapshot (9 files)
watchlist.json                  extra tickers + every tunable threshold
```

### Data flow

1. **One batched download** (`yf.download`, `period="2y"`, `group_by="ticker"`, threaded) fetches every OHLCV series in a single request. Per-ticker `.history()` calls are gone. Names with fewer than 210 valid daily bars are dropped rather than scored on thin data.
2. **Sector and ex-dividend map** (`data/sectors.json`) is cached for 7 days. Only missing or stale tickers are refreshed, fetched 8-at-a-time in a thread pool — never re-queried on every 30-minute run.
3. **Market regime** is computed from SPY vs its 50-day average and the VIX level.
4. **Equity scores** come from the cached bars — zero extra network.
5. **Options chains** are fetched only for high-conviction candidates (|score| ≥ 1.75, capped at 28 names), because chains still require individual requests.
6. **The ledger** (`scripts/evaluate_accuracy.py`) logs every published setup once, marks open positions to market, and closes them when an exit rule fires.

---

## Long-term growth screen (5 / 10 / 15 years)

The **Long-Term Growth** tab answers a different question from the short-term ratings: not "what is moving now" but "is this a business worth owning for 5 to 15 years, and is the price offering a margin of safety".

**Universe.** The S&P 100 (the same names as the daily ratings) plus ~40 quality growth names outside the index (ASML, TSM, ISRG, VRTX, AMAT, LRCX, ANET, NOW, INTU, UBER, SHOP, MELI, MSCI, SPGI, CDNS, CRWD, AXON and similar). 142 stocks in total.

**Statement-level inputs.** `probe_stock()` reads `t.financials`, `t.balance_sheet` and `t.cashflow` (each defensively wrapped) on top of `info`. The annual cash-flow statement is preferred over Yahoo's `freeCashflow` info field, which is frequently stale or wrong (MSFT reports ~$3B there against ~$67B in its statements).

**Core compounding and accounting metrics:**

- **ROIC (`roic_pct`)** = NOPAT / invested capital, NOPAT = EBIT x (1 - effective tax). Effective tax = Tax Provision / Pretax Income, clamped to 10-35%, default 21%. Invested capital uses the `Invested Capital` row when present, else Total Debt + Stockholders Equity - Cash. ROIC is **null for Financial Services and Real Estate** where the denominator is not an operating asset base; those names fall back to ROE and margins.
- **FCF yield (`fcf_yield_pct`)** = FCF / market cap x 100; **FCF margin** = FCF / revenue; **cash conversion** = FCF / net income (only when net income is positive). FCF-based metrics are reported as null for financials, where free cash flow tracks the loan book rather than earnings power.
- **Share count CAGR (`share_cagr_pct`)** from Diluted Average Shares (or Ordinary Shares Number) across the annual periods. Negative = buybacks, positive > +2%/yr = dilution, penalized in Durability and flagged as a risk.
- **Net Debt / FCF** = (Total Debt - Cash) / FCF. Net cash (<= 0) is a full pass; 6x is the fail line. Non-financials only.
- **Interest coverage** = EBIT / |Interest Expense|, 2x-10x band. Non-financials only.
- **Piotroski F-score (`piotroski_score` / `piotroski_max`)** - the 9 standard YoY checks: NI > 0, operating cash flow > 0, ROA improving, OCF > NI, long-term leverage falling, current ratio rising, no >1% dilution, gross margin rising, asset turnover rising. `piotroski_max` records how many checks had data, so missing Yahoo rows are never silently graded as failures.

**Owner-earnings DCF (margin of safety).** Runs only when FCF > 0, shares > 0, and the sector is not Financial Services (banks get `dcf: null`). Base FCF is the median of available positive annual FCFs. Stage 1 (years 1-5) grows at `clamp(min(revenue CAGR, 15%), 2%, 15%)`; stage 2 fades linearly to a 3% terminal rate; a 10% discount rate (hurdle) is applied throughout; terminal value = FCF_10 x 1.03 / (0.10 - 0.03); equity value = EV - Total Debt + Cash, divided by diluted shares. Exported as `dcf: { intrinsic_value, margin_of_safety_pct, base_fcf_b, growth_used_pct, discount_rate_pct: 10.0, note: "Illustrative 10% hurdle-rate DCF - not a price target" }`. This is an illustrative screen, not a valuation opinion.

**Sub-scores (0-100 each; missing inputs are excluded and coverage is recorded):**

- **Growth** - revenue growth YoY, earnings growth YoY, 3-4 year revenue and net-income CAGR.
- **Quality** - ROIC (preferred over ROE for non-financials), operating margin, gross margin, FCF margin, cash conversion. Banks add net margin.
- **Durability** - Net Debt/FCF, interest coverage, profitable-year share, revenue stability, operating-margin trend, share-count CAGR, and the Piotroski ratio. A 0-5 point scale term is added *after* averaging, never inside it - otherwise a mega-cap's durability would be diluted by the same term it was supposed to be rewarded by.
- **Valuation** - forward PE, PEG, price/sales, forward PE per point of revenue growth, FCF yield, and price-to-book for financials. **Cheaper scores higher** (bounds are reversed on purpose), so a high-FCF-yield stock outranks a low-FCF-yield stock at the same growth rate.

**Horizon fits.** `y5`, `y10`, `y15` blend those four sub-scores: 5-year leans on growth and valuation (40/25/10/25), 10-year on quality (25/35/25/15), 15-year on durability (15/35/40/10). They are durability screens, not price targets or forecasts.

**Buy verdict (decoupled from 52-week-low-only):**

| Condition | Verdict |
|---|---|
| Fundamentals 65+ and (DCF margin of safety >= 15% OR valuation >= 65 OR price within 8% of the 52-week low) | **BUY - UNDERVALUED QUALITY** (`buy_value`) |
| Fundamentals 65+ but valuation stretched and not near the low | **QUALITY - FAIR / WAIT** (`quality`) |
| Price within 10% of the low and fundamentals under 48 | **LOW BUT WEAK - VALUE TRAP** (`value_trap`) |
| Fundamentals 50-65 | **WATCH - MIXED** (`watch`) |
| Fundamentals under 50 | **AVOID** (`avoid`) |

The verdict text states which support applies: DCF discount, valuation multiples, or the 52-week low. A stock at its 52-week low is not a buy on its own.

**Covered-call compatibility.** Each stock carries `hv30_pct`, `lot_cost` (price x 100) and `cc_ready` (fundamental score >= 60 AND HV30 >= 25% AND one lot <= $50,000), so high-IV long-term compounders suitable for weekly/monthly covered calls filter in one click.

**Mutual funds.** Two sections, both with real annualised returns from month-end NAVs (dividends and splits reinvested), expense ratio, **10-year annualised volatility (`vol_10y_pct`)**, **max 10-year drawdown** and **Calmar ratio** (10y CAGR / |max drawdown|):

- **Index funds** - S&P 500, total US market, large-cap growth, mid-cap, small-cap, developed and total international, emerging markets, dividend growth, and US bond. Grouped by role. Bond funds are judged on expense ratio, yield and drawdown stability, **not** against the 2%-14% equity return band.
- **Sector funds** - technology, semiconductors, health care, financials, energy, utilities, staples, discretionary, industrials, materials, real estate. Grouped by sector and ranked by 10-year annualised return; the leader in each sector is marked `#1 IN SECTOR`. Sector funds are labelled as concentrated, not as a core holding.

**Caching.** Fundamentals change slowly, so `fetch_longterm.py` rebuilds `data/long_term.json` at most once every 20 hours and exits immediately when the file is fresh (`--force` overrides). The file is written with `allow_nan=False` and a sanitize pass, so a NaN can never produce invalid JSON for the browser.

**Drawers.** Growth cards open a drawer with the full breakdown - sub-scores, 52-week range and bar, ROIC, FCF yield, Piotroski, share dilution, DCF assumptions, Net Debt/FCF, interest coverage, revenue and net-income and FCF history, strengths and risks. S&P 100 names show the same growth block inside their existing drawer, below the short-term factors.

**Top Conviction Long-Term Buys.** The top of the Long-Term Growth tab ranks the BUY - UNDERVALUED QUALITY bucket with a composite conviction score (0-100):

`conviction = 35% fundamental_score + 20% 10Y fit + 15% valuation + 15% durability + 15% entry`

Entry is 60% DCF margin of safety (`clamp(50 + 2 x MoS% own index)`) and 40% distance above the 52-week low (`clamp(100 - 2 x pct_above_low)`), so closer to the low and cheaper vs intrinsic value score higher. A DCF margin outside the plausible band (-95% .. +200%) or a currency-mismatched record is treated as no DCF and the entry score falls back to the 52-week-low component. Levels: HIGH >= 82, MEDIUM >= 72, LOW below. Each top name shows rank, conviction bar, key metrics (fundamental score, 10Y fit, DCF MoS, ROIC/ROE, valuation), a 2-3 sentence data-derived "Business engine / Durability / Entry" summary, strengths/risks pills and a Why? link into the full drawer. The list and card grid carry a conviction pill for every buy, a `Conviction Score` sort option and a `Long-Term Buy (Conviction)` filter (buy-rated names at MEDIUM or HIGH).

**Verdict summary.** The counts strip above the stock grid shows stocks screened, BUY count, covered-call ready count, average 10Y fit and a stacked verdict breakdown (buy / quality wait / watch / value trap / avoid plus DCF-coverage and near-low counts).

**Currency and ADR handling.** Yahoo reports the quote in `currency` and the statements in `financialCurrency`. When they differ (TSM: USD quote, TWD statements; ASML: USD quote, EUR statements) the pipeline converts statement amounts into the quote currency at the current FX rate before any ratio is computed; without an FX rate it sets `currency_mismatch` and suppresses DCF / FCF ratios instead of publishing a mixed-currency number. Where the statement share count reflects ordinary shares but the listing trades ADRs/ADS (TSM: 1 ADS = 5 ordinary shares), the market-implied share count (`marketCap / price`) is used for per-share maths and the record is flagged `shares_adjusted_for_listing`. `fetch_research.py` applies the same normalisation to its fundamentals, DCF inputs and share count.

---

## Research Lab (nine modules)

The **Research Lab** tab hosts nine institutional-style analysis modules over the
same 142-name universe. Inputs (holdings, assumptions, watchlists, targets) are
stored only in `localStorage` under `wsd_research_v1` with JSON import/export.

**Module map** (`research.js`, one IIFE; each module is a dedicated view):

| Module | What it answers | Data files |
|---|---|---|
| **Screener** | Top 10 matches for risk tolerance, amount, horizon and sectors - P/E vs sector, 5y revenue CAGR, D/E, dividend yield + safety, moat rating, bear/bull targets, risk score 1-10, entry zone and stop. A **Long-Term Buy only** toggle restricts the universe to BUY - UNDERVALUED QUALITY names and ranks them by conviction (60%) + horizon fit, fundamentals and risk (40%) | fundamentals + long_term |
| **DCF Valuation** | 5-year revenue/margin/FCF projection, WACC breakdown, terminal value (perpetuity or exit multiple), WACC-vs-growth sensitivity grid, fair value vs price, verdict badge, model-breaking assumptions | dcf + fundamentals |
| **Portfolio Risk** | Correlation matrix heat map, sector/country concentration, rate sensitivity (TLT beta), 2008/2020 stress, liquidity per holding, concentration alerts, rebalancing deltas, top 3 hedges | returns, fundamentals, technical |
| **Pre-Earnings** | Buy-before/sell-before/wait banner, last 4 quarters actual vs consensus, consensus + revisions, analyst targets, options-implied move, post-earnings reactions, bull/bear cases | earnings |
| **Portfolio Builder** | Stocks/bonds/alternatives split with ETF tickers and core/satellite labels, expected return range, max bad-year drawdown, DCA schedule, tax notes, benchmark comparison, printable IPS | market, returns |
| **Technical Card** | Daily/weekly/monthly trend, MAs (50/100/200 + cross), RSI/MACD/Bollinger readings, volume trend, support/resistance, patterns, Fibonacci levels, trade plan with R:R, confidence label | technical |
| **Dividend Planner** | 15-20 picks ranked safest to most aggressive, yield, safety score 1-10, growth streak, payout flags, sector split, 5y growth, monthly income projection, 10y DRIP chart, after-tax yield | dividends |
| **Sector Landscape** | Top competitors table (cap, revenue, margins, ROIC, valuations, R&D), moat pillars, 3y share trend, threats, SWOT for top 2, best pick, 12-month catalysts | sectors, fundamentals |
| **Pattern Finder** | Monthly seasonality, day-of-week, FOMC/CPI day reactions, insider buying/selling, short interest + squeeze score, unusual options activity, post-earnings drift, sector correlations, edge summary - all sliced by 1/3/5/10y lookback | patterns, returns |

### Data generation (`scripts/fetch_research.py`)

- **Universe** - the same 142 names as the Long-Term Growth tab (`data/long_term.json`).
- **Snapshot** - ten deterministic JSON files in `data/research/`:
  `fundamentals.json`, `technical.json`, `dcf.json`, `earnings.json`,
  `dividends.json`, `sectors.json`, `patterns.json`, `market.json`,
  `returns.json`, `_stamp.json`.
- **Price history** - one chunked, retried `yf.download` (20y daily) for the
  universe plus 9 benchmarks and 11 sector ETFs; a separate dividend history;
  a 15y ETF history for the Portfolio Builder.
- **Per-ticker probe** (5 workers) - info, statements (falls back from
  `financials` to `income_stmt` when Yahoo's crumb endpoint returns empty),
  statements, earnings dates/history/estimates, insider transactions,
  institutional holders, short interest, one options chain (~21 DTE) and the
  earnings-expiry straddle for the implied move.
- **Macro calendar** - FOMC decision dates parsed from the Fed's calendar page,
  CPI release dates from the BLS monthly schedules (defensive parsing; empty on
  failure, never invented).
- **Technical** - `scripts/research/price_analysis.py`: SMA/RSI/MACD/Bollinger/
  ATR, swing-point support/resistance clustering, patterns, Fibonacci, trade plan,
  plus monthly weekday and event-reaction series for the lookback input.
- **Caching** - rebuilds at most once every 20 hours (`--force` overrides).
  A completeness guard stages writes in `data/research/_stage/` and refuses to
  promote a degraded snapshot (e.g. a Yahoo rate-limited run), printing the
  failing counts instead. `--limit N` writes to staging only.
- **Workflow** - added to `.github/workflows/update_data.yml` (non-fatal,
  `continue-on-error: true`) and to `scripts/refresh_and_push.py`.

### Computed vs manual

Every module footer states which fields are computed from free market data and
which are user assumptions. In short: all metrics come from Yahoo Finance data
(price, statements, options, insider, short interest, macro dates); the manual
inputs are the sliders, holdings/weights, risk tolerance, age/income/savings,
account type and tax bracket. **Nothing here is investment advice.**

---

## Market regime filter

| Condition | Regime | Effect on options |
|---|---|---|
| SPY > SMA50 **and** VIX < 20 | `RISK_ON` | Standard rules |
| SPY > SMA50 **and** 20 ≤ VIX ≤ 28 | `CAUTION` | Bull put credit spreads need score ≥ 2.25 (standard is 1.75) |
| SPY < SMA50 **or** VIX > 28 | `RISK_OFF` | Bull put credit spreads and long calls suppressed unless score ≥ 3.5 |

The regime and its exact inputs are written to `data/market_overview.json` and shown as a coloured pill in the header. Hovering it shows SPY, its 50-day average, the VIX level, and the active gate.

Because this is a top-down filter, a bad tape legitimately produces *fewer* ideas. That is the point — the counts of everything suppressed are recorded in `options_setups.json` (`suppressed_by_regime`) rather than silently dropped.

---

## Earnings and ex-dividend guards

For every candidate, the next earnings date is taken from Yahoo's calendar and cross-checked against Nasdaq's public earnings calendar. The result is labelled with its provenance:

- `yahoo+nasdaq` — both sources agree
- `yahoo` — Nasdaq unreachable or did not list the name
- `nasdaq` — Yahoo had nothing, Nasdaq did
- `unverified` — neither source produced a date

If Nasdaq's endpoint is slow or blocking, a circuit breaker disables it after two failures for the rest of the run. A network problem degrades the *cross-check*, never the pipeline.

**Earnings inside DTE.** If the next earnings date falls between today and expiration:

- `block_earnings_inside_dte: true` (default) — the setup is skipped and counted in `suppressed_by_earnings`
- `false` — the setup is published with `earnings_warning: true` and a red **EARNINGS INSIDE DTE** badge on the card

**Ex-dividend risk.** Any strategy holding a short call (`Bear Call Credit Spread`, `Iron Condor`, `Covered Call`) where the ex-dividend date falls before expiry gets `ex_div_warning` and an amber **EX-DIV RISK** badge — early assignment risk is real on short calls before ex-div.

---

## Realistic fills: the 30% slippage haircut

Mid-price is a fantasy. Every leg is priced at a fill shifted 30% of the way from mid toward the natural side:

```
selling a leg:  fill = mid − 0.30 × (mid − bid)
buying  a leg:  fill = mid + 0.30 × (ask − mid)
```

`net_credit`, `net_debit`, `max_profit`, `max_loss` and `breakeven` are all computed from those haircut fills. The optimistic mid value is kept alongside as `mid_price` so the difference is visible — on the card you will see something like `Fill used $11.06 vs mid $10.73`.


**Return-on-risk floor.** Every credit strategy reports `ror = max_profit / max_loss`. Anything below `min_credit_ror` (default 0.25), or with a non-positive credit or max loss, is rejected and counted in `suppressed_by_ror`. Covered Calls are exempt: their max loss is the whole share position, so a spread-shaped RoR floor would reject every one. Their economics (annualised premium yield, upside buffer, return if called) are reported separately in `covered_call`.

**Mid price is positive for Covered Calls.** A Covered Call is a credit strategy, so its `mid_price` uses the credit sign convention like the other credit spreads. Previously it fell through the debit branch and reported a negative mid for a positive credit.

**Probability of profit (`pop_pct`).** Black-Scholes risk-neutral probability of finishing beyond the haircut breakeven, computed from Yahoo's implied-volatility model (for Covered Calls, the probability the short call expires OTM). Labelled **Est. PoP (BS)** in the UI: an estimate, not a measured win rate.

**Time-scaled liquidity gate.** The per-leg volume floor tracks how much of the session has elapsed: 25% of the floor before 10:30 ET, 50% before 12:00 ET, the full floor after. Outside market hours the prior session's complete volume is held to the full floor. A fixed floor would reject every strike at 09:45 and wave through dead strikes at 15:00.

**Covered-call quality bridge.** When `data/long_term.json` exists, `fetch_market_data.py` loads it into a `{ticker: record}` map and attaches a compact `fundamentals` summary (fundamental score, verdict key, ROIC, FCF yield, Piotroski, margin of safety) to every signal in `daily_signals.json`. Two consequences:

- **WATCH / NEUTRAL quality names can emit Covered Calls.** The directional candidate list only takes `|score| >= 1.75`, which excludes names like AMZN or PLTR. A dedicated pass adds tickers with score > -0.75, HV30 >= 22% and fundamental score >= 60 (capped by `max_cc_only_candidates`, default 10) and evaluates only the Covered Call strategy for them.
- **Long-dated positions are gated on quality.** For `horizon == "long"` (LEAPS) and Covered Calls, a name needs fundamental score >= 55 when a score is available; otherwise the setup is suppressed and counted in `suppressed_by_quality`. `fundamental_score` and `long_term_verdict` are attached to the setup JSON. If `long_term.json` is absent the gate is simply inactive.

**Sector concentration cap.** Passing setups are ranked by absolute conviction score (ties broken by tighter bid-ask spread), and at most `max_setups_per_sector` (default 2) survive per sector. The number dropped is recorded as `dropped_by_sector_cap`.

---

## Options outcome ledger

`data/options_ledger.json` is append-only. Entries are never deleted or rebuilt — only their exit fields are filled in.

**Logging.** Once per trading day, every published setup is recorded with its exact OCC contract symbols (`TGT270115P00165000`), entry fill, max profit/loss, the regime at entry, and `underlying_at_entry` (the share price when the position was opened - needed to mark Covered Calls as a position rather than an option alone). Deduplicated by `signal_date + ticker + strategy + expiration`, so back-to-back runs cannot double-log.

**Marking.** On every run, each open entry is priced against the live chain using the same 30% haircut, producing `last_mark_pnl_dollars`. Marks use the haircut rather than mid so unrealised P&L is not flattered — the practical consequence is that a position typically shows a small loss immediately after entry, which is honest about the spread you actually cross.

**Covered Calls are marked as shares + short call, not as naked options.** Marking the option leg alone would call a rally a loss: the short call goes against you while the shares you own rise by the same or more. The combined mark is `((spot - entry_spot) + (entry_fill - close_cost)) x 100`, with spot from `quotes.json` falling back to `daily_signals.json`. At expiry the settlement is `((min(spot, strike) - entry_spot) + entry_fill) x 100` and `assigned` is set when spot >= strike - a capped-gain outcome. `option_only_pnl_dollars` is recorded alongside so premium income and total-position performance stay separately visible.

**Exit rules**, in priority order:

| Rule | Trigger |
|---|---|
| `EXPIRED` | Past expiry - settled at intrinsic value against the underlying's close (Covered Call: at `min(spot, strike)` plus credit) |
| `TARGET_HIT` | P&L >= 50% of max profit (spreads) or >= +50% of debit (long options). Covered Calls judge the premium leg, so share appreciation does not auto-trigger it |
| `STOP_HIT` | Credit: close-out debit >= 1.75x credit. Debit: current value <= 60% of debit (-40%). **Never fires for Covered Calls** - an ITM short call on shares you own is assignment, not a blowout |
| `PRE_EARNINGS_EXIT` | Short/medium position with a report inside `pre_earnings_exit_trading_days` (default 2) |
| `TIME_EXIT` | DTE <= 3; for `horizon == "long"` (LEAPS) the roll window opens at DTE <= 60 |

If Yahoo has no chain for a name on a given run, the entry is left `OPEN` and unmarked rather than guessed at.

**Multi-horizon DTE bands.** Short 7-14d, medium 31-45d, long 180-365d; each horizon has its own delta targets for Covered Calls (0.15-0.25 short, 0.20-0.30 medium) and LEAPS (0.75-0.85), plus its own spread cap (8% short/medium, 10% long). All of them, together with the earnings blackout/window days, load from `watchlist.json` when present.

**Aggregates** land in `data/accuracy.json` under `options_performance`: open count, closed count, win rate, total P&L, average P&L as a percentage of risk, and breakdowns by strategy and exit reason. These render as a summary strip on the Options tab and a table on the News & Method tab.

**These are simulated positions.** No orders are ever placed. That is stated in the UI and in the JSON (`"simulated": true`), and the track record shows an honest *"Tracking X open setups — awaiting first exit trigger"* state until trades actually close.

---

## Per-stock equity accuracy

Two independent measurements, deliberately never blended. Code lives in
`scripts/equity_accuracy.py`; output lands in `data/accuracy.json` under `equity`.

### Live tracking (`data/prediction_ledger.json`)

Once per trading day, every **directional** rating — `STRONG BUY`, `ACCUMULATE`,
`TRIM / SELL`, `AVOID` — is logged with its entry price and SPY's price on the same
date. `WATCH` and `NEUTRAL` are excluded: they make no directional claim, so scoring
them would be measuring nothing.

Deduplicated by `ticker + signal_date`, so running the pipeline twice in one day
logs nothing twice.

Each entry resolves against actual closes 5 and 21 **trading** days later. Two
distinct questions are recorded, because they are not the same thing:

| Field | Question |
|---|---|
| `hit_5d` | Did the call's *direction* prove right? (headline accuracy) |
| `relative_hit_5d` | Did it beat SPY if bullish, lag SPY if bearish? |
| `beat_spy_5d` | Literal: did the ticker out-return SPY, regardless of call direction |

A bearish call can be directionally right while the stock still beats SPY (a down
week in a worse market). Keeping both prevents that from being hidden.

### Historical walk-forward replay

Every 5th bar from index 200 to `len(df) - 22`, per ticker. Indicators at bar `t`
are computed from bars `0..t` only — **zero lookahead** — and the outcome is read
at `t+5` and `t+21`. This is what the model would have said with only the data
available at that moment.

The trailing series (RSI, ATR, MACD, moving averages) are precomputed once and
indexed at `t`. Every value at `t` depends only on bars `<= t`, so this is
mathematically identical to recomputing on the truncated window, but runs in
~0.4s for 100 tickers instead of minutes.

### Display rule

`live` once it has **≥ 10** resolved 5-day samples; otherwise `historical` if it has
**≥ 5**; otherwise `UNVERIFIED` (rendered as `Acc —`, never as a fake 0%). Live can
also be a lower bound (≥5) — anything below that is noise, not evidence.

### Where it appears

- **Accuracy pill on every signal card** — `Acc 41% (42)`, or `Acc —` when unverified
- **Model Track Record on [TICKER]** in the detail drawer — live and historical
  shown as separate blocks, never combined
- **System Accuracy by Rating** table in *News & Method* — live 1W vs historical
  1W and 1M, per rating bucket

`accuracy.json` is co-owned: `evaluate_accuracy.py` writes `options_performance`,
`fetch_market_data.py` writes `equity`. Both load-merge, so neither stomps the other.

## Monthly $10k income simulation

The **$10k Income** tab replays a rules-based strategy that puts **one $10,000 bankroll** to work each calendar month — **no leverage, no margin, no borrowing**. Profit is withdrawn at month-end; nothing compounds. `scripts/simulate_income.py` writes `data/income_sim.json`; the tab renders it.

**Stocks and/or options.** Three strategies share the same $10k and the same cost/liquidity assumptions:

| Strategy | What it does | Per month |
|---|---|---|
| `both` (default) | one dip-buy stock + one cash-secured put | $5,000 stock, one put securing up to $5,000 |
| `stocks` | up to two dip-buys in an uptrend | 2 × $5,000 |
| `options` | up to two cash-secured puts | strike × 100 ≤ $10,000 |

**Stock leg — "Buy the Dip".** Price above its 200-day average (long-term uptrend intact), 20-day change of −5% or worse, RSI(14) below 45. Target **+3%**, stop **−5%**, month-end exit if neither is hit. Ranked by the depth of the pullback. Two names, one per sector.

**Option leg — "Cash-Secured Puts".** Price above its 50-day, which is above its 200-day. Sell a 32-day put with a strike ~5% below the price, only where the modelled probability of profit is **≥ 70%**. Buy it back at **50% of the credit**; otherwise hold to expiry and mark the assigned shares at the month-end close. One contract ties up strike × 100 of the $10k — the cash really is there. Highest probability first, one per sector.

**Earnings blackout.** A candidate is skipped when the company reports inside the holding window — the main way a "safe" short put or a dip-buy turns into a large gap loss. Earnings dates are cached weekly in `data/earnings_calendar.json`.

**Volume is a gate, not a footnote.** Price ≥ $20, 20-day average volume ≥ 1,000,000 shares and ≥ $40M/day, ATR% ≤ 5.0. Stock entries require entry-day volume ≥ 50% of the 20-day average and are capped at 2% of average daily volume; the volume checks are printed under every trade.

**Costs.** Stocks: 0.10% slippage each side. Options: the modelled mid is haircut 15% on the sale and **priced 15% over** the mid on the buyback — both sides penalised, never a mid fill. Each trade stores `gross_pl`, `costs`, `net_pl` with `net = gross - costs` asserted in the script.

**Option prices are modelled, not quoted.** Free data has no historical option chains, so put premiums are Black-Scholes values on `HV30 × 1.22` — the median live implied/realised volatility ratio across this universe's 30–40 day put chains when the feature was built — with the fill haircuts above. The tab labels this wherever options appear. Live chains exist only for today, so they cannot be used for a 2025/2026 replay.

**Walk-forward, no lookahead.** Indicators use closes strictly before the month starts; entries fill at the first session's open of the month; exits are checked bar by bar against that session's high/low/close. If a stock's low touches the stop and its high touches the target in the same session, the stop fills first (conservative). The current month is marked-to-market and labelled in progress.

**What history says (as of 2026-12-28, no leverage):** `both` earned **+$660** in 2026 with an 81% win rate but **−$165** in 2025; `stocks` +$1,065 in 2026 / −$934 in 2025; `options` −$52 in 2026 / −$29 in 2025. SPY bought with each $10k made +$945 (2026) and +$2,017 (2025). High win rate is not the same as profit: many small credits, occasional full-loss assignments. The tab shows the SPY comparison and these caveats on the tiles.

**Freshness.** The output depends only on completed sessions, so the script exits immediately when `data/income_sim.json` is already built for the last completed US session (set `INCOME_SIM_FORCE=1` to rebuild).This is wired into `update_data.yml` after the options ledger.

---

## Configuration

`watchlist.json` — extra tickers plus every tunable:

```json
{
  "watchlist": { "tickers": ["PLTR", "SOFI"] },
  "config": {
    "min_dte": 7,
    "max_dte": 45,
    "min_open_interest": 250,
    "min_volume": 50,
    "max_bid_ask_spread_pct": 10,
    "slippage_pct_from_mid": 0.30,
    "min_credit_ror": 0.25,
    "max_setups_per_sector": 2,
    "block_earnings_inside_dte": true
  }
}
```

Extra tickers merge into the built-in S&P 100 universe (deduplicated).

Position tracking is **browser-only** (`localStorage`) so your book never enters a public repo.

---

## Schedule

One lane only: **GitHub Actions**. Nothing runs on any local machine.

`.github/workflows/update_data.yml` runs `*/30 13-21 * * 1-5` (UTC) — every 30 minutes across a window that covers 09:30–16:00 Eastern under both daylight-saving offsets. Off-hours runs produce no data change and exit without committing.

- `fetch-depth: 1` shallow clone (data files are rewritten wholesale; deep history buys nothing)
- `concurrency` group so two runs never race each other's commit
- Rebase-retry loop that deepens the shallow clone on demand before rebasing
- Ledger step is `continue-on-error` — a ledger hiccup must never stop the dashboard updating

**Honest limitation:** GitHub cron is best-effort and routinely fires 5–15 minutes late, so treat data as 30–45 minutes old in practice. The dashboard shows the actual quote age rather than assuming the schedule held.

---

## Deterministic JSON

Every file in `data/` is written with `sort_keys=True` and `indent=2` so diffs stay minimal and concurrent runs do not produce spurious conflicts. `scripts/refresh_and_push.py` additionally strips volatile timestamp keys when comparing against `HEAD`, so a run that changes nothing but `last_updated` does not create a commit.

`data/sectors.json`, `data/options_ledger.json` and `data/accuracy.json` are load-merge-save and are validated for structural integrity (must be objects; ledger must have `entries`, sectors must have `sectors`) before any commit.

---

## Manual refresh

```bash
python scripts/refresh_and_push.py
```

Runs market data, long-term growth, live quotes and the options ledger, validates, commits, pushes. Exit `0` = pushed, `2` = nothing meaningfully changed, `1` = failure. Entirely optional — nothing invokes it automatically.

Full pipeline timing is roughly **3 minutes** for 100 names: batched download a few seconds, scoring under a second, sector cache only when stale, and the balance spent on options chains and ledger marks.

---

## Repository growth

Every run commits fresh `data/` snapshots, so `.git` grows over months. Two options if it becomes unwieldy:

**Squash old history.** Collapse periodic data-refresh commits into a single baseline:

```bash
git checkout --orphan clean-main
git add -A && git commit -m "Squashed baseline"
git branch -M clean-main main && git push -f origin main
```

Force-pushing rewrites history; if anyone else has cloned the repo, coordinate first.

**Move `data/` to a dedicated branch.** Serve the site from `main` (the GitHub Pages source is unchanged) but publish JSON to a `data` branch, then point the workflow's commit step at that branch. This keeps the Pages branch small.

Neither is required today. The live site is served from `main` and that should not be changed casually.

---

## Reality check

- **Near-live, not streaming.** ~1 minute delayed via Yahoo's free chart endpoint. Anything faster needs a paid feed.
- **No CORS.** Yahoo sends no `Access-Control-Allow-Origin` on any finance endpoint (verified across query1/query2 × chart/quote), so the browser cannot call it directly. Hence the quote file.
- **IV is Yahoo's model**, not a broker quote. The IV/HV ratio is meaningful as a relative regime signal; the absolute number is not tradeable.
- **No IV rank.** There is no historical IV series, so IV rank is genuinely absent rather than faked. IV vs HV30 is the honest substitute.
- **Max profit/loss assumes full fills at the haircut price.** Real execution can be worse.
- **Earnings dates are cross-checked but not authoritative.** Yahoo's calendar is frequently wrong for smaller names; Nasdaq's endpoint is slow and sometimes blocks.
- **The scoring model is a deterministic ruleset, not a backtested edge.** The ledger exists precisely so you can find out whether it works instead of taking it on faith.

Nothing here is financial advice.

## License

MIT.
