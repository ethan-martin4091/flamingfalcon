"""Technical indicators used by the strategy."""
from __future__ import annotations

import math
from typing import Sequence

import pandas as pd


def rsi(closes: Sequence[float], period: int = 14) -> float | None:
    """Wilder's RSI of the most recent bar. None if there isn't enough data."""
    s = pd.Series(list(closes), dtype="float64").dropna()
    if len(s) < period + 1:
        return None
    delta = s.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    g, l = gain.iloc[-1], loss.iloc[-1]
    if math.isnan(g) or math.isnan(l):
        return None
    if l == 0:
        return 100.0 if g > 0 else 50.0
    return float(100 - 100 / (1 + g / l))
