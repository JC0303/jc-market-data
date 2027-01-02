"""Monthly review of 2027-01-02. Each test fails on the code before the fix."""
import csv
import datetime as dt
import json
import pathlib
import subprocess
import sys

import holidays
import pytest

from scripts import fetch_market as market
from scripts import fetch_tw, run_marker, tw_calendar
from tests.test_stress_20261222 import STORED, dated, dump, run, table  # noqa: F401  (run is a fixture)
from test_sec import _always_refused, _old_file, sec, waits  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[1]


def tw_on(day):
    return {n: dated(n, day) for n in fetch_tw.DAILY}


# ---------------------------------------------------------------- old data called a holiday
def test_a_full_week_without_new_prices_is_stale_not_a_holiday(run):
    # Thursday 12/10 still shown on Thursday 12/17: five sessions are missing.
    code, report = run(tw_on(dt.date(2026, 12, 10)), now=dt.date(2026, 12, 17))
    assert (code, report["verdict"]) == (1, "STALE") and set(fetch_tw.DAILY) <= set(report["stale"])


def test_two_missing_sessions_are_stale_and_one_may_be_a_typhoon(run):
    assert run(tw_on(dt.date(2026, 12, 15)), now=dt.date(2026, 12, 17))[1]["verdict"] == "STALE"
    assert run(tw_on(dt.date(2026, 12, 16)), now=dt.date(2026, 12, 17))[1]["verdict"] == "HOLIDAY_SUSPECT"


def test_a_published_holiday_is_simply_not_expected(run):
    code, report = run(tw_on(dt.date(2026, 12, 31)), now=dt.date(2027, 1, 1))
    assert report["expected_trading_day"] == "2026-12-31" and not set(report["stale"]) & set(fetch_tw.DAILY)
    assert "HOLIDAY" not in report["verdict"]


def test_market_statistics_a_week_old_are_stale_too(tmp_path, monkeypatch):
    from tests.test_market import NOW, getter
    expected = market.expected_date
    monkeypatch.setattr(market, "expected_date", lambda name, now: expected(name, NOW) if name in market.FRED
                        else dt.date(2026, 12, 1))
    replies = getter()
    monkeypatch.setattr(market, "observations", lambda name, start, end, g, real=market.observations: real(
        name, *((start, end) if name in market.FRED else (dt.date(2026, 11, 1), dt.date(2026, 11, 30)) if name in market.INDEX
                else (dt.date(2026, 11, 23), dt.date(2026, 11, 23))), g))
    index = market.parse_exchange       # every Taiwan source must stop on the same day, or the old rule never applied
    monkeypatch.setattr(market, "parse_exchange", lambda name, body: {
        d: v for d, v in index(name, body).items() if d <= dt.date(2026, 11, 23)})
    assert market.daily(tmp_path, NOW, replies) == 1
    note = (tmp_path / "freshness.csv").read_text(encoding="utf-8")
    assert "HOLIDAY" not in note and "tw_index=STALE" in note


@pytest.mark.parametrize("held, later, result", [
    (True, 1, "OK"),             # Saturday after the last session, whose figures we already hold
    (False, 1, "FAIL"),          # the same refusal, but that session is missing from our file
])
def test_the_futures_exchange_refuses_on_closed_days_only(tmp_path, held, later, result):
    import requests
    from tests.test_market import getter
    friday = dt.datetime(2026, 11, 20, 20, tzinfo=market.TPE)
    replies = getter()

    def refuse(url, *a, **k):
        if "taifex" in url:
            raise requests.HTTPError(f"HTTP 403 at {url}")
        return replies(url, *a, **k)
    day = friday.date() if held else dt.date(2026, 11, 19)
    (tmp_path / "tx_oi.csv").write_text(",".join(["date", *market.COLUMNS["tx_oi"], "source_url", "fetched_utc"]) + "\n"
                                        + day.isoformat() + ",1" * len(market.COLUMNS["tx_oi"]) + ",u,t\n", encoding="utf-8")
    market.daily(tmp_path, friday + dt.timedelta(days=later), refuse)
    with (tmp_path / "status.csv").open(encoding="utf-8") as fh:
        assert {r["source"]: r["result"] for r in csv.DictReader(fh)}["tx_oi"] == result


def test_the_closures_match_the_library_and_the_real_sessions():
    library = {d for d in holidays.financial_holidays("XTAI", years=(2026, 2027)) if d.weekday() < 5}
    assert tw_calendar.DAYS == library | tw_calendar.TYPHOONS
    with (ROOT / "data/market/tw_index.csv").open(encoding="utf-8") as fh:
        real = {r["date"] for r in csv.DictReader(fh) if r["date"].startswith("2026")}
    days = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(365)]
    assert real == {d.isoformat() for d in days if tw_calendar.is_session(d)}


def test_a_year_without_a_table_keeps_the_length_rule_and_says_so():
    assert tw_calendar.maybe_closed(dt.date(2028, 1, 21), dt.date(2028, 2, 1))
    assert not tw_calendar.maybe_closed(dt.date(2028, 1, 10), dt.date(2028, 2, 1))
    assert "2028" in tw_calendar.table_note(dt.date(2027, 12, 1)) and tw_calendar.table_note(dt.date(2027, 11, 30)) == ""


# ---------------------------------------------------------------- yesterday's "OK" after a crash
def test_a_crash_half_way_does_not_leave_yesterdays_ok(run, tmp_path, monkeypatch):
    for name in ("freshness.csv", "freshness.json"):
        (tmp_path / name).write_text('{"verdict": "OK"}\n2026-12-30,OK\n', encoding="utf-8")
    monkeypatch.setattr(fetch_tw, "parse_data_date", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        run({})
    assert json.loads((tmp_path / "freshness.json").read_text(encoding="utf-8"))["verdict"] == "INCOMPLETE"
    assert "OK" not in (tmp_path / "freshness.csv").read_text(encoding="utf-8")


def test_a_crash_in_the_market_run_does_not_leave_yesterdays_ok(tmp_path, monkeypatch):
    from tests.test_market import NOW, getter
    (tmp_path / "freshness.csv").write_text("checked_utc,verdict,note\n2026-12-30,OK,\n", encoding="utf-8")
    monkeypatch.setattr(market, "overall", lambda status: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        market.daily(tmp_path, NOW, getter())
    assert "INCOMPLETE" in (tmp_path / "freshness.csv").read_text(encoding="utf-8")


@pytest.mark.parametrize("kind,header", [("tw", "data/tw/freshness.csv"), ("market", "data/market/freshness.csv")])
def test_the_marker_runs_before_anything_can_fail_and_may_be_published(tmp_path, kind, header):
    from scripts import check_public
    text = (ROOT / f".github/workflows/{kind}.yml").read_text(encoding="utf-8")
    assert text.index(f"run_marker.py {kind}") < text.index("pip install")
    assert "if: always()" in text.split("git commit")[0].rsplit("- name:", 1)[1]
    run_marker.mark(kind, tmp_path)
    check_public.check_table(tmp_path / "freshness.csv", check_public.HEADERS[header])
    # As the workflow runs it: plain python, no packages.
    done = subprocess.run([sys.executable, "-I", "-S", str(ROOT / "scripts/run_marker.py"), "nonsense"], capture_output=True, text=True)
    assert "usage" in done.stderr


# ---------------------------------------------------------------- monthly revenue with companies missing
def fewer(name, share, month=None):
    rows = table(STORED[name])
    rows = rows[:1 + round((len(rows) - 1) * share)]
    if month:
        at = rows[0].index("資料年月")
        rows = rows[:1] + [[*r[:at], month, *r[at + 1:]] for r in rows[1:]]
    return dump(rows)


@pytest.mark.parametrize("name", ("mops_rev_L", "mops_rev_O"))
def test_a_revenue_file_that_lost_five_percent_is_refused(run, tmp_path, name):
    for month in (None, "11512"):
        code, report = run({name: fewer(name, 0.95, month)}, now=dt.date(2027, 1, 12))
        assert code == 1 and report["failed"] == [name], month
        assert (tmp_path / f"{name}.csv").read_bytes() == STORED[name]


def test_a_new_month_with_a_few_late_companies_is_kept_and_counted(run):
    # 2026-12-11: 1,075 of 1,091 companies on the first day of the new month.
    _, report = run({"mops_rev_L": fewer("mops_rev_L", 0.985, "11512")}, now=dt.date(2027, 1, 12))
    assert "mops_rev_L" not in report["failed"] + report["stale"]
    assert "mops_rev_L: 16 of 1090 companies" in report["note"]


# ---------------------------------------------------------------- US revenue
def companies(n, quarter="CY2026Q3"):
    return [{"cik": str(i), "quarter": quarter} for i in range(n)]


def test_us_revenue_cannot_shrink_a_little_every_week():
    status = {"quarter": "CY2026Q3", "most_companies": "4000"}
    # Each step is within 20% of the week before; the total is what counts.
    with pytest.raises(SystemExit):
        sec.fewer_companies("CY2026Q3", 3600, companies(3700), status)
    most, note = sec.fewer_companies("CY2026Q3", 3900, companies(3950), status)
    assert most == 4000 and note.startswith("100 companies fewer")
    assert sec.fewer_companies("CY2026Q3", 4010, companies(4000), status) == (4010, "")
    assert sec.fewer_companies("CY2026Q4", 2400, companies(4000), status)[0] == 2400        # a new quarter starts small
    for damaged in ("abc", None, ""):
        assert sec.fewer_companies("CY2026Q3", 3990, companies(4000), {"quarter": "CY2026Q3", "most_companies": damaged})[0] == 4000
    with pytest.raises(SystemExit):
        sec.fewer_companies("CY2026Q2", 4000, companies(4000), status)


def test_index_members_without_revenue_are_named():
    tick = [{"ticker": t, "cik_str": c} for t, c in (("HAS", 1), ("AAPL", 2), ("SYY", 3))]
    without, part = sec.members_without_revenue({"HAS", "AAPL", "SYY"}, {"AAPL"}, tick, {1})
    assert (without, part) == (["HAS", "SYY"], ["HAS"])


def test_a_refusal_is_written_down_and_the_second_week_fails(tmp_path, monkeypatch, waits):
    now = dt.datetime.utcnow()
    _always_refused(monkeypatch)
    for days, fails in ((7, False), (14, True)):
        _old_file(tmp_path, monkeypatch, (now - dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M UTC"))
        sec._FRAMES.clear()
        if fails:
            with pytest.raises(SystemExit):
                sec.run()
        else:
            sec.run()
        got = sec.read_status()
        assert got["result"] == "REFUSED" and got["last_ok_utc"][:10] == (now - dt.timedelta(days=days)).date().isoformat()
        (tmp_path / sec.STATUS).unlink()


def test_the_status_row_of_a_good_run(tmp_path, monkeypatch):
    from scripts import check_public
    from test_full_revenue import run as revenue_run
    (tmp_path / "data/us").mkdir(parents=True)
    for name in sec.INDEX_LISTS:
        (tmp_path / f"data/us/{name}.csv").write_text("Symbol\nF0\nHIG\n", encoding="utf-8")
    rows = revenue_run(tmp_path, monkeypatch, {})
    monkeypatch.chdir(tmp_path)
    got = sec.read_status()
    assert got["result"] == "OK" and got["names_without_revenue"] == "HIG" and got["index_members"] == "2"
    assert int(got["companies"]) == len({r["cik"] for r in rows.values()}) == int(got["most_companies"])
    check_public.check_table(tmp_path / sec.STATUS, check_public.HEADERS[sec.STATUS])
    assert sec.STATUS in check_public.ALLOWED_DATA
    assert sec.STATUS in (ROOT / ".github/workflows/sec.yml").read_text(encoding="utf-8")
