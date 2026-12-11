# Weekly Swing &amp; Options Desk

A static trading dashboard: an automated Python pipeline pulls equity + options data from Yahoo Finance, scores each ticker, and publishes JSON. A single-page dashboard (GitHub Pages) renders it — equity signals, 7–45 DTE options setups, position exit monitoring, trajectories, and headlines.

No API keys. No server. No database.

---

## What it actually does

**Pipeline** (`scripts/fetch_market_data.py`)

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

**Currently active:** a local automation runs `scripts/refresh_and_push.py` every 30 minutes during US market hours (`35 13-20 * * 1-5`, America/New_York) and pushes only `data/*.json` to `main`. Pages rebuilds on push.

**Why not GitHub Actions:** `.github/workflows/update_data.yml` is included in this repo, but committing it requires a token with the `workflow` scope. The OAuth credential in use here has `repo`, `gist`, `read:org` only, so GitHub rejects any push that touches `.github/workflows/`. The Action is therefore **not** in the remote repo and will not run until the file is added by a credential that has that scope.

To switch to CI-based refreshing, either:

- authorize the missing scope — `gh auth refresh -h github.com -s workflow` (interactive), then push the workflow file; or
- paste the file into the GitHub web editor at `.github/workflows/update_data.yml` (web edits bypass the OAuth scope restriction).

Once it lands there, also set **Settings → Actions → General → Workflow permissions → Read and write** so the job can commit back.

Cron is UTC and does not shift with daylight saving, so a UTC schedule drifts an hour relative to the market twice a year. The local automation avoids this by running on an `America/New_York` cron with a real exchange-hours window.

---

## Manual refresh

```bash
python scripts/refresh_and_push.py
```

Runs the pipeline, validates that all four JSON files parse and are non-empty, commits only `data/`, and pushes. Exit `0` = pushed, `2` = nothing changed, `1` = failure. This is exactly what the scheduled automation invokes, so a manual run is a faithful test of the schedule.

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

- **~15 minutes delayed.** Yahoo's free feed. Fine for weekly positioning; useless for scalping.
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
scripts/refresh_and_push.py     pipeline + validate + commit + push
scripts/requirements.txt        yfinance, pandas, numpy, requests
.github/workflows/update_data.yml   included, not yet on the remote (see Schedule)
data/*.json                     generated; committed on each refresh
watchlist.json                  universe + liquidity config
active_positions.json           seed template (not live state)
```
