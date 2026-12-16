# Stock Signals & Options Ideas

A static dashboard that scores the 100 largest US stocks from −5 (sell) to +5 (buy), explains every point it awards, and publishes plain-English options ideas with realistic fills. No API keys, no database, no server.

**Live:** https://magnesiumk-gif.github.io/trading-dashboard/

---

## What it does

**For each of the S&P 100** it computes trend, momentum, trend acceleration, relative strength versus the S&P 500, volume confirmation, and daily swing size — then explains each score in plain English with the exact number behind it.

**For options** it selects strikes from real live bids and asks, prices them at a realistic fill (not mid), and gates every idea through a market-regime filter, an earnings calendar, an ex-dividend check, a return-on-risk floor, and a per-sector concentration cap.

**Nothing here uses analyst ratings, price targets, or anyone's opinion.** Every number derives from the stock's own price, volume and volatility series.

---

## Architecture

```
index.html                      dashboard (single file, no build step)
scripts/fetch_market_data.py    pipeline: OHLCV -> scores -> regime -> setups
scripts/scoring.py              scoring rules + per-factor audit trail
scripts/fetch_quotes.py         near-live price file for the cards
scripts/fetch_longterm.py       5/10/15-year growth screen + mutual funds
scripts/evaluate_accuracy.py    options ledger: mark-to-market + track record
scripts/refresh_and_push.py     orchestrates all three, validates, commits, pushes
.github/workflows/update_data.yml
data/*.json                     generated output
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

The **Long-Term Growth** tab answers a different question from the short-term ratings: not "what is moving now" but "is this a business worth owning for 5 to 15 years, and is today's price near its 52-week low".

**Universe.** The S&P 100 (the same names as the daily ratings) plus ~40 quality growth names outside the index (ASML, TSM, ISRG, VRTX, AMAT, LRCX, ANET, NOW, INTU, UBER, SHOP, MELI, MSCI, SPGI, CDNS, CRWD, AXON and similar). 142 stocks in total.

**Sub-scores (0-100 each; missing inputs are excluded and coverage is recorded):**

- **Growth** - revenue growth YoY, earnings growth YoY, and the 3-4 year revenue and net-income CAGR from the annual statements.
- **Quality** - return on equity, operating margin, gross margin, net margin.
- **Durability** - debt/equity, number of profitable years in the reported history, worst year of revenue growth, volatility of revenue growth, operating-margin trend, and company scale. This is the 15-year lens: does the business survive a bad decade.
- **Valuation** - forward PE, PEG, price/sales, and forward PE per point of revenue growth. Kept separate so a great business at a silly price is visible rather than hidden.

**Horizon fits.** `y5`, `y10`, `y15` blend those four sub-scores with different weights: 5-year leans on growth and valuation (40/25/10/25), 10-year on quality (25/35/25/15), 15-year on durability (15/35/40/10). They are durability screens, not price targets or forecasts.

**52-week low and the buy verdict.** Every row shows the 52-week low/high and how far the price sits above the low. The verdict combines that with the fundamental score:

| Condition | Verdict |
|---|---|
| Fundamentals 65+ and price within 8% of the 52w low | **BUY - QUALITY (NEAR) 52W LOW** |
| Fundamentals 65+ but price well off the low | **QUALITY - NOT AT LOW** (hold; wait for a pullback) |
| Price within 8% of the low but fundamentals under 45 | **LOW BUT WEAK - AVOID** (value trap) |
| Fundamentals 50-65 | **WATCH - MIXED** |
| Otherwise | **AVOID** |

The distinction matters: a stock at its 52-week low is not a buy on its own. The low is the entry point; the fundamentals decide whether the entry is worth taking.

**Mutual funds.** Two sections, both with real annualised returns from month-end NAVs (dividends and splits reinvested) and the fund's actual expense ratio:

- **Index funds** - S&P 500, total US market, large-cap growth, mid-cap, small-cap, developed and total international, emerging markets, dividend growth, and US bond. Grouped by role; each row also shows its distance from the 52-week low.
- **Sector funds** - technology, semiconductors, health care, financials, energy, utilities, staples, discretionary, industrials, materials, real estate. Grouped by sector and ranked by 10-year annualised return; the leader in each sector is marked `#1 IN SECTOR`. Sector funds are judged on cost and record but labelled as concentrated, not as a core holding.

**Caching.** Fundamentals change slowly, so `fetch_longterm.py` rebuilds `data/long_term.json` at most once every 20 hours and exits immediately when the file is fresh (`--force` overrides). The file is written with `allow_nan=False` and a sanitize pass, so a NaN can never produce invalid JSON for the browser.

**Drawers.** Growth cards open a drawer with the full breakdown - sub-scores, 52-week range, revenue and net-income history, strengths and risks. S&P 100 names show the same growth block inside their existing drawer, below the short-term factors.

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

**Ex-dividend risk.** Any strategy holding a short call (`Bear Call Credit Spread`, `Iron Condor`) where the ex-dividend date falls before expiry gets `ex_div_warning` and an amber **EX-DIV RISK** badge — early assignment risk is real on short calls before ex-div.

---

## Realistic fills: the 30% slippage haircut

Mid-price is a fantasy. Every leg is priced at a fill shifted 30% of the way from mid toward the natural side:

```
selling a leg:  fill = mid − 0.30 × (mid − bid)
buying  a leg:  fill = mid + 0.30 × (ask − mid)
```

`net_credit`, `net_debit`, `max_profit`, `max_loss` and `breakeven` are all computed from those haircut fills. The optimistic mid value is kept alongside as `mid_price` so the difference is visible — on the card you will see something like `Fill used $11.06 vs mid $10.73`.

**Return-on-risk floor.** Every credit strategy reports `ror = max_profit / max_loss`. Anything below `min_credit_ror` (default 0.25), or with a non-positive credit or max loss, is rejected and counted in `suppressed_by_ror`.

**Sector concentration cap.** Passing setups are ranked by absolute conviction score (ties broken by tighter bid-ask spread), and at most `max_setups_per_sector` (default 2) survive per sector. The number dropped is recorded as `dropped_by_sector_cap`.

---

## Options outcome ledger

`data/options_ledger.json` is append-only. Entries are never deleted or rebuilt — only their exit fields are filled in.

**Logging.** Once per trading day, every published setup is recorded with its exact OCC contract symbols (`TGT270115P00165000`), entry fill, max profit/loss, and the regime at entry. Deduplicated by `signal_date + ticker + strategy + expiration`, so back-to-back runs cannot double-log.

**Marking.** On every run, each open entry is priced against the live chain using the same 30% haircut, producing `last_mark_pnl_dollars`. Marks use the haircut rather than mid so unrealised P&L is not flattered — the practical consequence is that a position typically shows a small loss immediately after entry, which is honest about the spread you actually cross.

**Exit rules**, in priority order:

| Rule | Trigger |
|---|---|
| `TARGET_HIT` | P&L ≥ 50% of max profit (spreads) or ≥ +50% of debit (long options) |
| `STOP_HIT` | Credit: close-out debit ≥ 1.75× credit. Debit: current value ≤ 60% of debit (−40%) |
| `TIME_EXIT` | DTE ≤ 3 |
| `EXPIRED` | Past expiry — settled at intrinsic value against the underlying's close |

If Yahoo has no chain for a name on a given run, the entry is left `OPEN` and unmarked rather than guessed at.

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
