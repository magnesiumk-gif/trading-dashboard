#!/usr/bin/env python3
"""
Options outcome ledger.

Purpose: hold the system accountable. Every setup we publish gets logged once,
then marked to market on subsequent runs until an exit rule fires. Nothing here
is optimised for a flattering win rate — losses are recorded the same way.

Design:
  * data/options_ledger.json is append-only. Existing entries are never deleted
    or rebuilt; only status/exit fields are filled in when a trade closes.
  * mark-to-market uses the SAME 30% slippage haircut as entry pricing, so
    unrealised P&L is not flattered by mid-price marks.
  * closes are simulated: no real orders exist. That is stated in the output.
  * if Yahoo has no chain for a name on a given run, the entry is skipped and
    left OPEN rather than guessed at.

Writes:
  data/options_ledger.json   the ledger
  data/accuracy.json         aggregate track record (options_performance)
"""

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import pandas as pd
import yfinance as yf

try:
    from fetch_market_data import trading_days_until, _as_date
except Exception:  # pragma: no cover - keeps this module importable alone
    trading_days_until = None
    _as_date = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

DATA_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
)

LEDGER_PATH = os.path.join(DATA_DIR, "options_ledger.json")
ACCURACY_PATH = os.path.join(DATA_DIR, "accuracy.json")
SETUPS_PATH = os.path.join(DATA_DIR, "options_setups.json")
QUOTES_PATH = os.path.join(DATA_DIR, "quotes.json")
SIGNALS_PATH = os.path.join(DATA_DIR, "daily_signals.json")
WATCHLIST_PATH = os.path.normpath(os.path.join(DATA_DIR, "..", "watchlist.json"))

DEFAULT_SLIPPAGE_PCT_FROM_MID = 0.30


def load_slippage() -> float:
    """
    Read slippage_pct_from_mid from watchlist.json.

    Entry pricing in fetch_market_data.py uses the same key. Deriving both from
    one source means marks cannot silently diverge from the haircut the trade
    was priced at — which would make the track record quietly wrong.
    """
    try:
        with open(WATCHLIST_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        val = (cfg.get("config") or {}).get("slippage_pct_from_mid")
        if val is not None:
            v = float(val)
            if 0.0 <= v <= 1.0:
                return v
            logger.warning(f"slippage out of range ({v}); using default")
    except Exception as e:
        logger.warning(f"could not read slippage from watchlist.json: {e}")
    return DEFAULT_SLIPPAGE_PCT_FROM_MID


SLIPPAGE_PCT_FROM_MID = DEFAULT_SLIPPAGE_PCT_FROM_MID

TARGET_PCT_OF_MAX_PROFIT = 0.50
STOP_MULTIPLE_OF_CREDIT = 1.75
STOP_PCT_OF_DEBIT = 0.60          # close at 40% loss
TIME_EXIT_DTE = 3
LEAPS_TIME_EXIT_DTE = 60          # roll window for long-dated positions
PRE_EARNINGS_EXIT_TRADING_DAYS = 2
# Horizons that must not be held through an earnings report.
EARNINGS_SENSITIVE_HORIZONS = ("short", "medium")
LONG_TARGET_PCT_OF_DEBIT = 0.50   # long options: +50%


# ---------------------------------------------------------------------------
# JSON helpers (deterministic)
# ---------------------------------------------------------------------------

def read_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning(f"could not read {os.path.basename(path)}: {e}")
        return default


def write_json(path: str, payload) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)
    logger.info(f"wrote {os.path.basename(path)} ({os.path.getsize(path)} bytes)")


# ---------------------------------------------------------------------------
# Pricing helpers — mirror the pipeline's haircut so marks are honest
# ---------------------------------------------------------------------------

def fill_sell(bid: float, ask: float) -> float:
    mid = (bid + ask) / 2.0
    return mid - SLIPPAGE_PCT_FROM_MID * (mid - bid)


def fill_buy(bid: float, ask: float) -> float:
    mid = (bid + ask) / 2.0
    return mid + SLIPPAGE_PCT_FROM_MID * (ask - mid)


def leg_is_long(leg_name: str) -> bool:
    """'long_put' / 'long_call' are longs; everything else is short."""
    return leg_name.startswith("long")


def leg_is_call(leg_name: str) -> bool:
    return leg_name.endswith("_call") or leg_name == "call"


def strike_of_instrument(leg_name: str, legs: Dict) -> Optional[float]:
    v = legs.get(leg_name)
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Chain lookup
# ---------------------------------------------------------------------------

def load_chain(ticker: str, expiration: str) -> Optional[Dict[str, Dict]]:
    """{contractSymbol: {bid, ask, strike}} for one expiration."""
    try:
        t = yf.Ticker(ticker)
        chain = t.option_chain(expiration)
    except Exception as e:
        logger.debug(f"chain {ticker} {expiration}: {type(e).__name__}")
        return None

    out: Dict[str, Dict] = {}
    skipped_invalid = 0
    for frame in (chain.calls, chain.puts):
        if frame is None or frame.empty:
            continue
        for _, r in frame.iterrows():
            sym = str(r.get("contractSymbol") or "")
            if not sym:
                continue
            bid = r.get("bid")
            ask = r.get("ask")
            if bid is None or ask is None or pd.isna(bid) or pd.isna(ask):
                continue
            bid_f, ask_f = float(bid), float(ask)
            # Outside market hours Yahoo returns 0.00 bids on many strikes, and
            # occasionally crossed books. Pricing an exit off those quotes would
            # manufacture phantom STOP_HIT / TARGET_HIT closes, so skip the row.
            if bid_f <= 0 or ask_f <= 0 or ask_f < bid_f:
                skipped_invalid += 1
                continue
            out[sym] = {
                "bid": bid_f,
                "ask": ask_f,
                "strike": float(r["strike"]),
            }
    if skipped_invalid:
        logger.debug(
            f"chain {ticker} {expiration}: skipped {skipped_invalid} "
            f"zeroed/crossed quotes"
        )
    return out or None


def underlying_close(ticker: str, on_or_before: str) -> Optional[float]:
    """
    Last close at or before a date. Used only for expired settlements.

    yfinance's `end` is EXCLUSIVE, so passing the expiration date directly drops
    the expiration session's own bar. Add one day to make it inclusive.
    """
    try:
        try:
            base = datetime.strptime(str(on_or_before)[:10], "%Y-%m-%d").date()
        except ValueError:
            base = datetime.now().date()
        inclusive_end = (base + timedelta(days=1)).isoformat()

        h = yf.Ticker(ticker).history(
            start="2024-01-01", end=inclusive_end, interval="1d"
        )
        if h is None or h.empty:
            return None
        close = h["Close"].dropna()
        if close.empty:
            return None
        return float(close.iloc[-1])
    except Exception:
        return None


def days_to_expiry(expiration: str) -> Optional[int]:
    try:
        exp = datetime.strptime(expiration, "%Y-%m-%d").date()
    except ValueError:
        return None
    return (exp - datetime.now().date()).days


def load_spot_map() -> Dict[str, float]:
    """
    Current underlying prices for covered-call P&L: quotes.json first,
    daily_signals.json as the fallback. Built once per run.
    """
    spots: Dict[str, float] = {}
    try:
        quotes = (read_json(QUOTES_PATH, {}) or {}).get("quotes") or {}
        for tkr, q in quotes.items():
            px = q.get("price")
            try:
                if px is not None and float(px) > 0:
                    spots[str(tkr).upper()] = float(px)
            except (TypeError, ValueError):
                continue
    except Exception:
        pass
    try:
        signals = (read_json(SIGNALS_PATH, {}) or {}).get("signals") or []
        for s in signals:
            tkr = str(s.get("ticker") or "").upper()
            px = s.get("price")
            try:
                if tkr and tkr not in spots and px is not None and float(px) > 0:
                    spots[tkr] = float(px)
            except (TypeError, ValueError):
                continue
    except Exception:
        pass
    return spots


def spot_for(ticker: str, spot_map: Optional[Dict[str, float]] = None) -> Optional[float]:
    """Live spot from the map, else the latest close from Yahoo as a fallback."""
    if spot_map:
        px = spot_map.get(str(ticker).upper())
        if px:
            return px
    return underlying_close(ticker, datetime.now().date().isoformat())


# ---------------------------------------------------------------------------
# Close-out valuation
# ---------------------------------------------------------------------------

def close_cost_from_chain(entry: Dict, chain: Dict[str, Dict]) -> Optional[float]:
    """
    Per-share cost to close the position right now, using haircut fills.

    For each leg: closing a short means paying (buy), closing a long means
    receiving (sell). Returns None if any contract is missing from the chain.
    """
    contracts = entry.get("contracts") or {}
    net = 0.0
    for leg_name, occ in contracts.items():
        quote = chain.get(occ)
        if quote is None:
            return None
        if leg_is_long(leg_name):
            # closing a long: we sell -> receive a bid-side fill
            net -= fill_sell(quote["bid"], quote["ask"])
        else:
            # closing a short: we buy back -> pay an ask-side fill
            net += fill_buy(quote["bid"], quote["ask"])
    return round(net, 4)


def intrinsic_value_at_expiry(entry: Dict, spot: float) -> float:
    """Net per-share value of the position if it settles at `spot`."""
    legs = entry.get("legs") or {}
    total = 0.0
    for leg_name, strike in legs.items():
        try:
            k = float(strike)
        except (TypeError, ValueError):
            continue
        if leg_is_call(leg_name):
            intr = max(0.0, spot - k)
        else:
            intr = max(0.0, k - spot)
        total += intr if leg_is_long(leg_name) else -intr
    return round(total, 4)


def entry_cash_flow(entry: Dict) -> float:
    """
    Positive for credit strategies (we received premium), negative for debits.
    """
    fill = entry.get("entry_fill")
    try:
        fill = float(fill)
    except (TypeError, ValueError):
        return 0.0
    return fill if entry.get("is_credit") else -fill


def pnl_from_close(entry: Dict, close_cost: float) -> Tuple[float, float]:
    """
    Returns (pnl_dollars, pnl_pct_of_risk).

    Credit: PnL = (entry_credit - cost_to_close) * 100
    Debit : PnL = (current_value - entry_debit) * 100
            where current_value = -close_cost (we receive when closing)
    """
    max_loss = abs(float(entry.get("max_loss") or 0.0)) or 1.0

    if entry.get("is_credit"):
        per_share = float(entry.get("entry_fill") or 0.0) - close_cost
    else:
        current_value = -close_cost
        per_share = current_value - float(entry.get("entry_fill") or 0.0)

    dollars = round(per_share * 100.0, 2)
    pct_of_risk = round(dollars / max_loss * 100.0, 2)
    return dollars, pct_of_risk


def covered_call_entry_spot(entry: Dict) -> Optional[float]:
    """Share price when the covered call was opened, if it was recorded."""
    for key in ("underlying_at_entry", "underlying_close"):
        try:
            v = entry.get(key)
            if v is not None and float(v) > 0:
                return float(v)
        except (TypeError, ValueError):
            continue
    return None


def covered_call_live_pnl(entry: Dict, close_cost: float,
                          spot: Optional[float]) -> Optional[Dict]:
    """
    True combined P&L for a covered call, per 100-share lot.

    A covered call is a share position plus a short call. Marking it on the
    option leg alone (what a spread does) would call a winning rally a loss:
    the call goes against you while the shares you own go up by the same or
    more. Combined:
        ((spot - entry_spot) + (entry_fill - close_cost)) * 100

    Returns None when the entry spot was never recorded - the caller then
    falls back to the option-only mark rather than inventing a share leg.
    """
    entry_spot = covered_call_entry_spot(entry)
    if entry_spot is None or spot is None or spot <= 0:
        return None
    entry_fill = float(entry.get("entry_fill") or 0.0)
    option_pnl = round((entry_fill - close_cost) * 100.0, 2)
    combined = round(((spot - entry_spot) + (entry_fill - close_cost)) * 100.0, 2)
    max_loss = abs(float(entry.get("max_loss") or 0.0)) or 1.0
    return {
        "combined": combined,
        "pct_of_risk": round(combined / max_loss * 100.0, 2),
        "option_only": option_pnl,
    }


def covered_call_settlement(entry: Dict, spot: float) -> Optional[Dict]:
    """
    Covered call P&L at expiry.

    If the stock is at or above the short strike the shares are called away at
    that strike - a capped-gain outcome, not a naked-call blowout. Otherwise
    the call expires worthless and the shares keep their value.
        ((min(spot, strike) - entry_spot) + entry_fill) * 100
    """
    entry_spot = covered_call_entry_spot(entry)
    if entry_spot is None or spot is None:
        return None
    try:
        strike = float((entry.get("legs") or {}).get("short_call"))
    except (TypeError, ValueError):
        strike = None
    if strike is None:
        return None
    entry_fill = float(entry.get("entry_fill") or 0.0)
    assigned = bool(spot >= strike)
    stock_exit = min(spot, strike)
    combined = round(((stock_exit - entry_spot) + entry_fill) * 100.0, 2)
    max_loss = abs(float(entry.get("max_loss") or 0.0)) or 1.0
    return {
        "combined": combined,
        "pct_of_risk": round(combined / max_loss * 100.0, 2),
        "option_only": round(entry_fill * 100.0, 2),
        "assigned": assigned,
        "stock_exit": round(stock_exit, 2),
    }


# ---------------------------------------------------------------------------
# Entry creation
# ---------------------------------------------------------------------------

def make_id(setup: Dict) -> str:
    return "|".join([
        str(setup.get("signal_date", "")),
        str(setup.get("ticker", "")),
        str(setup.get("strategy", "")),
        str(setup.get("expiration", "")),
    ])


def new_ledger_entry(setup: Dict) -> Dict:
    return {
        "id": make_id(setup),
        "signal_date": setup.get("signal_date"),
        "ticker": setup.get("ticker"),
        "name": setup.get("name"),
        "sector": setup.get("sector"),
        "strategy": setup.get("strategy"),
        "is_credit": bool(setup.get("is_credit")),
        "expiration": setup.get("expiration"),
        "horizon": setup.get("horizon"),
        "earnings_date": setup.get("earnings_date"),
        "pre_earnings_exit_date": setup.get("pre_earnings_exit_date"),
        "contracts": setup.get("contracts") or {},
        "legs": setup.get("legs") or {},
        "entry_fill": setup.get("entry_fill"),
        "mid_price": setup.get("mid_price"),
        "underlying_at_entry": setup.get("underlying_price"),
        "fundamental_score": setup.get("fundamental_score"),
        "long_term_verdict": setup.get("long_term_verdict"),
        "max_profit": setup.get("max_profit"),
        "max_loss": setup.get("max_loss"),
        "ror": setup.get("ror"),
        "regime_at_entry": setup.get("regime_at_entry"),
        "score_at_entry": setup.get("score"),
        "status": "OPEN",
        "exit_reason": None,
        "exit_date": None,
        "exit_fill": None,
        "pnl_dollars": None,
        "pnl_pct_of_risk": None,
        "last_mark_date": None,
        "last_mark_pnl_dollars": None,
        "last_underlying": None,
        "option_only_pnl_dollars": None,
        "assigned": False,
    }


# ---------------------------------------------------------------------------
# Resolution rules
# ---------------------------------------------------------------------------

def evaluate_exit(entry: Dict, chain: Optional[Dict[str, Dict]],
                  dte: Optional[int],
                  spot_map: Optional[Dict[str, float]] = None) -> Optional[Dict]:
    """
    Returns a dict describing the exit if a rule fired, else None.

    Rules, in priority order:
      EXPIRED   - past expiry; settle at intrinsic
      (then TARGET_HIT / STOP_HIT / PRE_EARNINGS_EXIT / TIME_EXIT)
      TARGET_HIT- >= 50% of max profit (spreads) or +50% of debit (long options)
      STOP_HIT  - credit: close-out >= 1.75x credit; debit: value <= 60% of debit
                  (never for Covered Calls - an ITM short call on shares you own
                   is a capped-gain assignment outcome, not a blowout)
      TIME_EXIT - dte <= 3, or dte <= 60 for long-horizon (LEAPS) roll window

    A Covered Call is marked as shares + short call, not as a naked option:
    a rally that pushes the call ITM is a gain on the shares, not a loss.
    """
    today = datetime.now().date()
    exp_str = entry.get("expiration") or ""
    try:
        exp_date = datetime.strptime(exp_str, "%Y-%m-%d").date()
    except ValueError:
        exp_date = None

    strategy = entry.get("strategy") or ""
    is_covered_call = strategy == "Covered Call"
    horizon = (entry.get("horizon") or "").lower()

    # ---- EXPIRED ------------------------------------------------------
    if exp_date is not None and today > exp_date:
        spot = underlying_close(entry["ticker"], exp_str)
        if spot is None:
            return None  # cannot settle honestly; try again next run

        if is_covered_call:
            settle = covered_call_settlement(entry, spot)
            if settle is not None:
                return {
                    "reason": "EXPIRED",
                    "exit_fill": round(-float((entry.get("legs") or {}).get("short_call") or 0.0), 4),
                    "pnl_dollars": settle["combined"],
                    "pnl_pct_of_risk": settle["pct_of_risk"],
                    "underlying": spot,
                    "option_only_pnl_dollars": settle["option_only"],
                    "assigned": settle["assigned"],
                }

        net_value = intrinsic_value_at_expiry(entry, spot)
        per_share = (
            float(entry.get("entry_fill") or 0.0) + net_value
            if entry.get("is_credit")
            else float(entry.get("entry_fill") or 0.0) * -1 + net_value
        )
        max_loss = abs(float(entry.get("max_loss") or 0.0)) or 1.0
        dollars = round(per_share * 100.0, 2)
        return {
            "reason": "EXPIRED",
            "exit_fill": round(-net_value if entry.get("is_credit") else -net_value, 4),
            "pnl_dollars": dollars,
            "pnl_pct_of_risk": round(dollars / max_loss * 100.0, 2),
            "underlying": spot,
        }

    if chain is None:
        return None
    close_cost = close_cost_from_chain(entry, chain)
    if close_cost is None:
        return None

    pnl_dollars, pnl_pct = pnl_from_close(entry, close_cost)
    max_profit = entry.get("max_profit")
    max_loss = abs(float(entry.get("max_loss") or 0.0)) or 1.0

    # Covered calls: true combined P&L when the entry spot was recorded.
    option_only_pnl = None
    cc_spot = None
    if is_covered_call:
        cc_spot = spot_for(entry.get("ticker"), spot_map)
        cc = covered_call_live_pnl(entry, close_cost, cc_spot)
        if cc is not None:
            pnl_dollars = cc["combined"]
            pnl_pct = cc["pct_of_risk"]
            option_only_pnl = cc["option_only"]

    context = {
        "exit_fill": round(close_cost, 4),
        "pnl_dollars": pnl_dollars,
        "pnl_pct_of_risk": pnl_pct,
        "underlying": None,
    }
    if option_only_pnl is not None:
        context["option_only_pnl_dollars"] = option_only_pnl
    if is_covered_call and cc_spot is not None:
        context["underlying"] = cc_spot

    # ---- TARGET_HIT ---------------------------------------------------
    # For a Covered Call the target is a premium-capture rule: taking 50% of
    # the credit is a decision about the option leg. Judging it on combined
    # P&L would mark every covered call "target hit" the moment the shares
    # rally, which is share appreciation, not premium income.
    if max_profit is not None:
        target_pnl = option_only_pnl if (is_covered_call and option_only_pnl is not None) else pnl_dollars
        try:
            if target_pnl >= TARGET_PCT_OF_MAX_PROFIT * float(max_profit):
                return {**context, "reason": "TARGET_HIT"}
        except (TypeError, ValueError):
            pass
    else:
        # long options: +50% of the debit paid
        debit = abs(float(entry.get("entry_fill") or 0.0))
        if debit > 0 and pnl_dollars >= LONG_TARGET_PCT_OF_DEBIT * debit * 100.0:
            return {**context, "reason": "TARGET_HIT"}

    # ---- STOP_HIT -----------------------------------------------------
    # Covered calls are exempt: a covered call whose short call goes ITM is an
    # assignment (capped gain) on shares already owned, never a naked-call loss.
    if entry.get("is_credit") and not is_covered_call:
        credit = float(entry.get("entry_fill") or 0.0)
        if credit > 0 and close_cost >= STOP_MULTIPLE_OF_CREDIT * credit:
            return {**context, "reason": "STOP_HIT"}
    elif not entry.get("is_credit"):
        debit = abs(float(entry.get("entry_fill") or 0.0))
        current_value = -close_cost
        if debit > 0 and current_value <= STOP_PCT_OF_DEBIT * debit:
            return {**context, "reason": "STOP_HIT"}

    # ---- PRE_EARNINGS_EXIT ---------------------------------------------
    # Short and medium positions must not be carried through a report. If the
    # report is within 2 trading days, close now at the live haircut mark.
    if horizon in EARNINGS_SENSITIVE_HORIZONS:
        ed = _as_date(entry.get("earnings_date")) if _as_date else None
        if ed is not None and trading_days_until is not None:
            days = trading_days_until(ed)
            if days is not None and 0 <= days <= PRE_EARNINGS_EXIT_TRADING_DAYS:
                return {**context, "reason": "PRE_EARNINGS_EXIT"}

    # ---- TIME_EXIT ----------------------------------------------------
    if horizon == "long":
        # LEAPS are rolled with months left, not days. A 3-DTE rule would never
        # fire where the premium is, so the roll window opens at 60 DTE.
        if dte is not None and dte <= LEAPS_TIME_EXIT_DTE:
            return {**context, "reason": "TIME_EXIT"}
    elif dte is not None and dte <= TIME_EXIT_DTE:
        return {**context, "reason": "TIME_EXIT"}

    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    global SLIPPAGE_PCT_FROM_MID
    SLIPPAGE_PCT_FROM_MID = load_slippage()
    logger.info(f"evaluating options ledger (slippage {SLIPPAGE_PCT_FROM_MID:.2%} from mid)")

    setups_doc = read_json(SETUPS_PATH, {})
    setups = setups_doc.get("setups", []) or []
    ledger = read_json(LEDGER_PATH, {"entries": [], "first_run": None, "last_run": None})
    ledger.setdefault("entries", [])
    if ledger.get("first_run") is None:
        ledger["first_run"] = datetime.now(timezone.utc).isoformat()

    existing_ids = {e.get("id") for e in ledger["entries"]}

    # An identical position already open means we are not taking a second one.
    # Without this, a setup re-emitted on consecutive days inflates open_count
    # and double-counts the same exposure.
    def _open_position_key(e: Dict) -> Tuple:
        return (e.get("ticker"), e.get("strategy"), e.get("expiration"))

    open_keys = {
        _open_position_key(e)
        for e in ledger["entries"]
        if e.get("status") == "OPEN"
    }

    # ---- 1. log today's setups (deduped) -------------------------------
    added = 0
    skipped_already_open = 0
    for setup in setups:
        eid = make_id(setup)
        if eid in existing_ids:
            continue
        if not setup.get("contracts"):
            continue  # cannot track without OCC symbols
        key = (setup.get("ticker"), setup.get("strategy"), setup.get("expiration"))
        if key in open_keys:
            skipped_already_open += 1
            continue
        ledger["entries"].append(new_ledger_entry(setup))
        existing_ids.add(eid)
        open_keys.add(key)
        added += 1

    logger.info(
        f"new entries logged: {added}"
        + (f" (skipped {skipped_already_open} already open)" if skipped_already_open else "")
    )

    # ---- 1b. one-time migration: collapse duplicate OPEN rows -----------
    # Keeps the earliest OPEN per (ticker, strategy, expiration) and closes the
    # rest as DUPLICATE_SUPERSEDED with zero P&L. Nothing is deleted, so the
    # audit trail stays intact; only the open count becomes truthful.
    seen_open: Dict[Tuple, str] = {}
    superseded = 0
    for entry in ledger["entries"]:
        if entry.get("status") != "OPEN":
            continue
        key = (entry.get("ticker"), entry.get("strategy"), entry.get("expiration"))
        if key in seen_open:
            entry["status"] = "CLOSED"
            entry["exit_reason"] = "DUPLICATE_SUPERSEDED"
            entry["exit_date"] = datetime.now(timezone.utc).date().isoformat()
            entry["exit_fill"] = 0.0
            entry["pnl_dollars"] = 0.0
            entry["pnl_pct_of_risk"] = 0.0
            superseded += 1
        else:
            seen_open[key] = entry.get("id")
    if superseded:
        logger.info(f"collapsed {superseded} duplicate open entries (audit trail kept)")

    # Duplicate-superseded rows carry no economic outcome, so they must not
    # pollute win rate or P&L totals.
    NON_PNL_EXIT_REASONS = {"DUPLICATE_SUPERSEDED"}

    # ---- 2. mark to market + resolve -----------------------------------
    chain_cache: Dict[Tuple[str, str], Optional[Dict]] = {}
    spot_map = load_spot_map()
    logger.info(f"spot map: {len(spot_map)} tickers")
    marked = 0
    closed = 0

    for entry in ledger["entries"]:
        if entry.get("status") != "OPEN":
            continue

        key = (entry.get("ticker"), entry.get("expiration"))
        if key not in chain_cache:
            chain_cache[key] = load_chain(entry["ticker"], entry["expiration"])
        chain = chain_cache[key]

        dte = days_to_expiry(entry.get("expiration"))
        is_covered_call = (entry.get("strategy") or "") == "Covered Call"

        # record a live mark even if no exit fires
        if chain is not None:
            cc = close_cost_from_chain(entry, chain)
            if cc is not None:
                pnl_dollars, pct = pnl_from_close(entry, cc)
                live_spot = None
                if is_covered_call:
                    # Mark a covered call on shares + short call, not the option
                    # leg alone: a rally that puts the call ITM is a share gain.
                    live_spot = spot_for(entry.get("ticker"), spot_map)
                    combined = covered_call_live_pnl(entry, cc, live_spot)
                    if combined is not None:
                        pnl_dollars = combined["combined"]
                        pct = combined["pct_of_risk"]
                        entry["option_only_pnl_dollars"] = combined["option_only"]
                entry["last_mark_date"] = datetime.now(timezone.utc).date().isoformat()
                entry["last_mark_pnl_dollars"] = pnl_dollars
                entry["last_mark_pct_of_risk"] = pct
                if live_spot is not None:
                    entry["last_underlying"] = live_spot
                marked += 1

        exit_info = evaluate_exit(entry, chain, dte, spot_map=spot_map)
        if exit_info:
            entry["status"] = "CLOSED"
            entry["exit_reason"] = exit_info["reason"]
            entry["exit_date"] = datetime.now(timezone.utc).date().isoformat()
            entry["exit_fill"] = exit_info["exit_fill"]
            entry["pnl_dollars"] = exit_info["pnl_dollars"]
            entry["pnl_pct_of_risk"] = exit_info["pnl_pct_of_risk"]
            if exit_info.get("underlying") is not None:
                entry["last_underlying"] = exit_info["underlying"]
            if exit_info.get("option_only_pnl_dollars") is not None:
                entry["option_only_pnl_dollars"] = exit_info["option_only_pnl_dollars"]
            if is_covered_call:
                entry["assigned"] = bool(exit_info.get("assigned", False))
            closed += 1
            logger.info(
                f"  CLOSED {entry['ticker']} {entry['strategy']} "
                f"{exit_info['reason']} pnl=${exit_info['pnl_dollars']}"
            )

        time.sleep(0.25)

    ledger["last_run"] = datetime.now(timezone.utc).isoformat()
    write_json(LEDGER_PATH, ledger)

    # ---- 3. aggregate --------------------------------------------------
    entries = ledger["entries"]
    open_entries = [e for e in entries if e.get("status") == "OPEN"]
    closed_entries = [
        e for e in entries
        if e.get("status") == "CLOSED"
        and e.get("exit_reason") not in NON_PNL_EXIT_REASONS
    ]

    wins = [e for e in closed_entries if (e.get("pnl_dollars") or 0) > 0]
    total_pnl = round(sum(e.get("pnl_dollars") or 0 for e in closed_entries), 2)
    pcts = [e.get("pnl_pct_of_risk") for e in closed_entries
            if e.get("pnl_pct_of_risk") is not None]
    avg_pct = round(sum(pcts) / len(pcts), 2) if pcts else None

    by_strategy: Dict[str, Dict] = {}
    for e in closed_entries:
        k = e.get("strategy") or "Unknown"
        d = by_strategy.setdefault(k, {"count": 0, "wins": 0, "pnl_dollars": 0.0})
        d["count"] += 1
        d["pnl_dollars"] = round(d["pnl_dollars"] + (e.get("pnl_dollars") or 0), 2)
        if (e.get("pnl_dollars") or 0) > 0:
            d["wins"] += 1

    by_exit: Dict[str, int] = {}
    for e in closed_entries:
        k = e.get("exit_reason") or "UNKNOWN"
        by_exit[k] = by_exit.get(k, 0) + 1

    performance = {
        "open_count": len(open_entries),
        "closed_count": len(closed_entries),
        "win_rate_pct": round(len(wins) / len(closed_entries) * 100.0, 1) if closed_entries else None,
        "total_pnl_dollars": total_pnl,
        "avg_pnl_pct_of_risk": avg_pct,
        "by_strategy": by_strategy,
        "by_exit_reason": by_exit,
        "simulated": True,
        "note": (
            "Simulated fills only — no real orders. Closes use the same 30% "
            "slippage haircut applied at entry."
        ),
        "open_entries": [
            {
                "ticker": e.get("ticker"),
                "strategy": e.get("strategy"),
                "expiration": e.get("expiration"),
                "signal_date": e.get("signal_date"),
                "last_mark_pnl_dollars": e.get("last_mark_pnl_dollars"),
                "last_mark_date": e.get("last_mark_date"),
            }
            for e in open_entries
        ],
        "closed_entries": [
            {
                "ticker": e.get("ticker"),
                "strategy": e.get("strategy"),
                "exit_reason": e.get("exit_reason"),
                "exit_date": e.get("exit_date"),
                "pnl_dollars": e.get("pnl_dollars"),
                "pnl_pct_of_risk": e.get("pnl_pct_of_risk"),
            }
            for e in closed_entries
        ],
    }

    accuracy = read_json(ACCURACY_PATH, {})
    accuracy["options_performance"] = performance
    accuracy["last_updated"] = datetime.now(timezone.utc).astimezone().isoformat()
    write_json(ACCURACY_PATH, accuracy)

    logger.info(
        f"ledger: open={len(open_entries)} closed={len(closed_entries)} "
        f"marked={marked} newly_closed={closed} total_pnl=${total_pnl}"
    )


if __name__ == "__main__":
    main()
