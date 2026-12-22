"""Shared rules that turn filed XBRL facts into one row per company and period.

Nothing here estimates. A value is either a filed number, or a difference/sum of filed
numbers of the SAME concept (listed in the row's `derived` column), or it is blank.

Facts of one company:
  flows    {concept: {(start, end): value}}     dates are datetime.date
  instants {concept: {end: value}}
"""
import csv
import datetime as dt
import os
import pathlib

QUARTER_DAYS = (75, 125)   # 12, 13, 14 and 16 week quarters
YEAR_DAYS = (350, 380)     # 52/53 week fiscal years included

FLOW_FIELDS = ["revenue", "cost_of_revenue", "gross_profit", "operating_income", "interest_expense",
               "net_income", "operating_cash_flow", "capex", "share_based_comp"]
SHARE_FIELDS = ["eps_diluted", "diluted_shares"]   # filed values only, never subtracted
INSTANT_FIELDS = ["cash", "receivables", "inventory", "payables", "current_assets", "current_liabilities",
                  "total_assets", "total_liabilities", "equity", "debt_current", "debt_noncurrent"]
PERIOD_COLUMNS = ["ticker", "company_id", "name", "period_type", "period_start", "period_end", "currency",
                  *FLOW_FIELDS, *SHARE_FIELDS, *INSTANT_FIELDS, "revenue_concept", "derived"]
TTM_FIELDS = ["revenue", "operating_income", "net_income", "operating_cash_flow", "capex", "share_based_comp"]
LATEST_COLUMNS = ["ticker", "company_id", "name", "market", "currency", "basis", "period_end", "filed_period_end",
                  "status", "revenue", "revenue_prior_year", "revenue_yoy_pct", "net_income",
                  "net_income_prior_year", *[f"{f}_ttm" for f in TTM_FIELDS], "free_cash_flow_ttm",
                  *INSTANT_FIELDS, "diluted_shares", "missing"]
# What the holding and buy checks need; a blank one is named in the `missing` column.
REQUIRED = ["revenue", "net_income", "operating_cash_flow_ttm", "total_assets", "equity"]
REQUIRED_NONFINANCIAL = ["capex_ttm", "inventory", "debt_current", "debt_noncurrent"]


def span(k):
    return (k[1] - k[0]).days + 1


def is_quarter(k):
    return QUARTER_DAYS[0] <= span(k) <= QUARTER_DAYS[1]


def is_year(k):
    return YEAR_DAYS[0] <= span(k) <= YEAR_DAYS[1]


def quarters_of(facts):
    """{end: (start, value, derived?)}: filed single quarters, else longer minus shorter
    year-to-date figures that begin on the same day and end one quarter apart."""
    out = {}
    for k, v in facts.items():
        if is_quarter(k) and (k[1] not in out or k[0] > out[k[1]][0]):
            out[k[1]] = (k[0], v, False)
    by_start = {}
    for (s, e), v in facts.items():
        by_start.setdefault(s, []).append((e, v))
    for s, items in by_start.items():
        items.sort()
        for (e0, v0), (e1, v1) in zip(items, items[1:]):
            start = e0 + dt.timedelta(days=1)
            if e1 not in out and is_quarter((start, e1)) and (e1 - s).days < YEAR_DAYS[1]:
                out[e1] = (start, v1 - v0, True)
    return out


def years_of(facts):
    out = {}
    for k, v in facts.items():
        if is_year(k):
            out[k[1]] = (k[0], v, False)
    return out


def ttm_of(facts):
    """{end: (start, value, derived?)} for twelve months ending at `end`: a filed fiscal year, or
    last fiscal year + this year-to-date - last year's year-to-date (all filed), or four
    consecutive filed quarters."""
    out = years_of(facts)
    years = {k: v for k, v in facts.items() if is_year(k)}
    for (s, e), ytd in facts.items():
        if e in out or span((s, e)) > 300:
            continue
        for (ys, ye), full in years.items():
            if ye + dt.timedelta(days=1) != s:
                continue
            same = [v for (ps, pe), v in facts.items()
                    if ps == ys and abs(span((ps, pe)) - span((s, e))) <= 8]
            if len(same) == 1:
                out[e] = (pe_start(e), full + ytd - same[0], True)
    qs = quarters_of(facts)
    for e in qs:
        if e in out:
            continue
        total, at = 0, e
        for _ in range(4):
            if at not in qs:
                break
            total += qs[at][1]
            first, at = qs[at][0], qs[at][0] - dt.timedelta(days=1)
        else:
            out[e] = (first, total, True)
    return out


def pe_start(e):
    return e - dt.timedelta(days=364)


def year_before(series, end):
    """Value of the same series one year earlier (52/53 week years included), else None."""
    near = [e for e in series if YEAR_DAYS[0] <= (end - e).days <= YEAR_DAYS[1]]
    return series[min(near, key=lambda e: abs((end - e).days - 365))][1] if near else None


def pick(series, groups, end):
    """First group with a value at `end`; inside a group the largest value wins (a company
    may tag both its total revenue and the part from customer contracts)."""
    for group in groups:
        have = [(series[c][end][1], c) for c in group if c in series and end in series[c]]
        if have:
            best = max(have, key=lambda x: x[0])[1]
            return best, series[best][end]
    return None, None


def instant_value(instants, rule, end):
    """rule: list of alternatives; each alternative is a list of (concepts, needed) parts that
    are added up. A needed part with no filed value rejects that alternative."""
    for parts in rule:
        total, seen = 0, 0
        for concepts, needed in parts:
            v = next((instants[c][end] for c in concepts if c in instants and end in instants[c]), None)
            if v is None and needed:
                seen = -1
                break
            if v is not None:
                total, seen = total + v, seen + 1
        if seen > 0:
            return total, seen > 1
    return None, False


def period_rows(flows, instants, flow_map, share_map, instant_map, n_quarters=9, n_years=4, year_ends=None):
    """Newest-first rows of one company: quarters (Q) then fiscal years (FY)."""
    concepts = {c for groups in flow_map.values() for g in groups for c in g}
    q_all = {c: quarters_of(flows[c]) for c in concepts if c in flows}
    y_all = {c: years_of(flows[c]) for c in concepts if c in flows}
    t_all = {c: ttm_of(flows[c]) for c in concepts if c in flows}
    rows = []
    for kind, series, limit in (("Q", q_all, n_quarters), ("FY", y_all, n_years)):
        anchors = [c for f in ("revenue", "net_income", "operating_cash_flow") for g in flow_map[f] for c in g]
        ends = {e for c in anchors for e in series.get(c, {})}
        if kind == "FY" and year_ends is not None:
            ends &= year_ends      # some utilities also file rolling twelve-month figures
        for end in sorted(ends, reverse=True)[:limit]:
            r = {"period_type": kind, "period_end": end.isoformat()}
            derived, starts = [], []
            for f in FLOW_FIELDS:
                c, got = pick(series, flow_map.get(f, []), end)
                if got is None:
                    continue
                r[f] = got[1]
                starts.append(got[0])
                if got[2]:
                    derived.append(f)
                if f == "revenue":
                    r["revenue_concept"] = c
            if "revenue" not in r and flow_map.get("revenue_parts"):
                parts = [pick(series, [g], end)[1] for g in flow_map["revenue_parts"]]
                if all(parts):
                    r["revenue"] = sum(p[1] for p in parts)
                    r["revenue_concept"] = "+".join(g[0] for g in flow_map["revenue_parts"])
                    derived.append("revenue")
                    starts.append(parts[0][0])
            r["period_start"] = max(set(starts), key=starts.count).isoformat() if starts else ""
            test = is_quarter if kind == "Q" else is_year
            for f in SHARE_FIELDS:
                for c in share_map[f]:
                    v = next((v for k, v in flows.get(c, {}).items() if k[1] == end and test(k)), None)
                    if v is not None:
                        r[f] = v
                        break
            for f in INSTANT_FIELDS:
                v, summed = instant_value(instants, instant_map.get(f, []), end)
                if v is not None:
                    r[f] = v
                    if summed:
                        derived.append(f)
            r["derived"] = "/".join(derived)
            if end == max(ends):     # only the newest row feeds the summary
                r["_ttm"], r["_prior"] = {}, {}
                for f in TTM_FIELDS:
                    c, got = pick(t_all, flow_map.get(f, []), end)
                    if got:
                        r["_ttm"][f] = got[1]
                for f in ("revenue", "net_income"):
                    c, _ = pick(series, flow_map.get(f, []), end)
                    v = year_before(series[c], end) if c else None
                    if v is not None:
                        r["_prior"][f] = v
                if flow_map.get("revenue_parts") and "+" in r.get("revenue_concept", ""):
                    for key, src, fn in (("_ttm", t_all, lambda x: x[end][1] if end in x else None),
                                         ("_prior", series, lambda x: year_before(x, end))):
                        vals = [fn(src.get(g[0], {})) for g in flow_map["revenue_parts"]]
                        if None not in vals:
                            r[key]["revenue"] = sum(vals)
            rows.append(r)
    return rows


def _d(s):
    return dt.date.fromisoformat(s)


def latest_row(rows, filed_period_end=None, financial=False):
    """One summary row. Uses quarters when they are the newest thing filed, else the fiscal year."""
    qs = [r for r in rows if r["period_type"] == "Q"]
    ys = [r for r in rows if r["period_type"] == "FY"]
    if not qs and not ys:
        return None
    use_q = bool(qs) and (not ys or qs[0]["period_end"] >= ys[0]["period_end"])
    series = qs if use_q else ys
    cur = series[0]
    out = {"basis": "Q" if use_q else "FY", "period_end": cur["period_end"]}
    for f in ("revenue", "net_income", "diluted_shares", *INSTANT_FIELDS):
        if f in cur:
            out[f] = cur[f]
    for f, v in cur["_prior"].items():
        out[f"{f}_prior_year"] = v
    if "revenue" in out and out.get("revenue_prior_year", 0) > 0:
        out["revenue_yoy_pct"] = round((out["revenue"] / out["revenue_prior_year"] - 1) * 100, 2)
    for f, v in cur["_ttm"].items():
        out[f"{f}_ttm"] = v
    if "operating_cash_flow_ttm" in out and "capex_ttm" in out:
        out["free_cash_flow_ttm"] = out["operating_cash_flow_ttm"] - out["capex_ttm"]
    need = REQUIRED + ([] if financial else REQUIRED_NONFINANCIAL)
    out["missing"] = "/".join(f for f in need if f not in out)
    if filed_period_end:
        out["filed_period_end"] = filed_period_end
        behind = (_d(filed_period_end) - _d(cur["period_end"])).days
        out["status"] = "BEHIND" if behind > 10 else "OK"
    else:
        out["status"] = "UNKNOWN"
    return out


def num(v):
    if isinstance(v, float):
        return repr(round(v, 4)).rstrip("0").rstrip(".") if v % 1 else str(int(v))
    return v


def write_csv(path, columns, rows):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(columns)
        for r in rows:
            w.writerow([num(r.get(c, "")) for c in columns])
    os.replace(tmp, path)


def read_csv(path):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


STATUS_COLUMNS = ["market", "result", "checked_utc", "last_ok_utc", "companies_listed", "companies_with_data",
                  "up_to_date", "behind", "no_data", "newest_period", "note"]


def update_status(path, row):
    """One line per market. A failed run keeps last_ok_utc and says why."""
    old = {r["market"]: r for r in read_csv(path)}
    prev = old.get(row["market"], {})
    if row["result"] != "OK":
        row = {**prev, **{k: v for k, v in row.items() if v != ""}, "last_ok_utc": prev.get("last_ok_utc", "")}
    old[row["market"]] = row
    write_csv(path, STATUS_COLUMNS, [old[k] for k in sorted(old)])
