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

*(Format: date · what changed · why · which step it affects. Each amendment is committed before that step runs.)*

### Amendment 1 · 2026-12-18 · affects §7 data audit onward (committed before any data is built)

**Why:**
- Data checks on 2026-12-18, before any dataset was built and with no returns, found the following:
  - Alpaca SIP daily history starts 2016-01-04, and this account has no IEX history that early.
  - EDGAR has no ticker for delisted companies, and `companyfacts` has no ticker field.
  - Split- and dividend-adjusted prices distort price levels in the past.
  - EDGAR's `fy` label belongs to the filing, not the value.
  - `companyfacts` drops per-class share counts.
- The changes below were decided by Ethan.

**A1.1 Price feed (§2).**
- **SIP**, verified. This account can query SIP daily bars from 2016-01-04 on, including consolidated volume.
- The §3 dollar-volume filter therefore applies.
- Recent SIP data (the last 15 minutes) is not available; this does not affect the test.

**A1.2 Sample periods (§8).**
- SIP history starts 2016-01-04, so there is no formation close for January 2016, and the first 20-day volume window completes in February.
- New periods:
  - **Primary:** Mar 2016 – Dec 2023, 94 holding months. The first formation date is 2016-02-29.
  - **First half:** Mar 2016 – Dec 2019.
  - **Second half:** Jan 2020 – Dec 2023.
  - **Holdout:** unchanged, Jan 2024 – Nov 2026.

**A1.3 Raw vs. adjusted prices (§2, §3, §5).**
- **Raw closes** (`adjustment=raw`) are used for:
  - the $5 price filter;
  - market cap (raw formation close × cover-page shares);
  - the 20-day dollar-volume filter (raw close × raw volume).
- **Adjusted closes** (`adjustment=all`) are used only for returns.
- Why: adjusted history rescales past prices for later splits and dividends, so a stock that later split can fail the $5 filter.

**A1.4 Picking values by period end date (§4).**
1. **A 10-K's fiscal period end:** the latest `end` date of an `Assets` fact reported in that filing (same accession number), counting only `form = 10-K`.
2. **The original 10-K for that period end:** among all `form = 10-K` filings with that period end, the one with the earliest `filed` date. Values come only from that filing. EDGAR's `fy` and `fp` labels are not used, because they describe the filing, not the value.
3. **Flow values (Earnings_y, CFO_y):** a tag counts as present only if that filing has a fact for it with `end` = the period end and a duration of 350–380 days. Tags are tried in the fallback order of §4. If no tag qualifies, the firm-year is excluded.
4. **Assets:**
   - Assets_y is the `Assets` value at the period end.
   - Assets_{y−1} is the latest `Assets` value in the same filing whose date is 350–380 days before the period end.
5. **Conflicts:** if one filing reports two different values for the same tag and date, the firm-year is excluded as ambiguous. Each exclusion reason is counted in the audit.

**A1.5 Ticker matching by CIK (§3, §12). No name matching.**
1. **Candidates, in order:**
   - (a) the SEC's current ticker list (`company_tickers_exchange.json`) for that CIK;
   - (b) only if (a) gives no accepted symbol: the trading symbol(s) on that 10-K's XBRL cover page (`dei:TradingSymbol`), which exists only for filings from mid-2019 on.
   - SEC class notation is converted to Alpaca's (for example `BRK-B` becomes `BRK.B`).
2. **Acceptance:**
   - A symbol is accepted for a firm-year only if Alpaca has a SIP daily bar for it on the validation date.
   - The validation date is the first trading day on or after the 10-K's `filed` date, or 2016-01-04 if the filing is older, because SIP history starts then.
3. **One listing per CIK:**
   - If several symbols are accepted for a CIK (share classes), the one with the highest 20-day raw dollar volume at each formation date is used.
   - That listing's raw close is used for the price, market-cap and volume filters, and its adjusted prices for returns.
4. **Collisions:** if two CIKs map to the same symbol on the same formation date, both are dropped for that date. Collisions are counted.
5. **Unmatched:** everything unmatched counts as missing price data in §7 item 4.

**A1.6 Share classes (§3).**
- **Shares outstanding:** the sum of `dei:EntityCommonStockSharesOutstanding` over every share class reported on that 10-K's cover page.
- **Where the value comes from:**
  - the `companyfacts` value when it exists and the CIK has only one symbol in the SEC's current list;
  - otherwise the 10-K's own XBRL cover page, summing all classes reported there.
- **Partial data:** if only some classes are available, the partial sum is used for the market-cap filter. If none are available, the firm-year is excluded.
- **Returns:** the single class chosen in A1.5.3.

**A1.7 SEC access.**
- The SEC User-Agent is read from `SEC_USER_AGENT` in `.env`. It is never written in code or committed.
- Requests stay under SEC's rate limit: at most 5 per second, with backoff on refusals.

**A1.8 Audit details (§7). Fixed now so the audit can't be shaped by its output.**
1. **Formation dates:** the last trading day of each month, from SPY's SIP trading calendar.
   - Primary formations run 2016-02-29 to 2023-11-30; holdout formations run 2023-12-29 to 2026-10-30.
   - Every §7 statistic is reported separately for primary and holdout.
2. **Dollar volume:** the 20-day figure averages raw close × raw volume over the 20 market trading days ending at the formation date. Days with no bar count as zero.
3. **Quintiles:** at each formation date, eligible stocks are ranked by Accruals and split into five equal groups (ties broken by order). Q1 is the lowest accruals.
4. **§7 item 4, missing price data:**
   - **Population:** firm-years that pass the EDGAR-side filters: §3 items 1–3 (10-K filer, SIC, valid accruals and timing).
   - **Quintile:** each firm-year is placed in a quintile using the breakpoints of the eligible universe at its first formation date.
   - **"Missing"** has two parts, reported separately: (i) no accepted ticker match; (ii) matched, but no Alpaca bar on that formation date.
   - **Report-only extra view:** the same breakdown restricted to firm-years whose cover-page `dei:EntityPublicFloat` is ≥ $300M. This removes shells and micro-caps that would fail the market-cap filter anyway.
5. **The 10 random firm-years for Ethan's hand check:**
   - They are drawn with numpy seed **20261218** from firm-years that are eligible at least once.
   - Each one shows: company, CIK, accession number and EDGAR link, period end, `filed` date, the tag used for each component, Earnings, CFO, Assets_y, Assets_{y−1}, AvgAssets and Accruals.
   - No prices or returns are shown.

**A1.9 Added limitations (§12).**
- **Pre-2019 delisting gap:** EDGAR has no ticker for delisted companies, and cover-page tickers exist only from mid-2019. Firms that delisted between 2016 and mid-2019 can be matched only if they still appear in SEC's current ticker list, which they usually don't. Most of them will count as missing. §7 item 4 measures how much.
- **Reused symbols:** a current-list ticker may have belonged to a different company earlier. Alpaca bars do not carry a CIK, so a reused symbol can't always be detected. The collision rule (A1.5.4) catches it only when both companies map to the symbol.
- **Non-common share classes:** the current SEC list can include preferred shares or warrants. A1.5.3 picks the most traded listing, which is normally the common stock, but not always.
- **Current SIC codes:** SIC comes from EDGAR's current company record, not the code at the time. Firms that changed industry are classified by their present code.

### Amendment 2 · 2026-12-19 · affects the §7 audit rerun and everything after (committed before any new table or any return)

**Why:**
- Ethan's hand check of #5 (Fiserv FY2019) found that `IncomeLossFromContinuingOperations` (914M) is **before** the 21M attributable to noncontrolling interest (NCI).
- `NetIncomeLoss`, which 87% of firm-years used, is **after** NCI. So earnings were defined inconsistently across firms, while CFO and assets are consolidated (before NCI).
- Separately, the first audit flagged §7 item 4: in the primary period, the missing-price rate differs between Q1 and Q5 (Q1 − Q5 = +11.5 points even among firms with public float ≥ $300M). This is driven by the pre-2019 ticker-matching gap.

**A2.1 Earnings: consolidated, before NCI (replaces the Earnings line of §4 and A1.4).**
- New fallback order: `IncomeLossFromContinuingOperations` → `ProfitLoss` → `NetIncomeLoss`.
- The A1.4 rules (picking the value by period end, 350–380-day duration, ambiguity exclusion) apply unchanged.
- The share of firm-years using each tag is recorded in the audit.
- `NetIncomeLoss` remains only as the last fallback. A firm that reports only `NetIncomeLoss` normally has no NCI, so its after-NCI and before-NCI earnings are the same.

**A2.2 New audit table (no returns): the Q1 − Q5 missing-price gap by formation year.**
- **Population and quintiles:** as in A1.8.4. Each firm-year belongs to the calendar year of its first formation date.
- **Views:** two, "all" and "public float ≥ $300M".
- **Gap:** missing share in Q1 minus missing share in Q5, in percentage points. "Missing" means no ticker match, matched but no bar on the date, or a ticker collision.

**A2.3 Survivorship rule: sets the primary period. It's decided from the A2.2 table before any return is computed.**
1. **Start year Y:** the first formation year in which |Q1 − Q5 gap| ≤ 3 points in the float ≥ $300M view, **and** every later formation year through 2026 also stays at |gap| ≤ 3.
   - The 3-point limit applies to the absolute size of the gap, because a gap in either direction is a survivorship problem.
2. **If the primary would have ≥ 36 months:**
   - **Primary:** January Y through December 2023. Its first formation date is the last trading day of December Y−1; if Y = 2016, it starts in March 2016, as in Amendment 1.
   - **Criterion 3's halves:** split at the primary's midpoint. The first half gets the extra month if the count is odd.
   - **Holdout:** unchanged (Jan 2024 – Nov 2026), and criterion 4 is unchanged.
3. **If that leaves fewer than 36 primary months:**
   - primary and holdout merge into **one period**, January Y through November 2026;
   - criteria 1 and 2 are evaluated on it;
   - criterion 3's halves split at its midpoint, the first half getting the extra month if odd;
   - **criterion 4 is dropped**.
4. **If no formation year qualifies:** the test cannot run as confirmatory under this spec. The decision goes back to Ethan before any return is computed.
5. **Report-only:** results over the full Mar 2016 – Dec 2023 period are still produced, labelled **"survivorship-biased"**. They are never used for pass/fail.

**A2.4 Hand-check sample.**
- The hand-check sample stays the **same 10 filings** drawn in the first audit run (seed 20261218). Their accession numbers are:
  - 0000067215-19-000008, 0000712515-25-000022, 0000950170-24-070222, 0000769397-20-000013, 0000798354-20-000006,
  - 0000837465-22-000005, 0000886206-21-000040, 0001549346-20-000007, 0001628280-23-034807, 0001674910-19-000209.
- They are recomputed under A2.1, with changed values marked.
- They are pinned by accession number because A2.1 changes the pool of firm-years, and the same seed would draw different firms from a different pool.

### Amendment 3 · 2026-12-19 · affects which months are tested (committed before any return is computed)

**Disclosure:** this amendment was written **after** seeing the Amendment 2 audit's year-by-year Q1 − Q5 gap table, and **before** any return was computed or viewed.

**Why:**
- Amendment 2's rule (A2.3.1) had a design flaw: it let holdout years (2024–2026) decide where the primary period starts.
- The rule exists to exclude the pre-2019 ticker-matching gap (A1.9), and holdout years cannot be affected by that gap.
- Under A2.3.1, the float ≥ $300M gap of +3.014 points in 2025 disqualified every start year before 2026. The gap came from 15 of 416 Q1 firm-years missing against 2 of 338 in Q5. The result was an 11-month test.

**A3.1 Start-year rule (replaces A2.3.1).**
- The primary period starts in January of the first formation year Y in which |Q1 − Q5 gap| ≤ 3 points in the float ≥ $300M view, and stays ≤ 3 points in every formation year from Y through 2023.
- Years after 2023 do not affect the start year.
- The gap is as defined in A2.2. The absolute value is used, as in A2.3.1.
- A2.3.2 – A2.3.5 still apply: the 36-month test, the midpoint halves, the merged-period fallback, the no-qualifying-year fallback, and the survivorship-biased report-only results.
- The holdout is unchanged: Jan 2024 – Nov 2026, criterion 4.

**A3.2 Resulting periods** (from the Amendment 2 audit table, float ≥ $300M gaps):
- **Gaps by year:**
  - 2016 +12.43, 2017 +16.47, 2018 +20.10, 2019 +17.90: these fail.
  - 2020 +1.46, 2021 −0.67, 2022 +2.30, 2023 +1.23: all ≤ 3.
- **Start year Y = 2020.**
- **Primary:** Jan 2020 – Dec 2023, **48 holding months**. The first formation date is 2019-12-31, the last trading day of Dec 2019. Since 48 ≥ 36, primary and holdout stay separate.
- **Criterion 3's halves:** Jan 2020 – Dec 2021 (24 months) and Jan 2022 – Dec 2023 (24 months).
- **Holdout:** Jan 2024 – Nov 2026 (35 months), criterion 4 kept.
- **Report-only, labelled "survivorship-biased":** results over Mar 2016 – Dec 2023 (A2.3.5).

**A3.3 Report-only audit addition (no returns).** For each formation year, the float ≥ $300M view breaks Q1's and Q5's missing firm-years down by cause: no ticker match, matched but no bar on the date, or ticker collision. This shows what produced 2025's gap. It does not affect any rule.

### Amendment 4 · 2026-12-19 · affects the earnings definition (committed before rerunning the audit, and before any return)

**Hand check of the 10 pinned firm-years (A2.4):**
- **Who and how:** performed by Claude (chat) against each filing's SEC-rendered financial statements (the R pages). Ethan personally verified #5's earnings (Fiserv FY2019, 914M) in the 10-K itself.
- **Result:** 9 of 10 matched on all four inputs: earnings, CFO, Assets_y and Assets_y−1.
- **#9 (SGH / Penguin Solutions, FY ending 2023-08-25) did not match:**
  - The filing's net income from continuing operations is 9,690 (thousands). The pipeline had 7,858.
  - 7,858 is 9,690 minus the 1,832 attributable to NCI. It came from `IncomeLossFromContinuingOperations`, which us-gaap defines as "attributable to the parent".
  - The consolidated figure is `IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest` = 9,690,000.
- **#9 is resolved by this amendment.**
- **#5:** Fiserv reported its consolidated 914M under the parent-only element. Its parent-only figure is `NetIncomeLoss` = 893M. Under this amendment, 914M comes from the IncludingPortion element.

**Why `ProfitLoss` is not used at step 2:** `ProfitLoss` includes discontinued operations. For firms whose CFO is continuing-operations CFO, that mismatches scope badly. For SGH, accruals would be −0.162 with `ProfitLoss` against −0.035 with continuing operations.

**A4.1 Earnings: consolidated, before NCI (replaces A2.1's order).** The first step that gives a value is used. A1.4's rules apply to every element: pick by period end, a 350–380-day duration, and exclude ambiguous values.
1. `IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest`.
2. If missing: `IncomeLossFromContinuingOperations` + `NetIncomeLossAttributableToNoncontrollingInterest` for the same period.
   - The NCI amount must come from the same filing and the same period end, using the same selection rules. It counts as 0 if not reported.
   - If NCI is reported but its value is ambiguous, step 2 gives no value.
3. `ProfitLoss`.
4. `NetIncomeLoss`.

The audit records the share of firm-years at each step, including how many step-2 firm-years add a nonzero NCI.

**A4.2 Limitation.** Step 2 adds back *total* NCI. That total may include a small share from discontinued operations, so step-2 earnings can differ slightly from true consolidated continuing-operations earnings.

**A4.3 Report-only audit count.** The audit counts firm-years whose earnings and CFO cover different scopes, meaning continuing operations against total. Earnings scope: steps 1–2 are continuing; steps 3–4 are total. CFO scope: `…ContinuingOperations` is continuing; `NetCashProvidedByUsedInOperatingActivities` is total. The count is given for all valid firm-years and for those eligible at least once. It does not affect any rule.
