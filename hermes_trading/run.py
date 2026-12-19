"""Entrypoint: `uv run python -m hermes_trading.run [--asset AAPL,MSFT] [--once]`.

Tickers come from state/goal.yaml (all buckets in portfolio mode); --asset overrides them.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

from .common import GOAL_PATH, load_env, load_yaml, seed_state, tickers_from_goal
from .loop import POLL_SECONDS, run


def main(argv: list[str] | None = None) -> int:
    load_env()
    p = argparse.ArgumentParser(description="Hermes paper-trading worker")
    p.add_argument("--asset", help="override tickers from goal.yaml (comma-separated, e.g. AAPL,MSFT)")
    p.add_argument("--once", action="store_true", help="run a single tick and exit")
    p.add_argument("--poll", type=int, default=POLL_SECONDS, help="seconds between ticks (default 60)")
    args = p.parse_args(argv)

    mode = os.environ.get("HERMES_TRADING_MODE", "paper").lower()
    if mode != "paper":
        print(f"HERMES_TRADING_MODE={mode!r}: only paper trading is implemented. No live broker is wired up.", file=sys.stderr)
        return 2

    print("Booting hermes-trading worker", flush=True)
    seeded = seed_state()
    if seeded:
        print(f"Seeded state from image: {', '.join(seeded)}", flush=True)

    goal = load_yaml(GOAL_PATH)
    tickers = [t.strip() for t in args.asset.split(",") if t.strip()] if args.asset else tickers_from_goal(goal)
    if not tickers:
        print("No tickers: add buckets to state/goal.yaml or pass --asset.", file=sys.stderr)
        return 1

    try:
        return asyncio.run(run(tickers, once=args.once, poll_seconds=args.poll))
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
