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
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fin_split  # noqa: E402

QUARTER_DAYS = (75, 125)   # 12, 13, 14 and 16 week quarters
YEAR_DAYS = (350, 380)     # 52/53 week fiscal years included

FLOW_FIELDS = ["revenue", "cost_of_revenue", "gross_profit", "operating_income", "interest_expense",
               "net_income", "operating_cash_flow", "capex", "share_based_comp", "pretax_income"]
SHARE_FIELDS = ["eps_diluted", "diluted_shares"]   # filed values only, never subtracted
INSTANT_FIELDS = ["cash", "receivables", "inventory", "payables", "current_assets", "current_liabilities",
                  "total_assets", "total_liabilities", "equity", "debt_current", "debt_noncurrent",
                  "long_term_debt_total"]
PERIOD_COLUMNS = ["ticker", "company_id", "name", "period_type", "period_start", "period_end", "currency",
                  *FLOW_FIELDS, *SHARE_FIELDS, *INSTANT_FIELDS, "revenue_concept", "derived",
                  "shares_vs_newest", "split_factor", "eps_diluted_adj", "diluted_shares_adj"]
TTM_FIELDS = ["revenue", "operating_income", "net_income", "operating_cash_flow", "capex", "share_based_comp",
              "interest_expense", "pretax_income"]
LATEST_COLUMNS = ["ticker", "company_id", "name", "market", "currency", "basis", "period_end", "filed_period_end",
                  "status", "revenue", "revenue_prior_year", "revenue_yoy_pct", "net_income",
                  "net_income_prior_year", *[f"{f}_ttm" for f in TTM_FIELDS], "free_cash_flow_ttm",
                  *INSTANT_FIELDS, "diluted_shares", "missing", "derived",
                  "debt_status", "debt_at_least", "debt_note"]
# The figures a reader most often relies on; a blank one is named in the `missing` column.
REQUIRED = ["revenue", "revenue_ttm", "net_income", "net_income_ttm", "operating_cash_flow_ttm", "total_assets",
            "equity"]
REQUIRED_NONFINANCIAL = ["capex_ttm", "inventory", "debt_current", "debt_noncurrent"]
# The company itself has published nothing newer for this long: its last numbers are not current.
LATE_DAYS = {"Q": 200, "H": 320, "FY": 550}


def span(k):
    return (k[1] - k[0]).days + 1


def is_quarter(k):
    return QUARTER_DAYS[0] <= span(k) <= QUARTER_DAYS[1]


def is_year(k):
    return YEAR_DAYS[0] <= span(k) <= YEAR_DAYS[1]


def comparable(a, b, facts, revised):
    """Two filed figures may be subtracted only when they are on the same basis: not when just
    one of them was restated later (a business sold, a merger recast), and not when one was
    filed in the wrong scale (a bank filing 195,382 for 195,382,000)."""
    if (a in revised) != (b in revised):
        return False
    x, y = abs(facts[a]), abs(facts[b])
    return not (x and y and 500 < max(x, y) / min(x, y) < 2000)


def drop_mislabelled(facts):
    """Filers sometimes attach a value to the wrong period or scale. Left out: a quarter equal to the
    full year that ends the same day, a year 500 times off from its own four quarters, and quarters
    filed in thousands."""
    out = dict(facts)
    for (s, e), v in facts.items():
        if is_year((s, e)):
            inside = [k for k in facts if is_quarter(k) and k[0] >= s and k[1] <= e]
            for k in inside:
                if k[1] == e and v and facts[k] == v and any(facts[o] for o in inside if o != k):
                    out.pop(k, None)
            total = sum(abs(facts[k]) for k in inside)
            if v and total and (total > 500 * abs(v) or (len(inside) >= 3 and abs(v) > 500 * total)):
                out.pop((s, e), None)
            # Plexus files some quarters in thousands: times 1,000 they add up to the full year exactly.
            small = [k for k in inside if facts[k] and abs(v) > 1000 * abs(facts[k])]
            if len(inside) == 4 and small:
                whole = sum(facts[k] * (1000 if k in small else 1) for k in inside)
                if abs(whole / v - 1) < 0.001:
                    for k in small:
                        out.pop(k, None)
    return out


def share_count_plausible(shares, eps, income):
    """Earnings per share times shares must be within a factor of 100 of the profit (wrong-scale filings)."""
    if not (shares and eps and income):
        return True
    return 0.01 < abs(eps * shares / income) < 100


def quarters_of(facts, revised=frozenset()):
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
            if (e1 not in out and is_quarter((start, e1)) and (e1 - s).days < YEAR_DAYS[1]
                    and comparable((s, e0), (s, e1), facts, revised)):
                out[e1] = (start, v1 - v0, True)
    return out


def is_half(k):
    return 175 <= span(k) <= 190


def halves_of(facts):
    """First-half figures of companies that publish no second quarter (Taiwan emerging market)."""
    return {k[1]: (k[0], v, False) for k, v in facts.items() if is_half(k)}


def years_of(facts):
    out = {}
    for k, v in facts.items():
        if is_year(k):
            out[k[1]] = (k[0], v, False)
    return out


def ttm_of(facts, revised=frozenset()):
    """{end: (start, value, derived?)} for twelve months ending at `end`: a filed fiscal year, or
    last fiscal year + this year-to-date - last year's year-to-date (all filed), or four
    consecutive filed quarters. When both sums exist and disagree by over 1%, the value is blank."""
    out = years_of(facts)
    years = {k: v for k, v in facts.items() if is_year(k)}
    for (s, e), ytd in facts.items():
        if e in out or span((s, e)) > 300:
            continue
        for (ys, ye), full in years.items():
            if ye + dt.timedelta(days=1) != s:
                continue
            same = [k for k in facts if k[0] == ys and abs(span(k) - span((s, e))) <= 8]
            if len(same) == 1 and comparable(same[0], (ys, ye), facts, revised):
                out[e] = (pe_start(e), full + ytd - facts[same[0]], True)
    qs = quarters_of(facts, revised)
    for e in qs:
        total, at = 0, e
        for _ in range(4):
            if at not in qs:
                break
            total += qs[at][1]
            first, at = qs[at][0], qs[at][0] - dt.timedelta(days=1)
        else:
            if e not in out:
                out[e] = (first, total, True)
            elif abs(out[e][1] - total) > 0.01 * max(abs(total), abs(out[e][1])):
                del out[e]
    return out


def pe_start(e):
    return e - dt.timedelta(days=364)


def year_before(series, end):
    """Value of the same series one year earlier (52/53 week years included), else None."""
    near = [e for e in series if YEAR_DAYS[0] <= (end - e).days <= YEAR_DAYS[1]]
    return series[min(near, key=lambda e: abs((end - e).days - 365))][1] if near else None


def partial(series, group, c, end):
    """True when another concept of the group was clearly larger than `c` in a period both were
    filed for within the last 400 days: `c` is then only a part (fees, customer contracts)."""
    for other in group:
        if other != c and other in series:
            for e, got in series[other].items():
                if e in series[c] and abs((end - e).days) <= 400 and got[1] > 1.05 * abs(series[c][e][1]):
                    return True
    return False


def same_line(c, group, flows, end, revised):
    """(facts of `c`, its restated periods), completed with those of other tags the company used for the
    very same line: in at least two periods filed under both tags (one of them recent) the figures are
    identical, and they never differ. Companies often tag the 10-K and the 10-Q differently."""
    own, marks = flows.get(c, {}), set(revised.get(c, ()))
    out = dict(own)
    for other in group:
        theirs = flows.get(other, {})
        both = [k for k in theirs if k in own]
        if (other != c and len(both) >= 2 and max(k[1] for k in both) >= end - dt.timedelta(days=400)
                and all(theirs[k] == own[k] for k in both)):
            for k, v in theirs.items():
                if k not in out:
                    out[k] = v
                    if k in revised.get(other, ()):
                        marks.add(k)
                elif out[k] != v:
                    return own, revised.get(c, set())       # two tags disagree on a period: trust neither
    return out, marks


def mixed_sign(facts, end):
    """An expense filed as a negative number somewhere in the last two years: the company flips the sign
    between reports (or nets income against it), so its periods cannot be added up."""
    return any(v < 0 and 0 <= (end - k[1]).days <= 750 for k, v in facts.items())


def only_line(alone, rivals, flows):
    """A tag that usually covers only part of a line (`alone`) stands for the whole line when it is the
    single tag of its kind (`rivals`) the company filed in its last 400 days. Else None."""
    ends = [k[1] for c in rivals for k in flows.get(c, {})]
    recent = {c for c in rivals if any((max(ends) - k[1]).days <= 400 for k in flows.get(c, {}))}
    return next((c for c in alone if recent == {c}), None)


def share_steps(rows):
    """Marks rows whose share count is on another basis than the newest row (a stock split, or a very
    large issue or cancellation): `shares_vs_newest` = how many of today's shares one old share is.
    Per-share figures of those rows must not be compared with the newest ones. Nothing is restated."""
    have = sorted((r for r in rows if r.get("diluted_shares")), key=lambda r: r["period_end"], reverse=True)
    step = 1.0
    for new, old in zip(have, have[1:]):
        jump = new["diluted_shares"] / old["diluted_shares"]
        if not 1 / 1.45 < jump < 1.45:
            step *= jump
        if not 1 / 1.45 < step < 1.45:
            old["shares_vs_newest"] = round(step, 2)


def usable_groups(groups, flows, end):
    """The first group the company filed anything for at `end`, and nothing after it. When profit for
    owners was filed but could not be worked out for this period, the answer is a blank, not the
    next concept on the list, which means something else (profit including minority interests)."""
    out = []
    for g in groups:
        out.append(g)
        if any(k[1] == end for c in g for k in flows.get(c, {})):
            break
    return out


def pick(series, groups, end, prefer=None):
    """(concept, (start, value, derived?)) from the first group with a value at `end`. Inside a
    group the largest value wins, and a concept known to be only a part is not used. `prefer`
    keeps one concept across a company's periods where it was filed."""
    for group in groups:
        have = [c for c in group if c in series and end in series[c]]
        if prefer in have:
            return prefer, series[prefer][end]
        if len(group) > 1:
            have = [c for c in have if len(have) > 1 or not partial(series, group, c, end)]
        if have:
            best = max(have, key=lambda c: series[c][end][1])
            return best, series[best][end]
        if len(group) > 1 and any(c in series and end in series[c] for c in group):
            return None, None       # only a part is known: blank, not a smaller number
    return None, None


def instant_value(instants, rule, end):
    """rule: list of alternatives; each alternative is a list of (concepts, needed) parts that
    are added up. A needed part with no filed value rejects that alternative."""
    for parts in rule:
        total, seen, used = 0, 0, []
        for concepts, needed in parts:
            # A name that starts with "-" is subtracted (total liabilities = assets - all equity).
            v = next((-instants[c[1:]][end] if c[0] == "-" else instants[c][end] for c in concepts
                      if end in instants.get(c.lstrip("-"), {})), None)
            if v is None and needed:
                seen = -1
                break
            if v is not None and not (v and v in used):    # one balance tagged twice counts once
                total, seen = total + v, seen + 1
                used.append(v)
        if seen > 0:
            return total, seen > 1
    return None, False


def period_rows(flows, instants, flow_map, share_map, instant_map, n_quarters=9, n_years=4, year_ends=None,
                revised=None, halves=False, share_source=None):
    """Newest-first rows of one company: quarters (Q), half years (H, only when `halves`), fiscal years (FY)."""
    concepts = {c for groups in flow_map.values() for g in groups for c in g}
    filed = flows
    flows = {c: drop_mislabelled(v) if c in concepts else v for c, v in flows.items()}
    revised = revised or {}
    q_all = {c: quarters_of(flows[c], revised.get(c, frozenset())) for c in concepts if c in flows}
    y_all = {c: years_of(flows[c]) for c in concepts if c in flows}
    t_all = {c: ttm_of(flows[c], revised.get(c, frozenset())) for c in concepts if c in flows}
    h_all = {c: halves_of(flows[c]) for c in concepts if c in flows} if halves else {}
    rows, picked = [], {}
    prefer = None       # revenue concept of the newest period
    for kind, series, limit in (("Q", q_all, n_quarters), ("H", h_all, 2), ("FY", y_all, n_years)):
        anchors = [c for f in ("revenue", "net_income", "operating_cash_flow") for g in flow_map[f] for c in g]
        ends = {e for c in anchors for e in series.get(c, {})}
        if kind == "FY" and year_ends is not None:
            ends &= year_ends      # some utilities also file rolling twelve-month figures
        for end in sorted(ends, reverse=True)[:limit]:
            r = {"period_type": kind, "period_end": end.isoformat()}
            derived, starts = [], []
            for f in FLOW_FIELDS:
                groups = flow_map.get(f, [])
                if f != "revenue":
                    groups = usable_groups(groups, filed, end)
                c, got = pick(series, groups, end, prefer if f == "revenue" else None)
                if got is None or (f == "revenue" and got[1] == 0 and flow_map.get("revenue_parts")):
                    continue        # a lender filing zero for the total means the total is elsewhere
                if f == "revenue" and flow_map.get("revenue_parts"):
                    both = [pick(series, [g], end)[1] for g in flow_map["revenue_parts"]]
                    if all(both) and sum(x[1] for x in both) > 1.05 * got[1]:
                        continue    # Zions tags only its customer fees as Revenues: the two parts are the whole
                r[f] = got[1]
                starts.append(got[0])
                if got[2]:
                    derived.append(f)
                if f == "revenue":
                    r["revenue_concept"] = c
                    prefer = prefer or c
            if "revenue" not in r and flow_map.get("revenue_parts"):
                parts = [pick(series, [g], end)[1] for g in flow_map["revenue_parts"]]
                if all(parts):
                    r["revenue"] = sum(p[1] for p in parts)
                    r["revenue_concept"] = "+".join(g[0] for g in flow_map["revenue_parts"])
                    derived.append("revenue")
                    starts.append(parts[0][0])
            r["period_start"] = max(set(starts), key=starts.count).isoformat() if starts else ""
            test = {"Q": is_quarter, "H": is_half, "FY": is_year}[kind]
            for f in SHARE_FIELDS:
                for c in share_map[f]:
                    k = next((k for k in flows.get(c, {}) if k[1] == end and test(k)), None)
                    if k is not None:
                        r[f] = flows[c][k]
                        picked[len(rows), f] = share_source and share_source["filing"].get((c, k))
                        break
            if not share_count_plausible(r.get("diluted_shares"), r.get("eps_diluted"), r.get("net_income")):
                del r["diluted_shares"]
            for f in INSTANT_FIELDS:
                v, summed = instant_value(instants, instant_map.get(f, []), end)
                if v is not None:
                    r[f] = v
                    if summed:
                        derived.append(f)
            if "total_liabilities" in derived and r["total_liabilities"] < r.get("current_liabilities", 0):
                del r["total_liabilities"]      # the subtraction cannot be right
                derived.remove("total_liabilities")
            r["derived"] = "/".join(derived)
            if end == max(ends):     # only the newest row feeds the summary
                r["_ttm"], r["_prior"] = {}, {}
                for f in TTM_FIELDS:
                    groups = flow_map.get(f, [])
                    if f == "revenue":      # same concept as the period above, or blank
                        groups = [[r.get("revenue_concept")]]
                    else:
                        groups = usable_groups(groups, filed, end)
                    c, got = pick(t_all, groups, end)
                    if not got:     # the 10-K may carry another tag for the same line than the 10-Q
                        c = r.get("revenue_concept") if f == "revenue" else pick(series, groups, end)[0]
                        if c in flows:
                            group = [x for g in flow_map[f] for x in g]
                            got = ttm_of(*same_line(c, group, flows, end, revised)).get(end)
                    if f == "interest_expense" and got and mixed_sign(flows[c], end):
                        got = None
                    if got:
                        r["_ttm"][f] = got[1]
                for f in ("revenue", "net_income"):
                    c = r.get("revenue_concept") if f == "revenue" else \
                        pick(series, usable_groups(flow_map.get(f, []), filed, end), end)[0]
                    c = c if c in series else None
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
    share_steps(rows)
    if share_source:
        fin_split.add_adjusted(rows, picked, share_source["factors"])
    return rows


def _d(s):
    return dt.date.fromisoformat(s)


def basis_conflict(qs, ys):
    """The newest fiscal year and its own four quarters add up to different revenue: the company
    changed basis (sold a business, retagged). Its history must not be compared blindly."""
    for y in ys[:1]:
        four = [q for q in qs if q["period_end"] <= y["period_end"] and q["period_start"] >= y["period_start"]]
        if len(four) == 4 and all("revenue" in q for q in four) and y.get("revenue"):
            return abs(sum(q["revenue"] for q in four) / y["revenue"] - 1) > 0.02
    return False


def debt_view(row, exempt=(), other=None):
    """(debt_status, debt_at_least, debt_note). A blank debt cell means no filed figure was found, never
    zero, so the word UNKNOWN stands where a reader would otherwise take a blank for nothing.
    `other`: (tag, value) of another debt tag on the same balance sheet; it may be only a part."""
    cur, non, total = (row.get(f) for f in ("debt_current", "debt_noncurrent", "long_term_debt_total"))
    known = [v for v in ((cur or 0) + (non or 0) if (cur, non) != (None, None) else None, total) if v is not None]
    if "debt_noncurrent" in exempt:         # deposits and policies are not in these fields
        return "FINANCIAL", max(known) if known else "UNKNOWN", "bank or insurer: not comparable with other companies"
    if cur is not None and non is not None and not (other and other[1] > 1.5 * max(known)):
        return "FILED", max(known), ""
    if known and other and other[1] > max(known):
        known, note = [other[1]], f"from {other[0]}"
    elif known and max(known) > 0:
        note = "no figure for debt due within a year" if cur is None else "no figure for long-term debt"
    elif other:
        known, note = [other[1]], f"from {other[0]}"
    elif known:
        return "UNKNOWN", "UNKNOWN", "one debt line is zero, the other was not found"
    elif (row.get("interest_expense_ttm") or 0) > 0:
        return "UNKNOWN", "UNKNOWN", "pays interest, so it has debt that is not in these fields"
    else:
        return "UNKNOWN", "UNKNOWN", "no debt figure found; this does not prove there is none"
    return "PARTIAL", max(known), note


def latest_row(rows, filed_period_end=None, exempt=(), today=None, other_debt=None):
    """One summary row. Uses quarters when they are the newest thing filed, else the fiscal year.
    `exempt`: fields this kind of company does not report, so a blank is not a gap."""
    qs = [r for r in rows if r["period_type"] == "Q"]
    ys = [r for r in rows if r["period_type"] == "FY"]
    hs = [r for r in rows if r["period_type"] == "H"]
    if not qs and not ys and not hs:
        return None
    # The newest period; when two end the same day the shorter one says more.
    cur = max((s[0] for s in (qs, hs, ys) if s), key=lambda r: (r["period_end"], -"Q H FY".split().index(r["period_type"])))
    use_q = cur["period_type"] == "Q"
    out = {"basis": cur["period_type"], "period_end": cur["period_end"]}
    for f in ("revenue", "net_income", "diluted_shares", *INSTANT_FIELDS):
        if f in cur:
            out[f] = cur[f]
    out["derived"] = "/".join(f for f in cur.get("derived", "").split("/") if f in INSTANT_FIELDS)
    if use_q and "diluted_shares" not in out and ys and ys[0]["period_end"] == cur["period_end"]:
        if "diluted_shares" in ys[0]:       # year-end quarter: only the full-year average is filed
            out["diluted_shares"] = ys[0]["diluted_shares"]
    for f, v in cur["_prior"].items():
        out[f"{f}_prior_year"] = v
    if "revenue" in out and out.get("revenue_prior_year", 0) > 0:
        out["revenue_yoy_pct"] = round((out["revenue"] / out["revenue_prior_year"] - 1) * 100, 2)
    conflict = basis_conflict(qs, ys)
    for f, v in cur["_ttm"].items():
        if conflict and use_q and f in ("revenue", "operating_income"):
            continue        # the twelve months would add quarters with and without a sold business
        out[f"{f}_ttm"] = v
    if "operating_cash_flow_ttm" in out and "capex_ttm" in out:
        out["free_cash_flow_ttm"] = out["operating_cash_flow_ttm"] - out["capex_ttm"]
    need = [f for f in REQUIRED + REQUIRED_NONFINANCIAL if f not in exempt]
    if "long_term_debt_total" in out:       # filed as one figure, current part included
        need = [f for f in need if f != "debt_noncurrent"]
    gaps = [f for f in need if f not in out]
    if conflict:
        gaps.append("revenue_basis_conflict")
    out["missing"] = "/".join(gaps)
    if filed_period_end:
        out["filed_period_end"] = filed_period_end
        behind = (_d(filed_period_end) - _d(cur["period_end"])).days
        out["status"] = "BEHIND" if behind > 10 else "OK"
        if out["status"] == "OK" and today and (today - _d(cur["period_end"])).days > LATE_DAYS[out["basis"]]:
            out["status"] = "LATE"
    else:
        out["status"] = "UNKNOWN"
    other = (other_debt or {}).get(cur["period_end"])
    out["debt_status"], out["debt_at_least"], out["debt_note"] = debt_view(out, exempt, other)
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


def start_status(path, market, stamp):
    """Written before any work. A run that is killed or crashes leaves this line, never an old OK."""
    update_status(path, {"market": market, "result": "FAIL", "checked_utc": stamp,
                         "note": "old files kept: the run started and did not finish"})


def update_status(path, row):
    """One line per market. A failed run keeps last_ok_utc and says why."""
    old = {r["market"]: r for r in read_csv(path)}
    prev = old.get(row["market"], {})
    if row["result"] != "OK":
        row = {**prev, **{k: v for k, v in row.items() if v != ""}, "last_ok_utc": prev.get("last_ok_utc", "")}
    old[row["market"]] = row
    write_csv(path, STATUS_COLUMNS, [old[k] for k in sorted(old)])
