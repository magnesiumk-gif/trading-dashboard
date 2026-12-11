# Weekly Swing &amp; Options Desk

A static trading dashboard: an automated Python pipeline pulls equity + options data from Yahoo Finance, scores each ticker, and publishes JSON. A single-page dashboard (GitHub Pages) renders it — equity signals, 7–45 DTE options setups, position exit monitoring, trajectories, and headlines.

No API keys. No server. No database.

---

## What it actually does

**Pipeline** (`scripts/fetch_market_data.py`, `scripts/scoring.py`)

For each ticker in the universe:

1. Pulls 1 year of daily OHLCV.
2. Computes SMA 20/50/200, RSI-14, MACD (12/26/9), ATR-14, Bollinger(20,2), HV30, 14-day regression slope, RVOL vs trailing 20-session average (excluding the partial current session).
3. Classifies the trend into an ordered ruleset: `Strong Uptrend`, `Uptrend (developing)`, `Pullback in Uptrend`, `Range / Mean-Reverting`, `Volatility Squeeze`, `Downtrend (developing)`, `Downtrend`, `Breakdown`.
4. Scores it on a **−5 … +5** composite:
   - trend structure ±2.0
   - RSI regime between −1.0 and +1.0
   - MACD histogram ±0.75
   - 1-month relative strength vs SPY ±1.0
   - volume/slope confirmation ±0.5
   - ATR chase penalty −0.5 when ATR% > 5
5. Maps score to a signal: `STRONG BUY` ≥ 3.0, `ACCUMULATE` ≥ 1.75, `WATCH` ≥ 0.75, `NEUTRAL` > −0.75, `TRIM / SELL` > −2.0, else `AVOID`.
6. Fetches the options chain for the nearest expiry within 7–45 DTE and selects **actual strikes from live bid/ask**.
7. Picks the strategy from trend + IV/HV regime:

| Trend | IV/HV ≥ 1.10 (rich) | IV/HV ≤ 0.95 (cheap) |
|---|---|---|
| Strong Uptrend / developing | Bull Put Credit Spread | Bull Call Debit Spread |
| Pullback in Uptrend | Bull Put Credit Spread | Long Call |
| Range / Mean-Reverting | Iron Condor | Bull Call Debit Spread |
| Downtrend / Breakdown | Bear Call Credit Spread | Bear Put Debit Spread |
| Volatility Squeeze | — | Long Call / Long Put by score sign |

8. Writes `daily_signals.json`, `options_setups.json`, `market_overview.json`, `news_feed.json`.

**Quote refresher** (`scripts/fetch_quotes.py`) writes `data/quotes.json`: one small request per ticker against Yahoo's `v8/finance/chart` endpoint, which returns a much fresher last price than the daily bars. 49 symbols, ~12 KB.

### Why live prices come from a file and not the browser

A browser `fetch` from `github.io` to any Yahoo finance endpoint is **blocked by CORS** — the endpoints send no `Access-Control-Allow-Origin`. This was verified empirically against query1 and query2, chart and quote paths; all four returned `Failed to fetch`. So the page cannot call Yahoo itself. The quote file is the bridge: the pipeline writes it, the browser polls it every 60 s.

**Honest limitation:** this is a *near-live* price, not a streaming tick. Yahoo's free chart endpoint is typically ~1 minute delayed. The dashboard shows the real age ("3m ago") rather than claiming real-time. Anything faster needs a paid feed with an API key.

### Why each stock is a buy or sell

Every ticker carries a `factors` array. Each factor records the measured value, the threshold it crossed, the points awarded, and a sentence explaining the mechanism in plain English. Example, IBM at score +4.50:

| Factor | Measured | Points |
|---|---|---|
| Trend structure | Strong Uptrend | +2.00 |
| RSI-14 | 77.9 | +0.25 |
| MACD histogram | +3.483 | +0.75 |
| Relative strength vs SPY (1M) | +17.56 pts | +1.00 |
| Volume / slope | 1.55x | +0.50 |
| Volatility (ATR%) | 4.00% | 0.00 |

Clicking any card opens the full breakdown, including a composition bar splitting positive from negative contributions and the raw indicator values.

**No analyst ratings, price targets, or third-party opinions are consumed anywhere.** Every number is computed from that ticker's own price, volume, and volatility series in this pipeline. There is no external sentiment source and no consensus estimate in the scoring path.

### Two data-quality fixes worth knowing

**Yahoo omits `openInterest` on most strikes.** A naive `OI >= 250` filter rejects every chain and you get zero setups. The liquidity gate here accepts a row when *either* known OI clears the threshold *or* OI is missing and traded volume does. Spread must always be ≤ 10%.

**`yfinance.Ticker(...).news` was throwing `YFDataException` on this version.** Headlines come from the `v1/finance/search` endpoint instead, with a query2 fallback.

---

## Deploy

### 1. Create the repo and push

The repo already exists at `https://github.com/magnesiumk-gif/trading-dashboard` with the dashboard, pipeline, and 44-ticker data published. Steps below are for rebuilding from scratch.

```bash
gh repo create trading-dashboard --public --source=. --remote=origin --push
```

### 2. Enable Pages

Repo **Settings → Pages → Source: Deploy from a branch → `main` / `/ (root)`**.
Live at `https://<user>.github.io/trading-dashboard/`.

### 3. Allow the workflow to commit

Only relevant once `.github/workflows/update_data.yml` is on the remote. **Settings → Actions → General → Workflow permissions → Read and write permissions → Save.** Without this the pipeline runs but cannot push refreshed JSON back.

### 4. Run it once by hand

**Actions → Update Market Data → Run workflow.** Requires the workflow file to be on the remote first.

---

## Configuration

`watchlist.json` — extra tickers plus the liquidity thresholds:

```json
{
  "watchlist": { "tickers": ["PLTR", "SOFI", "COIN"] },
  "config": {
    "min_dte": 7,
    "max_dte": 45,
    "min_open_interest": 250,
    "min_volume": 50,
    "max_bid_ask_spread_pct": 10
  }
}
```

Extra tickers are appended to the built-in 45-name universe (deduplicated).

`active_positions.json` is a seed template only. **Live position tracking happens in the browser** (localStorage, key `wsd_positions_v1`) — the Positions tab stores whatever you add locally and never writes back to the repo. That keeps the repo read-only for positions and avoids putting your book in a public repo.

---

## Schedule

**One lane only: GitHub Actions.** Nothing runs on the local machine.

`.github/workflows/update_data.yml` runs `*/30 13-21 * * 1-5` (UTC) and executes the pipeline, the quote refresher, and a commit. Uses a `concurrency` group plus a rebase-retry loop so overlapping pushes cannot fail the job. Verified green end-to-end, including the `Refresh live quotes` step.

### Why the window is 13:00–21:30 UTC and not "exactly market hours"

GitHub cron is UTC-only and does not shift with daylight saving. The window has to cover 09:30–16:00 Eastern under both offsets:

| Offset | 13:00–21:30 UTC becomes | Market covered? |
|---|---|---|
| EST (UTC−5, winter) | 08:00–16:30 ET | yes, 1h before open to 30m after close |
| EDT (UTC−4, summer) | 09:00–17:30 ET | yes, 30m before open to 1.5h after close |

A narrower window — the earlier `13-20` — ended at 15:30 Eastern in winter, **missing the last 30 minutes of every trading day**. Widening it means a few runs land outside market hours, which is harmless: no data changes, so the job exits without committing.

Effective update cadence: every 30 minutes, roughly 08:00–16:30 ET (winter) / 09:00–17:30 ET (summer), weekdays. Outside those hours the site is static until the next window.

Write permission is required for the Action to commit: **Settings → Actions → General → Workflow permissions → Read and write**. This is configured.

### Expected latency

GitHub scheduled crons are best-effort and routinely fire 5–15 minutes late under load. So a given data file may be 30–45 minutes old in practice. Pages then takes ~35–60 s to rebuild. The dashboard shows the real quote age rather than assuming the schedule held.

---

## Manual refresh

```bash
python scripts/refresh_and_push.py
```

Runs the pipeline, validates that all JSON files parse and are non-empty, commits only `data/`, and pushes. Exit `0` = pushed, `2` = nothing changed, `1` = failure. Entirely optional — it exists so a refresh can be forced by hand without waiting for the schedule. Nothing invokes it automatically.

---

## Local run

```bash
pip install -r scripts/requirements.txt
python scripts/fetch_market_data.py
python -m http.server 8000   # then open http://localhost:8000
```

The pipeline writes into `data/`; the page fetches `data/*.json` with `cache: no-store`.

**First run is ~45 tickers × (history + chain + news + calendar) ≈ 60–90 s** plus `time.sleep(0.4)` throttling per ticker.

---

## Reality check on the data

- **Near-live, not streaming.** ~1 minute delayed on Yahoo's free chart endpoint; the UI displays actual quote age instead of claiming real-time.
- **IV is Yahoo's own model**, not a broker's. IV/HV ratio is meaningful as a relative regime signal; the absolute number is not a quote you could trade.
- **No Greeks, no IV rank history.** The pipeline has no historical IV series, so "IV rank" is genuinely absent rather than faked. IV vs HV30 is the honest substitute.
- **Max profit/loss assumes the spread fills at mid.** Real fills are worse. The numbers are sizing hints, not promises.
- **Earnings dates come from Yahoo's calendar** and are frequently wrong or missing for smaller names.

Nothing here is financial advice, and the scoring model is a deterministic ruleset — not a backtested edge. Treat the rankings as a triage order for your own research.

---

## Layout

```
index.html                      dashboard (single file, no build step)
scripts/fetch_market_data.py    pipeline
scripts/fetch_quotes.py         near-live quote file
scripts/scoring.py              scoring + audit trail
scripts/refresh_and_push.py     pipeline + quotes + validate + commit + push
scripts/requirements.txt        yfinance, pandas, numpy, requests
.github/workflows/update_data.yml
data/*.json                     generated (includes quotes.json)
watchlist.json                  universe + liquidity config
active_positions.json           seed template (not live state)
```
