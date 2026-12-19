# Results: pre-registered 1-day RSI test

**Verdict: FAIL.** Criterion 3 passed; criteria 1 and 2 failed. The spec requires all three.

- **Spec:** `PREREG_1DAY_RSI.md`. Rules committed in `5f692d6`, Amendment 1 (clarifications) and the test code in `fea467e`. Both were committed before any data was downloaded.
- **Run:** once, 2026-12-18, with code at commit `fea467e`. There was no re-run and no change after seeing results.
- **Raw output:** `backtest/runs/prereg_1day/result.json` (not in git).

## The three pass/fail criteria, as written in the spec

| # | Criterion (spec wording) | Result | Pass? |
|---|---|---|---|
| 1 | Strategy total return after full costs is higher than the exposure-matched basket's | Strategy **−18.69%** vs. basket **+18.00%** | **FAIL** |
| 2 | Daily excess return (strategy − matched basket) has mean > 0, one-sided p < 0.05, Newey–West 5 lags | Mean **−5.1 bps/day**, t = −9.43, p ≈ 1.00 (n = 729 days) | **FAIL** |
| 3 | Signal's 78-bar excess over the same-ticker, same-time-of-day baseline, averaged by signal date: mean > 14 bps and one-sided p < 0.05 (t-test on daily means, Newey–West lag 1) | Mean **+15.7 bps**, s.e. 3.7, t = 4.27, p < 0.0001 (56,151 signals on 728 days) | **PASS** |

## What it means

- **The signal effect is there.** Out of sample, on new stocks and years, the day after an RSI < 30 cross beat a random entry at the same time of day by about 16 bps. That clears the 14 bps cost bar on the per-day average, as criterion 3 asks.
- **It still doesn't make money as a strategy, because:**
  - Criterion 3 counts every signal, with each day weighted equally.
  - The strategy, holding one position per ticker, could take only 22,225 of the 56,151 signals.
  - It paid 14 bps on every round trip, roughly $31k on $100k over the period.
  - It still had to keep up with a market that went up strongly. Even with no costs the strategy made +10.98%, against +18.08% for the matched basket.
- After costs it lost money in every year.

## Data and limitations

- **Universe:** the 89 stocks pinned in the spec. **17 were excluded** by the pre-registered 90% coverage rule. Coverage is the share of the 56,562 expected regular-hours bars:
  - AMGN 88%, BKNG 33%, BLK 52%, BRK.B 85%, CHTR 85%, COST 77%, DE 84%, FDX 88%, GD 75%, GS 84%, INTU 83%, ISRG 83%, LIN 85%, LMT 75%, NOW 78%, SPG 79%, TMO 88%.
  - The test ran on the remaining **72**.
  - The excluded names are mostly high-priced stocks with thin IEX trading, so the tested universe leans toward more heavily traded, lower-priced names.
- **Index membership (limitation):**
  - The ticker list is an approximate S&P 100 as of about 2025, from Claude's knowledge. It is not an official historical constituent file, so a few names may not have been in the index for the whole period, or at all.
  - It is also a list of today's survivors. That biases both the strategy and the benchmark upward.
  - The list was kept as is at the user's request.
- **Data feed:** IEX bars cover only IEX's share of trading, so prices on thinly traded bars can differ from the consolidated tape.
- **Costs:** a flat 7 bps per side for every stock, as in the spec. Real spreads differ by stock.

## Reported in the spec but not used for pass/fail

| | No costs | Slippage only | Full costs |
|---|---|---|---|
| Strategy total return | +10.98% | −11.14% | −18.69% |
| Matched basket total return | +18.08% | +18.02% | +18.00% |
| Strategy max drawdown | 6.5% | 17.0% | 22.5% |
| Strategy Sharpe | 0.72 | −0.75 | −1.33 |
| Strategy win rate | 52.5% | 49.5% | 48.3% |

- **Trades:** 22,225, with none skipped for lack of cash. Average exposure was 31.4%.
- **SPY buy-and-hold, gross:** +84.25%.
- **By year, full costs:**
  - 2023: strategy −8.93% vs. basket +4.85%
  - 2024: strategy −7.84% vs. basket +5.94%
  - 2025 (through Nov 28): strategy −3.13% vs. basket +6.23%
- **Signal excess at shorter horizons** (averaged by day, Newey–West lag 1):
  - +5m: +0.9 bps (t 3.3)
  - +30m: +3.9 bps (t 6.0)
  - +1h: +5.5 bps (t 5.6)
