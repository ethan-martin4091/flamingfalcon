"""Train / test backtest of the Hermes worker.

  uv run python -m backtest.run                       # fallback reflector (default)
  uv run python -m backtest.run --reflector hermes    # ask the local `hermes` for each reflection

Last 12 months (ending yesterday), split 9 months train / 3 months test:
  train_v01    v01 strategy, never changes                 (baseline)
  train_tuned  v01 + a reflection every 20 closed trades    (produces the tuned strategy)
  test_v01     v01 strategy on the test months
  test_tuned   the final tuned strategy, frozen, on the test months (no reflection)

Outputs: backtest/runs/<timestamp>-<reflector>/{<run>/..., report.md, report.json}.
Reads ../state/goal.yaml and ../state/strategy.yaml (read-only); never writes ../state or the cloud.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import yaml

from hermes_trading.common import load_env, load_yaml, tickers_from_goal

from .data import load_bars

PROJECT = Path(__file__).resolve().parent.parent
LIVE_STATE = PROJECT / "state"
RUNS = Path(__file__).resolve().parent / "runs"
REFLECT_TRADES, REFLECT_DAYS = 150, 7.0  # backtest reflection window (overridable with --reflect-trades/--reflect-days)


def months_back(d: date, n: int) -> date:
    return (pd.Timestamp(d) - pd.DateOffset(months=n)).date()


def launch(label: str, out: Path, start: date, end: date, warmup: date, strategy: Path, reflect: str,
           fallback_rules: str = "stop_only") -> subprocess.Popen:
    cmd = [sys.executable, "-m", "backtest.engine", "--home", str(out / label), "--label", label,
           "--start", str(start), "--end", str(end), "--warmup-start", str(warmup),
           "--goal", str(out / "inputs" / "goal.yaml"), "--strategy", str(strategy), "--reflect", reflect,
           "--fallback-rules", fallback_rules, "--reflect-trades", str(REFLECT_TRADES), "--reflect-days", str(REFLECT_DAYS)]
    log = open(out / f"{label}.log", "w", encoding="utf-8")
    return subprocess.Popen(cmd, cwd=PROJECT, stdout=log, stderr=subprocess.STDOUT)


def wait(procs: dict[str, subprocess.Popen], out: Path) -> None:
    for label, p in procs.items():
        rc = p.wait()
        if rc != 0:
            tail = (out / f"{label}.log").read_text(encoding="utf-8")[-2000:]
            raise SystemExit(f"run {label} failed (exit {rc}):\n{tail}")
        print(f"  ✓ {label}")


def pct(x: float) -> str:
    return f"{x:+.2%}"


def report(out: Path, goal: dict, periods: dict, reflector: str, threshold_rule: str) -> str:
    from hermes_trading.common import read_jsonl

    from . import costs
    from .data import load_bars, regular_hours

    s = {k: json.loads((out / k / "summary.json").read_text(encoding="utf-8")) for k in
         ("train_v01", "train_tuned", "test_v01", "test_tuned")}
    for k in s:
        s[k]["costs"] = costs.strategy_costs(read_jsonl(out / k / "state" / "trades.jsonl"), goal, 100_000.0)
    v01 = load_yaml(out / "inputs" / "strategy.yaml")
    tuned = s["train_tuned"]["final_strategy"]

    tickers = tickers_from_goal(goal)
    first, last = periods["train"][0], periods["test"][1]
    bars = {t: regular_hours(df) for t, df in load_bars(tickers, "5Min", str(date.fromisoformat(first) - timedelta(days=10)),
                                                         last).items()}
    bench = {}
    for name, (a, b) in periods.items():
        bench[name] = {"Buy & hold · 25 tickers (equal weight)": costs.buy_and_hold(bars, tickers, a, b),
                       "Buy & hold · SPY": costs.buy_and_hold(bars, ["SPY"], a, b)}

    def diff(a: dict, b: dict, prefix: str = "") -> list[str]:
        rows = []
        for k in sorted(set(a) | set(b)):
            if k == "version":
                continue
            va, vb = a.get(k), b.get(k)
            if isinstance(va, dict) or isinstance(vb, dict):
                rows += diff(va or {}, vb or {}, f"{prefix}{k}.")
            elif va != vb:
                rows.append(f"| `{prefix}{k}` | {va} | {vb} |")
        return rows

    def strat_row(name: str, x: dict) -> str:
        c = x["costs"]
        return (f"| {name} | {x['metrics']['n_trades']} | {pct(c['gross']['return'])} | {pct(c['after_slippage']['return'])} | "
                f"**{pct(c['after_all']['return'])}** | {c['after_all']['max_drawdown']:.2%} | {c['after_all']['sharpe']:.2f} | "
                f"{c['after_all']['win_rate']:.0%} | {c['after_all']['score']:+.3f} | v{x['final_strategy'].get('version')} |")

    def bench_row(name: str, b: dict) -> str:
        r = b["return"]
        return (f"| {name} | 1 buy + 1 sell each | {pct(r['gross'])} | {pct(r['after_slippage'])} | **{pct(r['after_all'])}** | "
                f"{b['max_drawdown']:.2%} | {b['sharpe']:.2f} | – | – | – |")

    head = ["| Run | Trades | Return, no costs | After slippage | After slippage + spread | Max DD | Sharpe | Win | Score | Strategy |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    lines = [
        f"# Hermes worker backtest ({reflector} reflector, entry-threshold rule {threshold_rule})",
        "",
        f"Train: {periods['train'][0]} to {periods['train'][1]} · Test: {periods['test'][0]} to {periods['test'][1]} · "
        "5-min IEX bars, regular hours, $100k simulated sleeve",
        f"Goal: +{goal['target_return_30d']:.0%} / 30d · max DD {goal['max_drawdown']:.0%} · Sharpe ≥ {goal['min_sharpe']} · "
        f"backtest reflects every {REFLECT_TRADES} trades or {REFLECT_DAYS:g} days, whichever first",
        f"Costs: slippage {costs.SLIPPAGE_BPS:g} bps per side (simulated) · spread = half the typical quoted spread per side "
        "(estimated per ticker, 1-cent floor). Max DD / Sharpe / Score are after all costs; benchmark DD/Sharpe from daily closes.",
        "",
        "## Train period",
        "",
        *head,
        strat_row("Strategy v01", s["train_v01"]),
        strat_row("Strategy tuned (reflecting)", s["train_tuned"]),
        *[bench_row(k, v) for k, v in bench["train"].items()],
        "",
        "## Test period",
        "",
        *head,
        strat_row("Strategy v01", s["test_v01"]),
        strat_row("Strategy tuned (frozen)", s["test_tuned"]),
        *[bench_row(k, v) for k, v in bench["test"].items()],
        "",
        "## Cost drag (dollars on $100k)",
        "",
        "| Run | Slippage | Spread | Total |",
        "|---|---|---|---|",
        *[f"| {k} | {v['costs']['cost_dollars']['slippage']:,.0f} | {v['costs']['cost_dollars']['spread']:,.0f} | "
          f"{sum(v['costs']['cost_dollars'].values()):,.0f} |" for k, v in s.items()],
        "",
        f"## Tuned strategy (v01 → v{tuned.get('version')})",
        "",
        "| Variable | v01 | Tuned |",
        "|---|---|---|",
        *(diff(v01, tuned) or ["| (no change) | | |"]),
        "",
        "## Reflections during training",
        "",
        *([f"- {r}" for r in s["train_tuned"]["reflections"]] or ["- none"]),
        "",
        "## Exit reasons",
        "",
        *[f"- **{k}**: {v['exit_reasons']}" for k, v in s.items()],
        "",
        "## Per bucket (test period, after slippage)",
        "",
        "| Bucket | v01 trades | v01 win | v01 P&L | tuned trades | tuned win | tuned P&L |",
        "|---|---|---|---|---|---|---|",
    ]
    for b in goal["buckets"]:
        a, t = s["test_v01"]["per_bucket"].get(b, {}), s["test_tuned"]["per_bucket"].get(b, {})
        wr = lambda x: f"{x['wins'] / x['trades']:.0%}" if x.get("trades") else "–"
        lines.append(f"| {b} | {a.get('trades', 0)} | {wr(a)} | {a.get('pnl', 0):+,.0f} | "
                     f"{t.get('trades', 0)} | {wr(t)} | {t.get('pnl', 0):+,.0f} |")
    cov = s["train_v01"]["bar_coverage"]
    thin = sorted(cov.items(), key=lambda kv: kv[1])[:6]
    halts = {k: v["halted_at"] for k, v in s.items() if v["halted_at"]}
    lines += [
        "",
        "## Data notes",
        "",
        "- IEX bar coverage (share of regular-hours 5-min slots with a bar, train): lowest "
        + ", ".join(f"{t} {c:.0%}" for t, c in thin),
        f"- Drawdown halts: {halts or 'none'}",
        "- News and sentiment are not replayed (no history), so they played no part; the live worker only logs them.",
        "- Open positions at the end of each run are closed at the last price (`end_of_backtest`).",
        "- Spreads are estimates (IEX bars carry no quotes); see backtest/costs.py.",
    ]
    text = "\n".join(lines) + "\n"
    (out / "report.md").write_text(text, encoding="utf-8")
    (out / "report.json").write_text(json.dumps({"runs": s, "benchmarks": bench}, indent=1, default=str), encoding="utf-8")
    return text


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Train/test backtest of the Hermes worker")
    p.add_argument("--reflector", choices=["fallback", "hermes"], default="fallback")
    p.add_argument("--months", type=int, default=12)
    p.add_argument("--train-months", type=int, default=9)
    p.add_argument("--end", help="exclusive end date (default: today)")
    p.add_argument("--refresh-data", action="store_true")
    p.add_argument("--reflect-trades", type=int, default=150)
    p.add_argument("--reflect-days", type=float, default=7.0)
    p.add_argument("--threshold-rule", choices=["off", "on"], default="off",
                   help="fallback reflector's 'loosen entry.threshold by 2' rule (default off)")
    args = p.parse_args(argv)

    global REFLECT_TRADES, REFLECT_DAYS
    REFLECT_TRADES, REFLECT_DAYS = args.reflect_trades, args.reflect_days
    load_env(PROJECT / ".env")  # Alpaca data keys, read-only
    end = date.fromisoformat(args.end) if args.end else date.today()
    start = months_back(end, args.months)
    split = months_back(end, args.months - args.train_months)
    warmup = start - timedelta(days=10)
    periods = {"train": (start, split), "test": (split, end)}

    out = RUNS / f"{datetime.now():%Y%m%d-%H%M%S}-{args.reflector}-threshold-{args.threshold_rule}"
    rules = "all" if args.threshold_rule == "on" else "stop_only"
    (out / "inputs").mkdir(parents=True)
    for f in ("goal.yaml", "strategy.yaml"):  # snapshot the live inputs, read-only
        (out / "inputs" / f).write_bytes((LIVE_STATE / f).read_bytes())
    goal = load_yaml(out / "inputs" / "goal.yaml")
    tickers = tickers_from_goal(goal)

    print(f"Train {start} → {split} · Test {split} → {end} · {len(tickers)} tickers · output {out}")
    print("Loading bars (cached after the first download)…")
    load_bars(tickers, "5Min", str(warmup), str(end), refresh=args.refresh_data)
    load_bars(["SPY"], "1Day", str(warmup - timedelta(days=120)), str(end), refresh=args.refresh_data)

    v01 = out / "inputs" / "strategy.yaml"
    print("Phase 1: train_v01, train_tuned, test_v01 (parallel)…")
    wait({
        "train_v01": launch("train_v01", out, start, split, warmup, v01, "none"),
        "train_tuned": launch("train_tuned", out, start, split, warmup, v01, args.reflector, rules),
        "test_v01": launch("test_v01", out, split, end, split - timedelta(days=10), v01, "none"),
    }, out)

    tuned = out / "inputs" / "strategy_tuned.yaml"
    tuned.write_bytes((out / "train_tuned" / "state" / "strategy.yaml").read_bytes())
    print(f"Phase 2: test_tuned with frozen v{yaml.safe_load(tuned.read_text())['version']}…")
    wait({"test_tuned": launch("test_tuned", out, split, end, split - timedelta(days=10), tuned, "none")}, out)

    print()
    print(report(out, goal, {k: (str(a), str(b)) for k, (a, b) in periods.items()}, args.reflector, args.threshold_rule))
    print(f"Full report: {out / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
