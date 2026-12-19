"""Alpaca PAPER broker. Orders go to Alpaca's paper-trading API; the worker trades a "sleeve".

Sleeve rules (the Alpaca account may hold other positions the worker didn't open):
  * the worker has its own budget (PAPER_STARTING_CASH, default 100k) tracked in state/portfolio.json
  * every order carries a client_order_id starting with "hermes-"
  * it only ever sells the exact quantity it bought, never "close the whole position"
  * before every sell it re-reads the buy order from Alpaca and refuses unless that order's
    client_order_id starts with "hermes-", is a buy, and is for the same symbol
  * if a position was reduced outside the worker, it shrinks its own record to match
  * it skips entries in tickers where the account is short

Only the paper endpoint is supported. There is no setting that points this at a live account.
"""
from __future__ import annotations

import os
import time
import uuid
from typing import Any

import httpx

from .broker import PaperBroker
from .common import TRADES_PATH, append_jsonl, now_iso

PAPER_URL = "https://paper-api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"
FILL_TIMEOUT_S = 20
CLIENT_PREFIX = "hermes-"


class AlpacaError(Exception):
    pass


def has_keys() -> bool:
    return bool(os.environ.get("ALPACA_API_KEY", "").strip() and os.environ.get("ALPACA_SECRET_KEY", "").strip())


def headers() -> dict[str, str]:
    return {
        "APCA-API-KEY-ID": os.environ["ALPACA_API_KEY"].strip(),
        "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET_KEY"].strip(),
    }


class AlpacaBroker(PaperBroker):
    name = "alpaca-paper"

    def __init__(self) -> None:
        super().__init__()
        self.state["broker"] = self.name
        self.http = httpx.Client(base_url=PAPER_URL, headers=headers(), timeout=20)
        acct = self._get("/v2/account")
        if acct.get("trading_blocked") or acct.get("status") != "ACTIVE":
            raise AlpacaError(f"Alpaca paper account not tradable: status={acct.get('status')}")
        self._clock: dict[str, Any] = {}
        self._clock_at = 0.0

    # --- HTTP -------------------------------------------------------------
    def _get(self, path: str, **params: Any) -> Any:
        r = self.http.get(path, params=params or None)
        if r.status_code >= 400:
            raise AlpacaError(f"GET {path} -> {r.status_code}: {r.text[:200]}")
        return r.json()

    def _post(self, path: str, body: dict[str, Any]) -> Any:
        r = self.http.post(path, json=body)
        if r.status_code >= 400:
            raise AlpacaError(f"POST {path} -> {r.status_code}: {r.text[:200]}")
        return r.json()

    # --- market state -----------------------------------------------------
    def can_trade(self) -> bool:
        if time.monotonic() - self._clock_at > 60:
            self._clock = self._get("/v2/clock")
            self._clock_at = time.monotonic()
        return bool(self._clock.get("is_open"))

    def reconcile(self) -> list[dict[str, Any]]:
        """Shrink sleeve positions that were sold outside the worker. Returns close records."""
        account_qty = {p["symbol"]: float(p["qty"]) for p in self._get("/v2/positions")}
        records = []
        for t in list(self.positions):
            mine = float(self.positions[t]["qty"])
            held = max(0.0, account_qty.get(t, 0.0))
            if held + 1e-6 < mine:
                if held <= 1e-6:
                    records.append(self._record_close(t, self.positions[t]["last_price"], "closed_outside_worker", {}))
                else:
                    self.positions[t]["qty"] = held
        self._account_qty = account_qty
        return records

    def can_enter(self, ticker: str) -> bool:
        return getattr(self, "_account_qty", {}).get(ticker, 0.0) >= 0  # never buy into a short

    # --- orders -----------------------------------------------------------
    def _submit(self, symbol: str, side: str, *, qty: float | None = None, notional: float | None = None) -> dict[str, Any] | None:
        body: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "type": "market",
            "time_in_force": "day",
            "client_order_id": f"{CLIENT_PREFIX}{symbol}-{side}-{uuid.uuid4().hex[:10]}",
        }
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
        else:
            body["qty"] = f"{qty:.9f}".rstrip("0").rstrip(".")  # Alpaca accepts 9 decimal places
        order = self._post("/v2/orders", body)

        deadline = time.monotonic() + FILL_TIMEOUT_S
        while order.get("status") not in ("filled", "canceled", "expired", "rejected") and time.monotonic() < deadline:
            time.sleep(0.5)
            order = self._get(f"/v2/orders/{order['id']}")
        if order.get("status") != "filled":
            try:
                self.http.delete(f"/v2/orders/{order['id']}")
            except httpx.HTTPError:
                pass
            order = self._get(f"/v2/orders/{order['id']}")
        if float(order.get("filled_qty") or 0) <= 0:
            return None
        return order

    def open_long(self, ticker: str, price: float, notional: float, stop_pct: float, context: dict[str, Any]) -> dict[str, Any] | None:
        notional = min(notional, self.cash)
        if notional < 1:
            return None
        try:
            order = self._submit(ticker, "buy", notional=notional)
        except AlpacaError as e:
            if "fractional" not in str(e).lower() and "notional" not in str(e).lower():
                raise
            whole = int(notional // price)  # asset isn't fractionable: buy whole shares
            if whole < 1:
                return None
            order = self._submit(ticker, "buy", qty=whole)
        if not order:
            return None
        qty = float(order["filled_qty"])
        fill = float(order["filled_avg_price"])
        cost = qty * fill
        self.state["cash"] = self.cash - cost
        self.positions[ticker] = {
            "qty": qty,
            "entry_price": fill,
            "entry_time": now_iso(),
            "stop_price": fill * (1 - stop_pct / 100),
            "last_price": price,
            "order_id": order["id"],
            "client_order_id": order.get("client_order_id"),
            **context,
        }
        rec = {"event": "open", "ts": now_iso(), "ticker": ticker, "side": "long", "qty": qty, "price": fill,
               "notional": cost, "broker": self.name, "order_id": order["id"], **context}
        append_jsonl(TRADES_PATH, rec)
        return rec

    def _verify_own(self, ticker: str, pos: dict[str, Any]) -> None:
        """Refuse to sell unless the sleeve position traces back to a filled hermes- buy of this symbol."""
        if not pos.get("order_id"):
            raise AlpacaError(f"refusing to sell {ticker}: sleeve record has no buy order id")
        buy = self._get(f"/v2/orders/{pos['order_id']}")
        if not (str(buy.get("client_order_id", "")).startswith(CLIENT_PREFIX) and buy.get("side") == "buy"
                and buy.get("symbol") == ticker and float(buy.get("filled_qty") or 0) + 1e-6 >= float(pos["qty"])):
            raise AlpacaError(f"refusing to sell {ticker}: order {pos['order_id']} is not a filled {CLIENT_PREFIX} buy "
                              f"covering qty {pos['qty']}")

    def close(self, ticker: str, price: float, reason: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        pos = self.positions[ticker]
        self._verify_own(ticker, pos)
        held = getattr(self, "_account_qty", {}).get(ticker, pos["qty"])
        qty = min(float(pos["qty"]), max(0.0, held))
        order = self._submit(ticker, "sell", qty=qty) if qty > 0 else None
        if order:
            sold = float(order["filled_qty"])
            fill = float(order["filled_avg_price"])
            if sold + 1e-6 < qty:  # partial fill: keep the remainder in the sleeve, record the part sold
                pos["qty"] = qty - sold
                part = dict(pos, qty=sold)
                return self._record_close(ticker, fill, reason, {**(extra or {}), "order_id": order["id"], "partial": True}, part)
            return self._record_close(ticker, fill, reason, {**(extra or {}), "order_id": order["id"]})
        raise AlpacaError(f"sell {ticker} x {qty} did not fill")

    def _record_close(self, ticker: str, fill: float, reason: str, extra: dict[str, Any], pos: dict[str, Any] | None = None) -> dict[str, Any]:
        """Book a close at an actual fill price (no simulated slippage)."""
        full = pos is None
        pos = pos or self.positions[ticker]
        proceeds = pos["qty"] * fill
        self.state["cash"] = self.cash + proceeds
        if full:
            self.positions.pop(ticker)
            from datetime import timedelta

            from .broker import COOLDOWN_MINUTES
            from .common import now_utc

            self.state["cooldowns"][ticker] = (now_utc() + timedelta(minutes=COOLDOWN_MINUTES)).isoformat()
        pnl = proceeds - pos["qty"] * pos["entry_price"]
        rec = {
            "event": "close", "ts": now_iso(), "ticker": ticker, "side": "long", "qty": pos["qty"],
            "entry_price": pos["entry_price"], "entry_time": pos["entry_time"], "exit_price": fill,
            "pnl": round(pnl, 2), "return_pct": round((fill / pos["entry_price"] - 1) * 100, 3), "reason": reason,
            "bucket": pos.get("bucket"), "strategy_version": pos.get("strategy_version"), "entry_rsi": pos.get("rsi"),
            "broker": self.name, **extra,
        }
        append_jsonl(TRADES_PATH, rec)
        return rec
