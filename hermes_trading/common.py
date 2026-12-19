"""Shared paths and file helpers. All state lives in ./state as YAML / JSON / JSONL."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(os.environ.get("HERMES_TRADING_HOME", Path(__file__).resolve().parent.parent))
STATE = ROOT / "state"
GOAL_PATH = STATE / "goal.yaml"
STRATEGY_PATH = STATE / "strategy.yaml"
TRADES_PATH = STATE / "trades.jsonl"
HYPOTHESES_PATH = STATE / "hypotheses.jsonl"
HISTORY_DIR = STATE / "history"
HEARTBEAT_PATH = STATE / "heartbeat.json"
PORTFOLIO_PATH = STATE / "portfolio.json"


SEED_DIR = ROOT / "state_seed"  # baked into the Docker image; copied into an empty volume on first boot


def seed_state() -> list[str]:
    """Copy any state file missing from STATE out of SEED_DIR. Never overwrites existing files."""
    import shutil

    copied: list[str] = []
    if not SEED_DIR.is_dir():
        return copied
    for src in SEED_DIR.rglob("*"):
        dest = STATE / src.relative_to(SEED_DIR)
        if src.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
        elif not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            copied.append(str(src.relative_to(SEED_DIR)))
    return copied


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat(timespec="seconds")


def load_env(path: Path | None = None) -> None:
    """Minimal .env loader. Real environment variables always win."""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_yaml(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def save_yaml(path: Path, data: dict[str, Any]) -> None:
    _atomic_write(path, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, data: Any) -> None:
    _atomic_write(path, json.dumps(data, indent=2, default=str))


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, default=str) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def tickers_from_goal(goal: dict[str, Any]) -> list[str]:
    """Portfolio goals list tickers per bucket; single-asset goals use `asset`."""
    if goal.get("mode") == "portfolio":
        seen: list[str] = []
        for bucket in (goal.get("buckets") or {}).values():
            for t in bucket.get("tickers", []):
                if t not in seen:
                    seen.append(t)
        return seen
    asset = goal.get("asset")
    return [asset] if asset else []


def bucket_of(goal: dict[str, Any], ticker: str) -> str | None:
    for name, bucket in (goal.get("buckets") or {}).items():
        if ticker in bucket.get("tickers", []):
            return name
    return None


def closed_trades(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in trades if t.get("event") == "close"]
