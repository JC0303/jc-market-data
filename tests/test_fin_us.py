import datetime as dt
import math
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import fin_common as fc  # noqa: E402
import fin_us as us  # noqa: E402

TODAY = dt.date(2026, 12, 22)


def f(c, start, end, val, accn="A1", form="10-Q", filed="2026-05-01", unit="USD"):
    return (c, unit, start, end, val, accn, form, filed)


BASE = [f("Revenues", "2026-01-01", "2026-03-31", 100), f("NetIncomeLoss", "2026-01-01", "2026-03-31", 9),
        f("Assets", None, "2026-03-31", 900), f("StockholdersEquity", None, "2026-03-31", 300)]
Q3 = ("A3", "10-Q", "2026-09-30", "2026-11-05", "x.htm")
Q1 = ("A1", "10-Q", "2026-03-31", "2026-05-01", "x.htm")


def run(facts, filed, reader):
    return us.build({7: [("ABC", "Abc Inc", "NYSE")]}, {7: (list(facts), "4911", filed)}, TODAY, fetch_direct=reader)


def test_report_missing_from_the_bulk_file_is_read_directly():
    got = [f("Revenues", "2026-07-01", "2026-09-30", 150, "A3", filed="2026-11-05")]
    _, latest, note = run(BASE, [Q3, Q1], lambda cik, g: got)
    assert (latest[0]["period_end"], latest[0]["revenue"], latest[0]["status"]) == ("2026-09-30", 150, "OK")
    assert "; 1 filings read directly; 0 could not" in note


def test_unreadable_report_leaves_the_company_marked_behind():
    def broken(cik, g):
        raise us.SourceError("HTTP 404")
    _, latest, note = run(BASE, [Q3, Q1], broken)
    assert (latest[0]["period_end"], latest[0]["status"], latest[0]["filed_period_end"]) == ("2026-03-31", "BEHIND", "2026-09-30")
    assert "1 could not be" in note


def test_company_without_statements_is_listed_not_dropped():
    periods, latest, _ = us.build({8: [("NEW", "New Holdings", "NYSE")]}, {8: ([], "", [])}, TODAY)
    assert periods == [] and latest[0]["status"] == "NO_DATA" and latest[0]["ticker"] == "NEW"


def test_share_classes_each_get_a_row_but_history_is_stored_once():
    by = {9: [("BRK-A", "B", "NYSE"), ("BRK-B", "B", "NYSE")]}
    periods, latest, _ = us.build(by, {9: (list(BASE), "4911", [Q1])}, TODAY)
    assert [r["ticker"] for r in latest] == ["BRK-A", "BRK-B"] and len(periods) == 1


def test_restated_figure_wins():
    facts = BASE + [f("Revenues", "2026-01-01", "2026-03-31", 95, "A2", "10-Q/A", "2026-08-01")]
    assert us.rows_from(facts)[1][0]["revenue"] == 95


def test_local_currency_beats_the_dollar_translation():
    facts = []
    for unit, k in (("USD", 1), ("CNY", 7)):
        facts += [f("Revenues", "2025-01-01", "2025-12-31", 10 * k, form="20-F", unit=unit),
                  f("NetIncomeLoss", "2025-01-01", "2025-12-31", k, form="20-F", unit=unit)]
    cur, rows = us.rows_from(facts)
    assert cur == "CNY" and rows[0]["revenue"] == 70


INSTANCE = """<?xml version="1.0"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:us-gaap="http://fasb.org/us-gaap/2026" xmlns:iso="i" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<context id="a"><entity><identifier scheme="s">0000000007</identifier></entity><period><startDate>2026-07-01</startDate><endDate>2026-09-30</endDate></period></context>
<context id="seg"><entity><identifier scheme="s">0000000007</identifier><segment><x/></segment></entity><period><startDate>2026-07-01</startDate><endDate>2026-09-30</endDate></period></context>
<context id="other"><entity><identifier scheme="s">0000000099</identifier></entity><period><startDate>2026-07-01</startDate><endDate>2026-09-30</endDate></period></context>
<unit id="u"><measure>iso4217:USD</measure></unit>
<us-gaap:Revenues contextRef="a" unitRef="u">150</us-gaap:Revenues>
<us-gaap:Revenues contextRef="seg" unitRef="u">40</us-gaap:Revenues>
<us-gaap:Revenues contextRef="other" unitRef="u">60</us-gaap:Revenues>
<us-gaap:CostOfRevenue contextRef="a" unitRef="u" xsi:nil="true"/>
</xbrl>"""


def test_instance_keeps_only_whole_company_numbers():
    got = us.instance_facts(INSTANCE.encode(), 7, "A3", "10-Q", "2026-11-05")
    assert got == [("Revenues", "USD", "2026-07-01", "2026-09-30", 150, "A3", "10-Q", "2026-11-05")]


@pytest.mark.parametrize("reply", ["error page", "network"])
def test_bad_download_keeps_the_old_files_and_fails(tmp_path, monkeypatch, reply):
    out = tmp_path / "data/fin"
    out.mkdir(parents=True)
    (out / "us_latest.csv").write_text("old")
    monkeypatch.setattr(us, "OUT", out)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))

    def fetch(url, dest=None, tries=4):
        if dest is None:
            return b'{"fields":["cik","name","ticker","exchange"],"data":[[1,"A","A","NYSE"]]}'
        if reply == "network":
            raise us.SourceError("HTTP 403")
        pathlib.Path(dest).write_text("<html>Request Rate Threshold Exceeded</html>")
    monkeypatch.setattr(us, "fetch", fetch)
    assert us.main() == 1
    assert (out / "us_latest.csv").read_text() == "old"
    assert fc.read_csv(out / "status.csv")[0]["result"] == "FAIL"


def test_bank_revenue_is_interest_plus_other_income_never_fees_alone():
    q = ("2026-01-01", "2026-03-31")
    facts = [f("RevenueFromContractWithCustomerExcludingAssessedTax", *q, 5), f("InterestIncomeExpenseNet", *q, 80),
             f("NoninterestIncome", *q, 20), f("NetIncomeLoss", *q, 30)]
    assert us.rows_from(facts, "6022")[1][0]["revenue"] == 100
    assert us.rows_from(facts[:2] + facts[3:], "6022")[1][0].get("revenue") is None


def test_period_ending_after_its_filing_date_is_ignored():
    facts = BASE + [f("Revenues", "2026-10-01", "2026-12-31", 1, "A3", filed="2026-11-05")]
    assert us.rows_from(facts)[1][0]["period_end"] == "2026-03-31"


def year_of_quarters(concept, values, year=2025):
    ends = ("03-31", "06-30", "09-30", "12-31")
    starts = ("01-01", "04-01", "07-01", "10-01")
    return [f(concept, f"{year}-{a}", f"{year}-{b}", v, f"Q{b}", filed=f"{year + 1}-02-01")
            for a, b, v in zip(starts, ends, values)]


def test_proxy_statement_pay_table_never_replaces_the_audited_profit():
    # Arista's 2025 profit read 3,511 dollars because the proxy was filed after the 10-K.
    item = {"start": "2025-01-01", "end": "2025-12-31"}
    body = {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [
        {**item, "val": 3511000000, "accn": "K", "form": "10-K", "filed": "2026-02-13"},
        {**item, "val": 3511, "accn": "P", "form": "DEF 14A", "filed": "2026-04-10"}]}}}}}
    assert us.rows_from(us.bulk_facts(body))[1][0]["net_income"] == 3511000000


def test_profit_for_owners_is_blank_not_swapped_for_total_profit():
    # Sunrun Q4: owners' profit was filed for the year but the quarter cannot be derived.
    facts = [f("NetIncomeLoss", "2025-01-01", "2025-12-31", 450, form="10-K"),
             *year_of_quarters("ProfitLoss", [-100, -100, -100, -175])]
    q4 = us.rows_from(facts)[1][0]
    assert q4["period_end"] == "2025-12-31" and "net_income" not in q4
    only_total = us.rows_from(year_of_quarters("ProfitLoss", [1, 2, 3, 4]))[1][0]
    assert only_total["net_income"] == 4


def test_another_periods_figure_tagged_on_an_old_quarter_is_not_a_restatement():
    # H&R Block's September report repeated its own quarter's loss on the previous March quarter.
    facts = [f("NetIncomeLoss", "2026-01-01", "2026-03-31", 848), f("NetIncomeLoss", "2026-07-01", "2026-09-30", -188, "A3", filed="2026-11-05"),
             f("NetIncomeLoss", "2026-01-01", "2026-03-31", -188, "A3", filed="2026-11-05")]
    got = {r["period_end"]: r["net_income"] for r in us.rows_from(facts)[1]}
    assert got == {"2026-09-30": -188, "2026-03-31": 848}


def test_quarter_carrying_the_full_year_figure_is_not_used():
    # Tractor Supply's year was also tagged as its fourth quarter.
    facts = year_of_quarters("NetIncomeLoss", [10, 20, 30, 100]) + [f("NetIncomeLoss", "2025-01-01", "2025-12-31", 100, form="10-K")]
    facts.append(f("NetIncomeLoss", "2025-01-01", "2025-09-30", 60))
    assert us.rows_from(facts)[1][0]["net_income"] == 40


def test_year_in_the_wrong_scale_is_blank():
    facts = year_of_quarters("NetIncomeLoss", [10_000_000] * 4) + [f("NetIncomeLoss", "2025-01-01", "2025-12-31", 40_000, form="10-K"),
                                                              f("Revenues", "2025-01-01", "2025-12-31", 90_000_000, form="10-K")]
    year = [r for r in us.rows_from(facts)[1] if r["period_type"] == "FY"][0]
    assert "net_income" not in year and year["revenue"] == 90_000_000


def test_lender_filing_zero_total_revenue_uses_its_two_parts():
    q = ("2026-01-01", "2026-03-31")
    facts = [f("Revenues", *q, 0), f("InterestIncomeExpenseNet", *q, 80), f("NoninterestIncome", *q, 20)]
    assert us.rows_from(facts, "6022")[1][0]["revenue"] == 100


def test_share_count_in_the_wrong_scale_is_blank():
    q = ("2026-01-01", "2026-03-31")
    def shares(n):
        return us.rows_from([f("NetIncomeLoss", *q, 12_000_000), f("EarningsPerShareDiluted", *q, 1.0, unit="USD/shares"),
                             f("WeightedAverageNumberOfDilutedSharesOutstanding", *q, n, unit="shares")])[1][0].get("diluted_shares")
    assert shares(12_300) is None and shares(12_300_000) == 12_300_000


def test_debt_of_a_property_company_is_named_when_blank():
    def missing(sic):
        return us.build({7: [("O", "O", "NYSE")]}, {7: (list(BASE), sic, [Q1])}, dt.date(2026, 6, 1))[1][0]["missing"].split("/")
    assert "debt_noncurrent" in missing("6798") and "debt_noncurrent" not in missing("6022")
    assert "revenue_ttm" in missing("6022") and "net_income_ttm" in missing("6022")


def test_company_that_stopped_publishing_is_late_not_ok():
    row = us.build({7: [("OLD", "Old", "NYSE")]}, {7: (list(BASE), "4911", [Q1])}, TODAY)[1][0]
    assert row["status"] == "LATE"


@pytest.fixture
def full_run(tmp_path, monkeypatch):
    out = tmp_path / "data/fin"
    fc.update_status(out / "status.csv", {"market": "US", "result": "OK", "checked_utc": "x", "last_ok_utc": "last week"})
    (out / "us_latest.csv").write_text("old")
    monkeypatch.setattr(us, "OUT", out)
    monkeypatch.setattr(us, "MIN_COMPANIES", 1)
    monkeypatch.setattr(us, "fetch", lambda *a, **k: b'{"fields":["cik","name","ticker","exchange"],"data":[[7,"A","A","NYSE"]]}')
    monkeypatch.setattr(us, "archive", lambda *a: None)

    class Pool:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def map(self, fn, jobs, chunksize=1): return [(7, list(BASE), "4911", self.filed)]
    monkeypatch.setattr(us.cf, "ProcessPoolExecutor", Pool)
    return out, Pool


def status(out):
    return fc.read_csv(out / "status.csv")[0]


def test_frozen_archive_or_company_behind_is_a_failed_run(full_run, monkeypatch):
    out, pool = full_run
    pool.filed = [Q1]                                  # newest filing months ago
    assert us.main() == 1 and "is old" in status(out)["note"]
    day = dt.datetime.now(dt.timezone.utc).date().isoformat()
    pool.filed = [("A3", "10-Q", "2026-09-30", day, "x.pdf"), Q1]
    assert us.main() == 1 and "newest report" in status(out)["note"]
    pool.filed = [("A1", "10-Q", "2026-03-31", day, "x.htm")]
    assert us.main() == 0 and status(out)["result"] == "OK"


@pytest.mark.parametrize("error", [TypeError("x"), AttributeError("x"), KeyboardInterrupt()])
def test_any_crash_or_kill_leaves_fail_not_last_weeks_ok(full_run, monkeypatch, error):
    out, _ = full_run

    def boom(*a):
        raise error
    monkeypatch.setattr(us, "universe", boom)
    try:
        assert us.main() == 1
    except KeyboardInterrupt:
        pass            # the runner killed it: nothing after this line ever runs
    row = status(out)
    assert row["result"] == "FAIL" and row["last_ok_utc"] == "last week" and (out / "us_latest.csv").read_text() == "old"


def test_dropped_and_dripping_connections_become_source_errors(monkeypatch):
    class Reply:
        length = 5
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read1(self, n): return b""
    monkeypatch.setattr(us.urllib.request, "urlopen", lambda *a, **k: Reply())
    monkeypatch.setattr(us.time, "sleep", lambda s: None)
    with pytest.raises(us.SourceError):
        us.fetch("https://x/y")
    Reply.read1 = lambda self, n: b"."
    clock = iter(range(0, 10**6, 50))
    monkeypatch.setattr(us.time, "monotonic", lambda: next(clock))
    with pytest.raises(us.SourceError):
        us.fetch("https://x/y")


def pq(y, q):
    return [(f"{y}-01-01", f"{y}-03-31"), (f"{y}-04-01", f"{y}-06-30"), (f"{y}-07-01", f"{y}-09-30"),
            (f"{y}-10-01", f"{y}-12-31")][q - 1]


def newest(facts, sic="2834"):
    _, rows = us.rows_from(facts, sic)
    return fc.latest_row(rows, exempt=us.exempt_fields(sic), today=TODAY)


def ytd_story(concept_10q, concept_10k, also=None, twin=None):
    """Nine months of 2026, all of 2025 (10-K) and nine months of 2025 for one line."""
    out = [f(concept_10k, "2025-01-01", "2025-12-31", 400, "K", "10-K", "2026-02-01"),
           f(concept_10q, "2026-01-01", "2026-09-30", 330, "Q3", filed="2026-11-01"),
           f(concept_10q, "2025-01-01", "2025-09-30", 300, "Q3", filed="2026-11-01")]
    for n, v in ((1, 95), (2, 100), (3, 135)):
        out.append(f(concept_10q, *pq(2026, n), v, "Q", filed="2026-11-01"))
        if also:
            out.append(f(also, *pq(2026, n), twin or v, "Q", filed="2026-11-01"))
    return out


def test_liabilities_are_assets_less_all_equity_when_no_total_is_filed():
    end = "2026-03-31"
    base = BASE + [f("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", None, end, 320),
                   f("RedeemableNoncontrollingInterestEquityCarryingAmount", None, end, 30)]
    _, rows = us.rows_from(base)
    assert rows[0]["total_liabilities"] == 900 - 320 - 30 and "total_liabilities" in rows[0]["derived"]
    filed = us.rows_from(base + [f("Liabilities", None, end, 555)])[1][0]
    assert filed["total_liabilities"] == 555 and "total_liabilities" not in filed["derived"]
    impossible = us.rows_from(base + [f("LiabilitiesCurrent", None, end, 700)])[1][0]
    assert "total_liabilities" not in impossible


def test_profit_before_tax_is_kept_for_companies_without_an_operating_income_line():
    tag = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
    row = newest(BASE + ytd_story("Revenues", "Revenues") + ytd_story(tag, tag))
    assert row["pretax_income_ttm"] == 430 and "operating_income_ttm" not in row


def test_twelve_months_survive_a_different_tag_in_the_annual_report():
    q, k = "RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"
    assert newest(ytd_story(q, k, also=k))["revenue_ttm"] == 430
    assert "revenue_ttm" not in newest(ytd_story(q, k))                 # nothing shows they are the same line
    assert "revenue_ttm" not in newest(ytd_story(q, k, also=k, twin=1))   # they are not


def test_narrow_capital_spending_tag_counts_only_when_it_is_the_only_one():
    other, soft = "PaymentsToAcquireOtherPropertyPlantAndEquipment", "PaymentsToDevelopSoftware"
    base = BASE + ytd_story("Revenues", "Revenues") + ytd_story(other, other)
    assert newest(base)["capex_ttm"] == 430
    assert "capex_ttm" not in newest(base + ytd_story(soft, soft))
    assert "capex_ttm" not in newest(base, sic="6798")


def test_rows_from_before_a_stock_split_are_marked():
    sh, eps = "WeightedAverageNumberOfDilutedSharesOutstanding", "EarningsPerShareDiluted"
    facts = []
    for (s, e), n, x, day in ((pq(2026, 3), 750, 4, "2026-11-01"), (pq(2026, 2), 770, 4, "2026-11-01"),
                              (pq(2024, 3), 34, 90, "2024-11-01"), (pq(2024, 2), 35, 88, "2024-11-01")):
        facts += [f("Revenues", s, e, 9000, filed=day), f("NetIncomeLoss", s, e, 3000, filed=day),
                  f(sh, s, e, n, filed=day, unit="shares"), f(eps, s, e, x, filed=day, unit="USD/shares")]
    marks = [r.get("shares_vs_newest") for r in us.rows_from(facts)[1]]
    assert marks == [None, None, 22.65, 22.65]


def test_liabilities_stay_blank_when_the_equity_tag_holds_only_the_minority_share():
    facts = BASE + [f("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", None, "2026-03-31", -20)]
    assert "total_liabilities" not in us.rows_from(facts)[1][0]


def test_temporary_equity_that_includes_the_minority_is_not_subtracted_twice():
    facts = BASE + [
        f("TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests", None, "2026-03-31", 100),
        f("RedeemableNoncontrollingInterestEquityCarryingAmount", None, "2026-03-31", 60)]
    assert us.rows_from(facts)[1][0]["total_liabilities"] == 900 - 300 - 100


def test_interest_filed_with_both_signs_is_not_added_up():
    base = BASE + ytd_story("Revenues", "Revenues")
    good = ytd_story("InterestExpense", "InterestExpense")
    assert newest(base + good)["interest_expense_ttm"] == 430
    flipped = [x if x[6] != "10-K" else x[:4] + (-x[4],) + x[5:] for x in good]
    assert "interest_expense_ttm" not in newest(base + flipped)


def test_another_tag_does_not_undo_the_restatement_guard():
    y, n = ("2025-01-01", "2025-12-31"), ("2025-01-01", "2025-09-30")
    facts = BASE + ytd_story("NetIncomeLoss", "NetIncomeLoss", also="ProfitLoss")
    facts += [f("NetIncomeLoss", *y, 200, "K2", "10-K/A", "2026-12-01"),
              f("ProfitLoss", *n, 700, "Q9", filed="2025-11-01"), f("ProfitLoss", *n, 300, "Q3", filed="2026-11-01")]
    assert "net_income_ttm" not in newest(facts)


def test_calculated_liabilities_are_named_in_the_latest_row():
    assert newest(BASE)["derived"] == "total_liabilities"


SH, EPS = "WeightedAverageNumberOfDilutedSharesOutstanding", "EarningsPerShareDiluted"


def per_share(period, shares, eps, day, accn=None):
    s, e = period
    accn = accn or day
    return [f("Revenues", s, e, 9e9, accn, filed=day), f("NetIncomeLoss", s, e, shares * eps, accn, filed=day),
            f(SH, s, e, shares, accn, filed=day, unit="shares"), f(EPS, s, e, eps, accn, filed=day, unit="USD/shares")]


def adjusted(facts):
    return {(r["period_type"], r["period_end"]): (r.get("split_factor"), r.get("eps_diluted_adj"), r.get("diluted_shares_adj"))
            for r in us.rows_from(facts)[1]}


def klac():
    """KLA split 10 for 1 in June 2026. Its March 2026 quarter was filed before, and is not refiled until 2027."""
    return (per_share(pq(2025, 3), 132_380_800, 8.47, "2025-10-30") + per_share(pq(2024, 3), 134_858_000, 7.01, "2025-10-30")
            + per_share(pq(2026, 1), 131_750_000, 9.12, "2026-04-30") + per_share(pq(2025, 1), 133_303_000, 8.16, "2026-04-30")
            + per_share(pq(2026, 3), 1_311_064_000, 1.18, "2026-10-30") + per_share(pq(2025, 3), 1_323_808_000, 0.85, "2026-10-30"))


def test_per_share_history_is_put_on_todays_share_basis():
    got = adjusted(klac())
    assert got["Q", "2026-09-30"] == (1.0, 1.18, 1_311_064_000)
    assert got["Q", "2025-09-30"] == (1.0, 0.85, 1_323_808_000)         # refiled: already on today's basis
    factor, eps, shares = got["Q", "2026-03-31"]                        # filed between the two dates
    assert (factor, round(eps, 4), shares) == (10, 0.912, 1_317_500_000)
    assert round(got["Q", "2024-09-30"][1], 4) == 0.701


def test_two_splits_multiply_and_a_reverse_split_works():
    facts = (per_share(pq(2023, 1), 10_000_000, 40.0, "2023-05-01") + per_share(pq(2024, 1), 40_000_000, 10.0, "2024-05-01")
             + per_share(pq(2023, 1), 40_000_000, 10.0, "2024-05-01") + per_share(pq(2024, 1), 400_000_000, 1.0, "2025-05-01")
             + per_share(pq(2025, 1), 400_000_000, 1.0, "2025-05-01") + per_share(pq(2022, 1), 10_000_000, 40.0, "2023-05-01"))
    assert adjusted(facts)["Q", "2022-03-31"] == (40, 1.0, 400_000_000)
    facts = (per_share(pq(2025, 1), 500_000_000, 0.02, "2025-05-01") + per_share(pq(2024, 1), 500_000_000, 0.02, "2025-05-01")
             + per_share(pq(2025, 1), 25_000_000, 0.4, "2026-05-01") + per_share(pq(2026, 1), 25_000_000, 0.4, "2026-05-01"))
    factor, eps, shares = adjusted(facts)["Q", "2024-03-31"]
    assert (round(factor, 6), round(eps, 4), round(shares)) == (0.05, 0.4, 25_000_000)


def test_a_share_issue_is_not_a_split_and_an_unexplained_jump_stays_blank():
    # Doubled by a merger: the year-ago quarter is filed again with the same count, so there was no split.
    merger = (per_share(pq(2025, 3), 200_000_000, 2.0, "2025-10-30") + per_share(pq(2025, 3), 200_000_000, 2.0, "2026-10-30")
              + per_share(pq(2026, 3), 400_000_000, 2.1, "2026-10-30"))
    assert adjusted(merger)["Q", "2025-09-30"] == (1.0, 2.0, 200_000_000)
    # The same jump with nothing refiled to explain it: no adjusted figure, never a guess.
    alone = per_share(pq(2024, 3), 200_000_000, 2.0, "2024-10-30") + per_share(pq(2026, 3), 400_000_000, 2.1, "2026-10-30")
    assert adjusted(alone)["Q", "2024-09-30"] == (None, None, None)
    # Ten times more shares with unchanged earnings per share is a typing error, not a split.
    typo = (per_share(pq(2025, 3), 20_000_000, 2.0, "2025-10-30") + per_share(pq(2024, 3), 20_000_000, 2.0, "2025-10-30")
            + per_share(pq(2025, 3), 200_000_000, 2.0, "2026-10-30") + per_share(pq(2026, 3), 200_000_000, 2.0, "2026-10-30"))
    assert adjusted(typo)["Q", "2024-09-30"] == (None, None, None)


def test_a_basis_that_cannot_be_placed_is_blank():
    def year(y, shares, eps, day, back=None):
        out = per_share(pq(y, 1), shares, eps, day)
        return out + (per_share(pq(y - 1, 1), *back, day) if back else [])
    # A 10% stock dividend: the refiled quarter shows the count moved, but no split explains it.
    facts = year(2025, 100_000_000, 5.0, "2025-05-01") + year(2026, 110_000_000, 4.6, "2026-05-01", (110_000_000, 4.55))
    facts += per_share(pq(2024, 4), 100_000_000, 5.0, "2025-05-01")
    got = adjusted(facts)
    assert got["Q", "2025-03-31"][1] == 4.55 and got["Q", "2024-12-31"] == (None, None, None)
    # An amended annual report on the old basis, filed after the newest quarter, does not turn history round.
    late = [f(SH, *pq(2025, 1), 132_000_000, "KA", "10-K/A", "2026-12-01", "shares"),
            f(EPS, *pq(2025, 1), 8.0, "KA", "10-K/A", "2026-12-01", "USD/shares")]
    assert adjusted(klac() + late)["Q", "2026-09-30"][:2] == (1.0, 1.18)


@pytest.mark.parametrize("first,second", [((5, "2026-05-14"), (2, "2026-08-29")), ((1 / 8, "2026-07-14"), (1 / 15, "2026-09-28")),
                                          ((1.25, "2026-05-10"), (1.25, "2026-09-10")), ((4, "2025-09-01"), (10, "2026-03-01"))])
def test_two_splits_within_a_year_are_right_or_blank(first, second):
    truth, facts = {}, []
    basis = lambda day: math.prod(r for r, d in (first, second) if d <= day)  # noqa: E731
    for y in (2022, 2023, 2024, 2025, 2026):
        for q in (1, 2, 3):
            day = f"{y}-{('05', '08', '11')[q - 1]}-05"
            for back in (0, 1):
                n = 120_000_000 * basis(day) * (1 + 0.001 * q)
                facts += per_share(pq(y - back, q), round(n), 600_000_000 / n, day)
    for (kind, end), (factor, eps, shares) in adjusted(facts).items():
        if shares is not None:
            assert abs(shares / (120_000_000 * basis("2026-11-05")) - 1) < 0.02, (end, factor)
            truth[end] = factor
    assert "2026-09-30" in truth and "2025-09-30" in truth


def debt(facts, sic="2834"):
    _, latest, _ = us.build({7: [("ABC", "Abc Inc", "NYSE")]}, {7: (list(facts), sic, [Q1])}, TODAY)
    return tuple(latest[0][k] for k in ("debt_status", "debt_at_least", "debt_note"))


def test_blank_debt_is_the_word_unknown_never_an_empty_cell():
    end = "2026-03-31"
    assert debt(BASE)[:2] == ("UNKNOWN", "UNKNOWN")
    paying = BASE + ytd_story("Revenues", "Revenues") + ytd_story("InterestExpense", "InterestExpense")
    assert newest(paying)["debt_note"].startswith("pays interest")
    assert debt(BASE + [f("LongTermDebtNoncurrent", None, end, 500)]) == (
        "PARTIAL", 500, "no figure for debt due within a year")
    assert debt(BASE + [f("DebtCurrent", None, end, 0)])[:2] == ("UNKNOWN", "UNKNOWN")      # half a zero is not zero
    both = BASE + [f("LongTermDebtNoncurrent", None, end, 500), f("DebtCurrent", None, end, 0)]
    assert debt(both) == ("FILED", 500, "")
    # Oracle's balance sheet line uses another tag: a floor, and the regular columns stay blank.
    assert debt(BASE + [f("LongTermNotesAndLoans", None, end, 800), f("SeniorNotes", None, end, 700)]) == (
        "PARTIAL", 800, "from LongTermNotesAndLoans")
    assert debt(BASE, sic="6021")[0] == "FINANCIAL"


def test_company_without_statements_has_unknown_debt():
    _, latest, _ = us.build({8: [("NEW", "New Holdings", "NYSE")]}, {8: ([], "", [])}, TODAY)
    assert latest[0]["debt_at_least"] == "UNKNOWN"


def test_quarters_filed_in_thousands_are_left_out():
    facts = []
    for n, v in ((1, 1_069_852), (2, 1_163_757), (3, 1_304_778), (4, 1_426_570_000)):   # Plexus, fiscal 2026
        facts.append(f("Revenues", *pq(2025, n), v, "Q", filed="2026-02-01"))
    facts.append(f("Revenues", "2025-01-01", "2025-12-31", 4_964_957_000, "K", "10-K", "2026-02-01"))
    rows = [r for r in us.rows_from(facts)[1] if r["period_type"] == "Q"]
    assert [r["revenue"] for r in rows if "revenue" in r] == [1_426_570_000]


def test_bank_fees_under_the_total_tag_are_not_its_revenue():
    """Zions files 192 million of customer fees as Revenues; interest plus other income is 881 million."""
    facts = []
    for y, fees, interest, other in ((2026, 192, 690, 191), (2025, 163, 672, 189)):
        for c, v in (("Revenues", fees), ("InterestIncomeExpenseNet", interest), ("NoninterestIncome", other), ("NetIncomeLoss", 200)):
            facts.append(f(c, *pq(y, 3), v, "Q3", filed="2026-11-05"))
    row = newest(facts, "6021")
    assert (row["revenue"], row["revenue_prior_year"], row["revenue_yoy_pct"]) == (881, 861, 2.32)
    whole = [d if d[0] != "Revenues" else d[:4] + (1000 + d[4],) + d[5:] for d in facts]
    assert newest(whole, "6021")["revenue"] == 1192         # a real total stays
