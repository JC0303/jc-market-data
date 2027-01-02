"""2026-12-22 全專案檢查。每個測試在修正前的程式上都會失敗。"""
import csv
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys

import pytest

from scripts import fetch_market as market
from scripts import fetch_tw
from tests import test_sec_fiscal_q4 as fq4

ROOT = pathlib.Path(__file__).resolve().parents[1]
NO_DATA = json.dumps({"stat": "很抱歉，沒有符合條件的資料!"}).encode()
STAMP = "2027-01-01T11:00:00+00:00"
INDEX_FIELDS = {"tw": ["日期", "發行量加權股價指數", "漲跌點數", "成交金額"],
                "otc": ["日期", "櫃買指數", "漲/跌", "金額（仟元）"]}


def new_year_getter(empty_otc_table):
    """2027-01-01 休市：一月的指數查無資料，其餘來源只有 2026-12-31。"""
    from tests.test_market import getter, fixture

    def read(url):
        for side, marker, month in (("tw", "FMTQIK", "202701"), ("otc", "tradingIndex", "2027/01")):
            if marker in url:
                table = dict(fields=INDEX_FIELDS[side], data=[["115/12/31", "100", "1", "5"]])
                if month in url:
                    if side == "tw":
                        return NO_DATA, STAMP
                    table["data"] = [] if empty_otc_table else [["garbage"]]
                return json.dumps(dict(stat="ok", **(dict(tables=[table]) if side == "otc" else table))).encode(), STAMP
        body, stamp = getter()(url)
        if "fredgraph" not in url:
            assert not empty_otc_table or re.search(r"2026/?12/?31", url), url         # 問的是最後一個交易日，不是休市日
            if "futContracts" in url:
                lines = body.splitlines()
                first = lines[1].split(b",")[0]
                return b"\n".join(lines[:1] + [l.replace(first, b"2026/12/31") for l in lines[1:]
                                               if l.startswith(first)]), stamp
            body = body.replace(b"20261123", b"20261231").replace(b"115/11/23", b"115/12/31")
        return body, stamp
    return read


def unannounced(monkeypatch):
    """1/1 is a published closure and is no longer expected; take it off the table to act as a sudden one."""
    from scripts import tw_calendar
    monkeypatch.setattr(tw_calendar, "DAYS", tw_calendar.DAYS - {dt.date(2027, 1, 1)})


def seed(tmp_path):
    day = dt.date(2026, 12, 30)
    for name in market.INDEX:
        market.save_series(tmp_path, name, {}, {day: dict(date="2026-12-30", close=1, change_points=1,
                                                          turnover_twd=1, source_url="x", fetched_utc="x")})


def status_of(tmp_path):
    with (tmp_path / "status.csv").open(encoding="utf-8") as fh:
        return {r["source"]: r for r in csv.DictReader(fh)}


def test_holiday_on_the_first_weekday_of_a_month_is_a_holiday_not_a_failure(tmp_path, monkeypatch):
    unannounced(monkeypatch)
    seed(tmp_path)
    market.daily(tmp_path, dt.datetime(2027, 1, 1, 19, tzinfo=market.TPE), new_year_getter(True))
    status = status_of(tmp_path)
    tw = {n: status[n]["result"] for n in market.COLUMNS if n not in market.FRED}
    assert set(tw.values()) == {"HOLIDAY_SUSPECT"}, tw
    assert status["tw_margin"]["pending_dates"] == ""


def test_an_unreadable_month_is_still_a_failure(tmp_path, monkeypatch):
    unannounced(monkeypatch)
    seed(tmp_path)
    market.daily(tmp_path, dt.datetime(2027, 1, 1, 19, tzinfo=market.TPE), new_year_getter(False))
    assert status_of(tmp_path)["otc_index"]["result"] == "FAIL"


def test_a_holiday_does_not_stay_on_the_margin_retry_list(tmp_path):
    from tests.test_market import NOW, getter
    day = market.INDEX[0]
    seed_days = {d: dict(date=d.isoformat(), close=1, change_points=1, turnover_twd=1, source_url="x",
                         fetched_utc="x") for d in (dt.date(2026, 10, 23), dt.date(2026, 10, 27), dt.date(2026, 11, 2))}
    market.save_series(tmp_path, day, {}, seed_days)
    market.write_csv(tmp_path / "status.csv", market.STATUS,
                     [dict(source="tw_margin", result="STALE", pending_dates="2026-10-26")])

    def read(url):
        if "MI_MARGN" in url and "20261026" in url:
            return NO_DATA, STAMP
        return getter()(url)
    market.daily(tmp_path, NOW, read)
    row = status_of(tmp_path)["tw_margin"]
    assert (row["result"], row["pending_dates"]) == ("OK", "")


def test_an_error_page_does_not_replace_a_good_file(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_tw, "OUT", tmp_path)
    monkeypatch.setattr(fetch_tw, "SOURCES", {"stock_day_all": ["x"]})
    good = tmp_path / "stock_day_all.csv"
    good.write_text("good")
    monkeypatch.setattr(fetch_tw, "fetch", lambda urls: (b"<html>busy</html>" * 2000, "x", None))
    assert fetch_tw.main() == 1
    assert good.read_text() == "good"


def test_every_workflow_that_commits_uses_the_push_retry():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        if "git commit" in text:
            assert "push_with_retry.sh" in text and "git push" not in text, path.name


@pytest.mark.parametrize("make", ["missing", "empty"])
def test_secret_scan_never_calls_an_unscanned_folder_clean(tmp_path, make):
    target = tmp_path / "x"
    if make == "empty":
        target.mkdir()
    run = subprocess.run([sys.executable, str(ROOT / "scripts/secret_scan.py"), str(target)],
                         capture_output=True, text=True)
    assert run.returncode != 0 and "clean" not in run.stdout


# ------------------------------------------------------------------ 美股第四季
def year_end_filers(n, filed):
    sec, facts = fq4.sec, {}
    spans = {"Q1": ("01-01", "03-31"), "Q2": ("04-01", "06-30"), "Q3": ("07-01", "09-30")}
    for y, base in ((2025, 100), (2026, 110)):
        for q, (s, e) in spans.items():
            facts[(sec.REV[0], f"CY{y}{q}")] = {c: dict(start=f"{y}-{s}", end=f"{y}-{e}", val=base) for c in range(n)}
        facts[(sec.REV[0], f"CY{y}")] = {c: dict(start=f"{y}-01-01", end=f"{y}-12-31", val=base * 4 + 20)
                                         for c in range(n if y == 2025 else filed)}
    return facts


@pytest.mark.parametrize("filed,quarter", [(1150, "CY2026Q4"), (610, "CY2026Q3")])
def test_fourth_quarter_is_used_only_when_enough_annual_reports_are_in(tmp_path, monkeypatch, filed, quarter):
    sec, n = fq4.sec, 1200
    facts = year_end_filers(n, filed)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sec, "frame_facts", lambda con, period: facts.get((con, period), {}))
    monkeypatch.setattr(sec, "tickers", lambda: [dict(cik_str=c, ticker=f"T{c}", title="t") for c in range(n)])

    class Clock(dt.datetime):
        @classmethod
        def utcnow(cls):
            return dt.datetime(2027, 3, 8)
    monkeypatch.setattr(sec, "statements", lambda today: ([], None))
    monkeypatch.setattr(sec, "MIN_STATEMENTS", 0)
    monkeypatch.setattr(sec.dt, "datetime", Clock)
    sec.main()
    with (tmp_path / "data/sec_revenue.csv").open() as fh:
        rows = list(csv.DictReader(fh))
    assert {r["quarter"] for r in rows} == {quarter}
    if quarter.endswith("Q4"):
        assert (rows[0]["revenue"], rows[0]["revenue_prior_year"]) == ("130", "120")
