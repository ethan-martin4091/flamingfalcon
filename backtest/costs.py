"""Trading-cost views and the buy-and-hold benchmark.

The simulation itself fills at bar close +/- 5 bps slippage (as the live PaperBroker does).
From each closed trade this module derives three versions of its P&L:

  gross            fills at the bar close, no costs at all
  after_slippage   what the simulation booked (close +/- 5 bps)
  after_all        after_slippage minus half the quoted bid/ask spread on entry and on exit

Spreads are NOT in the IEX bar data, so they are an assumption: a typical quoted NBBO spread per
ticker in bps, with a one-cent floor (a $12 stock can't quote tighter than $0.01 = 8 bps).
`SPREAD_MULT` scales them all for a sensitivity check. Costs are applied after the fact, so they do
not change which trades happened (sizing, drawdown halts); for these small costs that's negligible.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from hermes_trading.score import metrics, score

SLIPPAGE_BPS = 5.0

# Typical full quoted spread in bps for each ticker (estimate; liquid ETFs/megacaps tightest).
TYPICAL_SPREAD_BPS = {
    "SPY": 0.3, "QQQ": 0.3, "IWM": 0.5, "SMH": 1.0, "XLE": 2.0,
    "NVDA": 0.6, "AAPL": 0.5, "MSFT": 0.5, "AMZN": 0.5, "GOOGL": 0.6,
    "AMD": 1.0, "AVGO": 1.0, "MU": 1.0, "CRWD": 2.0, "PANW": 2.0,
    "JPM": 1.0, "XOM": 1.0, "CAT": 2.0, "GEV": 4.0, "WMT": 1.0,
    "TSLA": 0.5, "PLTR": 1.0, "DELL": 2.0, "MRNA": 3.0, "SOFI": 1.0,
}
DEFAULT_SPREAD_BPS = 3.0
SPREAD_MULT = 1.0


def half_spread(ticker: str, price: float) -> float:
    """Half the quoted spread as a fraction of price (one-cent tick floor)."""
    full_bps = max(TYPICAL_SPREAD_BPS.get(ticker, DEFAULT_SPREAD_BPS) * SPREAD_MULT, 0.01 / price * 1e4)
    return full_bps / 2 / 1e4


def cost_views(trades: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Closed trades with pnl recomputed as gross / after_slippage / after_all."""
    s = SLIPPAGE_BPS / 1e4
    views: dict[str, list[dict[str, Any]]] = {"gross": [], "after_slippage": [], "after_all": []}
    for t in trades:
        if t.get("event") != "close":
            continue
        qty = float(t["qty"])
        entry_close = float(t["entry_price"]) / (1 + s)
        exit_close = float(t["exit_price"]) / (1 - s)
        gross = qty * (exit_close - entry_close)
        booked = float(t["pnl"])
        spread = qty * (entry_close * half_spread(t["ticker"], entry_close) + exit_close * half_spread(t["ticker"], exit_close))
        views["gross"].append({**t, "pnl": gross})
        views["after_slippage"].append({**t, "pnl": booked})
        views["after_all"].append({**t, "pnl": booked - spread})
    return views


def strategy_costs(trades: list[dict[str, Any]], goal: dict[str, Any], start_eq: float) -> dict[str, Any]:
    out = {}
    for name, view in cost_views(trades).items():
        m = metrics(view, goal, start_eq)
        out[name] = {"return": m["realised_return"], "max_drawdown": m["max_drawdown"], "sharpe": m["sharpe"],
                     "win_rate": m["win_rate"], "score": score(view, goal, start_eq), "pnl": sum(t["pnl"] for t in view)}
    out["cost_dollars"] = {"slippage": out["gross"]["pnl"] - out["after_slippage"]["pnl"],
                           "spread": out["after_slippage"]["pnl"] - out["after_all"]["pnl"]}
    return out


def _daily_closes(df: pd.DataFrame) -> pd.Series:
    local = df.index.tz_convert("America/New_York")
    return df["c"].groupby(local.date).last()


def buy_and_hold(bars: dict[str, pd.DataFrame], tickers: list[str], start: str, end: str,
                 capital: float = 100_000.0) -> dict[str, Any]:
    """Equal-weight buy at the first regular-hours close on/after `start`, sell at the last close before `end`."""
    lo, hi = pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC")
    s = SLIPPAGE_BPS / 1e4
    per = capital / len(tickers)
    daily, entry, exit_, shares = {}, {}, {}, {}
    for t in tickers:
        df = bars[t]
        df = df[(df.index >= lo) & (df.index < hi)]
        if df.empty:
            continue
        entry[t], exit_[t] = float(df["c"].iloc[0]), float(df["c"].iloc[-1])
        shares[t] = per / entry[t]
        daily[t] = _daily_closes(df)
    held = list(shares)
    values = pd.DataFrame(daily).sort_index().ffill()
    values = (values[held] * pd.Series(shares)).sum(axis=1)

    gross_end = sum(shares[t] * exit_[t] for t in held)
    cost_slip = sum(shares[t] * (entry[t] + exit_[t]) * s for t in held)
    cost_spread = sum(shares[t] * (entry[t] * half_spread(t, entry[t]) + exit_[t] * half_spread(t, exit_[t])) for t in held)
    invested = per * len(held)

    curve = values.to_numpy()
    dd = float(np.max(1 - curve / np.maximum.accumulate(curve))) if len(curve) else 0.0
    rets = pd.Series(curve).pct_change().dropna()
    sharpe = float(rets.mean() / rets.std(ddof=1) * np.sqrt(252)) if len(rets) > 2 and rets.std(ddof=1) > 0 else 0.0
    return {
        "tickers": len(held),
        "return": {"gross": gross_end / invested - 1,
                   "after_slippage": (gross_end - cost_slip) / invested - 1,
                   "after_all": (gross_end - cost_slip - cost_spread) / invested - 1},
        "max_drawdown": dd,
        "sharpe": sharpe,
    }
