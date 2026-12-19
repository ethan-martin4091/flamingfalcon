"""Price bars, completed bars only.

US equities/ETFs: Alpaca market data, IEX feed, split/dividend-adjusted, regular hours only (09:30-16:00
New York) - the same bars the backtest replays. yfinance is used only when no Alpaca keys are set
(local simulator runs). Crypto pairs like BTC/USDT come from ccxt.

Every source returns the bar that is still forming; it is dropped, so RSI is only ever computed on
bars that have closed (a bar starting at 13:40 is used from 13:45 on).
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import datetime, timedelta
from typing import Any

import httpx
import pandas as pd

from .. import common
from . import AdapterError

SCHEMA_VERSION = 1
MAX_BARS = 200
NY = "America/New_York"
ALPACA_BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
LOOKBACK_DAYS = 8           # 200 regular-hours 5-min bars = ~2.6 sessions; 8 calendar days covers long weekends
FULL_REFRESH_S = 30 * 60    # refetch the whole window every 30 min (picks up split/dividend re-adjustments)
OVERLAP = timedelta(minutes=15)  # incremental fetches re-read the last few bars (late trades can revise them)

_cfg: dict[str, Any] = {"tickers": [], "interval": "5m", "period": "5d"}
_cache: dict[str, Any] = {"bars": {}, "full_at": 0.0}  # Alpaca IEX bars kept between ticks


def configure(tickers: list[str], interval: str = "5m", period: str = "5d") -> None:
    _cfg.update(tickers=list(tickers), interval=interval, period=period)
    _cache.update(bars={}, full_at=0.0)


def interval_delta(interval: str) -> timedelta:
    m = re.fullmatch(r"(\d+)\s*(m|min|h|d)", interval.strip().lower())
    if not m:
        raise AdapterError(f"unsupported interval {interval!r}")
    n, unit = int(m.group(1)), m.group(2)
    return timedelta(minutes=n) if unit in ("m", "min") else timedelta(hours=n) if unit == "h" else timedelta(days=n)


def completed(s: pd.Series, now: datetime | None = None, interval: str | None = None) -> pd.Series:
    """Drop bars that have not closed yet. The index is each bar's START time (UTC)."""
    now = now or common.now_utc()
    step = interval_delta(interval or _cfg["interval"])
    idx = pd.DatetimeIndex(s.index)
    idx = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    s = pd.Series(s.to_numpy(), index=idx)
    return s[s.index + step <= pd.Timestamp(now)]


def regular_hours(s: pd.Series) -> pd.Series:
    """Keep bars that start 09:30 <= t < 16:00 New York time (identical to backtest.data.regular_hours)."""
    if s.empty:
        return s
    local = s.index.tz_convert(NY)
    minutes = local.hour * 60 + local.minute
    return s[(minutes >= 9 * 60 + 30) & (minutes < 16 * 60)]


def _series_payload(s: pd.Series, now: datetime | None = None) -> dict[str, list]:
    s = completed(s.dropna(), now).tail(MAX_BARS)
    return {"time": [t.isoformat() for t in s.index], "close": [float(v) for v in s.values]}


# --- Alpaca IEX (live default) ----------------------------------------------------------------
def _alpaca_headers() -> dict[str, str] | None:
    key, secret = os.environ.get("ALPACA_API_KEY", "").strip(), os.environ.get("ALPACA_SECRET_KEY", "").strip()
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret} if key and secret else None


def _alpaca_timeframe() -> str:
    step = interval_delta(_cfg["interval"])
    minutes = int(step.total_seconds() // 60)
    return f"{minutes}Min" if minutes < 60 else f"{minutes // 60}Hour" if minutes < 1440 else "1Day"


def _download_alpaca(tickers: list[str], start: datetime, headers: dict[str, str]) -> dict[str, list[dict]]:
    params: dict[str, Any] = {"symbols": ",".join(tickers), "timeframe": _alpaca_timeframe(),
                              "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "feed": "iex", "adjustment": "all",
                              "limit": 10000, "sort": "asc"}
    out: dict[str, list[dict]] = {t: [] for t in tickers}
    with httpx.Client(headers=headers, timeout=20) as client:
        for _page in range(50):
            r = client.get(ALPACA_BARS_URL, params=params)
            if r.status_code >= 400:
                raise AdapterError(f"Alpaca IEX bars HTTP {r.status_code}: {r.text[:200]}")
            body = r.json()
            for sym, rows in (body.get("bars") or {}).items():
                out.setdefault(sym, []).extend(rows)
            token = body.get("next_page_token")
            if not token:
                break
            params["page_token"] = token
    return out


def _fetch_alpaca_iex(tickers: list[str], headers: dict[str, str]) -> dict[str, dict[str, list]]:
    now = common.now_utc()
    full = not _cache["bars"] or time.monotonic() - _cache["full_at"] > FULL_REFRESH_S
    if full:
        start = now - timedelta(days=LOOKBACK_DAYS)
    else:  # only the newest bars, overlapping the last few already held
        last = max((s.index[-1] for s in _cache["bars"].values() if len(s)), default=now - timedelta(days=LOOKBACK_DAYS))
        start = last.to_pydatetime() - OVERLAP
    raw = _download_alpaca(tickers, start, headers)
    merged: dict[str, pd.Series] = {}
    for t in tickers:
        rows = raw.get(t) or []
        new = pd.Series([float(r["c"]) for r in rows], index=pd.to_datetime([r["t"] for r in rows], utc=True), dtype="float64")
        old = pd.Series(dtype="float64") if full else _cache["bars"].get(t, pd.Series(dtype="float64"))
        s = pd.concat([old, new]) if len(old) else new
        s = s[~s.index.duplicated(keep="last")].sort_index()  # a re-read bar replaces the stored one
        merged[t] = regular_hours(s).tail(MAX_BARS + 5)
    _cache["bars"] = merged
    if full:
        _cache["full_at"] = time.monotonic()
    bars = {}
    for t, s in merged.items():
        payload = _series_payload(s, now)
        if payload["close"]:
            bars[t] = payload
    return bars


# --- yfinance (only when no Alpaca keys: local simulator) ----------------------------------------
def _fetch_yfinance(tickers: list[str]) -> dict[str, dict[str, list]]:
    import yfinance as yf

    df = yf.download(tickers=tickers, period=_cfg["period"], interval=_cfg["interval"], group_by="ticker",
                     auto_adjust=True, progress=False, threads=True)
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
        rows = ex.fetch_ohlcv(sym, timeframe=_cfg["interval"], limit=MAX_BARS + 1)
        s = pd.Series([r[4] for r in rows], index=pd.to_datetime([r[0] for r in rows], unit="ms", utc=True))
        bars[sym] = _series_payload(s)
    return bars


def source() -> str:
    return "alpaca-iex" if _alpaca_headers() else "yfinance"


def _fetch_all() -> dict[str, dict[str, list]]:
    tickers = _cfg["tickers"]
    if not tickers:
        raise AdapterError("price adapter not configured with any tickers")
    crypto = [t for t in tickers if "/" in t]
    equities = [t for t in tickers if "/" not in t]
    bars: dict[str, dict[str, list]] = {}
    if equities:
        headers = _alpaca_headers()
        bars.update(_fetch_alpaca_iex(equities, headers) if headers else _fetch_yfinance(equities))
    if crypto:
        bars.update(_fetch_crypto(crypto))
    if not bars:
        raise AdapterError("no completed price bars for any ticker")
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
        "source": f"{source()}/ccxt" if any("/" in t for t in _cfg["tickers"]) else source(),
        "fetched_at": common.now_iso(),
        "interval": _cfg["interval"],
        "bars": bars,
    }
