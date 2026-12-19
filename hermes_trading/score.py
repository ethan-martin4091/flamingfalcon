"""Score closed trades against goal.yaml: a single number in [-1, +1].

Composite of three components, each mapped to [-1, +1]:
  return   (40%) realised return vs target_return_30d, pro-rated to the window length
  drawdown (30%) +1 at zero drawdown, 0 at half of max_drawdown, -1 at or beyond max
  sharpe   (30%) Sharpe / min_sharpe, clipped
If realised return falls below `failure_below`, the score is -1 regardless.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

import numpy as np

from .common import closed_trades

W_RETURN, W_DRAWDOWN, W_SHARPE = 0.4, 0.3, 0.3


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def metrics(trades: list[dict[str, Any]], goal: dict[str, Any], starting_equity: float = 100_000.0) -> dict[str, Any]:
    closed = sorted(closed_trades(trades), key=lambda t: t["ts"])
    if not closed:
        return {"n_trades": 0, "realised_return": 0.0, "max_drawdown": 0.0, "sharpe": 0.0, "days": 0.0, "win_rate": 0.0}

    pnls = np.array([float(t["pnl"]) for t in closed])
    equity = starting_equity + np.cumsum(pnls)
    curve = np.concatenate([[starting_equity], equity])
    peaks = np.maximum.accumulate(curve)
    max_dd = float(np.max(1 - curve / peaks))

    # Daily Sharpe from P&L grouped by exit date, annualised with 252 trading days.
    daily: dict[str, float] = {}
    for t in closed:
        daily[t["ts"][:10]] = daily.get(t["ts"][:10], 0.0) + float(t["pnl"])
    daily_ret = np.array(list(daily.values())) / starting_equity
    sharpe = 0.0
    if len(daily_ret) >= 2 and daily_ret.std(ddof=1) > 0:
        sharpe = float(daily_ret.mean() / daily_ret.std(ddof=1) * math.sqrt(252))

    start = datetime.fromisoformat(closed[0].get("entry_time") or closed[0]["ts"])
    end = datetime.fromisoformat(closed[-1]["ts"])
    days = max((end - start).total_seconds() / 86400, 1.0)

    return {
        "n_trades": len(closed),
        "realised_return": float(pnls.sum() / starting_equity),
        "max_drawdown": max_dd,
        "sharpe": sharpe,
        "days": round(days, 2),
        "win_rate": float((pnls > 0).mean()),
    }


def score(trades: list[dict[str, Any]], goal: dict[str, Any], starting_equity: float = 100_000.0) -> float:
    m = metrics(trades, goal, starting_equity)
    if m["n_trades"] == 0:
        return 0.0
    if m["realised_return"] < float(goal.get("failure_below", -1.0)):
        return -1.0

    target = float(goal.get("target_return_30d", 0.05)) * m["days"] / 30
    max_dd = float(goal.get("max_drawdown", 0.1))
    min_sharpe = float(goal.get("min_sharpe", 1.0))

    r = _clip(m["realised_return"] / target) if target > 0 else 0.0
    d = _clip(1 - 2 * m["max_drawdown"] / max_dd) if max_dd > 0 else 0.0
    s = _clip(m["sharpe"] / min_sharpe) if min_sharpe > 0 else 0.0
    return round(_clip(W_RETURN * r + W_DRAWDOWN * d + W_SHARPE * s), 4)
