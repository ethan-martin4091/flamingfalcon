# Case Study: Testing an Intraday RSI Strategy

**Ethan Martin · December 2026 · Hermes Trading**

**Summary:** I built an automated intraday trading system and deployed it on a paper account, then tested whether its signal actually worked. I added realistic costs, fair benchmarks, and a pre-registered test on data I hadn't seen. The signal has a small, real effect (about 16 bps better than a random entry over one day), but that isn't enough to cover trading costs, so I retired the strategy. All results are backtests and paper trading; no real money was used.

---

## The system

- **Live worker:** a Python service on Railway, trading an Alpaca paper account.
- **Universe:** 25 hand-picked tickers (`goal.yaml`).
- **Strategy v01:** buy when 14-period RSI on 5-minute bars crosses below 30; sell when RSI recovers or on a −2% stop.
- **Self-adjustment rule:** loosened the buy trigger whenever returns fell short of target.

## Step 1: The first backtest showed the auto-tuner was making things worse (2-month smoke test, Oct 18 – Dec 18, 2026)

| Run | Trades | Return | Score |
|---|---|---|---|
| Train, v01 | 397 | −1.93% | −0.47 |
| Train, tuned | 922 | −5.51% | −1.00 |
| Test, v01 | 340 | −0.76% | −0.25 |
| Test, tuned | 1,189 | −4.59% | −1.00 |

Tuning made the **training** results worse too, so this wasn't overfitting. The rule was pushing in the wrong direction: it added more losing trades whenever results were weak. I turned it off.

## Step 2: Realistic costs and benchmarks (Dec 2025 – Dec 2026)

| Period | Strategy, no costs | Strategy, after costs | Buy & hold, 25 tickers, after costs | Buy & hold, SPY, after costs |
|---|---|---|---|---|
| Train (Dec 18, 2025 – Sep 18, 2026) | +6.34% | −1.05% | +69.44% | +13.35% |
| Test (Sep 18 – Dec 18, 2026) | −1.24% | −4.03% | −5.96% | −5.62% |

- **Costs erased the training profit.** Over 2,863 trades it made $6,340 before costs and paid $7,396 in costs. To break even, costs would have to stay under about 4.9 bps per side.
- **The payoffs were lopsided.** It won 56–59% of trades, but 613 stop-outs at −2% outweighed many small RSI-exit gains.
- **The ticker list showed signs of hindsight.** The hand-picked 25 beat SPY by 56 points in training, then matched SPY in the test period.

## Step 3: Does the signal predict anything?

- **Signal vs. random entry:** in training, the extra return 5 minutes to 1 hour after a signal was +0.4 to +3.4 bps. That's indistinguishable from zero and below the 10–13 bps a round trip costs.
- **Exposure-matched benchmark:** the strategy had only 12–14% of its money invested on average. Simply holding the basket at that same exposure beat it in both periods, before and after costs. (Plain buy-and-hold is the wrong comparison here: a strategy that sits mostly in cash will "beat" the market in any downturn.)
- **One lead:** one trading day after a signal, entries beat random by +17 bps (train) and +27.5 bps (test).

## Step 4: A pre-registered test of the one-day effect

I found the one-day lead only after looking at many numbers, so I tested it **once**, on data I hadn't seen, with the rules committed to git before any results existed.

- **Data:** signals from Jan 2023 to Nov 2025, entirely before the earlier backtest window; 72 large-cap stocks from an approximate S&P 100 list that weren't in my original list.
- **Rules:** buy when 5-minute RSI crosses below 30, sell one trading day (78 bars) later; 1% of equity per trade; 7 bps per side in costs.
- **Timeline:** spec committed at 21:12, results committed at 21:31.

| Criterion (all three required) | Result | |
|---|---|---|
| 1. Beats the exposure-matched basket after costs | −18.69% vs. +18.00% | **FAIL** |
| 2. Daily excess return > 0 (Newey–West) | −5.10 bps/day, t = −9.43 | **FAIL** |
| 3. Signal edge clears the 14 bps round-trip cost (grouped by day) | +15.74 bps, t = 4.27 | PASS |

**Verdict: FAIL.** The bounce after an oversold reading is real and statistically significant, but it's only about 1.7 bps above trading costs. The tradeable version lost 18.7%, while holding the same stocks at the same exposure gained 18.0%.

## Engineering problems found along the way

- **Live trading ran a different strategy than the backtest.** The worker acted on unfinished 5-minute bars. Fixed: it now uses finished bars only.
- **Live and backtest used different data.** The live feed was yfinance and the backtest used Alpaca IEX. Both now use Alpaca, and a replay matched all 15 of one day's trades.
- **The log said "goal met" when it wasn't.** The reflection log printed that message whenever no change was proposed, even when goals were missed. Fixed.
- **The evaluation window was too short.** At 20 trades, the per-window Sharpe swung from −8,423 to +449. It's now every 150 trades or 7 days.
- **A sell guard was added,** so the worker can only sell positions it opened.
- **The LLM reflector was deliberately not run.** With no edge to tune, it would only have chased noise, at real API cost.

## Lessons

1. **Test the signal before building infrastructure.** A signal-vs-random check takes minutes; the live system took days.
2. **Compare against an exposure-matched benchmark,** not just buy-and-hold.
3. **A statistically real effect can still be untradeable.** Significance and profit are different questions.
4. **Write the rules down and commit them before seeing results.** A clear FAIL is a useful answer.
5. **Watch for hindsight in how the universe is chosen.**

## Next

A pre-registered test of the accruals (earnings-quality) signal, using point-in-time SEC filings: see `backtest/PREREG_ACCRUALS.md`.

---

*Stack: Python, Alpaca API (paper), Railway, SEC EDGAR, git. Built with Claude Code.*
