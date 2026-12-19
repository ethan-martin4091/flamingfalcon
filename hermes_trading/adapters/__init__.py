"""Data adapters. Each exposes `async def fetch() -> dict` carrying a `schema_version`."""
from __future__ import annotations

from typing import Any


class SchemaError(Exception):
    """An adapter returned data in a shape the loop doesn't understand. Halts the loop."""


class AdapterError(Exception):
    """A fetch failed (network, empty response, rate limit). Retried by the loop."""


def check_schema(name: str, payload: Any, expected_version: int, required: tuple[str, ...]) -> None:
    if not isinstance(payload, dict):
        raise SchemaError(f"{name}: expected dict, got {type(payload).__name__}")
    got = payload.get("schema_version")
    if got != expected_version:
        raise SchemaError(f"{name}: schema_version {got!r} != expected {expected_version}")
    missing = [k for k in required if k not in payload]
    if missing:
        raise SchemaError(f"{name}: missing keys {missing}")
