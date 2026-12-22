import datetime as dt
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
    assert note.startswith("1 filings read directly; 0 could not")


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
