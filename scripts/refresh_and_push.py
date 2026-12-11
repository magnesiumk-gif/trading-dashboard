#!/usr/bin/env python3
"""
Refresh the dashboard data and push it to GitHub.

Runs the pipeline, commits only data/*.json, and pushes to origin/main.
Usable from a local scheduler when GitHub Actions is unavailable
(the OAuth token here lacks the `workflow` scope needed to add the Action).

Exit codes:
  0  pushed new data
  2  pipeline ran, nothing changed
  1  failure
"""

import json
import os
import subprocess
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(ROOT, ".."))


def run(cmd, cwd=ROOT, check=True):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and p.returncode != 0:
        sys.stderr.write(f"FAILED: {' '.join(cmd)}\n{p.stdout}\n{p.stderr}\n")
        sys.exit(1)
    return p


def main():
    print(f"[{datetime.now().isoformat(timespec='seconds')}] running pipeline")

    p = subprocess.run(
        [sys.executable, os.path.join("scripts", "fetch_market_data.py")],
        cwd=ROOT, capture_output=True, text=True,
    )
    if p.returncode != 0:
        sys.stderr.write(p.stdout[-2000:] + "\n" + p.stderr[-2000:])
        sys.exit(1)

    # Fast quote file (near-live prices for the dashboard cards)
    qp = subprocess.run(
        [sys.executable, os.path.join("scripts", "fetch_quotes.py")],
        cwd=ROOT, capture_output=True, text=True,
    )
    if qp.returncode != 0:
        sys.stderr.write("quote refresh failed:\n" + qp.stderr[-1500:])
        # non-fatal: stale quotes are better than no data push
        print("WARNING: quote refresh failed, continuing")

    # Sanity: every generated file must be valid JSON with content
    expected = ["daily_signals.json", "options_setups.json",
                "market_overview.json", "news_feed.json", "quotes.json"]
    for name in expected:
        path = os.path.join(ROOT, "data", name)
        if not os.path.exists(path):
            sys.stderr.write(f"missing {name}\n")
            sys.exit(1)
        try:
            with open(path, encoding="utf-8") as f:
                payload = json.load(f)
        except json.JSONDecodeError as e:
            sys.stderr.write(f"invalid JSON in {name}: {e}\n")
            sys.exit(1)
        if not payload:
            sys.stderr.write(f"empty payload in {name}\n")
            sys.exit(1)

    with open(os.path.join(ROOT, "data", "daily_signals.json"), encoding="utf-8") as f:
        cov = json.load(f).get("coverage")
    with open(os.path.join(ROOT, "data", "quotes.json"), encoding="utf-8") as f:
        nq = json.load(f).get("count")
    print(f"coverage: {cov} tickers, quotes: {nq}")

    # Commit only data files
    run(["git", "add", "data/"])

    diff = run(["git", "diff", "--cached", "--quiet"], check=False)
    if diff.returncode == 0:
        print("no changes")
        sys.exit(2)

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    run(["git", "commit", "-q", "-m", f"Data refresh {stamp}"])
    p = subprocess.run(["git", "push", "origin", "main"], cwd=ROOT,
                       capture_output=True, text=True)
    if p.returncode != 0:
        sys.stderr.write(p.stdout + "\n" + p.stderr + "\n")
        sys.exit(1)
    print("pushed")


if __name__ == "__main__":
    main()
