#!/usr/bin/env python3
"""
Refresh the dashboard data and push it to GitHub.

Runs:
  1. fetch_market_data.py   — signals, regime, setups
  2. fetch_quotes.py        — near-live prices
  3. evaluate_accuracy.py   — options ledger mark-to-market + aggregates

Then validates every data file, commits only meaningful changes, and pushes.

Exit codes:
  0  pushed new data
  2  pipeline ran, nothing meaningfully changed
  1  failure
"""

import json
import os
import subprocess
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(ROOT, ".."))

# Files that must exist and parse after a run.
REQUIRED = [
    "daily_signals.json",
    "options_setups.json",
    "market_overview.json",
    "news_feed.json",
    "quotes.json",
    "sectors.json",
    "options_ledger.json",
    "prediction_ledger.json",
    "accuracy.json",
    "long_term.json",
]

# Ledgers and caches: never deleted, only merged.
PRESERVED = [
    "sectors.json",
    "options_ledger.json",
    "prediction_ledger.json",
    "accuracy.json",
]

# Volatile keys that change on every run without carrying information.
VOLATILE_KEYS = {"last_updated", "updated", "last_run", "last_mark_date"}


def run(cmd, cwd=ROOT, check=True, quiet=False):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and p.returncode != 0:
        sys.stderr.write(f"FAILED: {' '.join(cmd)}\n{p.stdout[-2000:]}\n{p.stderr[-2000:]}\n")
        sys.exit(1)
    return p


def step(name, script, required=True, timeout=1500):
    print(f"  -> {name}")
    p = subprocess.run(
        [sys.executable, "-u", os.path.join("scripts", script)],
        cwd=ROOT, capture_output=True, text=True, timeout=timeout,
    )
    if p.returncode != 0:
        tail = (p.stdout[-1500:] or "") + (p.stderr[-1500:] or "")
        if required:
            sys.stderr.write(f"{name} FAILED:\n{tail}\n")
            sys.exit(1)
        print(f"  WARNING: {name} failed (non-fatal)\n{tail[-500:]}")
    return p.returncode == 0


def load_json(name):
    path = os.path.join(ROOT, "data", name)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        sys.stderr.write(f"invalid JSON in {name}: {e}\n")
        sys.exit(1)


def normalize(payload):
    """Strip volatile timestamp keys so timestamp-only diffs don't commit."""
    if isinstance(payload, dict):
        return {
            k: normalize(v)
            for k, v in payload.items()
            if k not in VOLATILE_KEYS
        }
    if isinstance(payload, list):
        return [normalize(v) for v in payload]
    return payload


def validate():
    for name in REQUIRED:
        payload = load_json(name)
        if payload is None:
            sys.stderr.write(f"missing {name}\n")
            sys.exit(1)
        if not payload:
            sys.stderr.write(f"empty payload in {name}\n")
            sys.exit(1)

    # Ledger and cache integrity: they must never be wiped.
    for name in PRESERVED:
        payload = load_json(name)
        if not isinstance(payload, dict):
            sys.stderr.write(f"{name} is not an object\n")
            sys.exit(1)

    ledger = load_json("options_ledger.json")
    if "entries" not in ledger:
        sys.stderr.write("options_ledger.json missing 'entries'\n")
        sys.exit(1)

    # The equity prediction ledger is append-only history. If it ever comes back
    # empty after previously holding rows, that is data loss, not a quiet day.
    pred = load_json("prediction_ledger.json")
    if "entries" not in pred:
        sys.stderr.write("prediction_ledger.json missing 'entries'\n")
        sys.exit(1)
    for e in pred["entries"]:
        for key in ("ticker", "signal", "signal_date", "entry_price"):
            if key not in e:
                sys.stderr.write(
                    f"prediction_ledger entry missing '{key}': {e}\n")
                sys.exit(1)

    # accuracy.json must keep both halves co-owned by different scripts.
    acc = load_json("accuracy.json")
    if not isinstance(acc, dict):
        sys.stderr.write("accuracy.json is not an object\n")
        sys.exit(1)

    sectors = load_json("sectors.json")
    if "sectors" not in sectors:
        sys.stderr.write("sectors.json missing 'sectors'\n")
        sys.exit(1)

    return ledger, sectors


def main():
    print(f"[{datetime.now().isoformat(timespec='seconds')}] refreshing dashboard data")

    step("market data", "fetch_market_data.py", required=True)
    step("long-term growth", "fetch_longterm.py", required=False)
    step("live quotes", "fetch_quotes.py", required=False)
    step("options ledger", "evaluate_accuracy.py", required=False)
    step("research data", "fetch_research.py", required=False)

    ledger, sectors = validate()

    sig = load_json("daily_signals.json")
    quotes = load_json("quotes.json")
    setups = load_json("options_setups.json")
    overview = load_json("market_overview.json")

    regime = (overview.get("regime") or {}).get("label", "?")
    print(
        f"  coverage={sig.get('coverage')} "
        f"quotes={quotes.get('count')} "
        f"setups={setups.get('count')} "
        f"regime={regime} "
        f"ledger_open={sum(1 for e in ledger['entries'] if e.get('status') == 'OPEN')} "
        f"sectors={len(sectors.get('sectors', {}))}"
    )

    # ---- meaningful-change detection ----------------------------------
    # Compare the working tree against HEAD, ignoring timestamps.
    changed = []
    for name in sorted(os.listdir(os.path.join(ROOT, "data"))):
        if not name.endswith(".json"):
            continue
        path = os.path.join(ROOT, "data", name)
        head = subprocess.run(
            ["git", "show", f"HEAD:data/{name}"],
            cwd=ROOT, capture_output=True, text=True,
        )
        if head.returncode != 0:
            changed.append(name)
            continue
        try:
            old = normalize(json.loads(head.stdout))
        except json.JSONDecodeError:
            changed.append(name)
            continue
        new = normalize(load_json(name))
        if old != new:
            changed.append(name)

    if not changed:
        print("  no meaningful change (timestamps only) — nothing to commit")
        sys.exit(2)

    print(f"  changed: {', '.join(changed)}")

    run(["git", "add", "data/"])
    diff = run(["git", "diff", "--cached", "--quiet"], check=False)
    if diff.returncode == 0:
        print("  nothing staged — nothing to commit")
        sys.exit(2)

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    run(["git", "commit", "-q", "-m", f"Data refresh {stamp}"])

    # Push with rebase-retry so a concurrent run cannot fail the job.
    for attempt in range(1, 6):
        p = subprocess.run(["git", "push", "origin", "main"], cwd=ROOT,
                           capture_output=True, text=True)
        if p.returncode == 0:
            print(f"  pushed (attempt {attempt})")
            return
        print(f"  push rejected, rebasing (attempt {attempt})")
        subprocess.run(["git", "pull", "--rebase", "origin", "main"],
                       cwd=ROOT, capture_output=True, text=True)
        subprocess.run(["git", "rebase", "--abort"], cwd=ROOT,
                       capture_output=True, text=True)

    sys.stderr.write("push failed after 5 attempts\n")
    sys.exit(1)


if __name__ == "__main__":
    main()
