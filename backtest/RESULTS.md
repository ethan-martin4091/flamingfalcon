# Backtest results: Hermes worker, strategy v01

Run on 2026-12-18. Nothing here was tuned: every number is the v01 strategy as deployed
(RSI(14) on 5-minute bars, buy below 30, sell above 55, 2% stop, 2–4% of equity per position).

**Bottom line:** the RSI signal has a small positive edge, but it is smaller than trading costs. After
costs the strategy lost money in both periods. It also did worse than simply holding the same 25
tickers at the same average exposure (about 12–14% of capital, the rest in cash), both before and
after costs.

## Setup

| | |
|---|---|
| Data | Alpaca IEX 5-minute bars, regular hours only, 25 tickers from `state/goal.yaml` (≥98% bar coverage each) |
| Train / test | 2025-12-18 → 2026-09-18 (9 months) / 2026-09-18 → 2026-12-18 (3 months) |
| Engine | The live `Worker.tick()` replayed bar by bar on a simulated clock; decision at bar close, filled at that close. One NVDA trade was checked by hand: no lookahead, RSI and fill match. |
| Capital | $100k simulated sleeve, same sizing and drawdown halt as live |
| Costs | 5 bps slippage per side (simulated) plus half the estimated quoted spread per side (per-ticker estimate, 1-cent floor; see `costs.py`). The spread column likely double-counts part of the slippage for liquid names. |
| Reflection | Fallback rule with the "raise the buy trigger" rule **off**. It never fired, so "tuned" = v01. Window: 150 trades or 7 days (the earlier runs used 20). |
| Not modelled | News and sentiment (no history), borrowing, taxes, intrabar stop fills |

## 1. Returns vs buy-and-hold

| Train (9 mo) | Trades | No costs | After slippage | After slippage + spread | Max DD | Sharpe |
|---|---|---|---|---|---|---|
| Strategy v01 | 2,863 | +6.34% | −0.12% | **−1.05%** | 4.2% | −0.33 |
| Buy & hold, 25 tickers equal weight | – | +69.59% | +69.46% | **+69.44%** | 13.1% | 2.70 |
| Buy & hold, SPY | – | +13.46% | +13.35% | **+13.35%** | 8.9% | 1.40 |

| Test (3 mo) | Trades | No costs | After slippage | After slippage + spread | Max DD | Sharpe |
|---|---|---|---|---|---|---|
| Strategy v01 | 1,052 | −1.24% | −3.66% | **−4.03%** | 5.5% | −2.50 |
| Buy & hold, 25 tickers equal weight | – | −5.85% | −5.95% | **−5.96%** | 19.0% | −0.54 |
| Buy & hold, SPY | – | −5.52% | −5.62% | **−5.62%** | 11.6% | −0.94 |

Cost drag on $100k: train $7,396 (slippage $6,464 + spread $931), test $2,783. Break-even cost in
training was about 4.9 bps per side. Win rate 59% / 56%, but 613 / 286 stop-outs at −2% outweigh many
small RSI-exit gains. Average hold is about 10 hours (positions often carry overnight).

## 2. Is the signal any good? Forward returns after a buy signal

Close-to-close from the signal bar, before costs. "Random" = the average forward return of the same
ticker at the same 5-minute time of day over every day in the period. Excess = signal − random.

| Excess return | +5m | +30m | +1h | +1d |
|---|---|---|---|---|
| Train · every RSI cross below 30 (5,242) | +0.9 bps | +0.4 bps | +2.5 bps | +16.9 bps |
| Train · bars actually bought (2,863) | +2.4 bps | +2.4 bps | +3.4 bps | +12.2 bps |
| Test · every RSI cross below 30 (~2,040) | +4.7 bps | +9.3 bps | +2.2 bps | +27.5 bps |
| Test · bars actually bought (~1,050) | +8.0 bps | +13.1 bps | +0.1 bps | +9.0 bps |

- **Training:** the intraday edge is indistinguishable from zero (t below 1). Only the next-day horizon is positive.
- **Test:** +5 to +13 bps at 5–30 minutes. That looks significant (t ≈ 3), but signals overlap in time and across correlated tickers, so the real significance is lower.
- **Against costs:** a round trip costs about 10–13 bps, more than the intraday excess return in training and comparable to it in test.

## 3. Exposure and an exposure-matched benchmark

The strategy has a position open 96% of the time but averages only **12.3% (train) / 14.4% (test)**
of equity invested, peaking at 55–63%.

| | No costs | After slippage | After slippage + spread | Max DD | Sharpe |
|---|---|---|---|---|---|
| Train · strategy v01 | +6.34% | −0.12% | −1.05% | 4.2% | −0.33 |
| Train · basket at 12.3%, rest cash | +8.54% | +8.53% | +8.53% | 2.3% | 2.46 |
| Test · strategy v01 | −1.24% | −3.66% | −4.03% | 5.5% | −2.50 |
| Test · basket at 14.4%, rest cash | −0.84% | −0.86% | −0.86% | 2.9% | −0.69 |

Taking the same amount of market risk passively beat the strategy in both periods, before and after
costs, with lower drawdown. Its smaller loss than full buy-and-hold in the test quarter comes from
holding little stock, not from timing.

## Reproduce

```
uv run python -m backtest.run                         # train/test, fallback reflector, threshold rule off
uv run python -m backtest.diagnostics backtest/runs/<run-folder>
```

Source runs (not in git): `backtest/runs/20261218-135601-fallback-threshold-off/` (`report.md`, `diagnostics.md`).
Market data is cached in `backtest/data/` (not in git) and downloads again on first run.
