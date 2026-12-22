"""Fetch latest-quarter revenue and net income for all SEC filers (XBRL frames API).

Output: data/sec_revenue.csv  (one row per ticker)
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
# Quarterly data: a CY Q3 file stays the latest quarter until Q4/10-K data arrives
# (Feb-Mar). While SEC blocks the shared GitHub servers, keep the last good file
# and only fail the run once that file is older than this.
MAX_AGE_DAYS = 100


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

    tick = tickers()
    stamp = today.strftime("%Y-%m-%d %H:%M UTC")
    rows = []
    for e in tick:
        cik, t = e["cik_str"], e["ticker"].upper()
        if cik not in cur:
            continue
        v, con = cur[cik]
        pv = prev[cik]
        yoy = round((v / pv - 1) * 100, 2) if pv else ""
        rows.append([t, cik, e["title"], chosen, v, pv, yoy, con,
                     ni_cur.get(cik, ""), ni_prev.get(cik, ""), stamp])
    rows.sort()
    # Stress test 2026-12-22: with a 20-line ticker list the file went from 4,655 companies to 20
    # and the job stayed green. A new quarter starts at 60% of filers, so half is never normal.
    before = _previous()
    if len(rows) < len(before) / 2:
        raise SystemExit(f"only {len(rows)} companies, the file on disk has {len(before)}: kept the old file")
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
    except Refused as e:
        age = age_days(dt.datetime.utcnow())
        msg = f"SEC refused the shared GitHub server ({e}); kept data/sec_revenue.csv"
        if age is None or age > MAX_AGE_DAYS:
            print(f"::error::{msg}, but it is {age} days old (limit {MAX_AGE_DAYS})")
            sys.exit(1)
        print(f"::warning::{msg} ({age} days old, limit {MAX_AGE_DAYS})")


if __name__ == "__main__":
    run()
