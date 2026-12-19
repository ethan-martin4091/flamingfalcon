"""Signal and exposure diagnostics for a finished backtest run. Measures only; changes nothing.

  uv run python -m backtest.diagnostics backtest/runs/<run-folder>

For the train and test periods separately:

1. Forward returns after RSI buy signals at +5m, +30m, +1h, +1d (1, 6, 12, 78 regular-hours
   5-min bars, close to close from the signal bar's close, i.e. the price the strategy fills at
   before costs). Two signal sets:
     * signal onsets: every bar where RSI(14) crosses below the v01 threshold (30)
     * actual entries: the trades the v01 backtest really opened (after cooldown / one-position limits)
   Baseline = a random entry in the same ticker at the same time of day: the exact average forward
   return over every day in the period for that (ticker, 5-min slot). Excess = signal - baseline.

2. Market exposure of the v01 run (value of open positions / equity, every 5-min tick) and an
   exposure-matched benchmark: the equal-weight 25-ticker basket bought with that fraction of the
   capital at the start, the rest in cash (0% interest), with and without costs.
"""
from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from hermes_trading.common import load_yaml, read_jsonl, tickers_from_goal

from . import costs
from .data import load_bars, regular_hours

HORIZONS = {"+5m": 1, "+30m": 6, "+1h": 12, "+1d": 78}
NY = "America/New_York"


def rsi_series(close: pd.Series, period: int = 14) -> pd.Series:
    """Same Wilder formula as hermes_trading.indicators.rsi, for every bar at once."""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    r = 100 - 100 / (1 + gain / loss)
    r[(loss == 0) & (gain > 0)] = 100.0
    r[(loss == 0) & (gain == 0)] = 50.0
    return r


def prepare(df: pd.DataFrame, period: int) -> pd.DataFrame:
    out = pd.DataFrame({"c": df["c"]})
    out["rsi"] = rsi_series(out["c"], period)
    for name, h in HORIZONS.items():
        out[name] = out["c"].shift(-h) / out["c"] - 1
    local = out.index.tz_convert(NY)
    out["slot"] = local.hour * 60 + local.minute
    return out


def signal_stats(frames: dict[str, pd.DataFrame], picks: dict[str, pd.DatetimeIndex], lo, hi) -> dict:
    """Mean forward return of picked bars vs the same-ticker, same-time-of-day average in [lo, hi)."""
    rows = []
    for t, f in frames.items():
        inper = f[(f.index >= lo) & (f.index < hi)]
        base = inper.groupby("slot")[list(HORIZONS)].mean()
        base_hit = (inper[list(HORIZONS)] > 0).groupby(inper["slot"]).mean()
        idx = picks.get(t)
        if idx is None or len(idx) == 0:
            continue
        sel = inper.loc[inper.index.intersection(idx)]
        for name in HORIZONS:
            b = base.loc[sel["slot"], name].to_numpy()
            bh = base_hit.loc[sel["slot"], name].to_numpy()
            for fwd, bb, hh in zip(sel[name].to_numpy(), b, bh):
                if np.isfinite(fwd) and np.isfinite(bb):
                    rows.append((name, fwd, bb, hh))
    out = {}
    df = pd.DataFrame(rows, columns=["h", "fwd", "base", "base_hit"])
    for name in HORIZONS:
        x = df[df["h"] == name]
        if x.empty:
            continue
        ex = x["fwd"] - x["base"]
        se = ex.std(ddof=1) / np.sqrt(len(ex)) if len(ex) > 1 else float("nan")
        out[name] = {"n": len(x), "signal_bps": x["fwd"].mean() * 1e4, "random_bps": x["base"].mean() * 1e4,
                     "excess_bps": ex.mean() * 1e4, "se_bps": se * 1e4, "t": ex.mean() / se if se else float("nan"),
                     "signal_hit": (x["fwd"] > 0).mean(), "random_hit": x["base_hit"].mean()}
    return out


def exposure(run: Path) -> dict:
    eq = pd.read_csv(run / "equity.csv")
    eq["ts"] = pd.to_datetime(eq["ts"], utc=True)
    events = []
    for t in read_jsonl(run / "state" / "trades.jsonl"):
        flow = -float(t["notional"]) if t["event"] == "open" else float(t["qty"]) * float(t["exit_price"])
        events.append((pd.Timestamp(t["ts"]), flow))
    ev = pd.DataFrame(events, columns=["ts", "flow"]).sort_values("ts", kind="stable")
    cash_after = 100_000 + ev["flow"].cumsum().to_numpy()
    pos = np.searchsorted(ev["ts"].to_numpy(), eq["ts"].to_numpy(), side="right")
    cash = np.where(pos > 0, cash_after[np.maximum(pos - 1, 0)], 100_000.0)
    exp = (eq["equity"].to_numpy() - cash) / eq["equity"].to_numpy()
    invested = exp > 1e-9
    return {"avg": float(exp.mean()), "share_of_time_invested": float(invested.mean()),
            "avg_when_invested": float(exp[invested].mean()) if invested.any() else 0.0, "max": float(exp.max())}


def basket_curve(bars: dict[str, pd.DataFrame], tickers: list[str], lo, hi) -> pd.Series:
    daily, shares = {}, {}
    for t in tickers:
        df = bars[t][(bars[t].index >= lo) & (bars[t].index < hi)]
        if df.empty:
            continue
        shares[t] = 1.0 / len(tickers) / float(df["c"].iloc[0])
        daily[t] = df["c"].groupby(df.index.tz_convert(NY).date).last()
    v = pd.DataFrame(daily).sort_index().ffill()
    return (v[list(shares)] * pd.Series(shares)).sum(axis=1)  # starts near 1.0


def matched(bars, tickers, lo, hi, e: float) -> dict:
    bh = costs.buy_and_hold(bars, tickers, str(lo.date()), str(hi.date()))
    curve = (1 - e) + e * basket_curve(bars, tickers, lo, hi).to_numpy()
    curve = np.concatenate([[1.0], curve])
    dd = float(np.max(1 - curve / np.maximum.accumulate(curve)))
    r = pd.Series(curve).pct_change().dropna()
    sharpe = float(r.mean() / r.std(ddof=1) * np.sqrt(252)) if r.std(ddof=1) > 0 else 0.0
    return {"exposure": e, "return": {k: e * v for k, v in bh["return"].items()}, "max_drawdown": dd, "sharpe": sharpe,
            "full_basket_return": bh["return"]}


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        raise SystemExit("usage: python -m backtest.diagnostics backtest/runs/<run-folder>")
    out = Path(argv[0]).resolve()
    goal = load_yaml(out / "inputs" / "goal.yaml")
    strat = load_yaml(out / "inputs" / "strategy.yaml")
    threshold, period = float(strat["entry"]["threshold"]), int(strat["entry"].get("period", 14))
    tickers = tickers_from_goal(goal)
    rep = json.loads((out / "report.json").read_text(encoding="utf-8"))
    periods = {name: rep["runs"][f"{name}_v01"]["period"] for name in ("train", "test")}

    first = pd.Timestamp(periods["train"]["start"]) - pd.Timedelta(days=10)
    raw = load_bars(tickers, "5Min", str(first.date()), periods["test"]["end"])
    bars = {t: regular_hours(df) for t, df in raw.items()}
    frames = {t: prepare(df, period) for t, df in bars.items() if not df.empty}

    result: dict = {"threshold": threshold}
    lines = [f"# Diagnostics: RSI({period}) < {threshold:g} signals and exposure (v01, no tuning)", ""]
    for name in ("train", "test"):
        lo, hi = pd.Timestamp(periods[name]["start"], tz="UTC"), pd.Timestamp(periods[name]["end"], tz="UTC")

        onsets = {t: f.index[(f["rsi"] < threshold) & (f["rsi"].shift(1) >= threshold)] for t, f in frames.items()}
        opens = [t for t in read_jsonl(out / f"{name}_v01" / "state" / "trades.jsonl") if t["event"] == "open"]
        entries: dict[str, list] = {}
        for o in opens:  # trade ts = bar close; the signal bar starts 5 minutes earlier
            entries.setdefault(o["ticker"], []).append(pd.Timestamp(o["ts"]) - timedelta(minutes=5))
        entries_idx = {t: pd.DatetimeIndex(v) for t, v in entries.items()}

        # check the vectorised RSI reproduces what the backtest logged at entry
        diffs = []
        for o in opens[:300]:
            bar = pd.Timestamp(o["ts"]) - timedelta(minutes=5)
            if bar in frames[o["ticker"]].index:
                diffs.append(abs(frames[o["ticker"]].loc[bar, "rsi"] - o["rsi"]))
        sig, ent = signal_stats(frames, onsets, lo, hi), signal_stats(frames, entries_idx, lo, hi)
        ex = exposure(out / f"{name}_v01")
        mt = matched(bars, tickers, lo, hi, ex["avg"])
        sc = rep["runs"][f"{name}_v01"]["costs"]
        result[name] = {"signal_onsets": sig, "actual_entries": ent, "exposure": ex, "matched": mt,
                        "rsi_check_max_abs_diff": float(max(diffs)) if diffs else None}

        def table(title: str, st: dict) -> list[str]:
            rows = [f"**{title}**", "", "| Horizon | Signals | Signal avg | Random avg (same ticker & time of day) | "
                    "Excess | ± 1 s.e. | t | Signal hit rate | Random hit rate |", "|---|---|---|---|---|---|---|---|---|"]
            for h, v in st.items():
                rows.append(f"| {h} | {v['n']:,} | {v['signal_bps']:+.1f} bps | {v['random_bps']:+.1f} bps | "
                            f"**{v['excess_bps']:+.1f} bps** | {v['se_bps']:.1f} | {v['t']:+.1f} | {v['signal_hit']:.0%} | "
                            f"{v['random_hit']:.0%} |")
            return rows + [""]

        lines += [f"## {name.title()}: {periods[name]['start']} to {periods[name]['end']}", "",
                  *table(f"Every RSI cross below {threshold:g} (signal onsets)", sig),
                  *table("Bars the v01 backtest actually bought", ent),
                  "**Exposure (v01)**", "",
                  f"- Average exposure {ex['avg']:.1%} of equity · invested {ex['share_of_time_invested']:.0%} of the time · "
                  f"{ex['avg_when_invested']:.1%} average when invested · peak {ex['max']:.1%}", "",
                  "| | No costs | After slippage | After slippage + spread | Max DD | Sharpe |", "|---|---|---|---|---|---|",
                  f"| Strategy v01 | {sc['gross']['return']:+.2%} | {sc['after_slippage']['return']:+.2%} | "
                  f"{sc['after_all']['return']:+.2%} | {sc['after_all']['max_drawdown']:.2%} | {sc['after_all']['sharpe']:.2f} |",
                  f"| Basket at {ex['avg']:.1%} exposure, rest cash | {mt['return']['gross']:+.2%} | "
                  f"{mt['return']['after_slippage']:+.2%} | {mt['return']['after_all']:+.2%} | {mt['max_drawdown']:.2%} | "
                  f"{mt['sharpe']:.2f} |",
                  f"| Basket at 100% (for reference) | {mt['full_basket_return']['gross']:+.2%} | "
                  f"{mt['full_basket_return']['after_slippage']:+.2%} | {mt['full_basket_return']['after_all']:+.2%} | | |",
                  "", f"_RSI check: vectorised RSI vs RSI logged at entry, max difference "
                  f"{result[name]['rsi_check_max_abs_diff']:.4f}_", ""]
    lines += ["Notes: forward returns are close-to-close in regular-hours bars, so +30m/+1h/+1d from late-day signals "
              "include the overnight gap. Signals overlap in time and across correlated tickers, so the t-values "
              "overstate significance. Matched benchmark = one buy at the period start (no rebalancing), costs on the "
              "invested fraction only."]
    text = "\n".join(lines) + "\n"
    (out / "diagnostics.md").write_text(text, encoding="utf-8")
    (out / "diagnostics.json").write_text(json.dumps(result, indent=1, default=float), encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
