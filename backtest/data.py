"""Historical bars from Alpaca's market-data API (free IEX feed), cached under backtest/data/.

Only read endpoints of data.alpaca.markets are used. No orders, no account calls.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
import pandas as pd

DATA_DIR = Path(__file__).resolve().parent / "data"
URL = "https://data.alpaca.markets/v2/stocks/bars"
NY = "America/New_York"


def _headers() -> dict[str, str]:
    key, secret = os.environ.get("ALPACA_API_KEY", "").strip(), os.environ.get("ALPACA_SECRET_KEY", "").strip()
    if not (key and secret):
        raise SystemExit("ALPACA_API_KEY / ALPACA_SECRET_KEY not set (they are read from hermes-trading/.env).")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def _cache_paths(symbol: str, timeframe: str) -> tuple[Path, Path]:
    d = DATA_DIR / timeframe
    return d / f"{symbol}.csv.gz", d / f"{symbol}.meta.json"


def _download(symbols: list[str], timeframe: str, start: str, end: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {s: [] for s in symbols}
    params = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start, "end": end,
              "feed": "iex", "adjustment": "all", "limit": 10000, "sort": "asc"}
    pages = 0
    with httpx.Client(headers=_headers(), timeout=60) as client:
        while True:
            for attempt in range(5):
                r = client.get(URL, params=params)
                if r.status_code == 429:
                    time.sleep(2 ** attempt)
                    continue
                break
            if r.status_code != 200:
                raise SystemExit(f"Alpaca bars HTTP {r.status_code}: {r.text[:300]}")
            body = r.json()
            for sym, bars in (body.get("bars") or {}).items():
                out[sym].extend(bars)
            pages += 1
            token = body.get("next_page_token")
            if not token:
                break
            params["page_token"] = token
    print(f"  downloaded {timeframe} {start}..{end}: {sum(len(v) for v in out.values()):,} bars in {pages} pages")
    return out


def load_bars(symbols: list[str], timeframe: str, start: str, end: str, refresh: bool = False) -> dict[str, pd.DataFrame]:
    """Bars per symbol, index = bar start time (UTC). Downloads whatever isn't cached for [start, end)."""
    missing = []
    for s in symbols:
        data, meta = _cache_paths(s, timeframe)
        if refresh or not data.exists() or not meta.exists():
            missing.append(s)
            continue
        m = json.loads(meta.read_text())
        if m["start"] > start or m["end"] < end:
            missing.append(s)
    if missing:
        for i in range(0, len(missing), 25):
            chunk = missing[i:i + 25]
            raw = _download(chunk, timeframe, start, end)
            for s in chunk:
                df = pd.DataFrame(raw[s])
                data, meta = _cache_paths(s, timeframe)
                data.parent.mkdir(parents=True, exist_ok=True)
                df.to_csv(data, index=False, compression="gzip")
                meta.write_text(json.dumps({"start": start, "end": end, "rows": len(df)}))

    frames: dict[str, pd.DataFrame] = {}
    for s in symbols:
        data, _ = _cache_paths(s, timeframe)
        df = pd.read_csv(data, compression="gzip")
        if df.empty:
            frames[s] = df
            continue
        df["t"] = pd.to_datetime(df["t"], utc=True)
        df = df.set_index("t").sort_index()
        frames[s] = df.loc[(df.index >= pd.Timestamp(start, tz="UTC")) & (df.index < pd.Timestamp(end, tz="UTC"))]
    return frames


def regular_hours(df: pd.DataFrame) -> pd.DataFrame:
    """Keep bars that start 09:30 <= t < 16:00 New York time (the worker only trades regular hours)."""
    if df.empty:
        return df
    local = df.index.tz_convert(NY)
    minutes = local.hour * 60 + local.minute
    return df[(minutes >= 9 * 60 + 30) & (minutes < 16 * 60)]
