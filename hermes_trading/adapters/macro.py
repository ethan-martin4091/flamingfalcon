"""Macro regime: VIX, 10-year yield and SPY vs its 50-day average, via yfinance. Cached for an hour."""
from __future__ import annotations

import asyncio
import time
from typing import Any

from ..common import now_iso
from . import AdapterError

SCHEMA_VERSION = 1
CACHE_SECONDS = 3600

_cache: dict[str, Any] = {"at": 0.0, "payload": None}


def _last(df, ticker: str) -> float | None:
    try:
        s = df[ticker]["Close"].dropna()
    except KeyError:
        return None
    return float(s.iloc[-1]) if len(s) else None


def _fetch() -> dict[str, Any]:
    import yfinance as yf

    df = yf.download(
        tickers=["^VIX", "^TNX", "SPY"],
        period="6mo",
        interval="1d",
        group_by="ticker",
        auto_adjust=True,
        progress=False,
    )
    if df is None or df.empty:
        raise AdapterError("yfinance returned no macro data")
    spy = df["SPY"]["Close"].dropna()
    if len(spy) < 50:
        raise AdapterError("not enough SPY history for the 50-day average")
    vix = _last(df, "^VIX")
    tnx = _last(df, "^TNX")
    spy_close = float(spy.iloc[-1])
    spy_sma50 = float(spy.tail(50).mean())

    if vix is not None and (vix > 25 or spy_close < spy_sma50 * 0.97):
        regime = "risk_off"
    elif vix is not None and vix < 20 and spy_close > spy_sma50:
        regime = "risk_on"
    else:
        regime = "neutral"

    return {
        "schema_version": SCHEMA_VERSION,
        "source": "yfinance",
        "fetched_at": now_iso(),
        "vix": vix,
        "us10y_yield": tnx,
        "spy_close": spy_close,
        "spy_sma50": spy_sma50,
        "regime": regime,
    }


async def fetch() -> dict[str, Any]:
    if _cache["payload"] and time.monotonic() - _cache["at"] < CACHE_SECONDS:
        return _cache["payload"]
    try:
        payload = await asyncio.to_thread(_fetch)
    except AdapterError:
        raise
    except Exception as e:
        raise AdapterError(f"macro fetch failed: {e}") from e
    _cache.update(at=time.monotonic(), payload=payload)
    return payload
