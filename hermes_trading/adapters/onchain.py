"""On-chain metrics for crypto assets (Glassnode). Not used for US equities.

The loop only calls this adapter when the goal contains a crypto pair (e.g. BTC/USDT).
Free tier: blockchain.info network stats (BTC only). With GLASSNODE_API_KEY: active addresses.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from ..common import now_iso
from . import AdapterError

SCHEMA_VERSION = 1


async def fetch() -> dict[str, Any]:
    key = os.environ.get("GLASSNODE_API_KEY", "").strip()
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            if key:
                r = await client.get(
                    "https://api.glassnode.com/v1/metrics/addresses/active_count",
                    params={"a": "BTC", "i": "24h", "api_key": key},
                )
                r.raise_for_status()
                rows = r.json()
                metrics = {"active_addresses": rows[-1]["v"] if rows else None}
                source = "glassnode"
            else:
                r = await client.get("https://api.blockchain.info/stats")
                r.raise_for_status()
                d = r.json()
                metrics = {
                    "hash_rate": d.get("hash_rate"),
                    "n_tx_24h": d.get("n_tx"),
                    "difficulty": d.get("difficulty"),
                }
                source = "blockchain.info"
    except Exception as e:
        raise AdapterError(f"onchain fetch failed: {e}") from e
    return {"schema_version": SCHEMA_VERSION, "source": source, "fetched_at": now_iso(), "metrics": metrics}
