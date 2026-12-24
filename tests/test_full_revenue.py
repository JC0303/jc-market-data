"""The US revenue file shows a company's whole revenue or nothing (full-power review 2026-12-23).

The old script kept the first tag it found, often only a part: customer fees of a bank or an insurer.
Figures are the filed values of 2026-12-23, except where a comment says otherwise.
"""
import csv
import datetime as dt

import pytest
from test_sec_fiscal_q4 import FACTS, R0, R1, fake_sec, run_main, sec


WAL, HIG, REXR, DUK, PLXS = 1212545, 874766, 1571283, 1326160, 785786
Q = ("2026-07-01", "2026-09-30")
QP = ("2025-07-01", "2025-09-30")


def with_companies(monkeypatch, facts):
    base = fake_sec({**{k: dict(v) for k, v in FACTS.items()}, **{k: {**FACTS.get(k, {}), **v} for k, v in facts.items()}})
    extra = {WAL: "WAL", HIG: "HIG", REXR: "REXR", DUK: "DUK", PLXS: "PLXS"}

    def get(url):
        got = base(url)
        if url.endswith("company_tickers.json"):
            got = {**got, **{f"x{c}": {"cik_str": c, "ticker": t, "title": t} for c, t in extra.items()}}
        return got
    return get


def run(tmp_path, monkeypatch, facts, full=()):
    monkeypatch.setattr(sec, "statements", lambda today: (list(full), None), raising=False)
    return run_main(tmp_path, monkeypatch, with_companies(monkeypatch, facts))[1]


def test_a_part_of_revenue_is_never_shown_as_the_whole(tmp_path, monkeypatch):
    facts = {
        (R0, "CY2026Q3"): {WAL: (*Q, 51400000), HIG: (*Q, 111000000)},
        (R0, "CY2025Q3"): {WAL: (*QP, 24500000), HIG: (*QP, 109000000)},
        (R1, "CY2026Q3"): {HIG: (*Q, 7520000000)}, (R1, "CY2025Q3"): {HIG: (*QP, 7235000000)},
        ("InterestIncomeExpenseNet", "CY2026Q3"): {WAL: (*Q, 800000000)},
        ("InterestIncomeExpenseNet", "CY2025Q3"): {WAL: (*QP, 750000000)},
        ("NoninterestIncome", "CY2026Q3"): {WAL: (*Q, 200000000)},
        ("NoninterestIncome", "CY2025Q3"): {WAL: (*QP, 188000000)},
    }
    rows = run(tmp_path, monkeypatch, facts)
    assert int(rows["HIG"]["revenue"]) == 7520000000 and rows["HIG"]["revenue_concept"] == R1
    assert int(rows["WAL"]["revenue"]) == 1000000000 and float(rows["WAL"]["revenue_yoy_pct"]) == 6.61
    assert rows["F0"]["revenue_yoy_pct"] == "10.0"


def test_when_only_a_part_can_be_compared_the_company_is_listed_as_missing(tmp_path, monkeypatch):
    facts = {(R0, "CY2026Q3"): {HIG: (*Q, 111000000)}, (R0, "CY2025Q3"): {HIG: (*QP, 55000000)},
             (R1, "CY2026Q3"): {HIG: (*Q, 7520000000)}}
    rows = run(tmp_path, monkeypatch, facts)
    assert "HIG" not in rows                    # the old script wrote +101.8%


def statement(cik, now, then, **over):
    row = {"company_id": str(cik), "period_type": "Q", "currency": "USD", "period_end": "2026-09-30",
           "revenue": str(now), "revenue_concept": "Revenues", **over}
    year_ago = str(int(row["period_end"][:4]) - 1) + row["period_end"][4:]
    return [row, {**row, "period_end": year_ago, "revenue": str(then)}]


def test_companies_absent_from_sec_frames_come_from_the_full_statements(tmp_path, monkeypatch):
    facts = {(R0, "CY2026Q3"): {REXR: (*Q, 0)}, (R0, "CY2025Q3"): {REXR: (*QP, 118000)}}
    full = [statement(REXR, 242_000_000, 256_300_000), statement(DUK, 8_900_000_000, 8_542_000_000),
            statement(REXR, 1, 9, period_end="2026-12-31"),                         # the next quarter, already filed
            statement(10_000_000, 111, 101),                                        # about the same: kept
            statement(10_000_002, 900, 100, period_end="2026-06-30"),
            statement(10_000_003, 900, 100, currency="TWD"), statement(10_000_004, 900, 100, period_type="FY")]
    rows = run(tmp_path, monkeypatch, facts, sum(full, []))
    assert float(rows["REXR"]["revenue_yoy_pct"]) == -5.58      # the old script wrote -100%
    assert rows["DUK"]["revenue_concept"].endswith("(full statements)")
    assert all(rows[f"F{i}"]["revenue"] == "110" for i in range(5))


def test_quarters_filed_in_thousands_do_not_make_a_fourth_quarter(tmp_path, monkeypatch):
    facts = {(R0, "CY2026"): {PLXS: ("2025-09-28", "2026-10-03", 4964957000)},
             (R0, "CY2025Q4"): {PLXS: ("2025-09-28", "2026-01-03", 1069852)},
             (R0, "CY2026Q1"): {PLXS: ("2026-01-04", "2026-04-04", 1163757)},
             (R0, "CY2026Q2"): {PLXS: ("2026-04-05", "2026-07-04", 1304778)},
             (R0, "CY2025Q3"): {PLXS: ("2025-06-29", "2025-09-27", 1058366000)}}
    rows = run(tmp_path, monkeypatch, facts)
    assert "PLXS" not in rows                   # the old script used a whole year as one quarter


def test_without_the_full_statements_a_good_file_is_not_replaced_by_a_worse_one(tmp_path, monkeypatch):
    run(tmp_path, monkeypatch, {}, statement(DUK, 8_900, 8_542))
    before = (tmp_path / "data/sec_revenue.csv").read_bytes()
    monkeypatch.setattr(sec, "statements", lambda today: ([], "last run did not succeed"))
    with pytest.raises(SystemExit):
        sec.main()
    assert (tmp_path / "data/sec_revenue.csv").read_bytes() == before


def test_statements_with_other_columns_stop_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(sec, "statements", lambda today: ([{"cik": 1, "sales": 5}] * 5000, None))
    monkeypatch.setattr(sec, "MIN_STATEMENTS", 1)
    with pytest.raises(SystemExit):
        sec.use_statements([{"cik": 1, "sales": 5}] * 5000, "CY2026Q3", {}, {})


@pytest.mark.parametrize("cur,prev,want", [
    ({"InterestIncomeExpenseNet": 50, "NoninterestIncome": 50, "Revenues": 1000},
     {"InterestIncomeExpenseNet": 45, "NoninterestIncome": 45, R0: 950}, "part"),
    ({"Revenues": 50, sec.GROSS_INTEREST: 1000}, {"Revenues": 40, sec.GROSS_INTEREST: 900}, "part"),
    ({R0: 50, sec.GROSS_INTEREST: 1000}, {R0: 40, sec.GROSS_INTEREST: 900}, "part"),
    ({sec.GROSS_INTEREST: 1000}, {sec.GROSS_INTEREST: 900}, "part"),
    ({"RevenuesNetOfInterestExpense": 600, sec.GROSS_INTEREST: 1000},
     {"RevenuesNetOfInterestExpense": 500, sec.GROSS_INTEREST: 900}, ("RevenuesNetOfInterestExpense", 600, 500)),
    ({sec.INCLUDING_TAX: 10}, {sec.INCLUDING_TAX: 9}, None)])
def test_which_figure_is_the_whole(cur, prev, want):
    assert sec.full_total(cur, prev) == want


@pytest.mark.parametrize("row,usable", [
    ({"market": "US", "result": "OK", "last_ok_utc": "2026-12-01 05:00 UTC"}, True),
    ({"market": "US", "result": "FAIL", "last_ok_utc": "2026-12-01 05:00 UTC"}, True),
    ({"market": "US", "result": "OK", "last_ok_utc": "2026-11-01 05:00 UTC"}, False),
    ({"market": "US", "result": "OK", "last_ok_utc": ""}, False),
    ({"market": "TW", "result": "OK", "last_ok_utc": "2026-12-01 05:00 UTC"}, False)])
def test_old_or_failed_statements_are_not_used(row, usable):
    assert (sec.statements_usable([row], dt.datetime(2026, 12, 7)) is None) is usable
