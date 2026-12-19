# Pre-registration: Accruals Signal Test

**Version:** 1.0 · **Drafted:** December 18, 2026 · **Owner:** Ethan Martin
**Status:** Spec only. No return data has been computed or viewed for this test.

This file is committed to git **before** any returns are computed. The commit timestamp is the proof that the rules came first. Any change after that is a dated amendment at the bottom of this file, committed before the step it affects.

---

## 1. Hypothesis

Companies whose reported earnings are mostly accruals (earnings well above operating cash flow) subsequently underperform companies whose earnings are backed by cash.

**Tradeable form (long-only):** an equal-weight portfolio of the lowest-accrual stocks, rebalanced monthly, beats an equal-weight portfolio of the whole eligible universe after costs.

---

## 2. Data sources

| Data | Source | Notes |
|---|---|---|
| Financial statements | SEC EDGAR XBRL `companyfacts` API (data.sec.gov) | Free. Includes the filing date and accession number for every fact. |
| Industry (SIC code) | SEC EDGAR `submissions` API | Used only for exclusions. |
| Shares outstanding | `dei:EntityCommonStockSharesOutstanding` from the same 10-K | Cover-page value, as of the cover date. |
| Daily prices | Alpaca historical daily bars, `adjustment=all` (splits and dividends) | **Feed:** use `sip` if the account can query historical SIP bars. If it can't, use `iex` closes and drop the dollar-volume filter in §3 (IEX volume is only a small slice of total volume, so the filter would be meaningless). Record which feed was used. |
| Factor returns (report-only) | Kenneth French Data Library (FF5 + momentum, monthly) | For the diagnostic in §8 only. |

---

## 3. Universe (rebuilt every month-end)

A stock is eligible at formation date *t* (last trading day of the month) if all of the following hold:

1. Files a **10-K** with the SEC (excludes foreign filers on 20-F, ADRs, ETFs, funds).
2. **SIC code not in** 6000–6999 (financials) or 4900–4999 (utilities). Accruals mean something different for banks, insurers and regulated utilities.
3. Has a valid accruals value under §4, from a 10-K **filed at least 1 trading day before *t*** and **no more than 15 months before *t***.
4. **Price ≥ $5** at the formation close.
5. **Market cap ≥ $300M** at formation (formation close × cover-page shares outstanding from the most recent 10-K).
6. **20-day average daily dollar volume ≥ $2M** (SIP feed only; see §2).
7. Has an Alpaca daily price on the formation date.

The universe is built from EDGAR filers, not from a hand-picked list and not from a list of currently listed stocks. That reduces survivorship bias (see §10).

---

## 4. Signal definition: accruals (cash-flow method)

For each company and fiscal year *y*, using **only the original 10-K for year *y*** (form = `10-K`, fp = `FY`, earliest `filed` date for that fiscal period; ignore 10-K/A amendments and any later restated comparatives):

```
Accruals_y = (Earnings_y − CFO_y) / AvgAssets_y
AvgAssets_y = (Assets_y + Assets_{y−1}) / 2     # both values taken from the year-y 10-K
```

**XBRL tags, in fallback order** (use the first one present; record which one was used):

- **Earnings_y:** `IncomeLossFromContinuingOperations` → `NetIncomeLoss`
- **CFO_y:** `NetCashProvidedByUsedInOperatingActivitiesContinuingOperations` → `NetCashProvidedByUsedInOperatingActivities`
- **Assets:** `Assets`

**Exclude the firm-year if:**
- any component is missing,
- the flow items' duration is not between 350 and 380 days,
- `AvgAssets_y ≤ 0`.

**Signal date:** the 10-K's `filed` date plus 1 trading day. A firm-year enters portfolios only at the first month-end on or after the signal date.

---

## 5. Portfolios

At each formation date *t*:

1. Rank all eligible stocks by `Accruals` into **quintiles**. **Q1 = lowest accruals** (cash-backed earnings); **Q5 = highest accruals.**
2. Form equal-weight portfolios for Q1 through Q5 and for the full eligible universe (**EW-Universe**).
3. Hold from the formation close (*t*) to the next month's formation close (*t+1*). Rebalance back to equal weight at every formation date.

**Returns:** daily close-to-close on adjusted prices, compounded to monthly.

**Delistings / missing prices mid-month:** the position earns its return up to the last available price and is then held as cash (0%) until the next rebalance. Count these events by quintile and report them (§7).

**Benchmarks:**
- **Primary:** EW-Universe (same universe, same rebalancing, same costs). Both portfolios are fully invested, so this is the exposure-matched comparison.
- **Context only:** SPY buy-and-hold.

---

## 6. Costs

- **10 bps per side** on all traded value at each rebalance, including trades to restore equal weights. Applied to both Q1 and EW-Universe.
- Alpaca charges no commissions; the 10 bps stands in for spread and slippage in mid-cap and small-cap names.
- **Sensitivity (report-only):** repeat at 20 bps per side. Not used for pass/fail.

---

## 7. Data audit (done BEFORE any returns are computed)

Claude Code builds the dataset and produces the items below **without computing or looking at any return statistics.** This output is committed to git before §8 is run.

1. Eligible stocks per month (min, median, max) and stocks per quintile.
2. Share of firm-years using each XBRL tag fallback.
3. Distribution of filing lag (fiscal year-end to `filed` date).
4. **Missing price data by accruals quintile:** the share of EDGAR firm-years that pass every filter except having Alpaca price data, split by quintile. If missingness differs a lot between Q1 and Q5, flag it, because that means survivorship could bias the result.
5. **Hand check by Ethan:** 10 randomly chosen firm-years (random seed recorded). For each one, Ethan compares the computed Earnings, CFO, Assets and Accruals against the actual 10-K on EDGAR. Every mismatch must be explained or fixed before the returns step. The fix and the rerun of this check go in an amendment.
6. Which price feed was used (SIP or IEX).

---

## 8. Sample periods and test sequence

| Period | Holding months | Use |
|---|---|---|
| **Primary** | Jan 2016 – Dec 2023 (96 months) | Pass/fail criteria 1–3 |
| First half | Jan 2016 – Dec 2019 | Criterion 3 |
| Second half | Jan 2020 – Dec 2023 | Criterion 3 |
| **Holdout** | Jan 2024 – Nov 2026 | Criterion 4. Run **once**, only after the primary results are committed. |

**Sequence (each step committed to git before the next):**
1. This spec.
2. The data audit (§7), including Ethan's hand check.
3. Primary-period results.
4. Holdout results.

---

## 9. Pass/fail criteria (ALL must hold)

Let **Excess** = monthly return of Q1 minus monthly return of EW-Universe, both after 10 bps per side.

1. **Tradeable edge (primary period):** mean monthly Excess > 0, with a Newey–West t-statistic (3 lags) giving **two-sided p < 0.05**.
2. **The signal sorts returns (primary period):** mean monthly (Q1 − Q5) **before costs** > 0, Newey–West (3 lags), **two-sided p < 0.05**.
3. **Not one lucky stretch:** mean monthly Excess after costs is **positive in both halves** of the primary period.
4. **Holdout:** mean monthly Excess after costs over the holdout is **> 0**.

If criterion 1, 2 or 3 fails, the holdout is still run once and reported, but the test is recorded as **FAIL**.

---

## 10. Report-only diagnostics (not used for pass/fail)

- Mean monthly returns for Q1 through Q5 (is there a rough downward pattern?).
- Annualized return, volatility, Sharpe and max drawdown for Q1, EW-Universe and SPY.
- Monthly turnover and dollar costs for Q1.
- Results at 20 bps per side.
- **Factor check:** regress Q1 Excess on Fama–French 5 factors plus momentum and report the intercept (alpha) and loadings. If the excess return is fully explained by size, value or profitability exposure, the "edge" can probably be had more cheaply through a factor ETF.
- Sector weights of Q1 compared with EW-Universe.
- Delisting and missing-price counts by quintile.

---

## 11. Decision rules (fixed now)

- **PASS:** paper-trade the monthly Q1 portfolio on Alpaca for **at least 6 months** and compare live results month by month against the backtest. No real money before that comparison is done. Any practical simplification for live trading (e.g., holding fewer names) gets its own pre-registration.
- **FAIL:** record the result in `backtest/RESULTS.md` and stop. No variants (deciles instead of quintiles, a different accruals definition, trailing-twelve-month data, sector-neutral ranking, different filters) are tested on this data as if they were confirmatory. Any variant needs a new pre-registration and is labeled exploratory.

---

## 12. Known limitations (stated in advance)

- **Survivorship:** EDGAR keeps filings from companies that later delisted, but Alpaca may not have prices for all of them, and CIK-to-ticker matching for old or renamed companies is imperfect. §7 item 4 measures how much this matters.
- **Price feed:** if only IEX history is available, closes for smaller stocks may be stale, and the liquidity filter is dropped.
- **Execution:** trades are assumed at the formation close. Real fills would come slightly later; the cost assumption is meant to cover this.
- **Delistings:** a firm that delists for bad reasons may lose more than its last traded price shows. That would mostly hurt high-accrual firms, so it biases the test slightly **against** finding the effect.
- **Published anomaly:** the accruals effect has been public since the mid-1990s and may have weakened. Finding out whether it still works is part of the point.

---

## Amendments

*(None yet. Format: date · what changed · why · which step it affects. Each amendment is committed before that step runs.)*
