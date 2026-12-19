"""Recent headlines per ticker. Free: Yahoo Finance via yfinance. With NEWS_API_KEY: newsapi.org.

Cached for 15 minutes so 25 tickers don't hammer either source.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import httpx

from ..common import now_iso
from . import AdapterError

SCHEMA_VERSION = 1
CACHE_SECONDS = 900
MAX_PER_TICKER = 5

_cfg: dict[str, Any] = {"tickers": []}
_cache: dict[str, Any] = {"at": 0.0, "payload": None}


def configure(tickers: list[str]) -> None:
    _cfg["tickers"] = [t for t in tickers if "/" not in t]


def _yahoo_item(item: dict[str, Any]) -> dict[str, Any]:
    # yfinance changed its news format in 2025: fields moved under "content".
    c = item.get("content") or item
    link = (c.get("canonicalUrl") or {}).get("url") if isinstance(c.get("canonicalUrl"), dict) else c.get("link")
    publisher = (c.get("provider") or {}).get("displayName") if isinstance(c.get("provider"), dict) else c.get("publisher")
    return {
        "title": c.get("title"),
        "published": c.get("pubDate") or c.get("providerPublishTime"),
        "publisher": publisher,
        "link": link,
    }


def _fetch_yahoo() -> dict[str, list[dict[str, Any]]]:
    import yfinance as yf

    out: dict[str, list[dict[str, Any]]] = {}
    for t in _cfg["tickers"]:
        try:
            items = yf.Ticker(t).news or []
        except Exception:
            items = []
        out[t] = [_yahoo_item(i) for i in items[:MAX_PER_TICKER] if isinstance(i, dict)]
    if not any(out.values()):
        raise AdapterError("Yahoo returned no headlines for any ticker")
    return out


async def _fetch_newsapi(key: str) -> dict[str, list[dict[str, Any]]]:
    tickers = _cfg["tickers"]
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(
            "https://newsapi.org/v2/everything",
            params={"q": " OR ".join(tickers), "language": "en", "sortBy": "publishedAt", "pageSize": 100},
            headers={"X-Api-Key": key},
        )
    if r.status_code != 200:
        raise AdapterError(f"newsapi HTTP {r.status_code}: {r.text[:200]}")
    articles = r.json().get("articles", [])
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in tickers}
    for a in articles:
        text = f" {a.get('title') or ''} {a.get('description') or ''} "
        for t in tickers:
            if f" {t} " in text or f"({t})" in text or f"${t}" in text:
                if len(out[t]) < MAX_PER_TICKER:
                    out[t].append(
                        {
                            "title": a.get("title"),
                            "published": a.get("publishedAt"),
                            "publisher": (a.get("source") or {}).get("name"),
                            "link": a.get("url"),
                        }
                    )
    return out


async def _fetch_alpaca() -> dict[str, list[dict[str, Any]]]:
    from ..alpaca import DATA_URL, headers

    tickers = _cfg["tickers"]
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in tickers}
    async with httpx.AsyncClient(base_url=DATA_URL, headers=headers(), timeout=20) as client:
        r = await client.get("/v1beta1/news", params={"symbols": ",".join(tickers), "limit": 50, "sort": "desc"})
    if r.status_code != 200:
        raise AdapterError(f"alpaca news HTTP {r.status_code}: {r.text[:200]}")
    for a in r.json().get("news", []):
        for t in a.get("symbols", []):
            if t in out and len(out[t]) < MAX_PER_TICKER:
                out[t].append({"title": a.get("headline"), "published": a.get("created_at"),
                               "publisher": a.get("source"), "link": a.get("url")})
    return out


async def fetch() -> dict[str, Any]:
    if _cache["payload"] and time.monotonic() - _cache["at"] < CACHE_SECONDS:
        return _cache["payload"]
    from ..alpaca import has_keys

    key = os.environ.get("NEWS_API_KEY", "").strip()
    try:
        if has_keys():
            headlines, source = await _fetch_alpaca(), "alpaca"
        elif key:
            headlines, source = await _fetch_newsapi(key), "newsapi"
        else:
            headlines, source = await asyncio.to_thread(_fetch_yahoo), "yahoo"
    except AdapterError:
        raise
    except Exception as e:
        raise AdapterError(f"news fetch failed: {e}") from e
    payload = {
        "schema_version": SCHEMA_VERSION,
        "source": source,
        "fetched_at": now_iso(),
        "headlines": headlines,
    }
    _cache.update(at=time.monotonic(), payload=payload)
    return payload
