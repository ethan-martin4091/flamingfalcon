"""Accruals test, §7 data audit only (PREREG_ACCRUALS.md v1.0 + Amendments 1–3). Computes NO returns.

  uv run python -m backtest.accruals_audit

Prices: Alpaca SIP daily bars, adjustment=raw ONLY (filters). Adjusted prices / returns are never fetched here.
SEC: User-Agent from SEC_USER_AGENT in .env (never printed, logged or written); at most 5 requests per second.
Caches: backtest/data/accruals/ (gitignored). Outputs: backtest/runs/accruals_audit/ (gitignored).
"""
from __future__ import annotations

import gzip
import io
import json
import math
import os
import pickle
import re
import sys
import threading
import time
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from hermes_trading.common import load_env

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
CACHE = ROOT / "data" / "accruals"
OUT = ROOT / "runs" / "accruals_audit"

# --- fixed by the spec + Amendment 1 ----------------------------------------------------------
SIP_START = date(2016, 1, 4)
PRIMARY_FORMATIONS = (date(2016, 2, 29), date(2023, 11, 30))
HOLDOUT_FORMATIONS = (date(2023, 12, 29), date(2026, 10, 30))
EARNINGS_TAGS = ("IncomeLossFromContinuingOperations", "ProfitLoss", "NetIncomeLoss")  # Amendment 2: before NCI
CFO_TAGS = ("NetCashProvidedByUsedInOperatingActivitiesContinuingOperations", "NetCashProvidedByUsedInOperatingActivities")
MIN_PRICE, MIN_MCAP, MIN_ADV = 5.0, 300e6, 2e6
ADV_DAYS, MAX_AGE_MONTHS = 20, 15
SEED = 20261218
COVER_TICKER_FROM = date(2019, 6, 1)  # cover-page dei:TradingSymbol tagging began mid-2019 (A1.5.1b)
SEC_RPS = 5.0
GAP_LIMIT_PTS = 3.0   # A2.3
MIN_PRIMARY_MONTHS = 36
HAND_CHECK_ACCNS = ("0000067215-19-000008", "0000712515-25-000022", "0000950170-24-070222", "0000769397-20-000013",
                    "0000798354-20-000006", "0000837465-22-000005", "0000886206-21-000040", "0001549346-20-000007",
                    "0001628280-23-034807", "0001674910-19-000209")  # A2.4: pinned from the first audit run

COMPANYFACTS_ZIP = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
SUBMISSIONS_ZIP = "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip"
TICKERS_JSON = "https://www.sec.gov/files/company_tickers_exchange.json"
ALPACA_BARS = "https://data.alpaca.markets/v2/stocks/bars"


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# --- SEC client: rate limited, User-Agent only from .env --------------------------------------
class Sec:
    def __init__(self) -> None:
        ua = os.environ.get("SEC_USER_AGENT", "").strip()
        if not ua:
            raise SystemExit("SEC_USER_AGENT is not set in hermes-trading/.env (format: 'Name contact@example.com').")
        self.client = httpx.Client(headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}, timeout=120,
                                   follow_redirects=True)
        self.lock, self.next_at = threading.Lock(), 0.0

    def _wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            if now < self.next_at:
                time.sleep(self.next_at - now)
            self.next_at = max(now, self.next_at) + 1 / SEC_RPS

    def get(self, url: str) -> httpx.Response | None:
        delay = 2.0
        for _ in range(6):
            self._wait()
            r = self.client.get(url)
            if r.status_code == 200:
                return r
            if r.status_code == 404:
                return None
            if r.status_code in (403, 429) or r.status_code >= 500:  # over-limit refusals and server errors: back off
                time.sleep(delay)
                delay = min(delay * 2, 120)
                continue
            raise RuntimeError(f"SEC {r.status_code} for {url}")
        raise RuntimeError(f"SEC kept refusing {url}")

    def download(self, url: str, dest: Path) -> None:
        if dest.exists():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        self._wait()
        with self.client.stream("GET", url) as r:
            if r.status_code != 200:
                raise RuntimeError(f"SEC {r.status_code} downloading {url}")
            with open(tmp, "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        tmp.replace(dest)
        log(f"downloaded {dest.name}: {dest.stat().st_size / 1e6:,.0f} MB")


# --- step 1: EDGAR filers, SIC, 10-K filings ---------------------------------------------------
def load_submissions(sec: Sec) -> tuple[dict, dict]:
    """Per CIK: name, current SIC; per accession: filed date, form, primary doc, inline flag (10-K only)."""
    pkl = CACHE / "submissions.pkl"
    if pkl.exists():
        return pickle.loads(pkl.read_bytes())
    zpath = CACHE / "submissions.zip"
    sec.download(SUBMISSIONS_ZIP, zpath)
    companies, filings = {}, {}
    with zipfile.ZipFile(zpath) as z:
        for name in z.namelist():
            m = re.match(r"CIK(\d{10})(-submissions-\d+)?\.json$", name)
            if not m:
                continue
            cik = int(m.group(1))
            j = json.loads(z.read(name))
            block = j if m.group(2) else (j.get("filings") or {}).get("recent") or {}
            if not m.group(2):
                companies[cik] = {"name": j.get("name"), "sic": j.get("sic")}
            forms = block.get("form") or []
            for i, form in enumerate(forms):
                if form != "10-K":
                    continue
                accn = block["accessionNumber"][i]
                filings[accn] = {"cik": cik, "filed": block["filingDate"][i], "doc": block["primaryDocument"][i],
                                 "inline": bool(block.get("isInlineXBRL", [0] * len(forms))[i])}
    pkl.write_bytes(pickle.dumps((companies, filings)))
    log(f"submissions: {len(companies):,} companies, {len(filings):,} 10-K filings")
    return companies, filings


def sic_ok(sic) -> bool:
    try:
        s = int(sic)
    except (TypeError, ValueError):
        return False  # no SIC code: cannot pass the industry exclusion
    return not (6000 <= s <= 6999 or 4900 <= s <= 4999)


# --- step 2: firm-years from companyfacts (A1.4) ------------------------------------------------
def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def firm_years_for(cik: int, facts: dict, filed_lo: str, filed_hi: str) -> tuple[list, Counter]:
    gaap, dei = facts.get("us-gaap", {}), facts.get("dei", {})

    def tagged(ns: dict, tag: str, unit: str) -> list:
        return [f for f in ((ns.get(tag) or {}).get("units") or {}).get(unit, []) if f.get("form") == "10-K"]

    assets = tagged(gaap, "Assets", "USD")
    by_accn = defaultdict(list)
    for f in assets:
        by_accn[f["accn"]].append(f)
    # A1.4.1/2: period end = latest Assets end in the filing; original = earliest filed per period end
    originals: dict[str, tuple] = {}
    for accn, fs in by_accn.items():
        pend, filed = max(f["end"] for f in fs), fs[0]["filed"]
        cur = originals.get(pend)
        if cur is None or (filed, accn) < (cur[1], cur[0]):
            originals[pend] = (accn, filed)
    flows = {t: tagged(gaap, t, "USD") for t in EARNINGS_TAGS + CFO_TAGS}
    shares = tagged(dei, "EntityCommonStockSharesOutstanding", "shares")
    floats = tagged(dei, "EntityPublicFloat", "USD")

    out, reasons = [], Counter()
    for pend, (accn, filed) in originals.items():
        if not (filed_lo <= filed <= filed_hi):
            continue
        rec = {"cik": cik, "accn": accn, "period_end": pend, "filed": filed}

        def flow(tags: tuple) -> tuple:
            wrong_duration = False
            for t in tags:
                hits = [f for f in flows[t] if f["accn"] == accn and f["end"] == pend and f.get("start")]
                good = [f for f in hits if 350 <= _days(f["start"], f["end"]) <= 380]
                if good:
                    vals = {f["val"] for f in good}
                    return (t, None, "ambiguous") if len(vals) > 1 else (t, float(good[0]["val"]), None)
                wrong_duration |= bool(hits)
            return None, None, "duration" if wrong_duration else "missing"

        e_tag, e_val, e_err = flow(EARNINGS_TAGS)
        c_tag, c_val, c_err = flow(CFO_TAGS)
        a_now = {f["val"] for f in by_accn[accn] if f["end"] == pend}
        prior_ends = [f["end"] for f in by_accn[accn] if 350 <= _days(f["end"], pend) <= 380]
        a_prev = {f["val"] for f in by_accn[accn] if prior_ends and f["end"] == max(prior_ends)}
        if e_err:
            reasons[f"earnings_{e_err}"] += 1
            continue
        if c_err:
            reasons[f"cfo_{c_err}"] += 1
            continue
        if len(a_now) != 1 or len(a_prev) != 1:
            reasons["assets_ambiguous" if (len(a_now) > 1 or len(a_prev) > 1) else
                    ("assets_prior_missing" if a_now else "assets_missing")] += 1
            continue
        a1, a0 = float(a_now.pop()), float(a_prev.pop())
        avg = (a1 + a0) / 2
        if avg <= 0:
            reasons["avg_assets_nonpositive"] += 1
            continue
        sh = [f for f in shares if f["accn"] == accn]
        latest = max((f["end"] for f in sh), default=None)
        sh_vals = {f["val"] for f in sh if f["end"] == latest}
        fl = [f for f in floats if f["accn"] == accn]
        rec.update(earnings_tag=e_tag, earnings=e_val, cfo_tag=c_tag, cfo=c_val, assets=a1, assets_prev=a0,
                   avg_assets=avg, accruals=(e_val - c_val) / avg,
                   cf_shares=float(sh_vals.pop()) if len(sh_vals) == 1 else None,
                   public_float=float(max(fl, key=lambda f: f["end"])["val"]) if fl else None)
        reasons["valid"] += 1
        out.append(rec)
    return out, reasons


def load_firm_years(sec: Sec, companies: dict, filings: dict) -> tuple[pd.DataFrame, Counter]:
    pkl = CACHE / "firm_years_a2.pkl"  # Amendment 2 earnings definition
    if pkl.exists():
        return pickle.loads(pkl.read_bytes())
    zpath = CACHE / "companyfacts.zip"
    sec.download(COMPANYFACTS_ZIP, zpath)
    filed_lo = (pd.Timestamp(PRIMARY_FORMATIONS[0]) - pd.DateOffset(months=MAX_AGE_MONTHS)).date().isoformat()
    filed_hi = HOLDOUT_FORMATIONS[1].isoformat()
    wanted = {f["cik"] for f in filings.values() if filed_lo <= f["filed"] <= filed_hi}
    sic_pass = {c for c in wanted if sic_ok((companies.get(c) or {}).get("sic"))}
    rows, reasons = [], Counter()
    reasons["ciks_with_10k_in_window"] = len(wanted)
    reasons["ciks_excluded_by_sic"] = len(wanted - sic_pass)
    with zipfile.ZipFile(zpath) as z:
        names = {int(m.group(1)): n for n in z.namelist() if (m := re.match(r"CIK(\d{10})\.json$", n))}
        reasons["ciks_without_companyfacts"] = len(sic_pass - set(names))
        for k, cik in enumerate(sorted(sic_pass & set(names))):
            fy, rs = firm_years_for(cik, json.loads(z.read(names[cik])).get("facts", {}), filed_lo, filed_hi)
            rows += fy
            reasons.update(rs)
            if k % 1000 == 0:
                log(f"companyfacts: {k:,}/{len(sic_pass):,} companies parsed")
    df = pd.DataFrame(rows)
    df["name"] = df["cik"].map(lambda c: (companies.get(c) or {}).get("name"))
    df["sic"] = df["cik"].map(lambda c: (companies.get(c) or {}).get("sic"))
    pkl.write_bytes(pickle.dumps((df, reasons)))
    return df, reasons


# --- step 3: Alpaca raw SIP daily bars ---------------------------------------------------------
def alpaca_symbol(sec_ticker: str) -> str:
    return sec_ticker.strip().upper().replace("-", ".")


def load_bars(symbols: set[str]) -> dict[str, pd.DataFrame]:
    """Raw (unadjusted) SIP daily close and volume per symbol, cached in batches."""
    store = CACHE / "bars_raw"
    store.mkdir(parents=True, exist_ok=True)
    have = {}
    for p in store.glob("*.pkl.gz"):
        have.update(pickle.loads(gzip.decompress(p.read_bytes())))
    todo = sorted(s for s in symbols if s not in have and re.fullmatch(r"[A-Z][A-Z0-9]{0,5}(\.[A-Z0-9]{1,3})?", s))
    headers = {"APCA-API-KEY-ID": os.environ["ALPACA_API_KEY"].strip(),
               "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET_KEY"].strip()}
    client = httpx.Client(headers=headers, timeout=60)

    def fetch(batch: list[str]) -> dict[str, list]:
        out = {s: [] for s in batch}
        params = {"symbols": ",".join(batch), "timeframe": "1Day", "start": SIP_START.isoformat(),
                  "end": "2026-10-31", "feed": "sip", "adjustment": "raw", "limit": 10000, "sort": "asc"}
        while True:
            for attempt in range(6):
                r = client.get(ALPACA_BARS, params=params)
                if r.status_code != 429:
                    break
                time.sleep(2 ** attempt)
            if r.status_code == 400 and len(batch) > 1:  # an invalid symbol spoils the batch: split it
                mid = len(batch) // 2
                return {**fetch(batch[:mid]), **fetch(batch[mid:])}
            if r.status_code == 400:
                return {batch[0]: []}
            r.raise_for_status()
            body = r.json()
            for s, bars in (body.get("bars") or {}).items():
                out.setdefault(s, []).extend(bars)
            if not body.get("next_page_token"):
                return out
            params["page_token"] = body["next_page_token"]

    for i in range(0, len(todo), 100):
        batch = todo[i:i + 100]
        raw = fetch(batch)
        frames = {s: pd.DataFrame({"close": [b["c"] for b in rows], "volume": [b["v"] for b in rows]},
                                  index=pd.to_datetime([b["t"][:10] for b in rows]).date) for s, rows in raw.items()}
        (store / f"{len(list(store.glob('*.pkl.gz'))):05d}.pkl.gz").write_bytes(gzip.compress(pickle.dumps(frames)))
        have.update(frames)
        if (i // 100) % 10 == 0:
            log(f"alpaca raw bars: {i + len(batch):,}/{len(todo):,} new symbols")
    return have


# --- step 4: cover pages (tickers after mid-2019; share classes) --------------------------------
def _num(text: str, scale: str | None, fmt: str | None) -> float | None:
    t = re.sub(r"<[^>]+>", "", text).strip()
    if fmt and ("zero" in fmt or "fixed-zero" in fmt) and not re.search(r"\d", t):
        return 0.0
    t = t.replace(",", "").replace(" ", "")
    if fmt and "numcommadecimal" in fmt.replace("-", ""):
        t = t.replace(".", "")
    try:
        v = float(t)
    except ValueError:
        return None
    return v * (10 ** int(scale)) if scale else v


FETCH_FAILED: list[str] = []  # cover pages SEC never served after all retries (reported in the audit; not cached)


def cover_page(sec: Sec, cik: int, accn: str, meta: dict) -> dict:
    """dei:TradingSymbol values and the per-class EntityCommonStockSharesOutstanding sum from one 10-K."""
    cache = CACHE / "cover" / f"{accn}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    try:
        return _cover_page(sec, cik, accn, meta, cache)
    except (RuntimeError, httpx.HTTPError):
        FETCH_FAILED.append(accn)
        return {"symbols": [], "share_classes": 0, "shares_sum": None, "fetch_failed": True}


def _cover_page(sec: Sec, cik: int, accn: str, meta: dict, cache: Path) -> dict:
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}"
    symbols, shares = [], {}
    if meta.get("inline") and meta.get("doc"):
        r = sec.get(f"{base}/{meta['doc']}")
        html = r.text if r else ""
        for m in re.finditer(r"<ix:nonNumeric[^>]*name=\"dei:TradingSymbol\"[^>]*>(.*?)</ix:nonNumeric>", html, re.S | re.I):
            s = re.sub(r"<[^>]+>", "", m.group(1)).strip()
            if s:
                symbols.append(s)
        for m in re.finditer(r"<ix:nonFraction([^>]*name=\"dei:EntityCommonStockSharesOutstanding\"[^>]*)>(.*?)</ix:nonFraction>",
                             html, re.S | re.I):
            attrs = m.group(1)
            ctx = re.search(r'contextRef="([^"]+)"', attrs)
            scale = re.search(r'scale="(-?\d+)"', attrs)
            fmt = re.search(r'format="([^"]+)"', attrs)
            v = _num(m.group(2), scale.group(1) if scale else None, fmt.group(1) if fmt else None)
            if ctx and v is not None:
                shares[ctx.group(1)] = v
    else:  # traditional XBRL: find the instance document in the filing index
        r = sec.get(f"{base}/index.json")
        items = (r.json().get("directory") or {}).get("item", []) if r else []
        inst = [i["name"] for i in items if i["name"].endswith(".xml") and not re.search(
            r"(_cal|_def|_lab|_pre|FilingSummary|MetaLinks)", i["name"], re.I) and not i["name"].startswith("R")]
        if inst:
            r = sec.get(f"{base}/{inst[0]}")
            if r:
                from lxml import etree
                try:
                    tree = etree.fromstring(r.content)
                    for el in tree.iter():
                        tag = etree.QName(el).localname if isinstance(el.tag, str) else ""
                        if tag == "EntityCommonStockSharesOutstanding" and el.text:
                            shares[el.get("contextRef")] = float(el.text.strip())
                        elif tag == "TradingSymbol" and el.text:
                            symbols.append(el.text.strip())
                except etree.XMLSyntaxError:
                    pass
    out = {"symbols": sorted(set(symbols)), "share_classes": len(shares), "shares_sum": sum(shares.values()) or None}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out))
    return out


# --- step 5: formation-date panel ----------------------------------------------------------------
def main() -> int:
    load_env(PROJECT / ".env")
    sec = Sec()
    CACHE.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    companies, filings = load_submissions(sec)
    fy, reasons = load_firm_years(sec, companies, filings)
    log(f"firm-years with valid accruals (SIC-eligible): {len(fy):,}")

    tick_path = CACHE / "company_tickers_exchange.json"
    if not tick_path.exists():
        r = sec.get(TICKERS_JSON)
        tick_path.write_bytes(r.content)
    tj = json.loads(tick_path.read_text())
    current = defaultdict(list)
    for row in tj["data"]:
        rec = dict(zip(tj["fields"], row))
        if rec.get("ticker"):
            current[int(rec["cik"])].append(alpaca_symbol(rec["ticker"]))

    # trading calendar and formation dates from SPY
    bars = load_bars({"SPY"} | {s for c in set(fy["cik"]) for s in current.get(c, [])})
    cal = pd.Index(sorted(bars["SPY"].index))
    cal_s = pd.Series(cal, index=cal)
    month_ends = cal_s.groupby([d.year * 100 + d.month for d in cal]).max().tolist()
    formations = [d for d in month_ends if PRIMARY_FORMATIONS[0] <= d <= HOLDOUT_FORMATIONS[1]]
    assert formations[0] == PRIMARY_FORMATIONS[0] and formations[-1] == HOLDOUT_FORMATIONS[1], formations[:2]

    def next_trading_day(d: date, strictly_after: bool) -> date | None:
        i = cal.searchsorted(d, side="right" if strictly_after else "left")
        return cal[i] if i < len(cal) else None

    fy["filed_d"] = fy["filed"].map(date.fromisoformat)
    # signal date = first trading day strictly after `filed` (filings before SIP history: first SIP day)
    fy["signal_date"] = fy["filed_d"].map(lambda d: next_trading_day(d, True) if d >= SIP_START else cal[0])
    # validation date = first trading day on or after `filed`, or 2016-01-04 for older filings (A1.5.2)
    fy["validation_date"] = fy["filed_d"].map(lambda d: next_trading_day(max(d, SIP_START), False))
    fy = fy.sort_values(["cik", "filed", "period_end", "accn"]).reset_index(drop=True)

    def accepted(symbols: list[str], vdate: date | None) -> list[str]:
        return [s for s in symbols if vdate is not None and s in bars and len(bars[s]) and vdate in bars[s].index]

    # A1.5: current list first; cover page only if nothing accepted (filings from mid-2019 on)
    symbols: list[list[str]] = []
    source: list[str] = []
    need_cover = []
    for i, r in enumerate(fy.itertuples()):
        acc = accepted(current.get(r.cik, []), r.validation_date)
        symbols.append(acc)
        source.append("sec_current_list" if acc else "unmatched")
        if not acc and r.filed_d >= COVER_TICKER_FROM:
            need_cover.append(i)
    log(f"cover pages needed for tickers: {len(need_cover):,}")
    covers = {}
    for k, i in enumerate(need_cover):
        r = fy.iloc[i]
        covers[r.accn] = cover_page(sec, int(r.cik), r.accn, filings.get(r.accn, {}))
        if k % 500 == 0:
            log(f"cover pages (tickers): {k:,}/{len(need_cover):,}")
    cover_syms = {alpaca_symbol(x) for c in covers.values() for x in c["symbols"]}
    bars.update(load_bars(cover_syms - set(bars)))
    for i in need_cover:
        r = fy.iloc[i]
        acc = accepted([alpaca_symbol(x) for x in covers[r.accn]["symbols"]], r.validation_date)
        if acc:
            symbols[i], source[i] = acc, "cover_page"
    fy["match_source"] = source

    # dollar volume, price and bar lookups at formation dates
    pos = {d: k for k, d in enumerate(cal)}
    dv_cache: dict[str, np.ndarray] = {}

    def adv(sym: str, t: date) -> float:
        if sym not in dv_cache:
            b = bars[sym]
            dv = (b["close"] * b["volume"]).reindex(cal).fillna(0.0)  # no bar = zero dollar volume
            dv_cache[sym] = dv.rolling(ADV_DAYS).mean().to_numpy()
        return float(dv_cache[sym][pos[t]])

    def close_on(sym: str, t: date) -> float | None:
        b = bars[sym]
        return float(b.at[t, "close"]) if t in b.index else None

    # firm-year active at t = most recent VALID 10-K with signal_date <= t and filed >= t - 15 months
    rows = list(fy.itertuples())
    per_cik: dict[int, tuple] = {}
    for c, g in fy.groupby("cik"):
        idx = g.index.to_numpy()
        # a filing on the calendar's last day has no next trading day: it can never be active (date.max)
        per_cik[c] = (idx, np.array([(d or date.max).toordinal() for d in g["signal_date"]]),
                      np.array([d.toordinal() for d in g["filed_d"]]))
    shares_used: dict[int, tuple] = {}
    panel, first_formation = [], {}
    for t in formations:
        lo = (pd.Timestamp(t) - pd.DateOffset(months=MAX_AGE_MONTHS)).date().toordinal()
        to = t.toordinal()
        active = []
        for c, (idx, sig, fil) in per_cik.items():
            k = int(np.searchsorted(sig, to, side="right")) - 1
            if k >= 0 and fil[k] >= lo:
                active.append(int(idx[k]))
        # A1.5.4 collisions: a symbol accepted for two CIKs on the same date drops both CIKs
        owners = defaultdict(set)
        for i in active:
            for x in symbols[i]:
                owners[x].add(rows[i].cik)
        collided = {c for x, cs in owners.items() if len(cs) > 1 for c in cs}
        n_elig = 0
        for i in active:
            r = rows[i]
            first_formation.setdefault(i, t)
            row = {"t": t, "fy": i, "cik": r.cik, "accruals": r.accruals, "matched": bool(symbols[i]),
                   "collision": r.cik in collided, "has_bar": False, "eligible": False, "listing": None}
            if symbols[i] and r.cik not in collided:
                listing = max(symbols[i], key=lambda x: (adv(x, t), x))  # A1.5.3 one listing per CIK
                px = close_on(listing, t)
                row.update(listing=listing, has_bar=px is not None)
                if px is not None and px >= MIN_PRICE and adv(listing, t) >= MIN_ADV:
                    # A1.6 shares: companyfacts when single current-list symbol, else cover-page class sum
                    if i not in shares_used:
                        if r.cf_shares and len(current.get(r.cik, [])) == 1:
                            shares_used[i] = (r.cf_shares, "companyfacts", 1)
                        else:
                            cp = cover_page(sec, int(r.cik), r.accn, filings.get(r.accn, {}))
                            shares_used[i] = ((cp["shares_sum"], "cover_page_sum", cp["share_classes"]) if cp["shares_sum"]
                                              else (None, "none", 0))
                    sh = shares_used[i][0]
                    row["eligible"] = bool(sh) and px * sh >= MIN_MCAP
            n_elig += row["eligible"]
            panel.append(row)
        log(f"formation {t}: {len(active):,} active firm-years, {n_elig:,} eligible")
    pdf = pd.DataFrame(panel)

    # quintiles among eligible; breakpoints classify every EDGAR-side firm-year (A1.8.3/4)
    pdf["quintile"] = np.nan
    breaks = {}
    for t, g in pdf[pdf["eligible"]].groupby("t"):
        order = g.sort_values(["accruals", "cik"])
        q = (np.arange(len(order)) * 5 // len(order)) + 1
        pdf.loc[order.index, "quintile"] = q
        breaks[t] = np.sort(order["accruals"].to_numpy())

    def classify(t: date, x: float) -> int | None:
        b = breaks.get(t)
        if b is None or not len(b):
            return None
        return int(min(5, max(1, math.ceil(5 * np.searchsorted(b, x, side="right") / len(b)))))

    fy["first_formation"] = fy.index.map(first_formation.get)
    fy["ever_eligible"] = fy.index.isin(set(pdf.loc[pdf["eligible"], "fy"]))
    report(fy, pdf, reasons, formations, classify, shares_used, covers)
    return 0


def _period(t: date | None) -> str | None:
    if t is None or (isinstance(t, float) and math.isnan(t)):
        return None
    return "primary" if t <= PRIMARY_FORMATIONS[1] else "holdout"


def report(fy, pdf, reasons, formations, classify, shares_used, covers) -> None:
    out, md = {"price_feed": "sip (Alpaca historical, adjustment=raw for filters)"}, []
    pdf["period"] = pdf["t"].map(_period)
    fy["period"] = fy["first_formation"].map(_period)
    pop = fy[fy["first_formation"].notna()].copy()  # firm-years passing §3 items 1-3 at some formation date

    md += ["# Accruals test: §7 data audit (no returns computed)", "",
           "Spec: `PREREG_ACCRUALS.md` v1.0 + Amendments 1–3. Price feed: **Alpaca SIP**, raw closes for filters. "
           "No adjusted prices or returns were fetched or computed.", ""]

    # 1. eligible per month and per quintile
    md += ["## 1. Eligible stocks per formation month", "", "| Period | Months | Eligible min | median | max | "
           "Per quintile min | median | max |", "|---|---|---|---|---|---|---|---|"]
    out["eligible_per_month"] = {}
    for per in ("primary", "holdout"):
        g = pdf[(pdf["period"] == per) & pdf["eligible"]]
        n = g.groupby("t").size().reindex([t for t in formations if _period(t) == per], fill_value=0)
        q = g.groupby(["t", "quintile"]).size()
        out["eligible_per_month"][per] = {"months": len(n), "min": int(n.min()), "median": float(n.median()),
                                          "max": int(n.max()), "q_min": int(q.min()), "q_median": float(q.median()),
                                          "q_max": int(q.max())}
        o = out["eligible_per_month"][per]
        md.append(f"| {per} | {o['months']} | {o['min']:,} | {o['median']:,.0f} | {o['max']:,} | {o['q_min']:,} | "
                  f"{o['q_median']:,.0f} | {o['q_max']:,} |")

    # 2. tag fallbacks
    md += ["", "## 2. XBRL tag used", "", "| Component | Tag | All valid firm-years in the window | "
           "Firm-years eligible at least once |", "|---|---|---|---|"]
    out["tags"] = {}
    for comp in ("earnings_tag", "cfo_tag"):
        a, e = pop[comp].value_counts(normalize=True), pop[pop["ever_eligible"]][comp].value_counts(normalize=True)
        out["tags"][comp] = {"all": a.to_dict(), "eligible": e.to_dict()}
        for tag in a.index:
            md.append(f"| {comp.split('_')[0]} | `{tag}` | {a[tag]:.1%} | {e.get(tag, 0):.1%} |")
    md.append("| assets | `Assets` | 100% | 100% |")

    # 3. filing lag
    lag = (pop["filed_d"] - pop["period_end"].map(date.fromisoformat)).map(lambda d: d.days)
    lag_e = lag[pop["ever_eligible"]]
    pct = [5, 25, 50, 75, 95, 99]
    out["filing_lag_days"] = {"all": {p: float(np.percentile(lag, p)) for p in pct},
                              "eligible": {p: float(np.percentile(lag_e, p)) for p in pct}}
    md += ["", "## 3. Filing lag (fiscal year-end to `filed`, days)", "",
           "| | " + " | ".join(f"p{p}" for p in pct) + " |", "|---" * (len(pct) + 1) + "|",
           "| All valid firm-years | " + " | ".join(f"{np.percentile(lag, p):.0f}" for p in pct) + " |",
           "| Eligible at least once | " + " | ".join(f"{np.percentile(lag_e, p):.0f}" for p in pct) + " |"]

    # 4. missing price data by quintile
    first = pdf.sort_values("t").drop_duplicates("fy").set_index("fy")
    pop["quintile_at_first"] = [classify(t, x) for t, x in zip(pop["first_formation"], pop["accruals"])]
    pop["status"] = ["unmatched" if not first.at[i, "matched"] else
                     ("collision" if first.at[i, "collision"] else ("no_bar_on_date" if not first.at[i, "has_bar"] else "priced"))
                     for i in pop.index]
    out["missing_by_quintile"] = {}
    md += ["", "## 4. Missing price data by accruals quintile", "",
           "Population: firm-years passing the EDGAR-side filters (§3 items 1–3), placed in a quintile using the "
           "eligible universe's breakpoints at their first formation date.", ""]
    for view, sub in (("all", pop), ("public_float_ge_300M", pop[pop["public_float"].fillna(0) >= MIN_MCAP])):
        md += [f"**View: {view.replace('_', ' ')}**" + (" (report-only)" if view != "all" else ""), "",
               "| Period | Quintile | Firm-years | No ticker match | Matched, no bar on date | Ticker collision | "
               "Missing total |", "|---|---|---|---|---|---|---|"]
        out["missing_by_quintile"][view] = {}
        for per in ("primary", "holdout"):
            for q in (1, 2, 3, 4, 5):
                g = sub[(sub["period"] == per) & (sub["quintile_at_first"] == q)]
                if not len(g):
                    continue
                s = g["status"].value_counts(normalize=True)
                miss = 1 - s.get("priced", 0)
                out["missing_by_quintile"][view][f"{per}_Q{q}"] = {"n": len(g), **s.to_dict(), "missing": miss}
                md.append(f"| {per} | Q{q} | {len(g):,} | {s.get('unmatched', 0):.1%} | {s.get('no_bar_on_date', 0):.1%} | "
                          f"{s.get('collision', 0):.1%} | **{miss:.1%}** |")
            q1 = out["missing_by_quintile"][view].get(f"{per}_Q1", {}).get("missing")
            q5 = out["missing_by_quintile"][view].get(f"{per}_Q5", {}).get("missing")
            if q1 is not None and q5 is not None:
                out["missing_by_quintile"][view][f"{per}_Q1_minus_Q5"] = q1 - q5
        md.append("")
    md += ["Note: an unmatched firm cannot be tested against the price, market-cap and volume filters, so this "
           "population includes shells and micro-caps that would fail them anyway; the public-float view removes most of them.", ""]

    # 5. hand check: the 10 filings pinned by A2.4, recomputed; changes vs. the first audit marked
    v1_path = OUT / "audit_v1.json"
    v1 = {r["accn"]: r for r in json.loads(v1_path.read_text())["hand_check"]["rows"]} if v1_path.exists() else {}
    out["hand_check"] = {"seed_of_original_draw": SEED, "pinned_accessions": list(HAND_CHECK_ACCNS), "rows": []}
    md += ["## 5. Hand check: the same 10 filings (pinned by Amendment 2), recomputed", "",
           "**Bold ✱** = changed since the first audit (old value in brackets). Values in USD as reported.", "",
           "| # | Company (CIK) | 10-K filing | Period end | Filed | Earnings (tag) | CFO (tag) | Assets_y | Assets_y−1 | "
           "AvgAssets | Accruals |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    short = lambda t: {"IncomeLossFromContinuingOperations": "IncomeLossFromContOps", "ProfitLoss": "ProfitLoss",
                       "NetIncomeLoss": "NetIncomeLoss"}.get(t, "NetCashOps(ContOps)" if str(t).endswith("ContinuingOperations")
                                                         else "NetCashOps")
    for n, accn in enumerate(HAND_CHECK_ACCNS, 1):
        hit = fy[fy["accn"] == accn]
        old = v1.get(accn, {})
        if hit.empty:
            md.append(f"| {n} | {old.get('name', '?')} | {accn} | | | **no longer a valid firm-year** | | | | | |")
            out["hand_check"]["rows"].append({"accn": accn, "missing": True})
            continue
        r = hit.iloc[0]
        link = f"https://www.sec.gov/Archives/edgar/data/{r.cik}/{accn.replace('-', '')}/"
        row = {k: (r[k].item() if hasattr(r[k], "item") else r[k]) for k in ("name", "cik", "accn", "period_end", "filed",
               "earnings_tag", "earnings", "cfo_tag", "cfo", "assets", "assets_prev", "avg_assets", "accruals")}
        row["eligible_at_least_once"] = bool(r["ever_eligible"])
        out["hand_check"]["rows"].append({**row, "link": link})

        def cell(key, fmt, tag_key=None):
            val = fmt(row[key]) + (f" ({short(row[tag_key])})" if tag_key else "")
            changed = key in old and (abs(float(old[key]) - float(row[key])) > 1e-9 or (tag_key and old.get(tag_key) != row[tag_key]))
            if not changed:
                return val
            prev = fmt(old[key]) + (f", {short(old[tag_key])}" if tag_key else "")
            return f"**{val} ✱** [{prev}]"
        money = lambda v: f"{v:,.0f}"
        md.append(f"| {n} | {row['name']} ({row['cik']}) | [{accn}]({link}) | {row['period_end']} | {row['filed']} | "
                  f"{cell('earnings', money, 'earnings_tag')} | {cell('cfo', money, 'cfo_tag')} | {cell('assets', money)} | "
                  f"{cell('assets_prev', money)} | {cell('avg_assets', money)} | {cell('accruals', lambda v: f'{v:+.4f}')} |")
    md.append("")

    # A2.2 gap by formation year + A2.3 survivorship rule
    pop["first_year"] = pop["first_formation"].map(lambda t: t.year)
    gap_rows, gaps = [], {"all": {}, "public_float_ge_300M": {}}
    for view, sub in (("all", pop), ("public_float_ge_300M", pop[pop["public_float"].fillna(0) >= MIN_MCAP])):
        for y, g in sub.groupby("first_year"):
            miss = {q: 1 - (g[g["quintile_at_first"] == q]["status"] == "priced").mean() for q in (1, 5)
                    if (g["quintile_at_first"] == q).any()}
            n1, n5 = int((g["quintile_at_first"] == 1).sum()), int((g["quintile_at_first"] == 5).sum())
            if 1 in miss and 5 in miss:
                gaps[view][int(y)] = {"q1_missing": miss[1], "q5_missing": miss[5], "gap_pts": 100 * (miss[1] - miss[5]),
                                      "n_q1": n1, "n_q5": n5}
    # A3.1: only formation years through 2023 decide the start year (holdout years cannot carry the pre-2019 gap)
    years = sorted(y for y in gaps["public_float_ge_300M"] if y <= 2023)
    start_year = next((y for y in years if all(abs(gaps["public_float_ge_300M"][z]["gap_pts"]) <= GAP_LIMIT_PTS
                                              for z in years if z >= y)), None)
    if start_year is None:
        rule = {"outcome": "no_year_qualifies", "text": "No formation year qualifies: decision goes back to Ethan (A2.3.4)."}
    else:
        first_month = (2016, 3) if start_year == 2016 else (start_year, 1)
        n_primary = (2023 - first_month[0]) * 12 + (12 - first_month[1] + 1)
        if n_primary >= MIN_PRIMARY_MONTHS:
            h1 = math.ceil(n_primary / 2)
            rule = {"outcome": "primary_plus_holdout", "start_year": start_year, "primary_months": n_primary,
                    "primary": f"{first_month[0]}-{first_month[1]:02d} to 2023-12", "first_half_months": h1,
                    "second_half_months": n_primary - h1, "holdout": "2024-01 to 2026-11", "criterion_4": "kept"}
        else:
            n_all = (2026 - first_month[0]) * 12 + (11 - first_month[1] + 1)
            h1 = math.ceil(n_all / 2)
            rule = {"outcome": "merged_single_period", "start_year": start_year, "primary_would_be_months": n_primary,
                    "period": f"{first_month[0]}-{first_month[1]:02d} to 2026-11", "months": n_all,
                    "first_half_months": h1, "second_half_months": n_all - h1, "criterion_4": "dropped"}
    out["survivorship_gap_by_year"], out["survivorship_rule"] = gaps, rule
    # A3.3 report-only: causes of the missing firm-years behind each year's gap (float >= $300M view)
    causes = {}
    fl = pop[pop["public_float"].fillna(0) >= MIN_MCAP]
    for y, g in fl.groupby("first_year"):
        causes[int(y)] = {f"Q{q}": {c: int((g[g["quintile_at_first"] == q]["status"] == c).sum())
                                     for c in ("unmatched", "no_bar_on_date", "collision")} | {"n": int((g["quintile_at_first"] == q).sum())}
                          for q in (1, 5)}
    out["gap_causes_by_year"] = causes
    md += ["## 4b. Q1 − Q5 missing-price gap by formation year (Amendment 2, no returns)", "",
           "Year = calendar year of the firm-year's first formation date. Gap = Q1 missing − Q5 missing, in points.", "",
           "| Year | Float ≥ $300M: Q1 missing | Q5 missing | **Gap** | n Q1 / Q5 | All: Q1 missing | Q5 missing | Gap |",
           "|---|---|---|---|---|---|---|---|"]
    for y in sorted(set(gaps["all"]) | set(gaps["public_float_ge_300M"])):
        f, a = gaps["public_float_ge_300M"].get(y), gaps["all"].get(y)
        fcols = (f"{f['q1_missing']:.1%} | {f['q5_missing']:.1%} | **{f['gap_pts']:+.1f}** | {f['n_q1']:,} / {f['n_q5']:,}"
                 if f else "– | – | – | –")
        acols = f"{a['q1_missing']:.1%} | {a['q5_missing']:.1%} | {a['gap_pts']:+.1f}" if a else "– | – | –"
        md.append(f"| {y} | {fcols} | {acols} |")
    md += ["", "**Survivorship rule (A2.3 as amended by A3.1):** " + json.dumps(rule), "",
           "### 4c. Causes of missing firm-years, float ≥ $300M (Amendment 3, report-only)", "",
           "| Year | Q1 n | Q1 unmatched | Q1 no bar | Q1 collision | Q5 n | Q5 unmatched | Q5 no bar | Q5 collision |",
           "|---|---|---|---|---|---|---|---|---|"]
    for y in sorted(causes):
        c1, c5 = causes[y]["Q1"], causes[y]["Q5"]
        md.append(f"| {y} | {c1['n']} | {c1['unmatched']} | {c1['no_bar_on_date']} | {c1['collision']} | "
                  f"{c5['n']} | {c5['unmatched']} | {c5['no_bar_on_date']} | {c5['collision']} |")
    md.append("")

    # 6. feed + supporting counts
    src = Counter(v[1] for v in shares_used.values())
    out["counts"] = {"exclusion_reasons": dict(reasons), "match_source": pop["match_source"].value_counts().to_dict(),
                     "shares_source": dict(src), "cover_pages_fetched_for_tickers": len(covers),
                     "collision_cik_dates": int(pdf["collision"].sum()), "cover_fetch_failed": sorted(set(FETCH_FAILED))}
    md += ["", "## 6. Price feed", "", "**SIP** (Alpaca historical daily bars, from 2016-01-04; `adjustment=raw` for filters).",
           "", "## Supporting counts", "",
           "- Firm-year construction: " + ", ".join(f"{k.replace('_', ' ')} {v:,}" for k, v in sorted(reasons.items())),
           "- Ticker match (firm-years in the population): " + ", ".join(f"{k} {v:,}" for k, v in
                                                                         pop["match_source"].value_counts().items()),
           "- Shares source (firm-years that reached the market-cap filter): " + ", ".join(f"{k} {v:,}" for k, v in src.items()),
           f"- Collision drops (CIK × formation date): {int(pdf['collision'].sum()):,}",
           f"- Cover pages fetched for tickers: {len(covers):,}",
           f"- Cover pages SEC never served after retries (treated as no symbols / no shares): {len(set(FETCH_FAILED)):,}", ""]
    (OUT / "audit.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    (OUT / "audit.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    fy.to_pickle(OUT / "firm_years.pkl")
    pdf.to_pickle(OUT / "panel.pkl")
    print("\n".join(md))


if __name__ == "__main__":
    sys.exit(main())
