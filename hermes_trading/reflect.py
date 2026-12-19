"""Reflection cycle: look at recent closed trades, change exactly ONE strategy variable.

  uv run python -m hermes_trading.reflect --fallback   # deterministic rule (before Hermes)
  uv run python -m hermes_trading.reflect --hermes     # ask Hermes for the hypothesis

Runs only once `reflection_every` new trades have closed since the last reflection
(override with --force). Every change: version bump, prior strategy saved to
state/history/v{NNNN}.yaml, hypothesis appended to state/hypotheses.jsonl.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import subprocess
import sys
from typing import Any

from .common import (
    GOAL_PATH,
    HISTORY_DIR,
    HYPOTHESES_PATH,
    PORTFOLIO_PATH,
    STRATEGY_PATH,
    TRADES_PATH,
    append_jsonl,
    closed_trades,
    load_env,
    load_yaml,
    now_iso,
    read_json,
    read_jsonl,
    save_yaml,
    write_json,
)
from .score import metrics, score

# Variables a reflection may change, with hard bounds so no hypothesis can wreck the book.
ALLOWED: dict[str, tuple[float, float]] = {
    "entry.threshold": (10, 50),
    "exit.threshold": (50, 90),
    "stop_loss_pct": (0.3, 10.0),
    "position_size_r": (0.1, 2.0),
}
HERMES_WINDOW = 25


def _get(d: dict, path: str) -> Any:
    for part in path.split("."):
        d = d[part]
    return d


def _set(d: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    for part in parts[:-1]:
        d = d.setdefault(part, {})
    d[parts[-1]] = value


def _starting_equity() -> float:
    return float((read_json(PORTFOLIO_PATH) or {}).get("starting_equity", 100_000))


def _new_trades_since_last_reflection() -> tuple[list[dict], int]:
    closed = closed_trades(read_jsonl(TRADES_PATH))
    hyps = read_jsonl(HYPOTHESES_PATH)
    last_mark = int(hyps[-1].get("closed_trades_total", 0)) if hyps else 0
    return closed[last_mark:], len(closed)


def fallback_hypothesis(m: dict[str, Any], goal: dict[str, Any], strategy: dict[str, Any]) -> dict[str, Any] | None:
    """Drawdown is checked first: protecting capital beats chasing return. One variable only."""
    if m["max_drawdown"] > float(goal["max_drawdown"]):
        old = float(strategy["stop_loss_pct"])
        return {"variable": "stop_loss_pct", "new_value": round(old - 0.2, 2),
                "rationale": f"drawdown {m['max_drawdown']:.2%} > max {goal['max_drawdown']:.0%}: tighten stop by 0.2"}
    target = float(goal["target_return_30d"]) * m["days"] / 30
    if m["realised_return"] < target:
        old = float(strategy["entry"]["threshold"])
        return {"variable": "entry.threshold", "new_value": old + 2,
                "rationale": f"return {m['realised_return']:.2%} < pro-rated target {target:.2%}: loosen RSI entry by 2"}
    return None


def hermes_hypothesis(window: list[dict], m: dict[str, Any], goal: dict[str, Any], strategy: dict[str, Any]) -> dict[str, Any]:
    slim = [{k: t.get(k) for k in ("ticker", "bucket", "entry_rsi", "exit_rsi", "return_pct", "pnl", "reason", "entry_time", "ts")} for t in window]
    prompt = (
        "You are the reflection step of a paper-trading agent. Propose exactly ONE change to the strategy.\n"
        f"Allowed variables and bounds: {json.dumps(ALLOWED)}\n\n"
        f"Goal:\n{json.dumps(goal, indent=1)}\n\nCurrent strategy:\n{json.dumps(strategy, indent=1)}\n\n"
        f"Metrics for the trades since last reflection:\n{json.dumps(m, indent=1)}\n\n"
        f"Last {len(slim)} closed trades:\n{json.dumps(slim, indent=1)}\n\n"
        'Reply with ONLY a JSON object: {"variable": "<one allowed variable>", "new_value": <number>, "rationale": "<one sentence>"}'
    )
    cmd = shlex.split(os.environ.get("HERMES_CMD", "hermes chat -q"), posix=os.name != "nt") + [prompt]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=600, encoding="utf-8")
    except FileNotFoundError:
        raise SystemExit(f"'{cmd[0]}' not found. Install Hermes (Phase 6) or use --fallback.")
    if out.returncode != 0:
        raise SystemExit(f"Hermes exited {out.returncode}: {out.stderr[-500:]}")
    match = re.search(r"\{[^{}]*\"variable\"[^{}]*\}", out.stdout, re.S)
    if not match:
        raise SystemExit(f"No JSON hypothesis in Hermes output:\n{out.stdout[-1000:]}")
    return json.loads(match.group(0))


def apply(hyp: dict[str, Any], strategy: dict[str, Any]) -> dict[str, Any]:
    var = hyp.get("variable")
    if var not in ALLOWED:
        raise SystemExit(f"Rejected hypothesis: {var!r} is not one of {list(ALLOWED)}")
    lo, hi = ALLOWED[var]
    value = float(hyp["new_value"])
    clamped = max(lo, min(hi, value))
    new = copy.deepcopy(strategy)
    _set(new, var, int(clamped) if var.endswith("threshold") else round(clamped, 2))
    return new


PENDING_PATH = HISTORY_DIR.parent / "pending_hypothesis.json"


def _hold_reason(m: dict[str, Any], goal: dict[str, Any]) -> str:
    """Say which goals the window actually met, instead of assuming all of them."""
    if not m or not m.get("n_trades"):
        return "No closed trades in the window."
    target = float(goal.get("target_return_30d", 0)) * float(m.get("days", 0)) / 30
    max_dd, min_sharpe = float(goal.get("max_drawdown", 0)), float(goal.get("min_sharpe", 0))
    checks = {
        "return": (m["realised_return"] >= target, f"return {m['realised_return']:+.2%} vs pro-rated target {target:+.2%}"),
        "drawdown": (m["max_drawdown"] <= max_dd, f"max DD {m['max_drawdown']:.2%} vs limit {max_dd:.0%}"),
        "Sharpe": (m["sharpe"] >= min_sharpe, f"Sharpe {m['sharpe']:.2f} vs min {min_sharpe:g}"),
    }
    detail = "; ".join(f"{text} ({'met' if ok else 'MISSED'})" for ok, text in checks.values())
    missed = [name for name, (ok, _) in checks.items() if not ok]
    head = "All goals met." if not missed else f"Goals missed: {', '.join(missed)}."
    return f"{head} {detail}"


def commit(hyp: dict[str, Any] | None, strategy: dict[str, Any], base: dict[str, Any], dry_run: bool = False) -> str:
    """Apply one hypothesis with full bookkeeping. Returns a one-line summary."""
    if hyp is None:
        reason = _hold_reason(base.get("metrics") or {}, load_yaml(GOAL_PATH))
        if not dry_run:
            append_jsonl(HYPOTHESES_PATH, {**base, "from_version": strategy["version"], "to_version": strategy["version"],
                                           "variable": None, "rationale": reason})
        return f"No change proposed: holding v{strategy['version']}. {reason}"
    new = apply(hyp, strategy)
    var = hyp["variable"]
    old_v, new_v = _get(strategy, var), _get(new, var)
    if old_v == new_v:
        return f"Hypothesis leaves {var} at {old_v} (no change or hit its bound)."
    old_version = str(strategy["version"])
    new_version = f"{int(old_version) + 1:02d}"
    new["version"] = new_version
    msg = f"v{old_version} -> v{new_version}: {var} {old_v} -> {new_v}  ({hyp.get('rationale', '')})"
    if dry_run:
        return msg
    save_yaml(HISTORY_DIR / f"v{int(old_version):04d}.yaml", strategy)
    save_yaml(STRATEGY_PATH, new)
    extra = {k: hyp[k] for k in ("prediction", "alternatives") if k in hyp}
    append_jsonl(HYPOTHESES_PATH, {**base, "from_version": old_version, "to_version": new_version, "variable": var,
                                   "old_value": old_v, "new_value": new_v, "rationale": hyp.get("rationale"), **extra})
    # A new strategy version lifts a drawdown halt and resets the high-water mark.
    pf = read_json(PORTFOLIO_PATH)
    if pf and pf.get("risk_halt"):
        pf["risk_halt"] = False
        pf["peak_equity"] = float(pf["cash"]) + sum(p["qty"] * p["last_price"] for p in pf["positions"].values())
        write_json(PORTFOLIO_PATH, pf)
        msg += " | drawdown halt lifted"
    return msg


def status() -> dict[str, Any]:
    """Everything an outside reflector (Hermes) needs, as one JSON document."""
    goal, strategy = load_yaml(GOAL_PATH), load_yaml(STRATEGY_PATH)
    new_trades, total_closed = _new_trades_since_last_reflection()
    every = int(goal.get("reflection_every", 20))
    start_eq = _starting_equity()
    slim = [{k: t.get(k) for k in ("ticker", "bucket", "entry_rsi", "exit_rsi", "return_pct", "pnl", "reason",
                                    "entry_time", "ts", "strategy_version")} for t in new_trades[-HERMES_WINDOW:]]
    hyps = read_jsonl(HYPOTHESES_PATH)
    return {
        "reflection_due": len(new_trades) >= every,
        "closed_since_last_reflection": len(new_trades),
        "reflection_every": every,
        "closed_trades_total": total_closed,
        "metrics": metrics(new_trades, goal, start_eq),
        "score": score(new_trades, goal, start_eq),
        "goal": goal,
        "strategy": strategy,
        "allowed_variables": {k: list(v) for k, v in ALLOWED.items()},
        "recent_trades": slim,
        "last_hypotheses": hyps[-3:],
        "pending_hypothesis_waiting": PENDING_PATH.exists(),
    }


def apply_pending(force: bool = False) -> str | None:
    """Apply state/pending_hypothesis.json (dropped there by Hermes) if a reflection is due. Called by the loop."""
    if not PENDING_PATH.exists():
        return None
    try:
        hyp = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        PENDING_PATH.rename(PENDING_PATH.with_suffix(".rejected.json"))
        return f"pending hypothesis rejected: unreadable JSON ({e})"
    st = status()
    if not (st["reflection_due"] or force or hyp.get("force")):
        return None  # keep it waiting until enough trades have closed
    base = {"ts": now_iso(), "mode": "hermes", "metrics": st["metrics"], "score": st["score"],
            "closed_trades_total": st["closed_trades_total"]}
    try:
        msg = commit(hyp, load_yaml(STRATEGY_PATH), base)
    except (SystemExit, KeyError, ValueError, TypeError) as e:  # bad variable or value
        PENDING_PATH.rename(PENDING_PATH.with_suffix(".rejected.json"))
        return f"pending hypothesis rejected: {e}"
    PENDING_PATH.unlink(missing_ok=True)
    return msg


def main(argv: list[str] | None = None) -> int:
    load_env()
    p = argparse.ArgumentParser(description="Reflect on recent trades and change one strategy variable")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fallback", action="store_true", help="deterministic rule")
    mode.add_argument("--hermes", action="store_true", help="ask the local `hermes` command for the hypothesis")
    mode.add_argument("--status", action="store_true", help="print a JSON status report for an outside reflector")
    mode.add_argument("--apply-pending", action="store_true", help="apply state/pending_hypothesis.json now")
    p.add_argument("--force", action="store_true", help="reflect even if fewer than reflection_every trades closed")
    p.add_argument("--dry-run", action="store_true", help="print the change without writing anything")
    args = p.parse_args(argv)

    if args.status:
        print(json.dumps(status(), indent=1, default=str))
        return 0
    if args.apply_pending:
        print(apply_pending(force=args.force) or "Nothing applied (no pending hypothesis, or reflection not due yet).")
        return 0

    goal, strategy = load_yaml(GOAL_PATH), load_yaml(STRATEGY_PATH)
    new_trades, total_closed = _new_trades_since_last_reflection()
    every = int(goal.get("reflection_every", 20))
    if len(new_trades) < every and not args.force:
        print(f"{len(new_trades)}/{every} closed trades since last reflection. Not reflecting yet (use --force to override).")
        return 0
    if not new_trades:
        print("No closed trades to reflect on.")
        return 0

    start_eq = _starting_equity()
    m = metrics(new_trades, goal, start_eq)
    s = score(new_trades, goal, start_eq)
    print(f"Window: {m['n_trades']} trades over {m['days']}d | return {m['realised_return']:+.2%} | "
          f"maxDD {m['max_drawdown']:.2%} | Sharpe {m['sharpe']:.2f} | win {m['win_rate']:.0%} | score {s:+.3f}")

    hyp = (hermes_hypothesis(new_trades[-HERMES_WINDOW:], m, goal, strategy) if args.hermes
           else fallback_hypothesis(m, goal, strategy))
    base = {"ts": now_iso(), "mode": "hermes" if args.hermes else "fallback", "metrics": m, "score": s,
            "closed_trades_total": total_closed}
    print(commit(hyp, strategy, base, dry_run=args.dry_run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
