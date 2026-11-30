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


def frame(concept, period):
    j = get(f"https://data.sec.gov/api/xbrl/frames/us-gaap/{concept}/USD/{period}.json")
    return {d["cik"]: d["val"] for d in (j or {}).get("data", [])}


def candidate_quarters(today):
    y, q = today.year, (today.month - 1) // 3  # previous quarter
    out = []
    for _ in range(4):
        if q <= 0:
            y, q = y - 1, 4
        if q != 4:  # Q4 is rarely filed as a standalone quarter
            out.append((y, q))
        q -= 1
    return out


def main():
    today = dt.datetime.utcnow()
    chosen = None
    for y, q in candidate_quarters(today):
        p, pp = f"CY{y}Q{q}", f"CY{y-1}Q{q}"
        cur, prev = {}, {}
        for con in REV:
            a, b = frame(con, p), frame(con, pp)
            for cik, v in a.items():
                if cik not in cur and cik in b:
                    cur[cik] = (v, con)
                    prev[cik] = b[cik]
        base = len(frame(REV[0], pp)) or 1
        print(f"{p}: {len(cur)} companies with current+prior revenue (baseline {base})")
        if len(cur) >= 0.6 * base:
            chosen = p
            ni_cur, ni_prev = frame(NI, p), frame(NI, pp)
            break
    if not chosen:
        raise SystemExit("no sufficiently complete quarter")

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
