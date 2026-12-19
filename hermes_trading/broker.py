"""Paper broker: simulated cash, positions and fills. Persists to state/portfolio.json.

There is deliberately no live broker here. Live trading would need a real broker
adapter and explicit opt-in; run.py refuses any mode other than `paper`.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Any

from .common import PORTFOLIO_PATH, TRADES_PATH, append_jsonl, now_iso, now_utc, read_json, write_json

COOLDOWN_MINUTES = 30  # after closing a ticker, wait before re-entering it


class PaperBroker:
    """Fully simulated fills at the data feed's price, plus slippage. Used when no Alpaca keys are set."""

    name = "simulated"

    def can_trade(self) -> bool:
        return True

    def reconcile(self) -> list[dict[str, Any]]:
        return []

    def can_enter(self, ticker: str) -> bool:
        return True

    def __init__(self) -> None:
        start = float(os.environ.get("PAPER_STARTING_CASH", "100000"))
        self.slippage = float(os.environ.get("PAPER_SLIPPAGE_BPS", "5")) / 10_000
        self.state: dict[str, Any] = read_json(PORTFOLIO_PATH) or {
            "starting_equity": start,
            "cash": start,
            "peak_equity": start,
            "positions": {},
            "cooldowns": {},
            "risk_halt": False,
            "created_at": now_iso(),
        }

    # --- accounting -------------------------------------------------------
    @property
    def positions(self) -> dict[str, dict[str, Any]]:
        return self.state["positions"]

    @property
    def cash(self) -> float:
        return float(self.state["cash"])

    def equity(self, prices: dict[str, float]) -> float:
        value = self.cash
        for t, p in self.positions.items():
            value += p["qty"] * prices.get(t, p["last_price"])
        return value

    def mark(self, prices: dict[str, float]) -> tuple[float, float]:
        """Update last prices and peak equity. Returns (equity, drawdown fraction)."""
        for t, p in self.positions.items():
            if t in prices:
                p["last_price"] = prices[t]
        eq = self.equity(prices)
        self.state["peak_equity"] = max(float(self.state["peak_equity"]), eq)
        dd = 1 - eq / self.state["peak_equity"] if self.state["peak_equity"] > 0 else 0.0
        return eq, dd

    def in_cooldown(self, ticker: str) -> bool:
        until = self.state["cooldowns"].get(ticker)
        return bool(until) and now_utc() < datetime.fromisoformat(until)

    # --- orders -----------------------------------------------------------
    def open_long(self, ticker: str, price: float, notional: float, stop_pct: float, context: dict[str, Any]) -> dict[str, Any] | None:
        notional = min(notional, self.cash)
        fill = price * (1 + self.slippage)
        qty = round(notional / fill, 4)
        if qty <= 0:
            return None
        cost = qty * fill
        self.state["cash"] = self.cash - cost
        self.positions[ticker] = {
            "qty": qty,
            "entry_price": fill,
            "entry_time": now_iso(),
            "stop_price": fill * (1 - stop_pct / 100),
            "last_price": price,
            **context,
        }
        rec = {"event": "open", "ts": now_iso(), "ticker": ticker, "side": "long", "qty": qty, "price": fill, "notional": cost, **context}
        append_jsonl(TRADES_PATH, rec)
        return rec

    def close(self, ticker: str, price: float, reason: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        p = self.positions.pop(ticker)
        fill = price * (1 - self.slippage)
        proceeds = p["qty"] * fill
        self.state["cash"] = self.cash + proceeds
        pnl = proceeds - p["qty"] * p["entry_price"]
        self.state["cooldowns"][ticker] = (now_utc() + timedelta(minutes=COOLDOWN_MINUTES)).isoformat()
        rec = {
            "event": "close",
            "ts": now_iso(),
            "ticker": ticker,
            "side": "long",
            "qty": p["qty"],
            "entry_price": p["entry_price"],
            "entry_time": p["entry_time"],
            "exit_price": fill,
            "pnl": round(pnl, 2),
            "return_pct": round((fill / p["entry_price"] - 1) * 100, 3),
            "reason": reason,
            "bucket": p.get("bucket"),
            "strategy_version": p.get("strategy_version"),
            "entry_rsi": p.get("rsi"),
            **(extra or {}),
        }
        append_jsonl(TRADES_PATH, rec)
        return rec

    def save(self) -> None:
        write_json(PORTFOLIO_PATH, self.state)
