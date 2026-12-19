"""One backtest run: replays cached 5-minute bars through the live worker's own Worker.tick().

  python -m backtest.engine --home RUN_DIR --start 2026-01-01 --end 2026-04-01 \
      --warmup-start 2025-12-20 --goal GOAL.yaml --strategy STRATEGY.yaml --reflect fallback

How it reuses the live code without changing it:
  * HERMES_TRADING_HOME points at RUN_DIR, so every state file (trades, portfolio, strategy,
    hypotheses, history) is written under RUN_DIR/state, never ../state.
  * BROKER=simulated forces the PaperBroker (5 bps slippage). No Alpaca keys reach this process.
  * The clock functions the worker, broker and reflection modules imported are swapped for a
    simulated clock, so cooldowns, freshness checks and trade timestamps are historical.
  * The worker's adapters are swapped for replay adapters that only ever see bars that have
    already closed at the simulated time (no lookahead).

Fill model: decisions are made at each bar's close and filled at that close +/- 5 bps (the same
"last price" rule the live worker uses). Stops are checked on bar closes, as live.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import shutil
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
PRICE_BARS = 200  # the live price adapter keeps the last 200 bars


def _prepare_home(home: Path, goal: Path, strategy: Path) -> None:
    state = home / "state"
    if state.exists():
        shutil.rmtree(state)
    (state / "history").mkdir(parents=True)
    shutil.copy(goal, state / "goal.yaml")
    shutil.copy(strategy, state / "strategy.yaml")
    (state / "trades.jsonl").touch()
    (state / "hypotheses.jsonl").touch()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--home", required=True)
    p.add_argument("--start", required=True, help="first simulated day (inclusive, YYYY-MM-DD)")
    p.add_argument("--end", required=True, help="last simulated day (exclusive)")
    p.add_argument("--warmup-start", required=True, help="bars from here are history only, for RSI warm-up")
    p.add_argument("--goal", required=True)
    p.add_argument("--strategy", required=True)
    p.add_argument("--reflect", choices=["none", "fallback", "hermes"], default="none")
    p.add_argument("--fallback-rules", choices=["all", "stop_only"], default="stop_only",
                   help="stop_only: the fallback may only tighten the stop (entry-threshold rule off)")
    p.add_argument("--reflect-trades", type=int, default=150, help="reflect after this many closed trades...")
    p.add_argument("--reflect-days", type=float, default=7, help="...or after this many days, whichever comes first")
    p.add_argument("--label", default="")
    args = p.parse_args(argv)

    home = Path(args.home).resolve()
    _prepare_home(home, Path(args.goal), Path(args.strategy))

    # --- isolate this process before importing the worker code ---------------------------
    os.environ["HERMES_TRADING_HOME"] = str(home)
    os.environ["BROKER"] = "simulated"
    os.environ["PAPER_SLIPPAGE_BPS"] = "5"
    os.environ["PAPER_STARTING_CASH"] = "100000"
    os.environ["HERMES_TRADING_MODE"] = "paper"
    if args.reflect == "hermes":  # one quiet answer per reflection, no multi-turn tool use
        os.environ["HERMES_CMD"] = "hermes chat -Q --oneshot --max-turns 1 -q"
    for k in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY", "MASSIVE_API_KEY", "ALPHA_VANTAGE_API_KEY", "NEWS_API_KEY"):
        os.environ.pop(k, None)

    import numpy as np
    import pandas as pd
    from rich.console import Console

    import hermes_trading.broker as broker_mod
    import hermes_trading.common as common
    import hermes_trading.loop as loop
    import hermes_trading.reflect as reflect
    from hermes_trading.common import GOAL_PATH, STATE, TRADES_PATH, load_yaml, read_jsonl, tickers_from_goal
    from hermes_trading.score import metrics, score

    from .data import load_bars, regular_hours

    assert STATE == home / "state", f"state dir not isolated: {STATE}"

    # --- simulated clock -------------------------------------------------------------------
    sim = {"now": datetime(2000, 1, 1, tzinfo=timezone.utc)}

    def now_utc() -> datetime:
        return sim["now"]

    def now_iso() -> str:
        return sim["now"].isoformat(timespec="seconds")

    for mod in (common, broker_mod, loop, reflect):
        for name, fn in (("now_utc", now_utc), ("now_iso", now_iso)):
            if hasattr(mod, name):
                setattr(mod, name, fn)
    loop.console = Console(quiet=True)

    # Windows: antivirus / the search indexer can briefly lock a file the worker just wrote, and the
    # backtest saves state thousands of times. Retry the atomic rename instead of crashing.
    _orig_atomic_write = common._atomic_write

    def _atomic_write_retry(path, text):
        import time as _time
        for attempt in range(20):
            try:
                return _orig_atomic_write(path, text)
            except PermissionError:
                _time.sleep(0.05 * (attempt + 1))
        return _orig_atomic_write(path, text)

    common._atomic_write = _atomic_write_retry

    # Optionally switch off the fallback's "loosen entry.threshold by 2" rule (backtest only).
    if args.fallback_rules == "stop_only":
        _orig_fallback = reflect.fallback_hypothesis

        def _stop_only(m, goal, strategy):
            hyp = _orig_fallback(m, goal, strategy)
            return hyp if hyp and hyp["variable"] == "stop_loss_pct" else None

        reflect.fallback_hypothesis = _stop_only

    # --- data --------------------------------------------------------------------------------
    goal = load_yaml(GOAL_PATH)
    tickers = tickers_from_goal(goal)
    bars = {t: regular_hours(df) for t, df in load_bars(tickers, "5Min", args.warmup_start, args.end).items()}
    spy_daily = load_bars(["SPY"], "1Day", (pd.Timestamp(args.warmup_start) - pd.Timedelta(days=120)).strftime("%Y-%m-%d"),
                          args.end)["SPY"]

    series = {}
    for t, df in bars.items():
        if df.empty:
            continue
        series[t] = (df.index.as_unit("ns").asi8, df["c"].to_numpy(dtype="float64"))  # pandas 3 defaults to us

    start_ts, end_ts = pd.Timestamp(args.start, tz="UTC"), pd.Timestamp(args.end, tz="UTC")
    all_times = sorted({int(x) for t, (ts, _) in series.items() for x in ts if start_ts.value <= x < end_ts.value})

    # macro regime per New York date, from daily SPY closes strictly before that date
    spy_closes = spy_daily["c"] if not spy_daily.empty else pd.Series(dtype=float)
    spy_dates = spy_closes.index.tz_convert("America/New_York").date if len(spy_closes) else []
    regime_cache: dict = {}

    def regime_for(day) -> dict:
        if day not in regime_cache:
            prior = spy_closes[[d < day for d in spy_dates]] if len(spy_closes) else spy_closes
            if len(prior) >= 50:
                close, sma = float(prior.iloc[-1]), float(prior.tail(50).mean())
                regime = "risk_off" if close < sma * 0.97 else "risk_on" if close > sma else "neutral"
            else:
                close, sma, regime = None, None, "neutral"
            regime_cache[day] = {"schema_version": 1, "source": "backtest", "fetched_at": None, "vix": None,
                                 "us10y_yield": None, "spy_close": close, "spy_sma50": sma, "regime": regime}
        return regime_cache[day]

    current: dict = {}

    async def price_fetch() -> dict:
        return current["price"]

    async def macro_fetch() -> dict:
        return current["macro"]

    async def news_fetch() -> dict:
        return {"schema_version": 1, "source": "backtest", "fetched_at": None, "headlines": {}}

    async def sentiment_fetch() -> dict:
        return {"schema_version": 1, "source": "backtest", "fetched_at": None, "enabled": False, "tickers": {}}

    worker = loop.Worker(tickers)
    assert isinstance(worker.broker, broker_mod.PaperBroker) and worker.broker.name == "simulated"
    worker.adapters = {
        "price": loop.Adapter("price", price_fetch, 1, ("bars", "fetched_at")),
        "macro": loop.Adapter("macro", macro_fetch, 1, ("regime", "vix"), critical=False),
        "news": loop.Adapter("news", news_fetch, 1, ("headlines",), critical=False),
        "sentiment": loop.Adapter("sentiment", sentiment_fetch, 1, ("enabled", "tickers"), critical=False),
    }

    # Backtest reflection window: every --reflect-trades closed trades or every --reflect-days, whichever first
    # (needs at least one closed trade). Overrides goal.yaml's reflection_every for this run only.
    every = args.reflect_trades
    window_days = timedelta(days=args.reflect_days)
    last_reflect_time = None
    closed_total, last_reflect_at = 0, 0
    trades_offset = 0
    equity_rows: list[tuple[str, float, float]] = []
    reflect_log: list[str] = []
    halted_at = None
    last_price: dict[str, float] = {}

    async def run_all() -> None:
        nonlocal closed_total, last_reflect_at, trades_offset, halted_at, last_reflect_time
        for i, T in enumerate(all_times):
            sim["now"] = datetime.fromtimestamp(T / 1e9, tz=timezone.utc) + timedelta(minutes=5)  # bar has closed
            payload = {}
            for t, (ts, closes) in series.items():
                idx = int(np.searchsorted(ts, T, side="right"))
                if idx == 0:
                    continue
                window = closes[max(0, idx - PRICE_BARS):idx]
                bar_time = datetime.fromtimestamp(ts[idx - 1] / 1e9, tz=timezone.utc).isoformat()
                payload[t] = {"time": [bar_time], "close": window.tolist()}
                last_price[t] = float(window[-1])
            current["price"] = {"schema_version": 1, "source": "backtest", "fetched_at": now_iso(),
                                "interval": "5m", "bars": payload}
            current["macro"] = regime_for(sim["now"].astimezone(NY).date())

            hb = await worker.tick()
            equity_rows.append((hb["ts"], hb["equity"], hb["drawdown"]))
            if hb["status"] == "halted_drawdown" and halted_at is None:
                halted_at = hb["ts"]

            # count newly closed trades without re-reading the whole log
            with open(TRADES_PATH, encoding="utf-8") as f:
                f.seek(trades_offset)
                chunk = f.read()
                trades_offset = f.tell()
            closed_total += chunk.count('"event": "close"')

            if last_reflect_time is None:
                last_reflect_time = sim["now"]
            since = closed_total - last_reflect_at
            due = since >= every or (since >= 1 and sim["now"] - last_reflect_time >= window_days)
            if args.reflect != "none" and due:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    reflect.main(["--hermes" if args.reflect == "hermes" else "--fallback", "--force"])
                last_reflect_at = closed_total
                last_reflect_time = sim["now"]
                reflect_log.append(f"{now_iso()} | {' | '.join(l for l in buf.getvalue().splitlines() if l.strip())}")

            if i % 2000 == 0:
                print(f"[{args.label}] {now_iso()[:10]} tick {i:,}/{len(all_times):,} equity {hb['equity']:,.0f} "
                      f"closed {closed_total} v{hb['strategy_version']}", flush=True)

    asyncio.run(run_all())

    # close anything still open at the last price so every trade is scored
    for t in list(worker.broker.positions):
        worker.broker.close(t, last_price.get(t, worker.broker.positions[t]["last_price"]), "end_of_backtest")
    worker.broker.save()

    # --- summary -----------------------------------------------------------------------------
    trades = read_jsonl(TRADES_PATH)
    closes = [t for t in trades if t.get("event") == "close"]
    start_eq = float(worker.broker.state["starting_equity"])
    m = metrics(trades, goal, start_eq)
    sc = score(trades, goal, start_eq)
    eq = np.array([e for _, e, _ in equity_rows]) if equity_rows else np.array([start_eq])
    curve = np.concatenate([[start_eq], eq])
    mtm_dd = float(np.max(1 - curve / np.maximum.accumulate(curve)))

    per_bucket: dict = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0})
    for c in closes:
        b = per_bucket[c.get("bucket") or "?"]
        b["trades"] += 1
        b["wins"] += int(c["pnl"] > 0)
        b["pnl"] = round(b["pnl"] + c["pnl"], 2)
    holds = [(datetime.fromisoformat(c["ts"]) - datetime.fromisoformat(c["entry_time"])).total_seconds() / 3600
             for c in closes if c.get("entry_time")]

    rth_days = len({datetime.fromtimestamp(T / 1e9, tz=timezone.utc).date() for T in all_times})
    coverage = {}
    for t in tickers:
        if t in series:
            ts = series[t][0]
            n = int(((ts >= start_ts.value) & (ts < end_ts.value)).sum())
        else:
            n = 0
        coverage[t] = round(n / max(1, rth_days * 78), 3)

    summary = {
        "label": args.label,
        "period": {"start": args.start, "end": args.end, "trading_days": rth_days, "ticks": len(all_times)},
        "reflect": args.reflect,
        "reflect_window": {"trades": args.reflect_trades, "days": args.reflect_days},
        "fallback_rules": args.fallback_rules if args.reflect == "fallback" else None,
        "metrics": m,
        "score": sc,
        "mtm_max_drawdown": round(mtm_dd, 4),
        "final_equity": round(float(curve[-1]), 2),
        "exit_reasons": dict(Counter(c["reason"] for c in closes)),
        "per_bucket": dict(per_bucket),
        "avg_hold_hours": round(float(np.mean(holds)), 2) if holds else None,
        "halted_at": halted_at,
        "reflections": reflect_log,
        "hypotheses": read_jsonl(home / "state" / "hypotheses.jsonl"),
        "final_strategy": load_yaml(home / "state" / "strategy.yaml"),
        "bar_coverage": coverage,
    }
    (home / "summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    pd.DataFrame(equity_rows, columns=["ts", "equity", "drawdown"]).to_csv(home / "equity.csv", index=False)
    print(f"[{args.label}] done: {m['n_trades']} trades, return {m['realised_return']:+.2%}, score {sc:+.3f}, "
          f"final v{summary['final_strategy'].get('version')}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
