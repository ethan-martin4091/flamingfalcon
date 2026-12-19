"""Price bars. US equities/ETFs via yfinance (free); crypto pairs like BTC/USDT via ccxt."""
from __future__ import annotations

import asyncio
import os
from typing import Any

import pandas as pd

from ..common import now_iso
from . import AdapterError

SCHEMA_VERSION = 1
MAX_BARS = 200

_cfg: dict[str, Any] = {"tickers": [], "interval": "5m", "period": "5d"}


def configure(tickers: list[str], interval: str = "5m", period: str = "5d") -> None:
    _cfg.update(tickers=list(tickers), interval=interval, period=period)


def _series_payload(s: pd.Series) -> dict[str, list]:
    s = s.dropna().tail(MAX_BARS)
    idx = pd.DatetimeIndex(s.index)
    idx = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    return {"time": [t.isoformat() for t in idx], "close": [float(v) for v in s.values]}


def _fetch_equities(tickers: list[str]) -> dict[str, dict[str, list]]:
    import yfinance as yf

    df = yf.download(
        tickers=tickers,
        period=_cfg["period"],
        interval=_cfg["interval"],
        group_by="ticker",
        auto_adjust=True,
        progress=False,
        threads=True,
    )
    if df is None or df.empty:
        raise AdapterError("yfinance returned no data")
    bars: dict[str, dict[str, list]] = {}
    for t in tickers:
        try:
            if isinstance(df.columns, pd.MultiIndex):
                if t not in df.columns.get_level_values(0):
                    continue
                s = df[t]["Close"]
            else:
                s = df["Close"]
        except KeyError:
            continue
        payload = _series_payload(s)
        if payload["close"]:
            bars[t] = payload
    return bars


def _fetch_crypto(symbols: list[str]) -> dict[str, dict[str, list]]:
    import ccxt

    params = {}
    if os.environ.get("EXCHANGE_API_KEY"):
        params = {"apiKey": os.environ["EXCHANGE_API_KEY"], "secret": os.environ.get("EXCHANGE_API_SECRET", "")}
    ex = ccxt.binance(params)
    bars = {}
    for sym in symbols:
        rows = ex.fetch_ohlcv(sym, timeframe=_cfg["interval"], limit=MAX_BARS)
        s = pd.Series([r[4] for r in rows], index=pd.to_datetime([r[0] for r in rows], unit="ms", utc=True))
        bars[sym] = _series_payload(s)
    return bars


def _fetch_all() -> dict[str, dict[str, list]]:
    tickers = _cfg["tickers"]
    if not tickers:
        raise AdapterError("price adapter not configured with any tickers")
    crypto = [t for t in tickers if "/" in t]
    equities = [t for t in tickers if "/" not in t]
    bars: dict[str, dict[str, list]] = {}
    if equities:
        bars.update(_fetch_equities(equities))
    if crypto:
        bars.update(_fetch_crypto(crypto))
    if not bars:
        raise AdapterError("no price bars returned for any ticker")
    return bars


async def fetch() -> dict[str, Any]:
    try:
        bars = await asyncio.to_thread(_fetch_all)
    except AdapterError:
        raise
    except Exception as e:  # network / library errors become retryable adapter errors
        raise AdapterError(f"price fetch failed: {e}") from e
    return {
        "schema_version": SCHEMA_VERSION,
        "source": "yfinance/ccxt",
        "fetched_at": now_iso(),
        "interval": _cfg["interval"],
        "bars": bars,
    }
