# Pre-registered test: does an RSI(14) < 30 signal on 5-min bars beat the market over the next day?

Status: **REGISTERED, NOT RUN.** Written and committed before any data for this test was downloaded or looked at.
Any change after this commit is an amendment: committed as a separate, dated commit **before** the run, with the
reason. After the run, nothing in this file changes; results go in `PREREG_1DAY_RSI_RESULTS.md`.

## Why this test

In the Hermes backtest (25 tickers, Dec 2025–Dec 2026, see `RESULTS.md`), the 1-day forward return after an
RSI < 30 signal was the only horizon that looked positive in both train and test:
- **Train:** +16.9 bps vs. random, t ≈ 2.5.
- **Test:** +27.5 bps vs. random, t ≈ 3.1.

Those numbers were found by looking at four horizons, so they may be luck. This test checks them once, on
data never used for anything in this project, as a strategy that pays costs and has to beat a passive benchmark.

## Hypothesis

**H1.** A long-only rule exists that:
- buys a large-cap US stock when its RSI(14) on regular-hours 5-minute bars first crosses below 30;
- holds it for exactly one trading day (78 bars);
- after costs, earns more than an equal-weight basket of the same stocks held at the same average exposure.

**H0.** It does not.

## Data (none of it seen before)

- **Universe:** 89 stocks. This is the S&P 100 list pinned below, minus the 25 Hermes tickers and GOOG (same company as GOOGL).
  - The list reflects index membership around 2025 from Claude's knowledge, not an official historical constituent file.
  - Using today's survivors adds survivorship bias, which favours both the strategy and the benchmark equally.

  `ABBV ABT ACN ADBE AIG AMGN AMT AXP BA BAC BK BKNG BLK BMY BRK.B C CHTR CL CMCSA COF COP COST CRM CSCO CVS CVX DE DHR DIS DUK EMR F FDX GD GE GILD GM GS HD HON IBM INTC INTU ISRG JNJ KO LIN LLY LMT LOW MA MCD MDLZ MDT MET META MMM MO MRK MS NEE NFLX NKE NOW ORCL PEP PFE PG PM PYPL QCOM RTX SBUX SCHW SO SPG T TGT TMO TMUS TXN UBER UNH UNP UPS USB V VZ WFC`
- **Period:** signals from the first session of 2023-01-03 through 2025-11-28. Bars from 2022-12-01 are used only to warm up RSI. An entry needs its full 78-bar exit inside the period, so later signals are dropped.
- **Bars:** Alpaca `v2/stocks/bars`, `feed=iex`, `adjustment=all`, 5Min, regular hours only (09:30–16:00 New York). This matches the backtest and the live worker.
- **Data-quality rule (fixed now):** a ticker is excluded if it has fewer than 90% of the expected regular-hours bars in the period. Any exclusions are reported by name. No other filtering.
- **What "unseen" means:** neither of us has looked at these bars or at any RSI result for these stocks in this window. Claude does have general knowledge of how markets moved in 2023–2025, which is why the rules below are fixed in advance and not tuned.

## Rules (no parameters may change)

- **RSI:** Wilder RSI(14), the same formula as `hermes_trading/indicators.py`. It runs across days on the continuous regular-hours series, as the worker does.
- **Signal:** bar *t* where RSI[t] < 30 and RSI[t−1] ≥ 30 (an onset, not every bar below 30).
- **Entry:** at the close of signal bar *t*. That's the first price the worker can act on, since it only uses finished bars.
- **Exit:** at the close of bar *t + 78*, one trading day later, counted in regular-hours bars. No stop loss, no RSI exit, no other exit.
- **One position per ticker:** signals on a ticker already held are ignored. There is no cooldown otherwise.
- **Sizing:** each entry is 1% of current equity (marked to market at the bar close). Start with $100,000. If cash is short, the entry is skipped and counted. No leverage, no shorting.
- **Costs per side:**
  - 5 bps slippage, the same as the backtest.
  - Plus a half spread of 2 bps for every stock. That is 7 bps per side, 14 bps per round trip.
  - Results are also reported with no costs and with slippage only, but **pass/fail uses full costs.**

## Benchmark: exposure-matched basket

- **What it is:** an equal-weight buy-and-hold of the same included tickers, bought at the first bar's close on 2023-01-03 and held to the end.
- **Scaling:** it is scaled to the strategy's **average exposure** (time-weighted share of equity in stocks), with the rest in cash at 0%.
- **Costs:** the same 7 bps per side on the invested part, paid once on entry and once at the end.

## Pass / fail (decided now)

H1 **passes only if all three hold:**

1. **Beats the basket after full costs:** the strategy's total return is higher than the exposure-matched basket's.
2. **Significant by day:**
   - Build the daily excess-return series (strategy daily return − matched basket daily return, one value per trading day).
   - Its mean must be > 0 with a one-sided p < 0.05.
   - Use Newey–West standard errors with 5 lags, because positions overlap into the next day.
3. **The signal survives costs, grouped by day:**
   - For each signal, take its 78-bar forward return minus the same-ticker, same-time-of-day average forward return over the whole period (the "random entry" baseline used in `diagnostics.py`).
   - Average those excess returns by signal date, so one day with many correlated signals counts once.
   - The mean of the daily averages must exceed **14 bps** (one round trip). Its one-sided p must be < 0.05, using a plain t-test on the daily means with Newey–West lag 1.

Anything else is a **FAIL**. A fail is reported as plainly as a pass, and there is no re-run with different settings.

## Reported but not used for pass/fail

- The +5m, +30m and +1h horizons.
- Results per calendar year (2023, 2024, 2025).
- Trade count, skipped entries, average exposure, max drawdown and Sharpe.
- The strategy vs. SPY buy-and-hold.

## Amendment 1 (2026-12-18, before any data was downloaded): clarifications only, no rule changed

1. **Criterion 3's p-value:** it tests H0 "mean ≤ 0". The 14 bps is a separate bar the mean itself must clear.
2. **p-values:** all use the normal approximation with Newey–West (Bartlett kernel) standard errors.
3. **"Expected bars" for the 90% coverage rule:** the union of every universe ticker's regular-hours bar times in the period. This is the trading calendar as seen in the data, half days included.
4. **The 78 bars are counted in each ticker's own bar series.** IEX skips a 5-minute bar with no trades, so a hold can occasionally run slightly past one day.
5. **Several events on the same bar:**
   - exits are processed first, then entries in alphabetical order by ticker;
   - entry sizing uses equity marked at that bar's closes, or the last known close for a ticker with no bar.
6. **Average exposure:** the mean, over every bar time in the period, of stock value ÷ equity.
7. **Daily series:**
   - each day's value is the equity at that day's last bar;
   - the first day is measured against the $100,000 start;
   - the basket uses the same days.
8. **Criterion 3 baseline and signals:**
   - the baseline is per ticker and 5-minute time-of-day slot, over every bar in the period whose 78-bar window ends inside the period;
   - criterion 3 uses every signal, including ones not traded because the ticker was already held or cash was short.
9. **Per-year results** compound within each calendar year.

## Procedure

1. Commit this file.
2. The user says go.
3. Download the data.
4. Run once with code written to this spec. The code is committed before the run, with no results in that commit.
5. Write the results file, which includes the code commit hash and any data exclusions.
