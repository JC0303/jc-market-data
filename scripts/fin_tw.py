"""Financial statements of every Taiwan listed (上市), OTC (上櫃) and emerging (興櫃) company.

Source: the 公開資訊觀測站 quarterly archives of all filed iXBRL reports (one ZIP per quarter,
about 90 MB, 2,000+ companies). Each report carries this quarter, the same quarter last year,
both year-to-date figures and the balance sheets, so six archives cover nine quarters. The server is slow (four to eight minutes per archive),
so three are fetched at a time.

Output (data/fin/): tw_periods.csv, tw_latest.csv, and the TW line of status.csv.
All amounts are in New Taiwan dollars (reports file in thousands; the scale is applied).
"""
import concurrent.futures as cf
import datetime as dt
import multiprocessing
import os
import pathlib
import re
import sys
import time
import zipfile

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fin_common as fc  # noqa: E402

OUT = pathlib.Path("data/fin")
HDR = {"User-Agent": "Mozilla/5.0 (jc-market-data research; github.com/JC0303/jc-market-data)"}
URL = ("https://mopsov.twse.com.tw/server-java/FileDownLoad?step=9&functionName=t203sb02"
       "&filePath=/home/html/nas/ifrs/{y}/&fileName=tifrs-{y}Q{q}.zip")
N_ARCHIVES = 6
PARALLEL_DOWNLOADS = 3
MIN_ZIP_BYTES = 20_000_000
MIN_COMPANIES = 1700
MAX_SHRINK = 0.95
MIN_CURRENT = 0.9           # share of companies that must have the newest due quarter
RESTATED = 0.005            # a later figure this far (share of the older one) from the first one is on another basis
MAX_SECONDS = 1500          # one archive; a server that drips bytes is cut off
# Last day by which every company, financial holdings included, must have filed (month, day, year offset).
DEADLINES = {1: (5, 31, 0), 2: (8, 31, 0), 3: (11, 30, 0), 4: (3, 31, 1)}
NAME = re.compile(r"-(ci|basi|bd|fh|ins|mim)-(cr|ir|er)-(\w{4,6})-(\d{4})Q([1-4])\.html?$", re.I)

FLOWS = {
    # Industrial firms and brokers file Revenue. Banks and financial holdings file 淨收益 (Net revenue,
    # confusingly tagged NetIncome / NetIncomeLoss), insurers 保險收入 (InsuranceRevenue).
    "revenue": [["Revenue"], ["NetIncome"], ["NetIncomeLoss"], ["InsuranceRevenue"]],
    "cost_of_revenue": [["OperatingCosts"]],
    "gross_profit": [["GrossProfit"], ["GrossProfitLossFromOperations"]],
    "operating_income": [["ProfitLossFromOperatingActivities"]],
    "interest_expense": [["FinanceCosts"]],
    "net_income": [["ProfitLossAttributableToOwnersOfParent"], ["ProfitLoss"]],
    "operating_cash_flow": [["CashFlowsFromUsedInOperatingActivities"]],
    "capex": [["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"]],
    "share_based_comp": [["AdjustmentsForSharebasedPayments"]],
}
SHARES = {"eps_diluted": ["DilutedEarningsLossPerShare"], "diluted_shares": []}


FINANCIAL_EXEMPT = ("inventory", "capex_ttm", "debt_current", "debt_noncurrent")


def one(*names):
    return [[(list(names), True)]]


def lines(*groups):
    """Sum of whichever of these balance-sheet lines the company reports."""
    return [[(list(g), False) for g in groups]]


INSTANTS = {
    "cash": one("CashAndCashEquivalents"),
    "receivables": lines(["AccountsReceivableNet"], ["AccountsReceivableDuefromRelatedPartiesNet"],
                         ["NotesReceivableNet"]),
    "inventory": one("Inventories"),
    "payables": lines(["TradeAndOtherCurrentPayablesToTradeSuppliers"], ["TradeAndOtherCurrentPayablesToRelatedParties"]),
    "current_assets": one("CurrentAssets"),
    "current_liabilities": one("CurrentLiabilities"),
    "total_assets": one("Assets"),
    "total_liabilities": one("Liabilities"),
    "equity": one("EquityAttributableToOwnersOfParent", "Equity"),
    "debt_current": lines(["ShorttermBorrowings"],
                          ["CurrentCommercialPapersIssuedAndCurrentPortionOfNoncurrentCommercialPapersIssued"],
                          ["LongtermLiabilitiesCurrentPortion"]),
    "debt_noncurrent": lines(["NoncurrentPortionOfNoncurrentBondsIssued"], ["LongtermBorrowings"]),
}
# Filed as a negative number because the cash-flow statement shows an outflow.
OUTFLOWS = {"PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"}
FLOW_NAMES = {c for g in FLOWS.values() for x in g for c in x} | {c for x in SHARES.values() for c in x}
INSTANT_NAMES = {c for alts in INSTANTS.values() for parts in alts for names, _ in parts for c in names}

FACT = re.compile(r"<ix:nonFraction\b([^>]*)>([^<]*)<")
ATTR = re.compile(r'([\w:]+)="([^"]*)"')
CONTEXT = re.compile(r'<xbrli:context id="([^"]+)">(.*?)</xbrli:context>', re.S)
DAY = re.compile(r"(startDate|endDate|instant)>\s*(\d{4}-\d{2}-\d{2})")
TEXT = re.compile(r'<ix:nonNumeric[^>]*name="tifrs-notes:(CompanyChineseName|Market)"[^>]*>([^<]*)<')


class SourceError(Exception):
    pass


def parse(html):
    """(info, flows, instants) of one report; whole-company contexts only."""
    ctx = {}
    for cid, body in CONTEXT.findall(html):
        if "Member" in body:            # a segment or component of equity
            continue
        d = {k: dt.date.fromisoformat(v) for k, v in DAY.findall(body)}
        if "instant" in d:
            ctx[cid] = (None, d["instant"])
        elif len(d) == 2:
            ctx[cid] = (d["startDate"], d["endDate"])
    flows, instants = {}, {}
    for attrs, text in FACT.findall(html):
        a = dict(ATTR.findall(attrs))
        prefix, _, name = a.get("name", "").rpartition(":")
        if prefix in ("tifrs-notes", "tifrs-ar") or a.get("contextRef") not in ctx:
            continue
        if name not in FLOW_NAMES and name not in INSTANT_NAMES:
            continue
        text = text.replace(",", "").strip()
        if not re.fullmatch(r"\d+(\.\d+)?", text):
            continue                    # a dash or blank is not a zero
        v = float(text) * 10 ** int(a.get("scale") or 0)
        v = int(round(v)) if a.get("scale") not in (None, "", "0") or "." not in text else v
        if a.get("sign") == "-":
            v = -v
        if name in OUTFLOWS:
            v = -v
        s, e = ctx[a["contextRef"]]
        if s is None:
            instants.setdefault(name, {}).setdefault(e, v)
        elif name in FLOW_NAMES:
            flows.setdefault(name, {}).setdefault((s, e), v)
    return dict(TEXT.findall(html)), flows, instants


def choose(names):
    """{code: (archive member, category)}: the consolidated report when both kinds exist."""
    out = {}
    for n in names:
        m = NAME.search(n)
        if m:
            cat, kind, code = m[1].lower(), m[2].lower(), m[3].upper()
            if code not in out or kind == "cr":
                out[code] = (n, cat)
    return out


def _parse_some(job):
    path, members = job
    out = []
    with zipfile.ZipFile(path) as z:
        for code, (member, cat) in members:
            out.append((code, cat, *parse(z.read(member).decode("utf-8", "replace"))))
    return out


def download(y, q, folder, min_bytes=MIN_ZIP_BYTES, tries=4):
    path = pathlib.Path(folder) / f"tifrs-{y}Q{q}.zip"
    last = ""
    for n in range(tries):
        try:
            stop = time.monotonic() + MAX_SECONDS
            with requests.get(URL.format(y=y, q=q), headers=HDR, timeout=60, stream=True) as r:
                r.raise_for_status()
                with path.open("wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
                        if time.monotonic() > stop:
                            raise requests.Timeout
            if path.stat().st_size >= min_bytes and zipfile.is_zipfile(path):
                return path
            last = f"only {path.stat().st_size} bytes"
        except requests.RequestException as e:
            last = type(e).__name__
        if n + 1 < tries:
            time.sleep(10 * (n + 1))
    raise SourceError(f"archive {y}Q{q}: {last}")


def due_quarters(today, n):
    """The n newest quarters whose filing deadline has passed, newest first."""
    out, y, q = [], today.year, 4
    while len(out) < n:
        m, d, off = DEADLINES[q]
        if dt.date(y + off, m, d) < today:
            out.append((y, q))
        y, q = (y, q - 1) if q > 1 else (y - 1, 4)
    return out


def early_quarter(today):
    """The quarter after the newest due one, once it has ended: early filers are already in it."""
    y, q = due_quarters(today, 1)[0]
    y, q = (y, q + 1) if q < 4 else (y + 1, 1)
    return (y, q) if quarter_end(y, q) < today else None


def quarter_end(y, q):
    return dt.date(y + q // 4, q * 3 % 12 + 1, 1) - dt.timedelta(days=1)


def merge(store, parsed):
    """Newest archive first: a figure already there (the later, possibly restated one) stays. A period whose
    later figure differs from an earlier one is noted in `revised`, so that it is never subtracted from a
    figure that was not restated (nine months on a new basis from a full year on the old one)."""
    for code, cat, info, flows, instants in parsed:
        c = store.setdefault(code, {"cat": cat, "info": info, "flows": {}, "instants": {}, "revised": {}})
        for side, src in (("flows", flows), ("instants", instants)):
            for name, items in src.items():
                into = c[side].setdefault(name, {})
                for k, v in items.items():
                    later = into.setdefault(k, v)
                    if side == "flows" and abs(later - v) > RESTATED * abs(v):
                        c["revised"].setdefault(name, set()).add(k)


def listed():
    out = {}
    for f, market in (("mops_rev_L", "上市"), ("mops_rev_O", "上櫃")):
        for r in fc.read_csv(f"data/tw/{f}.csv"):
            out[r["公司代號"].strip()] = (r["公司名稱"].strip(), market)
    return out


def build(store, universe, today):
    expected = quarter_end(*due_quarters(today, 1)[0])
    periods, latest = [], []
    for code in sorted(set(universe) | set(store)):
        c = store.get(code)
        name, market = universe.get(code, ("", ""))
        if not market:
            if "merging" not in c["info"].get("Market", ""):
                continue                # public but not traded anywhere
            name, market = c["info"].get("CompanyChineseName", ""), "興櫃"
        head = {"ticker": code, "company_id": code, "name": name, "market": market, "currency": "TWD"}
        rows = fc.period_rows(c["flows"], c["instants"], FLOWS, SHARES, INSTANTS, halves=market == "興櫃",
                              revised=c["revised"]) if c else []
        periods += [{**head, **r} for r in rows]
        # Emerging-market companies file half-yearly, so only Q2 and Q4 are due.
        due = expected
        if market == "興櫃" and expected.month in (3, 9):
            due = quarter_end(expected.year, 2) if expected.month == 9 else quarter_end(expected.year - 1, 4)
        row = fc.latest_row(rows, due.isoformat(), 
                            exempt=() if c and c["cat"] in ("ci", "mim") else FINANCIAL_EXEMPT, today=today)
        if row is None:
            row = {"status": "NO_DATA", "filed_period_end": due.isoformat(), "missing": "no report in the archives",
                   "debt_status": "UNKNOWN", "debt_at_least": "UNKNOWN", "debt_note": "no statements"}
        latest.append({**head, **row})
    return periods, latest


def main():
    now = dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y-%m-%d %H:%M UTC")
    today = (now + dt.timedelta(hours=8)).date()
    tmp = os.environ.get("RUNNER_TEMP", "/tmp")
    early_note = ""
    fc.start_status(OUT / "status.csv", "TW", stamp)
    try:
        universe = listed()
        if len(universe) < MIN_COMPANIES:
            raise SourceError(f"listed-company list has only {len(universe)} names")
        store, workers = {}, os.cpu_count() or 2
        early = early_quarter(today)
        wanted = ([early] if early else []) + due_quarters(today, N_ARCHIVES)
        # spawn: forking while download threads run can deadlock
        with cf.ProcessPoolExecutor(workers, multiprocessing.get_context("spawn")) as ex, cf.ThreadPoolExecutor(PARALLEL_DOWNLOADS) as pool:
            jobs = [pool.submit(download, y, q, tmp, *((100_000, 1) if (y, q) == early else ())) for y, q in wanted]
            for (y, q), job in zip(wanted, jobs):       # merged newest first, whatever arrives first
                try:
                    path = job.result()
                except SourceError as e:
                    if (y, q) != early:
                        pool.shutdown(wait=False, cancel_futures=True)
                        raise
                    early_note = f"; early reports for {y}Q{q} could not be fetched"
                    print(f"early archive not there yet: {e}", flush=True)
                    continue
                members = sorted(choose(zipfile.ZipFile(path).namelist()).items())
                for part in ex.map(_parse_some, [(path, members[i::workers * 4]) for i in range(workers * 4)]):
                    merge(store, part)
                path.unlink()
                print(f"{y}Q{q}: {len(members)} reports", flush=True)
        periods, latest = build(store, universe, today)
        main_market = [r for r in latest if r["market"] != "興櫃"]
        ok = [r for r in main_market if r["status"] != "NO_DATA"]
        before = [r for r in fc.read_csv(OUT / "tw_latest.csv") if r["market"] != "興櫃" and r["status"] != "NO_DATA"]
        if len(ok) < max(MIN_COMPANIES, MAX_SHRINK * len(before)):
            raise SourceError(f"only {len(ok)} companies with data (previous {len(before)})")
        current = sum(r["status"] == "OK" for r in ok)
        if current < MIN_CURRENT * len(ok):
            raise SourceError(f"only {current} of {len(ok)} companies have the newest due quarter")
        fc.write_csv(OUT / "tw_periods.csv", fc.PERIOD_COLUMNS, periods)
        fc.write_csv(OUT / "tw_latest.csv", fc.LATEST_COLUMNS, latest)
    except Exception as e:      # whatever went wrong, the status file must say so
        fc.update_status(OUT / "status.csv", {"market": "TW", "result": "FAIL", "checked_utc": stamp,
                                              "note": f"old files kept: {type(e).__name__}: {str(e)[:150]}"})
        print(f"::error::TW financials failed: {e}")
        return 1
    fc.update_status(OUT / "status.csv", {
        "market": "TW", "result": "OK", "checked_utc": stamp, "last_ok_utc": stamp,
        "companies_listed": len(main_market), "companies_with_data": len(ok),
        "up_to_date": sum(r["status"] == "OK" for r in ok), "behind": sum(r["status"] == "BEHIND" for r in ok),
        "no_data": len(main_market) - len(ok), "newest_period": max(r["period_end"] for r in ok),
        "note": f"listed and OTC only in these counts; plus {len(latest) - len(main_market)} emerging-market companies{early_note}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
