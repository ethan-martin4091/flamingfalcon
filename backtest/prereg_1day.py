"""Pre-registered 1-day RSI test. Implements backtest/PREREG_1DAY_RSI.md exactly; run once.

  uv run python -m backtest.prereg_1day

Data cache: backtest/data/prereg/ (gitignored). Output: backtest/runs/prereg_1day/result.json.
Results are written up by hand in backtest/PREREG_1DAY_RSI_RESULTS.md.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from hermes_trading.common import load_env

from . import data

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent

# --- fixed by the spec --------------------------------------------------------------------------
UNIVERSE = ("ABBV ABT ACN ADBE AIG AMGN AMT AXP BA BAC BK BKNG BLK BMY BRK.B C CHTR CL CMCSA COF COP COST CRM CSCO "
            "CVS CVX DE DHR DIS DUK EMR F FDX GD GE GILD GM GS HD HON IBM INTC INTU ISRG JNJ KO LIN LLY LMT LOW MA "
            "MCD MDLZ MDT MET META MMM MO MRK MS NEE NFLX NKE NOW ORCL PEP PFE PG PM PYPL QCOM RTX SBUX SCHW SO SPG "
            "T TGT TMO TMUS TXN UBER UNH UNP UPS USB V VZ WFC").split()
WARMUP_START, PERIOD_START, PERIOD_END_EXCL = "2022-12-01", "2023-01-03", "2025-11-29"  # signals 2023-01-03..2025-11-28
RSI_PERIOD, THRESHOLD, HOLD_BARS = 14, 30.0, 78
SIZE_FRAC, START_CASH = 0.01, 100_000.0
SLIPPAGE, HALF_SPREAD = 0.0005, 0.0002
COST_LEVELS = {"no_costs": 0.0, "slippage_only": SLIPPAGE, "full_costs": SLIPPAGE + HALF_SPREAD}
MIN_COVERAGE = 0.90
NW_LAGS_DAILY, NW_LAGS_SIGNAL = 5, 1
ROUND_TRIP_BPS = 2 * (SLIPPAGE + HALF_SPREAD) * 1e4  # 14
DESCRIPTIVE_HORIZONS = {"+5m": 1, "+30m": 6, "+1h": 12}
NY = "America/New_York"


def rsi_series(close: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    """Wilder RSI for every bar; same formula as hermes_trading.indicators.rsi."""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    r = 100 - 100 / (1 + gain / loss)
    r[(loss == 0) & (gain > 0)] = 100.0
    r[(loss == 0) & (gain == 0)] = 50.0
    return r


def nw_test(x: np.ndarray, lags: int, null: float = 0.0) -> dict:
    """One-sided test of mean(x) > null with Newey-West (Bartlett) standard error; normal approximation."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    d = x - x.mean()
    var = d @ d / n
    for lag in range(1, lags + 1):
        var += 2 * (1 - lag / (lags + 1)) * (d[lag:] @ d[:-lag]) / n
    se = math.sqrt(var / n)
    t = (x.mean() - null) / se
    p = 0.5 * math.erfc(t / math.sqrt(2))  # P(Z > t)
    return {"n": n, "mean": float(x.mean()), "se": se, "t": t, "p_one_sided": p}


def load_universe() -> tuple[dict[str, pd.Series], dict]:
    data.DATA_DIR = ROOT / "data" / "prereg"
    symbols = UNIVERSE + ["SPY"]
    for i in range(0, len(symbols), 3):  # small groups keep the download's memory use low
        data.load_bars(symbols[i:i + 3], "5Min", WARMUP_START, PERIOD_END_EXCL)
    raw = data.load_bars(symbols, "5Min", WARMUP_START, PERIOD_END_EXCL)
    closes = {t: data.regular_hours(df)["c"].astype(float) for t, df in raw.items()}

    lo, hi = pd.Timestamp(PERIOD_START, tz=NY).tz_convert("UTC"), pd.Timestamp(PERIOD_END_EXCL, tz=NY).tz_convert("UTC")
    in_period = {t: s[(s.index >= lo) & (s.index < hi)] for t, s in closes.items()}
    calendar = pd.DatetimeIndex(sorted(set().union(*(s.index for t, s in in_period.items() if t != "SPY"))))
    coverage = {t: len(in_period[t]) / len(calendar) for t in UNIVERSE}
    excluded = {t: c for t, c in coverage.items() if c < MIN_COVERAGE}
    info = {"expected_bars": len(calendar), "coverage": coverage, "excluded": excluded}
    return {t: closes[t] for t in UNIVERSE if t not in excluded} | {"SPY": closes["SPY"]}, info


def signals(closes: dict[str, pd.Series], lo, hi) -> pd.DataFrame:
    """Every RSI onset in the period whose 78-bar exit is also inside the period."""
    rows = []
    for t, s in closes.items():
        if t == "SPY":
            continue
        r = rsi_series(s)
        onset = (r < THRESHOLD) & (r.shift(1) >= THRESHOLD)
        idx = np.flatnonzero(onset.to_numpy())
        times = s.index
        for i in idx:
            if not (lo <= times[i] < hi) or i + HOLD_BARS >= len(s) or times[i + HOLD_BARS] >= hi:
                continue
            rows.append((t, times[i], times[i + HOLD_BARS], float(s.iloc[i]), float(s.iloc[i + HOLD_BARS])))
    return pd.DataFrame(rows, columns=["ticker", "entry_ts", "exit_ts", "entry_close", "exit_close"])


def simulate(closes: dict[str, pd.Series], sig: pd.DataFrame, cost: float, lo, hi) -> dict:
    tickers = sorted(t for t in closes if t != "SPY")
    col = {t: i for i, t in enumerate(tickers)}
    timeline = pd.DatetimeIndex(sorted(set().union(*(closes[t].index[(closes[t].index >= lo) & (closes[t].index < hi)]
                                                       for t in tickers))))
    wide = pd.DataFrame({t: closes[t] for t in tickers}).sort_index().ffill().reindex(timeline, method="ffill")
    px = wide.to_numpy()
    pos_of = {ts: k for k, ts in enumerate(timeline)}

    entries: dict[int, list] = {}
    for rec in sig.itertuples(index=False):
        entries.setdefault(pos_of[rec.entry_ts], []).append(rec)
    for k in entries:
        entries[k].sort(key=lambda r: r.ticker)  # same-bar entries in alphabetical order

    cash, qty = START_CASH, np.zeros(len(tickers))
    exits: dict[int, list] = {}
    held: dict[str, dict] = {}
    trades, skipped = [], 0
    equity_curve, exposure = np.empty(len(timeline)), np.empty(len(timeline))
    for k in range(len(timeline)):
        row = np.nan_to_num(px[k])
        for t in exits.pop(k, []):  # exits first
            h = held.pop(t)
            proceeds = h["qty"] * h["exit_close"] * (1 - cost)
            cash += proceeds
            qty[col[t]] -= h["qty"]
            trades.append({"ticker": t, "entry_ts": str(h["entry_ts"]), "pnl": proceeds - h["cost_basis"],
                           "ret": h["exit_close"] * (1 - cost) / (h["entry_close"] * (1 + cost)) - 1})
        equity = cash + qty @ row
        for rec in entries.get(k, []):
            if rec.ticker in held:
                continue  # one position per ticker: ignore
            notional = SIZE_FRAC * equity
            if notional > cash:
                skipped += 1
                continue
            q = notional / (rec.entry_close * (1 + cost))
            cash -= notional
            qty[col[rec.ticker]] += q
            held[rec.ticker] = {"qty": q, "entry_ts": rec.entry_ts, "entry_close": rec.entry_close,
                                "exit_close": rec.exit_close, "cost_basis": notional}
            exits.setdefault(pos_of[rec.exit_ts], []).append(rec.ticker)
        equity = cash + qty @ row
        equity_curve[k], exposure[k] = equity, (equity - cash) / equity
    assert not held and not exits, "every position must exit inside the period"

    eq = pd.Series(equity_curve, index=timeline)
    daily_eq = eq.groupby(eq.index.tz_convert(NY).date).last()
    daily_ret = pd.concat([pd.Series([START_CASH]), daily_eq.reset_index(drop=True)]).pct_change().dropna().to_numpy()
    dd = float(np.max(1 - daily_eq / np.maximum.accumulate(daily_eq)))
    p0 = pd.Series({t: float(closes[t][closes[t].index >= lo].iloc[0]) for t in tickers})  # first bar close, day 1
    return {"timeline": timeline, "wide": wide, "p0": p0, "daily_eq": daily_eq, "daily_ret": daily_ret,
            "total_return": float(daily_eq.iloc[-1] / START_CASH - 1), "avg_exposure": float(exposure.mean()),
            "trades": len(trades), "skipped": skipped, "max_drawdown": dd,
            "sharpe": float(daily_ret.mean() / daily_ret.std(ddof=1) * math.sqrt(252)),
            "win_rate": float(np.mean([tr["ret"] > 0 for tr in trades]))}


def matched_basket(sim: dict, cost: float) -> dict:
    """Equal-weight basket bought at each ticker's first bar close on the first day, scaled to the
    strategy's average exposure, rest in cash; cost paid on the invested part at entry and at the end."""
    wide, days = sim["wide"], sim["daily_eq"].index
    rel = (wide / sim["p0"]).mean(axis=1)
    daily_v = rel.groupby(rel.index.tz_convert(NY).date).last().to_numpy()
    e = sim["avg_exposure"]
    invested = e * START_CASH * (1 - cost) * daily_v
    eq = (1 - e) * START_CASH + invested
    eq[-1] -= invested[-1] * cost
    daily_ret = np.diff(np.concatenate([[START_CASH], eq])) / np.concatenate([[START_CASH], eq[:-1]])
    return {"daily_eq": pd.Series(eq, index=days), "daily_ret": daily_ret, "total_return": float(eq[-1] / START_CASH - 1),
            "exposure": e, "max_drawdown": float(np.max(1 - eq / np.maximum.accumulate(eq)))}


def signal_test(closes: dict[str, pd.Series], sig: pd.DataFrame, horizon: int, lo, hi) -> dict:
    """Per-signal forward return minus same-ticker, same-time-of-day average; averaged by signal date."""
    rows = []
    for t, s in closes.items():
        if t == "SPY":
            continue
        fwd = s.shift(-horizon) / s - 1
        # the baseline uses bars whose forward window ends inside the period, same as the signals
        end_ts = pd.Series(s.index, index=s.index).shift(-horizon)
        ok = (s.index >= lo) & (s.index < hi) & (end_ts < hi).to_numpy()
        frame = pd.DataFrame({"fwd": fwd[ok]})
        local = frame.index.tz_convert(NY)
        frame["slot"] = local.hour * 60 + local.minute
        frame["date"] = local.date
        base = frame.groupby("slot")["fwd"].mean()
        mine = sig[sig["ticker"] == t]["entry_ts"]
        if horizon != HOLD_BARS:  # descriptive horizons: same onsets, shorter windows
            mine = mine[mine.isin(frame.index)]
        sel = frame.loc[pd.DatetimeIndex(mine)]
        rows.append(pd.DataFrame({"date": sel["date"], "excess": sel["fwd"] - base.loc[sel["slot"]].to_numpy()}))
    allx = pd.concat(rows)
    by_day = allx.groupby("date")["excess"].mean()
    res = nw_test(by_day.to_numpy() * 1e4, NW_LAGS_SIGNAL)
    return {**res, "signals": len(allx), "days": len(by_day)}


def main() -> int:
    load_env(PROJECT / ".env")
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "backtest/prereg_1day.py", "backtest/PREREG_1DAY_RSI.md"],
                           cwd=PROJECT, capture_output=True, text=True).stdout.strip()
    if dirty:
        raise SystemExit("commit the spec and this script before running (pre-registration)")

    closes, info = load_universe()
    lo = pd.Timestamp(PERIOD_START, tz=NY).tz_convert("UTC")
    hi = pd.Timestamp(PERIOD_END_EXCL, tz=NY).tz_convert("UTC")
    sig = signals(closes, lo, hi)

    out: dict = {"code_commit": commit, "data": {k: v for k, v in info.items() if k != "coverage"},
                 "min_coverage_seen": min(info["coverage"].values()), "tickers_used": len(closes) - 1,
                 "signals": len(sig), "runs": {}}
    sims = {}
    for name, c in COST_LEVELS.items():
        sim = simulate(closes, sig, c, lo, hi)
        bench = matched_basket(sim, c)
        sims[name] = (sim, bench)
        out["runs"][name] = {"strategy": {k: sim[k] for k in ("total_return", "avg_exposure", "trades", "skipped",
                                                                "max_drawdown", "sharpe", "win_rate")},
                             "matched_basket": {k: bench[k] for k in ("total_return", "exposure", "max_drawdown")}}

    sim, bench = sims["full_costs"]
    excess_daily = sim["daily_ret"] - bench["daily_ret"]
    c2 = nw_test(excess_daily, NW_LAGS_DAILY)
    c3 = signal_test(closes, sig, HOLD_BARS, lo, hi)
    out["criteria"] = {
        "1_beats_matched_basket_after_full_costs": {"strategy": sim["total_return"], "basket": bench["total_return"],
                                                    "pass": sim["total_return"] > bench["total_return"]},
        "2_daily_excess_significant": {**c2, "pass": c2["mean"] > 0 and c2["p_one_sided"] < 0.05},
        "3_signal_excess_by_day_bps": {**c3, "bar_bps": ROUND_TRIP_BPS,
                                       "pass": c3["mean"] > ROUND_TRIP_BPS and c3["p_one_sided"] < 0.05},
    }
    out["verdict"] = "PASS" if all(v["pass"] for v in out["criteria"].values()) else "FAIL"

    # --- reported, not used for pass/fail (listed in the spec) -----------------------------------
    out["descriptive"] = {"horizons_bps": {h: signal_test(closes, sig, n, lo, hi) for h, n in DESCRIPTIVE_HORIZONS.items()}}
    years = {}
    s_eq, b_eq = sim["daily_eq"], bench["daily_eq"]
    for y in sorted({d.year for d in s_eq.index}):
        mask = np.array([d.year == y for d in s_eq.index])
        prev = np.flatnonzero(mask)[0] - 1
        s0 = START_CASH if prev < 0 else s_eq.iloc[prev]
        b0 = START_CASH if prev < 0 else b_eq.iloc[prev]
        years[y] = {"strategy": float(s_eq[mask].iloc[-1] / s0 - 1), "matched_basket": float(b_eq[mask].iloc[-1] / b0 - 1)}
    out["descriptive"]["by_year_full_costs"] = years
    spy = closes["SPY"][(closes["SPY"].index >= lo) & (closes["SPY"].index < hi)]
    out["descriptive"]["spy_buy_and_hold_gross"] = float(spy.iloc[-1] / spy.iloc[0] - 1)

    dest = ROOT / "runs" / "prereg_1day"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "result.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print(json.dumps({"verdict": out["verdict"], "criteria": out["criteria"], "runs": out["runs"],
                      "excluded": info["excluded"], "signals": len(sig)}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
