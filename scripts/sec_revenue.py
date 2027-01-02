"""Fetch latest-quarter revenue and net income for all SEC filers (XBRL frames API).

Output: data/sec_revenue.csv         (one row per ticker)
        data/sec_revenue_status.csv  (one row: did this run work, when did one last work, how many
                                      companies, and which index members have no revenue figure)
Optional env SEC_UA = "Name email" (SEC fair-access policy); a no-reply default is used otherwise.
"""
import csv, datetime as dt, gzip, http.client, json, os, re, sys, time, urllib.request, urllib.error

# SEC fair access asks for a name and contact in the User-Agent. A repository
# secret SEC_UA overrides; otherwise the public repo identifies itself with the
# owner's GitHub no-reply address (no personal email in a public file).
UA = os.environ.get("SEC_UA", "").strip()
if "@" not in UA:
    UA = "jc-market-data JC0303@users.noreply.github.com"

REV = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
       "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax",
       "RevenuesNetOfInterestExpense", "InterestAndDividendIncomeOperating"]  # last two: banks
NI = "NetIncomeLoss"


# 2026-11-30: both GitHub runs failed inside this script in ~20 s (three quick
# retries, then exit 1). SEC answers refused or throttled traffic with 403/429 and
# may hold the block for about ten minutes, so short retries never recover.
# Now: SEC's recommended headers, network errors retried too, long waits after a
# refusal, and the reason printed so the run log says why it stopped.
ATTEMPTS = 4
WAIT_REFUSED = (30, 90, 180)    # seconds after 403/429; total under the 30-minute job limit
WAIT_OTHER = (5, 15, 45)        # seconds after 5xx or a network error


OUT = "data/sec_revenue.csv"
# A quarter is accepted only with at least this many companies (about 3,500 normally).
MIN_COMPANIES = 1000
# While SEC blocks the shared GitHub servers the last good file is kept. One refused weekly run is
# bridged; the second fails. It was 100 days until 2027-01-02, and nothing but the run log said so.
MAX_AGE_DAYS = 10
STATUS = "data/sec_revenue_status.csv"
STATUS_COLUMNS = ["result", "checked_utc", "last_ok_utc", "quarter", "companies", "most_companies",
                  "index_members", "index_without_revenue", "names_without_revenue", "only_part_known", "note"]
INDEX_LISTS = ("sp500", "sp400", "sp600", "ndx")
# For one quarter the number of companies only grows while reports come in. The old rule compared with last
# week's file and allowed half to go, so a fifth could vanish every week without a word. Compared with the
# most ever seen for the quarter: 5% fewer is refused, over 1% fewer is written in the note.
# A change of method that drops companies on purpose must clear most_companies in the same commit.
FLOOR, REMARK = 0.95, 0.99


class Refused(Exception):
    """SEC kept answering 403/429 (e.g. 'Request Rate Threshold Exceeded')."""


def _read(r):
    raw = r.read()
    if (r.headers.get("Content-Encoding") or "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw)


def get(url):
    last = ""
    for attempt in range(1, ATTEMPTS + 1):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip, deflate"})
        refused = False
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = _read(r)
                time.sleep(0.2)  # stay far below SEC's 10 requests/second
                return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            try:
                raw = e.read()
                if raw[:2] == b"\x1f\x8b":  # SEC gzips its refusal page
                    raw = gzip.decompress(raw)
                body = re.sub(r"<[^>]+>", " ", raw.decode("utf-8", "replace"))
            except Exception:
                body = ""
            last = f"HTTP {e.code}: " + " ".join(body.split())[:300]
            refused = e.code in (403, 429)
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
            last = f"network error: {type(e).__name__}: {e}"
        print(f"{last} | {url} (attempt {attempt}/{ATTEMPTS})", file=sys.stderr)
        if attempt < ATTEMPTS:
            time.sleep((WAIT_REFUSED if refused else WAIT_OTHER)[attempt - 1])
    if refused:
        raise Refused(f"{last} | {url}")
    print(f"::error::SEC request failed after {ATTEMPTS} attempts: {last} | {url}")
    raise SystemExit(f"failed: {url} ({last})")


_FRAMES = {}


def frame_facts(concept, period):
    """cik -> {"start", "end", "val"} of one frame (each frame is downloaded once per run)."""
    key = (concept, period)
    if key not in _FRAMES:
        j = get(f"https://data.sec.gov/api/xbrl/frames/us-gaap/{concept}/USD/{period}.json")
        _FRAMES[key] = {d["cik"]: d for d in (j or {}).get("data", [])}
    return _FRAMES[key]


def frame(concept, period):
    return {cik: d["val"] for cik, d in frame_facts(concept, period).items()}


# Companies whose fiscal year does not end in December (AAPL, MU, AVGO, ...) file
# Q1-Q3 as single quarters (10-Q) but Q4 only inside the full-year 10-K figure, so
# SEC's calendar frame for that quarter has no entry for them. Their fiscal Q4 is
# derived as reported full year minus the three reported quarters (an identity on
# filed numbers, not an estimate) and labelled with DERIVED in revenue_concept.
DERIVED = " (FY minus Q1-Q3)"
# A fourth quarter whose first day cannot be found (the Q1-Q3 frames do not tile the
# year) is placed by its last ~13 weeks: midpoint = fiscal-year end minus this many days.
Q4_HALF_DAYS = 45


def _day(s):
    return dt.date.fromisoformat(s)


def _quarter_bounds(y, q):
    start = dt.date(y, 3 * q - 2, 1)
    end = dt.date(y + (q == 4), (3 * q) % 12 + 1, 1) - dt.timedelta(days=1)
    return start, end


def _previous_quarters(y, q, n):
    out = []
    for _ in range(n):
        y, q = (y - 1, 4) if q == 1 else (y, q - 1)
        out.append(f"CY{y}Q{q}")
    return out


def _tile_q4(fy, quarters):
    """(Q4 start, Q1-Q3 total) when three single-quarter facts tile the fiscal year from its start, else None."""
    by_start = {_day(d["start"]): d for d in quarters}
    start, total = _day(fy["start"]), 0
    for _ in range(3):
        d = by_start.get(start)
        if d is None:
            return None
        total += d["val"]
        start = _day(d["end"]) + dt.timedelta(days=1)
    return start, total


def fiscal_q4_in(facts_fn, concept, y, q, positive=True):
    """cik -> (annual fact, derived fiscal Q4 value or None) for fiscal years whose FOURTH
    QUARTER has its midpoint in calendar quarter y/q (the same "best-aligned calendar
    period" rule SEC uses to assign quarterly facts to frames; a year ending early in a
    quarter, e.g. 2026-11-01, has its Q4 midpoint in the previous calendar quarter).
    A value is derived only when ALL hold:
    - three single-quarter frame facts tile the annual period from its start;
    - the remaining fourth quarter is 80-120 days long (13, 14 or 16 weeks);
    - the result is positive (positive=False, for net income: a loss is a valid quarter).
    Annual frames CY{y} and CY{y-1} are read: such a fiscal year mostly lies in one of them.
    """
    lo, hi = _quarter_bounds(y, q)
    quarters = {}
    for period in _previous_quarters(y, q, 4):
        for cik, d in facts_fn(concept, period).items():
            if d.get("start"):
                quarters.setdefault(cik, []).append(d)
    out = {}
    for period in (f"CY{y}", f"CY{y-1}"):
        for cik, fy in facts_fn(concept, period).items():
            if not fy.get("start") or cik in out:
                continue
            end = _day(fy["end"])
            tiled = _tile_q4(fy, quarters.get(cik, []))
            val = None
            if tiled:
                start, total = tiled
                days = (end - start).days + 1
                mid = start + dt.timedelta(days=days // 2)
                if 80 <= days <= 120 and (fy["val"] - total > 0 or not positive):
                    val = fy["val"] - total
                    if abs(val) > 200 * abs(total) > 0:
                        val = None      # quarters filed in thousands, the year in dollars (Plexus)
            else:
                mid = end - dt.timedelta(days=Q4_HALF_DAYS)
            if lo <= mid <= hi:
                out[cik] = (fy, val)
    return out


def derive_fiscal_q4(facts_fn, concept, y, q, positive=True):
    """cik -> fiscal fourth quarter that falls in calendar quarter y/q, as reported FY minus Q1-Q3."""
    return {cik: v for cik, (_, v) in fiscal_q4_in(facts_fn, concept, y, q, positive).items() if v is not None}


def add_fiscal_q4(facts_fn, chosen, cur, prev):
    """Fill cur/prev for companies that only lack a frame because of a fiscal Q4; returns how many."""
    y, q = int(chosen[2:6]), int(chosen[7])
    added = 0
    for con in REV:
        a, b = frame(con, f"CY{y}Q{q}"), frame(con, f"CY{y-1}Q{q}")
        da, db = derive_fiscal_q4(facts_fn, con, y, q), derive_fiscal_q4(facts_fn, con, y - 1, q)
        for cik in sorted(set(da) | set(db)):
            if cik in cur:
                continue
            cv = a[cik] if cik in a else da.get(cik)
            pv = b[cik] if cik in b else db.get(cik)
            if cv is None or pv is None:
                continue
            cur[cik] = (cv, con + DERIVED)
            prev[cik] = pv
            added += 1
    return added


def with_fiscal_q4(facts_fn, concept, y, q, positive=True):
    """cik -> value of quarter y/q: the quarterly frame first, else FY minus Q1-Q3."""
    return {**derive_fiscal_q4(facts_fn, concept, y, q, positive), **frame(concept, f"CY{y}Q{q}")}


# Full-power review 2026-12-23: the first tag found was kept although it was often only a part of the
# company's sales (Western Alliance: 51 million of customer fees shown, 990 million of revenue).
TOTALS = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
          "RevenuesNetOfInterestExpense", "RegulatedAndUnregulatedOperatingRevenue"]
BANK_TOTALS = ["Revenues", "RevenuesNetOfInterestExpense"]      # a bank's customer contracts are only fees
BANK_PARTS = ["InterestIncomeExpenseNet", "NoninterestIncome"]
GROSS_INTEREST = "InterestAndDividendIncomeOperating"
INCLUDING_TAX = "RevenueFromContractWithCustomerIncludingAssessedTax"
FROM_STATEMENTS = " (full statements)"
MIN_STATEMENTS = 500    # companies with this quarter in the full statements; fewer means a broken file
FAR = 3                 # net and gross revenue of a lender differ, but never by this much
PART = 1.05             # a figure this much smaller than another one for the same quarter is only a part
MAX_STATEMENT_AGE = 16  # days: one failed weekly run is bridged, the figures are for a fixed quarter


def full_total(cur, prev):
    """One company's whole revenue: (label, this year, last year), "part" when only a part of it can be
    compared with last year, or None when none of these tags was filed. cur/prev: {tag: value}."""
    if all(c in cur for c in BANK_PARTS):
        now = sum(cur[c] for c in BANK_PARTS)
        then = sum(prev[c] for c in BANK_PARTS) if all(c in prev for c in BANK_PARTS) else None
        whole = [c for c in BANK_TOTALS if c in cur and c in prev and cur[c] * PART >= now
                 and (then is None or prev[c] * PART >= then)]
        if whole:
            best = max(whole, key=cur.get)
            return best, cur[best], prev[best]
        beyond = max([cur.get(c, 0) for c in TOTALS] + [0]) > FAR * now or (
            then is not None and max([prev.get(c, 0) for c in TOTALS] + [0]) > FAR * then)
        return "part" if then is None or beyond else ("+".join(BANK_PARTS), now, then)
    have = [c for c in TOTALS if c in cur]
    if not have:
        # Interest alone leaves out a lender's fees. (Contract revenue including tax is handled by the caller.)
        return "part" if GROSS_INTEREST in cur and INCLUDING_TAX not in cur else None
    best = max(have, key=cur.get)
    if cur.get(GROSS_INTEREST, 0) > (FAR if best in BANK_TOTALS else PART) * cur[best]:
        return "part"           # a lender's fees; its interest is several times larger
    top = max((prev[c] for c in TOTALS if c in prev), default=0)
    for c in sorted(have, key=cur.get, reverse=True):
        if cur[c] * PART >= cur[best] and c in prev and prev[c] * PART >= top:
            return c, cur[c], prev[c]
    return "part"


def use_full_revenue(facts_fn, chosen, cur, prev):
    """Replaces a partial figure by the whole one, in place. Returns the companies left without a value
    because only a part of their revenue can be compared."""
    y, q = int(chosen[2:6]), int(chosen[7])
    now, then = {}, {}
    for c in dict.fromkeys(TOTALS + BANK_PARTS + [GROSS_INTEREST]):
        for side, year in ((now, y), (then, y - 1)):
            for cik, v in with_fiscal_q4(facts_fn, c, year, q).items():
                side.setdefault(cik, {})[c] = v
    parts = set()
    for cik, tags in now.items():
        got = full_total(tags, then.get(cik, {}))
        if got == "part":
            parts.add(cik)
            cur.pop(cik, None)
            prev.pop(cik, None)
        elif got and (cik not in cur or cur[cik][0] != got[1] or prev[cik] != got[2]):
            filed = all(cik in frame(c, f"CY{n}Q{q}") for c in got[0].split("+") for n in (y, y - 1))
            cur[cik], prev[cik] = (got[1], got[0] + ("" if filed else DERIVED)), got[2]
    return parts


def statement_quarter(day):
    """Calendar quarter by the middle of the fiscal quarter, the rule SEC frames use."""
    mid = _day(day) - dt.timedelta(days=45)
    return f"CY{mid.year}Q{(mid.month - 1) // 3 + 1}"


def statement_revenue(rows, chosen):
    """{cik: (this year, last year)} for one calendar quarter. rows: us_periods.csv, which keeps nine quarters,
    so a company that has already filed its next quarter still has this one."""
    mine = {}
    for r in rows:
        try:
            if r["period_type"] == "Q" and r["currency"] == "USD" and r["revenue"] and r["revenue_concept"]:
                mine.setdefault(int(r["company_id"]), []).append(
                    (_day(r["period_end"]), int(float(r["revenue"])), r["revenue_concept"]))
        except (KeyError, ValueError, TypeError):
            continue
    out = {}
    for cik, items in mine.items():
        now = next((x for x in items if statement_quarter(x[0].isoformat()) == chosen), None)
        then = now and next((x for x in items if 350 <= (now[0] - x[0]).days <= 380 and x[2] == now[2]), None)
        if then and now[1] > 0 and then[1] > 0:
            out[cik] = (now[1], then[1])
    return out


def use_statements(rows, chosen, cur, prev):
    """SEC's frames leave out whole companies (several registrants in one filing: Duke, Prologis, Citigroup)
    or one of their tags. The full statements read those filings; they fill a missing company and replace
    a figure that is only a part. Returns the companies changed."""
    found = statement_revenue(rows, chosen)
    if len(found) < MIN_STATEMENTS:
        raise STOP(f"full statements hold only {len(found)} companies for {chosen}; nothing written")
    changed = set()
    for cik, (now, then) in found.items():
        if cik not in cur or cur[cik][0] * PART < now or prev[cik] * PART < then:
            cur[cik], prev[cik] = (now, "revenue" + FROM_STATEMENTS), then
            changed.add(cik)
    return changed


def statements_usable(status_rows, today):
    """None when the full statements may be used, else the reason. A failed run keeps the previous files,
    so the date of the last success decides."""
    us = next((r for r in status_rows if r.get("market") == "US"), None)
    try:
        seen = dt.datetime.strptime(us["last_ok_utc"], "%Y-%m-%d %H:%M UTC")
    except (KeyError, ValueError, TypeError):
        return "no readable date of a successful run"
    return f"last updated {us['last_ok_utc']}" if (today - seen).days > MAX_STATEMENT_AGE else None


def complete_revenue(chosen, cur, prev, today):
    """The two steps together. Returns the companies that stay without a value because only a part is known."""
    parts = use_full_revenue(frame_facts, chosen, cur, prev)
    rows, problem = statements(today)
    if problem:         # without them partial figures would pass as whole ones
        raise STOP(f"full statements not usable: {problem}; nothing written")
    changed = use_statements(rows, chosen, cur, prev)
    print(f"{chosen}: {len(parts)} companies with only partial tags, {len(changed)} taken from the full statements")
    return parts - set(cur)


STOP = SystemExit
FULL = "data/fin/us_periods.csv"
FULL_STATUS = "data/fin/status.csv"


def statements(today):
    """(rows of the full statements in this repository, reason they cannot be used or None)"""
    try:
        with open(FULL_STATUS, encoding="utf-8", newline="") as f:
            problem = statements_usable(list(csv.DictReader(f)), today)
        with open(FULL, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        return [], "file missing"
    return rows, problem or (None if rows else "file empty")


def candidate_quarters(today):
    """The four latest calendar quarters, newest first.

    Q4 is included since 2026-12-22. It is rarely filed as a standalone quarter, so
    it was skipped and the file would have stayed on Q3 until about mid-May, while
    the Q4 figures sit in the 10-Ks filed by early March. choose_quarter() fills
    it from FY minus Q1-Q3 and applies the same completeness rule.
    """
    y, q = today.year, (today.month - 1) // 3  # previous quarter
    out = []
    for _ in range(4):
        if q <= 0:
            y, q = y - 1, 4
        out.append((y, q))
        q -= 1
    return out


def choose_quarter(quarters, min_companies=None):
    """(quarter, year-ago quarter, cur, prev) for the first complete enough quarter, or None.

    An empty year-ago frame means completeness cannot be judged: skip that quarter.
    """
    for y, q in quarters:
        p, pp = f"CY{y}Q{q}", f"CY{y-1}Q{q}"
        cur, prev = {}, {}
        for con in REV:
            a, b = frame(con, p), frame(con, pp)
            for cik, v in a.items():
                if cik not in cur and cik in b:
                    cur[cik] = (v, con)
                    prev[cik] = b[cik]
        # Year-ago companies under ANY revenue concept, like the count above: with the first
        # concept alone (55-58% of companies) the 60% rule already passed at about 35% filed.
        base = len(set().union(*(frame(con, pp) for con in REV)))
        if q == 4:   # few companies have a Q4 frame, so count both sides with the derived ones
            add_fiscal_q4(frame_facts, p, cur, prev)
            base = len(set().union(*(with_fiscal_q4(frame_facts, con, y - 1, q) for con in REV)))
        print(f"{p}: {len(cur)} companies with current+prior revenue (baseline {base})")
        if base and len(cur) >= 0.6 * base and len(cur) >= (MIN_COMPANIES if min_companies is None else min_companies):
            return p, pp, cur, prev
    return None


def main():
    today = dt.datetime.utcnow()
    _FRAMES.clear()
    got = choose_quarter(candidate_quarters(today))
    if not got:
        raise SystemExit("no sufficiently complete quarter")
    chosen, pp, cur, prev = got
    y, q = int(chosen[2:6]), int(chosen[7])
    ni_cur, ni_prev = (with_fiscal_q4(frame_facts, NI, n, q, positive=False) for n in (y, y - 1))
    add_fiscal_q4(frame_facts, chosen, cur, prev)
    derived = sum(con.endswith(DERIVED) for _, con in cur.values())
    print(f"{chosen}: {derived} companies added from fiscal Q4 = FY minus Q1-Q3")
    parts = complete_revenue(chosen, cur, prev, today)

    tick = tickers()
    stamp = today.strftime("%Y-%m-%d %H:%M UTC")
    rows = []
    for e in tick:
        cik, t = e["cik_str"], e["ticker"].upper()
        if cik not in cur:
            continue
        v, con = cur[cik]
        pv = prev[cik]
        yoy = round((v / pv - 1) * 100, 2) if pv > 0 else ""
        rows.append([t, cik, e["title"], chosen, v, pv, yoy, con,
                     ni_cur.get(cik, ""), ni_prev.get(cik, ""), stamp])
    rows.sort()
    # Stress test 2026-12-22: with a 20-line ticker list the file went from 4,655 companies to 20
    # and the job stayed green. A new quarter starts at 60% of filers, so half is never normal.
    before = _previous()
    if len(rows) < len(before) / 2:
        raise SystemExit(f"only {len(rows)} companies, the file on disk has {len(before)}: kept the old file")
    companies = len({r[1] for r in rows})
    most, note = fewer_companies(chosen, companies, before, read_status())
    blank = sum(r[8] == "" for r in rows)
    if blank > len(rows) / 2 and sum(r["net_income"] == "" for r in before) < len(before) / 2:
        raise SystemExit(f"net income missing for {blank} of {len(rows)} companies: kept the old file")
    os.makedirs("data", exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "cik", "name", "quarter", "revenue", "revenue_prior_year",
                    "revenue_yoy_pct", "revenue_concept", "net_income", "net_income_prior_year", "updated"])
        w.writerows(rows)
    print(f"wrote {len(rows)} rows for {chosen}")
    members = index_members()
    without, partial = members_without_revenue(members, {r[0] for r in rows}, tick, parts)
    if not members:
        note = "; ".join(filter(None, [note, "the index lists could not be read, so gaps were not counted"]))
    write_status(result="OK", checked_utc=stamp, last_ok_utc=stamp, quarter=chosen, companies=companies,
                 most_companies=most, index_members=len(members), index_without_revenue=len(without) if members else "",
                 names_without_revenue=" ".join(without), only_part_known=" ".join(partial), note=note)
    print(f"::notice::{len(without)} of {len(members)} index members have no revenue figure: {' '.join(without)}")


def fewer_companies(quarter, companies, before, status):
    """(most companies seen for this quarter, remark). Raises when too many are gone or the quarter is older."""
    old = max((r["quarter"] for r in before), default="")
    if quarter < old:
        raise SystemExit(f"result is for {quarter}, the file on disk already has {old}: kept the old file")
    had = len({r["cik"] for r in before})
    if quarter > old:
        return companies, f"new quarter, {old} had {had} companies" if old else ""
    seen = str(status.get("most_companies") or "")       # a damaged status file must not stop every later run
    most = max(had, int(seen) if status.get("quarter") == quarter and seen.isdigit() else 0)
    if companies < FLOOR * most:
        raise SystemExit(f"only {companies} companies for {quarter}, there were {most}: kept the old file")
    return max(most, companies), f"{most - companies} companies fewer than the most seen" if companies < REMARK * most else ""


def index_members():
    """Tickers of the S&P 1500 and the Nasdaq-100, written the way SEC does; empty when a list is unreadable."""
    names = set()
    try:
        for name in INDEX_LISTS:
            with open(f"data/us/{name}.csv", encoding="utf-8", newline="") as f:
                names |= {r["Symbol"].replace(".", "-") for r in csv.DictReader(f)}
    except (OSError, KeyError, AttributeError, csv.Error):
        return set()
    return names


def members_without_revenue(members, present, tick, parts):
    """(all index members missing from the file, those of them whose tags cover only a part of revenue).
    About 30 were left out every week, HAS, APA and SYY among them, and nothing said so (review 2027-01-02)."""
    cik = {e["ticker"].upper(): e["cik_str"] for e in tick}
    without = sorted(members - present)
    return without, [t for t in without if cik.get(t) in parts]


def read_status():
    try:
        with open(STATUS, encoding="utf-8", newline="") as f:
            return next(csv.DictReader(f), {})
    except (OSError, csv.Error):
        return {}


def write_status(**row):
    os.makedirs("data", exist_ok=True)
    with open(STATUS, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, STATUS_COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerow(row)


def record_failure(result, reason):
    """The data file was kept: everything but the verdict still describes the last run that worked."""
    row = {c: read_status().get(c, "") for c in STATUS_COLUMNS}
    row.update(result=result, checked_utc=dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
               note=" ".join(str(reason).split())[:300])
    if not row["last_ok_utc"]:
        row["last_ok_utc"] = next((r["updated"] for r in _previous()), "")
    write_status(**row)


def tickers():
    """SEC ticker list; if www.sec.gov refuses, reuse the ticker-CIK pairs already in the CSV."""
    try:
        j = get("https://www.sec.gov/files/company_tickers.json")
        if j:
            return list(j.values())
        reason = "404"
    except Refused as e:
        reason = str(e)
    rows = _previous()
    if not rows:
        raise SystemExit(f"SEC ticker list unavailable ({reason}) and no previous file")
    print(f"::warning::SEC ticker list unavailable ({reason[:120]}); reusing {len(rows)} tickers from the previous file")
    return [{"cik_str": int(r["cik"]), "ticker": r["ticker"], "title": r["name"]} for r in rows]


def _previous():
    try:
        with open(OUT, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def age_days(now):
    rows = _previous()
    if not rows:
        return None
    updated = dt.datetime.strptime(rows[0]["updated"], "%Y-%m-%d %H:%M UTC")
    return (now - updated).days


def run():
    try:
        main()
    except (SystemExit, Exception) as e:
        record_failure("REFUSED" if isinstance(e, Refused) else "FAIL", e)
        if not isinstance(e, Refused):
            raise
        age = age_days(dt.datetime.utcnow())
        msg = f"SEC refused the shared GitHub server ({e}); kept data/sec_revenue.csv"
        if age is None or age > MAX_AGE_DAYS:
            print(f"::error::{msg}, but it is {age} days old (limit {MAX_AGE_DAYS})")
            sys.exit(1)
        print(f"::warning::{msg} ({age} days old, limit {MAX_AGE_DAYS})")


if __name__ == "__main__":
    run()
