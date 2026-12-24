"""Financial statements of every US-listed company, from the SEC's own bulk files.

  companyfacts.zip  every XBRL number filed (about 1.4 GB, one download)
  submissions.zip   what each company has filed and for which period, so a company whose
                    newest report is NOT in companyfacts is reported BEHIND, never as current
  filing instance   for those companies the missing 10-Q/10-K is read directly

Output (data/fin/): us_periods.csv (9 quarters + 4 fiscal years per company),
us_latest.csv (one row per ticker, companies without data included), status.csv.
Env SEC_UA = "Name email" (SEC fair-access policy).
"""
import concurrent.futures as cf
import datetime as dt
import gzip
import http.client
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fin_common as fc  # noqa: E402
import fin_split  # noqa: E402

UA = os.environ.get("SEC_UA", "").strip()
if "@" not in UA:
    UA = "jc-market-data JC0303@users.noreply.github.com"
OUT = pathlib.Path("data/fin")
FACTS_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
SUBS_URL = "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip"
TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
EXCHANGES = {"Nasdaq", "NYSE", "CBOE", "TXSE"}      # OTC is left out and said so in the README
ANNUAL = {"10-K", "10-K/A", "10-KT", "20-F", "20-F/A", "40-F", "40-F/A"}
PERIODIC = ANNUAL | {"10-Q", "10-Q/A", "10-QT"}
# Forms whose numbers are financial statements. Proxy statements (DEF 14A) reuse the net income tag
# for their pay table, often in thousands or millions, and must never replace the audited figure.
FACT_FORMS = PERIODIC | {"10-KT/A", "10-QT/A", "6-K", "6-K/A", "8-K", "8-K/A"}
SINCE_DAYS = 1900           # facts older than about five years are not needed
MIN_BYTES = 200_000_000     # both archives are far larger; a small reply is an error page
MIN_COMPANIES = 4000        # refuse to replace the file with a shrunken universe
MAX_SHRINK = 0.9
MIN_CURRENT = 0.9           # share of companies that must be up to date for the run to count as OK
MAX_FILING_AGE = 10         # days since the newest filing in submissions.zip; older means a frozen archive
MAX_SECONDS = 1200          # one download; a server that drips bytes is cut off
MAX_DIRECT = 1500           # filings read one by one per run
DIRECT_LOOKBACK = 460       # days: enough for last year's 10-K plus this year's quarters

FLOWS = {
    "revenue": [["Revenues", "RegulatedAndUnregulatedOperatingRevenue",
                 "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                 "RevenuesNetOfInterestExpense"],
                ["RevenueFromContractWithCustomerIncludingAssessedTax"], ["Revenue"]],
    "revenue_parts": [["InterestIncomeExpenseNet"], ["NoninterestIncome"]],   # banks
    "cost_of_revenue": [["CostOfRevenue"], ["CostOfGoodsAndServicesSold"], ["CostOfSales"]],
    "gross_profit": [["GrossProfit"]],
    "operating_income": [["OperatingIncomeLoss"], ["ProfitLossFromOperatingActivities"]],
    "interest_expense": [["InterestExpense"], ["InterestExpenseNonoperating"], ["InterestExpenseDebt"],
                         ["FinanceCosts"]],
    "net_income": [["NetIncomeLoss"], ["ProfitLossAttributableToOwnersOfParent"],
                   ["NetIncomeLossAvailableToCommonStockholdersBasic"], ["ProfitLoss"]],
    "operating_cash_flow": [["NetCashProvidedByUsedInOperatingActivities"],
                            ["NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
                            ["CashFlowsFromUsedInOperatingActivities"]],
    "capex": [["PaymentsToAcquirePropertyPlantAndEquipment"], ["PaymentsToAcquireProductiveAssets"],
              ["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"]],
    "share_based_comp": [["ShareBasedCompensation"], ["AdjustmentsForSharebasedPayments"]],
    # Profit before income tax. Many companies (Lilly, J&J, Merck, IBM) publish no operating income line.
    "pretax_income": [["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"],
                      ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
                      ["ProfitLossBeforeTax"]],
}
# Tags that mean all capital spending for some companies (Lilly, Verizon) and only a part for others:
# used only when a company files no other tag for buying property, software or oil and gas assets.
CAPEX_ALONE = ["PaymentsToAcquireOtherPropertyPlantAndEquipment", "PaymentsToAcquireOtherProductiveAssets",
               "PaymentsForCapitalImprovements"]
CAPEX_RIVALS = CAPEX_ALONE + [
    "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
    "PaymentsForProceedsFromProductiveAssets", "PaymentsForProceedsFromPropertyPlantAndEquipment",
    "PaymentsToAcquireMachineryAndEquipment", "PaymentsForFlightEquipment", "PaymentsToAcquireBuildings",
    "PaymentsToDevelopSoftware", "PaymentsToAcquireSoftware", "PaymentsForSoftware",
    "PaymentsToExploreAndDevelopOilAndGasProperties", "PaymentsToAcquireOilAndGasProperty",
    "PaymentsToAcquireOilAndGasPropertyAndEquipment", "PaymentsToAcquireRealEstate",
    "PaymentsToAcquireEquipmentOnLease", "PaymentsToAcquireAndDevelopRealEstate"]
# Lenders (SIC 60xx, 61xx): the customer-contract tags are only their fee income.
LENDER_FLOWS = {**FLOWS, "revenue": [["Revenues"], ["RevenuesNetOfInterestExpense"], ["Revenue"]]}
SHARES = {
    "eps_diluted": ["EarningsPerShareDiluted", "DilutedEarningsLossPerShare", "EarningsPerShareBasicAndDiluted",
                    "BasicAndDilutedEarningsLossPerShare"],
    "diluted_shares": ["WeightedAverageNumberOfDilutedSharesOutstanding", "AdjustedWeightedAverageShares",
                       "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"],
}


def one(*names):
    return [[(list(names), True)]]


INSTANTS = {
    "cash": one("CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents",
                "CashAndDueFromBanks", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
    "receivables": one("AccountsReceivableNetCurrent", "ReceivablesNetCurrent", "CurrentTradeReceivables",
                       "TradeAndOtherCurrentReceivables"),
    "inventory": one("InventoryNet", "PublicUtilitiesInventory", "Inventories"),
    "payables": one("AccountsPayableCurrent", "AccountsPayableTradeCurrent",
                    "TradeAndOtherCurrentPayablesToTradeSuppliers", "TradeAndOtherCurrentPayables"),
    "current_assets": one("AssetsCurrent", "CurrentAssets"),
    "current_liabilities": one("LiabilitiesCurrent", "CurrentLiabilities"),
    "total_assets": one("Assets"),
    # Half of the large companies print no total: it is total assets less all equity, both filed.
    "total_liabilities": [[(["Liabilities"], True)]] + [
        [(["Assets"], True), ([eq], True), (nci, False), *between]
        for eq, nci in (("-StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", []),
                        ("-StockholdersEquity", ["-MinorityInterest"]))
        for between in ([(["-TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests"], True)],
                        [(["-TemporaryEquityCarryingAmountAttributableToParent"], False),
                         (["-RedeemableNoncontrollingInterestEquityCarryingAmount",
                           "-RedeemableNoncontrollingInterestEquityCommonCarryingAmount",
                           "-RedeemableNoncontrollingInterestEquityFairValue"], False)])],
    "equity": one("StockholdersEquity", "EquityAttributableToOwnersOfParent",
                  "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity"),
    "debt_current": [
        [(["DebtCurrent", "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings"], True)],
        [(["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent",
           "CurrentPortionOfLongtermBorrowings"], True),
         (["ShortTermBorrowings", "CommercialPaper", "ShorttermBorrowings"], False)],
    ],
    "debt_noncurrent": one("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations",
                           "LongtermBorrowings", "NoncurrentPortionOfNoncurrentBorrowings"),
    "long_term_debt_total": one("LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"),
}
# Other tags for borrowings. Companies that use one of these for the balance sheet line (Oracle) may file
# further parts elsewhere, so the largest is only a floor and never fills a debt column.
OTHER_DEBT = ["DebtLongtermAndShorttermCombinedAmount", "LongTermNotesAndLoans", "LongTermNotesPayable", "NotesPayable",
              "SeniorLongTermNotes", "SeniorNotes", "SeniorNotesNoncurrent", "UnsecuredDebt", "UnsecuredLongTermDebt",
              "SecuredDebt", "SecuredLongTermDebt", "ConvertibleDebt", "ConvertibleDebtNoncurrent",
              "ConvertibleNotesPayable", "ConvertibleLongTermNotesPayable", "ConvertibleNotesPayableNoncurrent",
              "LongTermLineOfCredit", "LineOfCredit", "LoansPayable", "LongTermLoansPayable",
              "OtherLongTermDebtNoncurrent", "LongTermCommercialPaperNoncurrent", "NotesPayableCurrent",
              "ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent", "ShortTermBorrowings", "CommercialPaper",
              "LongTermDebtCurrent"]
FLOW_NAMES = {c for g in FLOWS.values() for x in g for c in x} | {c for x in SHARES.values() for c in x} | \
    set(CAPEX_RIVALS)
SHARE_NAMES = {c for x in SHARES.values() for c in x}
INSTANT_NAMES = {c.lstrip("-") for alts in INSTANTS.values() for parts in alts for names, _ in parts for c in names} | \
    set(OTHER_DEBT)
MONEY = FLOW_NAMES | INSTANT_NAMES


class SourceError(Exception):
    pass


def fetch(url, dest=None, tries=4):
    last = ""
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
            stop = time.monotonic() + (MAX_SECONDS if dest else 120)
            with urllib.request.urlopen(req, timeout=60) as r:
                if dest is None:
                    raw = b""
                    while chunk := r.read1(1 << 20):
                        raw += chunk
                        if time.monotonic() > stop:
                            raise TimeoutError
                    if r.length:
                        raise http.client.IncompleteRead(raw, r.length)
                    return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
                with open(dest, "wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                        if time.monotonic() > stop:
                            raise TimeoutError
                return dest
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code == 404:
                break
            wait = (30, 90, 180)[min(n, 2)] if e.code in (403, 429) else 5 * (n + 1)
        except (OSError, EOFError, http.client.HTTPException) as e:
            last, wait = f"{type(e).__name__}", 5 * (n + 1)
        if n + 1 < tries:
            time.sleep(wait)
    raise SourceError(f"{last} {url.rsplit('/', 1)[-1]}")


def archive(url, dest):
    fetch(url, dest)
    size = os.path.getsize(dest)
    if size < MIN_BYTES or not zipfile.is_zipfile(dest):
        raise SourceError(f"{url.rsplit('/', 1)[-1]} is not a complete archive ({size} bytes)")
    return zipfile.ZipFile(dest)


def bulk_facts(j):
    """companyfacts JSON -> list of (concept, unit, start, end, value, accession, form, filed)."""
    out = []
    floor = (dt.date.today() - dt.timedelta(days=SINCE_DAYS)).isoformat()
    for tax in ("us-gaap", "ifrs-full"):
        for c, body in j.get("facts", {}).get(tax, {}).items():
            if c in MONEY:
                for unit, items in body["units"].items():
                    out.extend((c, unit, d.get("start"), d["end"], d["val"], d["accn"], d["form"], d["filed"])
                               for d in items if d["end"] >= floor and d["form"] in FACT_FORMS and d["val"] is not None)
    return out


def instance_facts(xml, cik, accn, form, filed):
    """The same list from one filing's XBRL instance; only whole-company numbers (no segments)."""
    root = ET.fromstring(xml)
    x = "{http://www.xbrl.org/2003/instance}"
    ctx, units, out = {}, {}, []
    for c in root.iter(x + "context"):
        ident = c.find(f"{x}entity/{x}identifier")
        if c.find(f"{x}entity/{x}segment") is not None or c.find(x + "scenario") is not None:
            continue
        if ident is None or int(ident.text.strip()) != int(cik):
            continue        # another registrant inside a combined filing
        p = c.find(x + "period")
        get = lambda n: (p.findtext(x + n) or "").strip()[:10] or None  # noqa: E731
        ctx[c.get("id")] = (get("startDate"), get("endDate") or get("instant"))
    for u in root.iter(x + "unit"):
        names = [m.text.split(":")[-1].strip() for m in u.iter(x + "measure")]
        units[u.get("id")] = "/".join(names)
    for el in root:
        if "}" not in el.tag:
            continue
        ns, name = el.tag[1:].split("}")
        if name not in MONEY or not ("us-gaap" in ns or "ifrs-full" in ns or "ifrs" in ns):
            continue
        when = ctx.get(el.get("contextRef"))
        if not when or not when[1] or not (el.text or "").strip():
            continue
        v = float(el.text)
        out.append((name, units.get(el.get("unitRef"), ""), when[0], when[1],
                    int(v) if v == int(v) else v, accn, form, filed))
    return out


def reporting_currency(facts):
    """The currency most facts are filed in; a USD convenience translation loses a tie."""
    n = {}
    for c, unit, *_ in facts:
        if len(unit) == 3 and unit.isupper():
            n[unit] = n.get(unit, 0) + 1
    return max(n, key=lambda u: (n[u], u != "USD")) if n else None


def rows_from(facts, sic=""):
    """(currency, period rows). The newest filing wins when a period was restated."""
    cur = reporting_currency(facts)
    if not cur:
        return None, []
    flows, instants, year_ends, revised = {}, {}, set(), {}
    source = {}         # (per-share concept, period) -> the filing its figure was taken from
    places = {}         # (accession, concept, value) -> the periods that filing gave it for
    for c, unit, start, end, val, accn, *_ in facts:
        if start and val:
            places.setdefault((accn, c, val), []).append((start, end))
    for c, unit, start, end, val, accn, form, filed in sorted(facts, key=lambda d: (d[7], d[5])):
        if unit not in (cur, f"{cur}/shares", "shares"):
            continue
        try:
            e = dt.date.fromisoformat(end)
            s = dt.date.fromisoformat(start) if start else None
        except ValueError:
            continue
        if end > filed:
            continue        # a period that had not ended when it was filed is a typing error
        if s and c in FLOW_NAMES:
            old = flows.setdefault(c, {}).get((s, e))
            if old is not None and abs(val - old) > 0.005 * max(abs(val), abs(old)):
                twins = [k for k in places[(accn, c, val)] if k != (start, end)] if val else []
                if any(abs(fc.span((dt.date.fromisoformat(a), dt.date.fromisoformat(b))) - fc.span((s, e))) < 10
                       for a, b in twins) and c not in SHARE_NAMES:
                    continue    # not a restatement: the filing tagged another period's figure here too
                revised.setdefault(c, set()).add((s, e))
            flows[c][(s, e)] = val
            if c in SHARE_NAMES:
                source[c, (s, e)] = accn
            if form in ANNUAL and fc.is_year((s, e)):
                year_ends.add(e)
        elif not s and c in INSTANT_NAMES:
            instants.setdefault(c, {})[e] = val
    lines = LENDER_FLOWS if sic[:2] in ("60", "61") else FLOWS
    only = fc.only_line(CAPEX_ALONE, CAPEX_RIVALS, flows)
    # For property and hotel companies improvements are only a part of what they buy.
    if only and sic[:1] != "6" and sic != "7011":
        lines = {**lines, "capex": lines["capex"] + [[only]]}
    own = [d for d in facts if d[1] in (f"{cur}/shares", "shares")]
    factors = fin_split.share_factors(own, SHARES["diluted_shares"], SHARES["eps_diluted"])
    rows = fc.period_rows(flows, instants, lines, SHARES, INSTANTS, year_ends=year_ends, revised=revised,
                          share_source={"filing": source, "factors": factors})
    for r in rows:      # some companies file only the minority's share under the "all equity" tag
        e = dt.date.fromisoformat(r["period_end"])
        whole, parent = (instants.get(c, {}).get(e) for c in (
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "StockholdersEquity"))
        parts = r["derived"].split("/")
        if "total_liabilities" in parts and None not in (whole, parent) and whole < parent - 0.02 * r["total_assets"]:
            del r["total_liabilities"]
            r["derived"] = "/".join(p for p in parts if p != "total_liabilities")
    return cur, rows


def other_debt(facts, currency):
    """{balance sheet date: (tag, value)}: the largest figure under the other borrowing tags."""
    held = {}
    for c, unit, start, end, val, accn, form, filed in sorted(facts, key=lambda d: (d[7], d[5])):
        if c in OTHER_DEBT and unit == currency and not start and end <= filed:
            held.setdefault(end, {})[c] = val
    out = {}
    for end, tags in held.items():
        best = max(tags, key=tags.get)
        if tags[best] > 0:
            out[end] = (best, tags[best])
    return out


def periodic(sub, today=None):
    """[(accession, form, period end, filed, primary document)] newest first."""
    r = sub["filings"]["recent"]
    out = [(r["accessionNumber"][i], f, r["reportDate"][i], r["filingDate"][i], r["primaryDocument"][i])
           for i, f in enumerate(r["form"]) if f in PERIODIC and r["reportDate"][i]]
    return sorted(out, key=lambda d: (d[2], d[3]), reverse=True)


_Z = {}


def _company(job):
    """Worker: read one company from both archives."""
    cik, facts_path, subs_path = job
    for k, p in (("f", facts_path), ("s", subs_path)):
        if k not in _Z:
            _Z[k] = zipfile.ZipFile(p)
    name = f"CIK{cik:010d}.json"
    try:
        facts = bulk_facts(json.loads(_Z["f"].read(name)))
    except KeyError:
        facts = []
    try:
        sub = json.loads(_Z["s"].read(name))
        sic, filed = sub.get("sic") or "", periodic(sub)
    except KeyError:
        sic, filed = "", []
    return cik, facts, sic, filed[:12]


def absent_filings(facts, filed, today):
    """Recent 10-Q/10-K filings none of whose numbers are in companyfacts."""
    have = {f[5] for f in facts}
    floor = (today - dt.timedelta(days=DIRECT_LOOKBACK)).isoformat()
    return [f for f in filed if f[0] not in have and f[2] >= floor and not f[1].endswith("/A")]


def direct(cik, filing):
    accn, form, _, filed, doc = filing
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}/"
    if not doc.endswith(".htm"):
        raise SourceError("no inline XBRL document")
    return instance_facts(fetch(base + doc[:-4] + "_htm.xml", tries=3), cik, accn, form, filed)


def universe(raw):
    j = json.loads(raw)
    i = {k: n for n, k in enumerate(j["fields"])}
    by_cik = {}
    for d in j["data"]:
        if d[i["exchange"]] in EXCHANGES:
            by_cik.setdefault(int(d[i["cik"]]), []).append((d[i["ticker"]].upper(), d[i["name"]], d[i["exchange"]]))
    return by_cik


def index_members():
    out = set()
    for n in ("sp500", "sp400", "sp600", "ndx"):
        out |= {r["Symbol"].strip().upper().replace(".", "-") for r in fc.read_csv(f"data/us/{n}.csv")}
    return out


def exempt_fields(sic):
    """Lines a kind of company does not report. Property companies and REITs do have debt."""
    if sic[:2] == "65" or sic == "6798":
        return ("inventory", "capex_ttm")
    if sic[:1] == "6":
        return ("inventory", "capex_ttm", "debt_current", "debt_noncurrent")
    return ()


def index_gaps(latest):
    """Index members that cannot be used today, by ticker."""
    good = {r["ticker"] for r in latest if r["status"] == "OK"}
    return " ".join(sorted(index_members() - good)) or "none"


def build(by_cik, results, today, fetch_direct=direct, members=frozenset(), max_direct=MAX_DIRECT):
    """results: {cik: (facts, sic, filed)} -> (period rows, latest rows, notes)."""
    queue = []
    for cik, (facts, sic, filed) in results.items():
        gone = absent_filings(facts, filed, today)
        # Only when the newest report itself is absent (older gaps do not change today's picture).
        if gone and filed and gone[0][2] == filed[0][2]:
            first = not any(t in members for t, _, _ in by_cik[cik])
            queue += [(first, cik, g) for g in gone]
    queue.sort(key=lambda x: (x[0], x[1]))
    failed, read = 0, 0
    for _, cik, g in queue[:max_direct]:
        try:
            got = fetch_direct(cik, g)
            results[cik][0].extend(got)
            read += bool(got)
            failed += not got
        except Exception as e:      # one odd filing must not end the run; the company stays BEHIND
            print(f"direct read failed: CIK {cik} {g[0]} {type(e).__name__}")
            failed += 1
    periods, latest = [], []
    for cik in sorted(by_cik):
        facts, sic, filed = results.get(cik, ([], "", []))
        cur, rows = rows_from(facts, sic)
        names = sorted(by_cik[cik])
        head = {"ticker": names[0][0], "company_id": cik, "name": names[0][1], "currency": cur or ""}
        periods += [{**head, **r} for r in rows]
        row = fc.latest_row(rows, filed[0][2] if filed else None, exempt=exempt_fields(sic), today=today,
                            other_debt=other_debt(facts, cur))
        if row is None:
            row = {"debt_status": "UNKNOWN", "debt_at_least": "UNKNOWN", "debt_note": "no statements",
                   "status": "NO_DATA", "filed_period_end": filed[0][2] if filed else "",
                   "missing": "no 10-K/10-Q/20-F/40-F on file" if not filed else "report filed without usable XBRL"}
        for t, n, ex in names:
            latest.append({**head, **row, "ticker": t, "name": n, "market": ex})
    latest.sort(key=lambda r: r["ticker"])
    late = len({r["company_id"] for r in latest if r["status"] == "LATE"})
    note = f"{late} companies have published nothing recent (LATE); {read} filings read directly; {failed} could not be; {max(0, len(queue) - max_direct)} not tried"
    return periods, latest, note


def main():
    now = dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y-%m-%d %H:%M UTC")
    tmp = pathlib.Path(os.environ.get("RUNNER_TEMP", "/tmp"))
    fc.start_status(OUT / "status.csv", "US", stamp)
    try:
        by_cik = universe(fetch(TICKERS_URL))
        fz, sz = tmp / "companyfacts.zip", tmp / "submissions.zip"
        archive(FACTS_URL, fz)
        archive(SUBS_URL, sz)
        results = {}
        with cf.ProcessPoolExecutor() as ex:
            for cik, facts, sic, filed in ex.map(_company, [(c, fz, sz) for c in sorted(by_cik)], chunksize=40):
                results[cik] = (facts, sic, filed)
        print(f"{len(by_cik)} companies, {len(results)} read", flush=True)
        periods, latest, note = build(by_cik, results, now.date(), members=index_members())
        ok = {r["company_id"]: r for r in latest if r["status"] != "NO_DATA"}
        before = {r["company_id"] for r in fc.read_csv(OUT / "us_latest.csv") if r["status"] != "NO_DATA"}
        if len(ok) < max(MIN_COMPANIES, MAX_SHRINK * len(before)):
            raise SourceError(f"only {len(ok)} companies with data (previous {len(before)})")
        newest = max((f[3] for _, _, filed in results.values() for f in filed), default="")
        if newest < (now.date() - dt.timedelta(days=MAX_FILING_AGE)).isoformat():
            raise SourceError(f"the list of filings is old (newest {newest or 'none'})")
        current = sum(r["status"] != "BEHIND" for r in ok.values())
        if current < MIN_CURRENT * len(ok):
            raise SourceError(f"only {current} of {len(ok)} companies have their newest report")
        fc.write_csv(OUT / "us_periods.csv", fc.PERIOD_COLUMNS, periods)
        fc.write_csv(OUT / "us_latest.csv", fc.LATEST_COLUMNS, latest)
    except Exception as e:      # whatever went wrong, the status file must say so
        fc.update_status(OUT / "status.csv", {"market": "US", "result": "FAIL", "checked_utc": stamp,
                                              "note": f"old files kept: {type(e).__name__}: {str(e)[:150]}"})
        print(f"::error::US financials failed: {e}")
        return 1
    fc.update_status(OUT / "status.csv", {
        "market": "US", "result": "OK", "checked_utc": stamp, "last_ok_utc": stamp,
        "companies_listed": len(by_cik), "companies_with_data": len(ok),
        "up_to_date": sum(r["status"] == "OK" for r in ok.values()),
        "behind": sum(r["status"] == "BEHIND" for r in ok.values()),
        "no_data": len(by_cik) - len(ok), "newest_period": max(r["period_end"] for r in ok.values()),
        "note": note + "; index members without data: " + index_gaps(latest)})
    print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
