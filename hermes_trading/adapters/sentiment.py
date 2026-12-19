"""News sentiment per ticker.

Sources, first one with a key wins:
  1. Massive (MASSIVE_API_KEY): /v2/reference/news. Each article carries per-ticker
     `insights` (positive / neutral / negative + a one-line reasoning). Available on every
     plan, including the free Basic plan. One request covers the whole universe.
  2. Alpha Vantage (ALPHA_VANTAGE_API_KEY): NEWS_SENTIMENT. Premium only; on a free key the
     adapter switches that source off for the rest of the run.

Scores are averaged over the last 24h per ticker (-1 bearish .. +1 bullish) and refreshed
every SENTIMENT_REFRESH_MIN minutes (default 30; Massive updates news hourly). Informational
only for now: logged with each trade so a reflection can test whether it helps.
"""
from __future__ import annotations

import os
import time
from datetime import timedelta
from typing import Any

import httpx

from ..common import now_iso, now_utc
from . import AdapterError

SCHEMA_VERSION = 1
MASSIVE_URL = "https://api.massive.com/v2/reference/news"
AV_URL = "https://www.alphavantage.co/query"
MASSIVE_SCORES = {"positive": 1.0, "neutral": 0.0, "negative": -1.0}

_cfg: dict[str, Any] = {"tickers": []}
_state: dict[str, Any] = {"at": 0.0, "payload": None, "av_disabled": None}


def configure(tickers: list[str]) -> None:
    _cfg["tickers"] = [t for t in tickers if "/" not in t]


def _payload(source: str, enabled: bool, tickers: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "source": source, "fetched_at": now_iso(),
            "enabled": enabled, "tickers": tickers, **extra}


def _label(score: float) -> str:
    if score <= -0.35:
        return "bearish"
    if score <= -0.15:
        return "somewhat_bearish"
    if score < 0.15:
        return "neutral"
    if score < 0.35:
        return "somewhat_bullish"
    return "bullish"


def _summarise(rows: dict[str, list[tuple[float, float, str | None]]]) -> dict[str, Any]:
    out = {}
    for t, items in rows.items():
        weight = sum(w for _, w, _ in items)
        if items and weight > 0:
            score = sum(s * w for s, w, _ in items) / weight
            latest_reason = next((r for _, _, r in items if r), None)
            out[t] = {"score": round(score, 3), "label": _label(score), "articles": len(items),
                      "latest_reason": (latest_reason or "")[:240] or None}
    return out


async def _massive(key: str) -> dict[str, Any]:
    since = (now_utc() - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    wanted = set(_cfg["tickers"])
    rows: dict[str, list[tuple[float, float, str | None]]] = {t: [] for t in wanted}
    async with httpx.AsyncClient(timeout=30, headers={"Authorization": f"Bearer {key}"}) as client:
        r = await client.get(MASSIVE_URL, params={"published_utc.gte": since, "order": "desc",
                                                  "sort": "published_utc", "limit": 1000})
    if r.status_code != 200:
        raise AdapterError(f"massive news HTTP {r.status_code}: {r.text[:200]}")
    articles = r.json().get("results", [])
    for a in articles:  # newest first, so the first reasoning seen per ticker is the latest
        for ins in a.get("insights") or []:
            t = ins.get("ticker")
            if t in wanted and ins.get("sentiment") in MASSIVE_SCORES:
                rows[t].append((MASSIVE_SCORES[ins["sentiment"]], 1.0, ins.get("sentiment_reasoning")))
    return _payload("massive", True, _summarise(rows), articles_scanned=len(articles))


async def _alphavantage(key: str) -> dict[str, Any]:
    since = (now_utc() - timedelta(hours=24)).strftime("%Y%m%dT%H%M")
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(AV_URL, params={"function": "NEWS_SENTIMENT", "time_from": since, "sort": "LATEST",
                                             "limit": "1000", "apikey": key})
    data = r.json()
    if "feed" not in data:
        msg = str(data.get("Information") or data.get("Note") or data.get("Error Message") or "no feed")[:200]
        if "premium" in msg.lower():
            _state["av_disabled"] = "Alpha Vantage NEWS_SENTIMENT needs a premium plan"
            return _payload("alphavantage", False, {}, reason=_state["av_disabled"])
        raise AdapterError(f"alpha vantage: {msg}")
    wanted = set(_cfg["tickers"])
    rows: dict[str, list[tuple[float, float, str | None]]] = {t: [] for t in wanted}
    for article in data["feed"]:
        for ts in article.get("ticker_sentiment", []):
            if ts.get("ticker") in wanted:
                rows[ts["ticker"]].append((float(ts.get("ticker_sentiment_score", 0)),
                                           float(ts.get("relevance_score", 0)), None))
    return _payload("alphavantage", True, _summarise(rows), articles_scanned=len(data["feed"]))


async def fetch() -> dict[str, Any]:
    refresh = 60 * float(os.environ.get("SENTIMENT_REFRESH_MIN", "30"))
    if _state["payload"] and time.monotonic() - _state["at"] < refresh:
        return _state["payload"]

    massive_key = os.environ.get("MASSIVE_API_KEY", "").strip()
    av_key = os.environ.get("ALPHA_VANTAGE_API_KEY", "").strip()
    try:
        if massive_key:
            payload = await _massive(massive_key)
        elif av_key and not _state["av_disabled"]:
            payload = await _alphavantage(av_key)
        else:
            reason = _state["av_disabled"] or "no MASSIVE_API_KEY or ALPHA_VANTAGE_API_KEY"
            return _payload("none", False, {}, reason=reason)
    except AdapterError:
        raise
    except Exception as e:
        raise AdapterError(f"sentiment fetch failed: {e}") from e
    _state.update(at=time.monotonic(), payload=payload)
    return payload
