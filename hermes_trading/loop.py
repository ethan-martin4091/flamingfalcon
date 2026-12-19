"""The 24/7 reliability loop.

Every POLL_SECONDS: pull data through the adapters, evaluate strategy.yaml for every
ticker, take paper trades, log to state/trades.jsonl, write state/heartbeat.json.

Reliability rules:
  * each adapter call is retried 3 times with exponential backoff (1s, 2s, 4s)
  * 5 consecutive failed ticks for one adapter opens its circuit breaker -> loop halts
  * an adapter returning the wrong schema raises SchemaError -> loop halts
  * strategy.yaml and goal.yaml are re-read every tick, so reflections apply without a restart
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from rich.console import Console

import os

from . import alpaca, reflect
from . import broker as broker_mod
from .adapters import AdapterError, SchemaError, check_schema
from .adapters import macro, news, onchain, price, sentiment
from .common import GOAL_PATH, HEARTBEAT_PATH, STRATEGY_PATH, bucket_of, load_yaml, now_iso, now_utc, write_json
from .indicators import rsi

POLL_SECONDS = 60
RETRIES = 3
CIRCUIT_BREAK_AFTER = 5
STALE_AFTER = timedelta(minutes=30)  # bars older than this = market closed for that ticker

console = Console()
log = logging.getLogger("hermes_trading")


class CircuitBreakerOpen(Exception):
    pass


class Adapter:
    """critical=True: 5 failed ticks in a row halts the loop. Non-critical adapters just report degraded."""

    def __init__(self, name: str, fn: Callable[[], Awaitable[dict]], schema: int, required: tuple[str, ...], critical: bool = True):
        self.name, self.fn, self.schema, self.required, self.critical = name, fn, schema, required, critical
        self.consecutive_failures = 0
        self.last_ok: str | None = None
        self.last_error: str | None = None

    async def call(self) -> dict[str, Any] | None:
        delay = 1.0
        for attempt in range(1, RETRIES + 1):
            try:
                payload = await self.fn()
                check_schema(self.name, payload, self.schema, self.required)
                self.consecutive_failures = 0
                self.last_ok, self.last_error = now_iso(), None
                return payload
            except SchemaError:
                raise
            except (AdapterError, Exception) as e:  # noqa: BLE001 - any fetch failure is retryable
                self.last_error = str(e)[:300]
                if attempt < RETRIES:
                    await asyncio.sleep(delay)
                    delay *= 2
        self.consecutive_failures += 1
        console.print(f"[yellow]! {self.name} failed ({self.consecutive_failures}/{CIRCUIT_BREAK_AFTER}): {self.last_error}")
        if self.critical and self.consecutive_failures >= CIRCUIT_BREAK_AFTER:
            raise CircuitBreakerOpen(f"{self.name} failed {CIRCUIT_BREAK_AFTER} ticks in a row: {self.last_error}")
        return None

    def status(self) -> dict[str, Any]:
        return {"last_ok": self.last_ok, "consecutive_failures": self.consecutive_failures, "last_error": self.last_error,
                "critical": self.critical}


def _is_fresh(bar_time: str) -> bool:
    return now_utc() - datetime.fromisoformat(bar_time) <= STALE_AFTER


def _position_notional(equity: float, goal: dict, strategy: dict, rsi_value: float) -> float:
    """Base size = per-ticker target weight x position_size_r. Deeper oversold = up to 2x (soft caps)."""
    per_ticker = float((goal.get("allocation") or {}).get("per_ticker_target_weight", 0.04))
    threshold = float(strategy["entry"]["threshold"])
    conviction = 1 + max(0.0, min(1.0, (threshold - rsi_value) / max(threshold, 1)))
    return equity * per_ticker * float(strategy.get("position_size_r", 0.5)) * conviction


def make_broker() -> broker_mod.PaperBroker:
    """Alpaca paper when keys are set (BROKER=simulated forces the built-in simulator)."""
    if alpaca.has_keys() and os.environ.get("BROKER", "alpaca").lower() != "simulated":
        return alpaca.AlpacaBroker()
    return broker_mod.PaperBroker()


class Worker:
    def __init__(self, tickers: list[str]):
        self.tickers = tickers
        self.broker = make_broker()
        self.broker_failures = 0
        strategy = load_yaml(STRATEGY_PATH)
        price.configure(tickers, interval=strategy.get("timeframe", "5m"))
        news.configure(tickers)
        sentiment.configure(tickers)
        self.adapters = {
            "price": Adapter("price", price.fetch, price.SCHEMA_VERSION, ("bars", "fetched_at")),
            "macro": Adapter("macro", macro.fetch, macro.SCHEMA_VERSION, ("regime", "vix"), critical=False),
            "news": Adapter("news", news.fetch, news.SCHEMA_VERSION, ("headlines",), critical=False),
            "sentiment": Adapter("sentiment", sentiment.fetch, sentiment.SCHEMA_VERSION, ("enabled", "tickers"), critical=False),
        }
        if any("/" in t for t in tickers):
            self.adapters["onchain"] = Adapter("onchain", onchain.fetch, onchain.SCHEMA_VERSION, ("metrics",), critical=False)
        self.ticks = 0

    def _broker_call(self, fn: Callable[[], Any], what: str, events: list[str]) -> Any:
        """Run one broker action. Failures are logged; 5 in a row opens the broker circuit breaker."""
        try:
            result = fn()
            self.broker_failures = 0
            return result
        except Exception as e:  # noqa: BLE001
            self.broker_failures += 1
            events.append(f"[yellow]! broker {what} failed ({self.broker_failures}/{CIRCUIT_BREAK_AFTER}): {str(e)[:200]}")
            if self.broker_failures >= CIRCUIT_BREAK_AFTER:
                self.broker.save()
                raise CircuitBreakerOpen(f"broker failed {CIRCUIT_BREAK_AFTER} times in a row: {e}")
            return None

    async def tick(self) -> dict[str, Any]:
        events: list[str] = []
        applied = reflect.apply_pending()  # a hypothesis Hermes dropped into state/ (applied only when due)
        if applied:
            events.append(f"[magenta]REFLECTION {applied}")
        goal = load_yaml(GOAL_PATH)
        strategy = load_yaml(STRATEGY_PATH)
        results = await asyncio.gather(*(a.call() for a in self.adapters.values()))
        data = dict(zip(self.adapters.keys(), results))
        price_data, macro_data, news_data = data["price"], data.get("macro"), data.get("news")
        sentiment_data = data.get("sentiment") or {}

        for rec in self._broker_call(self.broker.reconcile, "reconcile", events) or []:
            events.append(f"[yellow]CLOSE {rec['ticker']} {rec['reason']} (sold outside the worker)")
        market_open = bool(self._broker_call(self.broker.can_trade, "clock", events))
        fresh: dict[str, dict[str, Any]] = {}
        prices: dict[str, float] = {}
        if price_data:
            for t, bars in price_data["bars"].items():
                prices[t] = bars["close"][-1]
                if _is_fresh(bars["time"][-1]):
                    fresh[t] = {"price": bars["close"][-1], "rsi": rsi(bars["close"], int(strategy["entry"].get("period", 14)))}

        equity, dd = self.broker.mark(prices)
        max_dd = float(goal.get("max_drawdown", 0.08))

        # Portfolio-wide bail-out: past max drawdown, flatten and stop entering until a reflection.
        if market_open and dd >= max_dd and not self.broker.state.get("risk_halt"):
            for t in list(self.broker.positions):
                px = prices.get(t, self.broker.positions[t]["last_price"])
                rec = self._broker_call(lambda t=t, px=px: self.broker.close(t, px, "max_drawdown"), f"close {t}", events)
                if rec:
                    events.append(f"[red]CLOSE {t} max_drawdown pnl {rec['pnl']:+.2f}")
            self.broker.state["risk_halt"] = True
            events.append(f"[red]RISK HALT: drawdown {dd:.1%} >= {max_dd:.0%}. No new entries until the next reflection.")

        # Exits: stop loss first, then RSI take-profit.
        exit_level = float((strategy.get("exit") or {}).get("threshold", 55))
        for t in list(self.broker.positions) if market_open else []:
            if t not in fresh:
                continue
            pos, px, r = self.broker.positions[t], fresh[t]["price"], fresh[t]["rsi"]
            reason = "stop_loss" if px <= pos["stop_price"] else "rsi_exit" if (r is not None and r >= exit_level) else None
            if reason:
                rec = self._broker_call(lambda t=t, px=px, reason=reason, r=r: self.broker.close(t, px, reason, {"exit_rsi": r}),
                                        f"close {t}", events)
                if rec:
                    colour = "green" if rec["pnl"] > 0 else "red"
                    events.append(f"[{colour}]CLOSE {t} {reason} pnl {rec['pnl']:+.2f} ({rec['return_pct']:+.2f}%)")

        # Entries: shared RSI rule across the whole book.
        entry = strategy["entry"]
        if market_open and entry.get("direction", "long") == "long" and not self.broker.state.get("risk_halt"):
            for t in self.tickers:
                if t in self.broker.positions or t not in fresh or self.broker.in_cooldown(t) or not self.broker.can_enter(t):
                    continue
                r = fresh[t]["rsi"]
                if r is None or r >= float(entry["threshold"]):
                    continue
                notional = _position_notional(equity, goal, strategy, r)
                if notional > self.broker.cash or notional < 1:
                    events.append(f"[dim]skip {t}: not enough cash for {notional:,.0f}")
                    continue
                context = {
                    "bucket": bucket_of(goal, t),
                    "strategy_version": strategy.get("version"),
                    "rsi": round(r, 2),
                    "macro_regime": (macro_data or {}).get("regime"),
                    "sentiment": (sentiment_data.get("tickers") or {}).get(t),
                    "headlines": [h["title"] for h in ((news_data or {}).get("headlines", {}).get(t) or [])[:3]],
                }
                stop = float(strategy["stop_loss_pct"])
                rec = self._broker_call(lambda t=t, n=notional, c=context: self.broker.open_long(t, fresh[t]["price"], n, stop, c),
                                        f"buy {t}", events)
                if rec:
                    events.append(f"[cyan]OPEN  {t} @ {rec['price']:.2f} x {rec['qty']} (RSI {r:.1f}, {rec['notional']:,.0f})")

        self.broker.save()
        equity, dd = self.broker.mark(prices)
        self.ticks += 1
        if self.broker.state.get("risk_halt"):
            status = "halted_drawdown"
        else:
            status = "trading" if (fresh and market_open) else "market_closed"
        heartbeat = {
            "ts": now_iso(),
            "status": status,
            "mode": "paper",
            "broker": self.broker.name,
            "market_open": market_open,
            "tick": self.ticks,
            "strategy_version": strategy.get("version"),
            "equity": round(equity, 2),
            "cash": round(self.broker.cash, 2),
            "drawdown": round(dd, 4),
            "open_positions": sorted(self.broker.positions),
            "tickers_with_fresh_data": len(fresh),
            "price_source": (price_data or {}).get("source"),
            "macro_regime": (macro_data or {}).get("regime"),
            "sentiment_enabled": sentiment_data.get("enabled", False),
            "adapters": {n: a.status() for n, a in self.adapters.items()},
        }
        write_json(HEARTBEAT_PATH, heartbeat)

        console.print(
            f"[bold]{heartbeat['ts']}[/] v{strategy.get('version')} {status} | equity {equity:,.2f} | "
            f"dd {dd:.2%} | open {len(self.broker.positions)} | fresh {len(fresh)}/{len(self.tickers)} | "
            f"regime {heartbeat['macro_regime']}"
        )
        for e in events:
            console.print("  " + e)
        return heartbeat


async def run(tickers: list[str], once: bool = False, poll_seconds: int = POLL_SECONDS) -> int:
    worker = Worker(tickers)
    console.print(f"[bold green]Hermes worker started[/] (paper, broker: {worker.broker.name}) on {len(tickers)} tickers: {', '.join(tickers)}")
    while True:
        started = asyncio.get_running_loop().time()
        try:
            await worker.tick()
        except SchemaError as e:
            console.print(f"[bold red]HALT schema error:[/] {e}")
            write_json(HEARTBEAT_PATH, {"ts": now_iso(), "status": "halted_schema", "error": str(e)})
            return 2
        except CircuitBreakerOpen as e:
            console.print(f"[bold red]HALT circuit breaker:[/] {e}")
            write_json(HEARTBEAT_PATH, {"ts": now_iso(), "status": "halted_circuit_breaker", "error": str(e)})
            return 3
        if once:
            return 0
        elapsed = asyncio.get_running_loop().time() - started
        await asyncio.sleep(max(1.0, poll_seconds - elapsed))
