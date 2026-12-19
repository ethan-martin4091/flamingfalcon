# Accruals test: results

Spec: `PREREG_ACCRUALS.md` v1.0 plus Amendments 1–3. Results will be added here after Ethan signs off on the §7 audit. No returns have been computed yet.

## Limitations

- **Residual Q1 − Q5 missing-price gap in the primary period.**
  - The survivorship rule (A3.1) picks 2020 as the start year. But even in the clean period, Q1 firm-years are slightly more often missing price data than Q5 firm-years.
  - Q1 − Q5 gaps in the float ≥ $300M view: 2020 +1.46, 2021 −0.67, 2022 +2.30, 2023 +1.23 points.
  - Missing firm-years are mostly unmatched tickers. Firms that delist or fail more often may sit disproportionately in Q1, so Q1's results may still carry a small survivorship bias.
- **Pre-2019 ticker-matching gap (A1.9).**
  - Firms delisted before about mid-2019 mostly cannot be matched to a ticker.
  - Results over Mar 2016 – Dec 2023 are therefore report-only and labelled survivorship-biased.
- **Eligible universe changes over time.**
  - The eligible count peaks at 1,827 in Mar 2021, against 1,076–1,096 around Dec 2019 – Jan 2020.
  - Two things drive the rise in 2020–2021:
    - firms passing the price, market-cap and volume filters during the 2020–21 rally;
    - the 2020–21 wave of IPOs and de-SPACs filing their first 10-Ks.
  - The universe is therefore not constant across the primary period.
