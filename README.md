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

Runs all three steps, validates, commits, pushes. Exit `0` = pushed, `2` = nothing meaningfully changed, `1` = failure. Entirely optional — nothing invokes it automatically.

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
