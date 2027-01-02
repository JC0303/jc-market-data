"""2026-12-22 壓力測試：故意弄壞輸入。每個測試在修正前的程式上都會失敗（基準測試除外）。"""
import csv
import datetime as dt
import io
import json
import pathlib
import shutil

import pytest

from scripts import fetch_market as market
from scripts import fetch_tw, secret_scan
from tests.test_public_only import check

ROOT = pathlib.Path(__file__).resolve().parents[1]
STORED = {n: (ROOT / f"data/tw/{n}.csv").read_bytes() for n in fetch_tw.SOURCES}


# The evening of the newest stored session, so the tests do not depend on today's date.
LATEST = max(fetch_tw.parse_data_date(n, STORED[n])[0] for n in fetch_tw.DAILY)


def table(body):
    return list(csv.reader(io.StringIO(body.decode("utf-8"))))


def dump(rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue().encode("utf-8")


def cut_off(rows):
    return rows[:400]


def last_rows_lost(rows):
    return rows[:-30]


def older_rows(rows):
    return rows[:2] + [["1151120", *r[1:]] for r in rows[2:]]


def no_close(rows):
    at = rows[0].index("收盤價")
    return [r[:at] + r[at + 1:] for r in rows]


def close_times_ten(rows):
    at = rows[0].index("收盤價")
    traded = next(r[1] for r in rows[1:] if r[at])
    return [[*r[:at], str(float(r[at]) * 10), *r[at + 1:]] if r[1] == traded else r for r in rows]


def twice(rows):
    return rows + [rows[-1]]


def far_future(rows):
    return [rows[0]] + [["1991221", *r[1:]] for r in rows[1:]]


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_tw, "OUT", tmp_path)

    def go(replies, now=None):
        for name, body in STORED.items():
            (tmp_path / f"{name}.csv").write_bytes(body)
        monkeypatch.setattr(fetch_tw, "SOURCES", {n: [n] for n in STORED})
        monkeypatch.setattr(fetch_tw, "fetch", lambda urls: ({**STORED, **replies}[urls[0]], urls[0], None))
        at = dt.datetime.combine(now or LATEST, dt.time(19), fetch_tw.TPE)

        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return at.astimezone(tz)
        monkeypatch.setattr(fetch_tw.dt, "datetime", Clock)
        code = fetch_tw.main()
        return code, json.loads((tmp_path / "freshness.json").read_text(encoding="utf-8"))
    return go


def test_the_real_files_pass(run):
    # Guards the opposite mistake: a check that refuses good files.
    assert run({})[1]["failed"] == []


@pytest.mark.parametrize("damage", [cut_off, last_rows_lost, older_rows, no_close, close_times_ten, twice, far_future])
def test_a_damaged_price_file_is_refused_and_the_good_one_kept(run, tmp_path, damage):
    bad = dump(damage(table(STORED["stock_day_all"])))
    code, report = run({"stock_day_all": bad})
    assert (code, report["verdict"], report["failed"]) == (1, "FAIL", ["stock_day_all"])
    assert (tmp_path / "stock_day_all.csv").read_bytes() == STORED["stock_day_all"]


@pytest.mark.parametrize("name", sorted(STORED))
def test_every_source_notices_a_download_cut_in_half(run, name):
    body = STORED[name]
    code, report = run({name: body[:len(body) // 2].decode("utf-8", errors="ignore").encode("utf-8")})
    assert code == 1 and report["failed"] == [name]


def test_an_error_page_that_carries_a_date_is_refused(run):
    page = ("<html>系統維護中 查詢日期 115/12/21" + "busy " * 40000 + "</html>").encode("cp950")
    assert run({"tpex_close": page})[1]["failed"] == ["tpex_close"]


def on_latest(name):
    """The stored file, dated LATEST: one source may have been a day behind when it was stored."""
    return dated(name, LATEST)


def dated(name, day):
    roc = f"{day.year - 1911}"
    old = fetch_tw.parse_data_date(name, STORED[name])[1]
    new = f"{roc}/{day:%m/%d}" if "/" in old else f"{roc}{day:%m%d}"
    return STORED[name].decode("utf-8").replace(old, new).encode("utf-8")


SAME_DAY = {n: on_latest(n) for n in fetch_tw.DAILY}


def test_a_month_without_new_prices_is_not_called_a_holiday(run):
    code, report = run(SAME_DAY, now=LATEST + dt.timedelta(days=28))
    assert code == 1 and set(fetch_tw.DAILY) <= set(report["stale"])


def test_a_long_new_year_closure_is_still_a_holiday(run):
    # 2027-02-01 is the last session before the new year, 02-11 the first after it.
    before = {n: dated(n, dt.date(2027, 2, 1)) for n in fetch_tw.DAILY}
    for day in (dt.date(2027, 2, 5), dt.date(2027, 2, 10)):
        report = run(before, now=day)[1]
        assert report["expected_trading_day"] == "2027-02-01" and not set(report["stale"]) & set(fetch_tw.DAILY)


# ------------------------------------------------------------ nothing private may be published
WORD = "avg" + "_cost"          # one of the words check_public.py already refuses in a .md file


@pytest.mark.parametrize("path,text", [
    ("results/mine.csv", "a,b\n1,2\n"),                    # an unknown table outside data/
    ("mine.csv", "a,b\n1,2\n"),
    ("docs/mine.html", WORD),
    ("NOTES", WORD),
    ("tests/fixtures/mine.md", WORD),
    ("docs/big5.md", "\u5e33\u6236".encode("cp950")),
])
def test_a_private_file_is_blocked_wherever_it_is_put(tmp_path, monkeypatch, path, text):
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    monkeypatch.setattr(check, "ROOT", tmp_path)
    assert any(path in p for p in check.problems())


@pytest.mark.parametrize("path", ["data/tw/stock_day_all.csv", "data/us/sp500.csv", "data/sec_revenue.csv",
                                  "results/market_gap_weekly.csv"])
def test_a_line_added_to_an_official_file_is_blocked(tmp_path, monkeypatch, path):
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / path, target)
    monkeypatch.setattr(check, "ROOT", tmp_path)
    assert check.problems() == []
    with target.open("a", encoding="utf-8") as f:
        f.write("mine,2330,5\n")
    assert any(path in p for p in check.problems())


# ------------------------------------------------------------ API keys. Fakes are built at run time.
FAKE = "0f1e2d3c" * 4


@pytest.mark.parametrize("line", [
    "FRED_API_KEY = '{}'", 'TIINGO_TOKEN = "{}"', "FRED_API_KEY={}", "api_key: {}",
    "https://api.example.org/fred?api_key={}&x=1", "Authorization: Bearer {}", "gl" + "pat-{}",
    "api_key = 'aB3dEtest{}'",
])
def test_a_key_is_found_however_it_is_written(line):
    assert secret_scan.find_secrets(line.format(FAKE), [])


@pytest.mark.parametrize("line", [
    "FRED_API_KEY: ${{ secrets.FRED_API_KEY }}", 'key = os.environ["TIINGO_TOKEN"]', "token = make_token_for(day1)",
    "api_key = 'test-0123456789abcdef'", "TOKEN = None",
])
def test_ordinary_code_is_not_called_a_key(line):
    assert not secret_scan.find_secrets(line, [])


# ------------------------------------------------------------ impossible values, shrinking files
@pytest.mark.parametrize("name,factor", [("tw_index", 10), ("SP500", 100), ("SP500", -1), ("VIXCLS", 100),
                                         ("DGS10", 100), ("DEXTAUS", 10)])
def test_impossible_market_values_are_not_stored(tmp_path, name, factor):
    old = market.read_series(ROOT / "data/market", name)
    column = "close" if name in market.INDEX else "value"
    day = max(old)
    wrong = {day + dt.timedelta(days=1): {**old[day], "date": day + dt.timedelta(days=1),
                                          column: str(float(old[day][column]) * factor)}}
    with pytest.raises(ValueError):
        market.save_series(tmp_path, name, dict(old), wrong)
    assert not (tmp_path / f"{name}.csv").exists()


def test_every_stored_series_would_pass_the_value_check():
    for name in market.COLUMNS:
        market.check_values(name, {}, market.read_series(ROOT / "data/market", name))


def sec_job(tmp_path, monkeypatch, listed, with_income=True):
    from scripts import sec_revenue as sec
    monkeypatch.chdir(tmp_path)
    n = 1200
    chosen = ("CY2026Q3", "CY2025Q3", {c: (10, "Revenues") for c in range(n)}, {c: 9 for c in range(n)})
    monkeypatch.setattr(sec, "choose_quarter", lambda quarters: chosen)
    monkeypatch.setattr(sec, "with_fiscal_q4",
                        lambda *a, **k: {c: 1 for c in range(n)} if with_income else {})
    monkeypatch.setattr(sec, "add_fiscal_q4", lambda *a: 0)
    monkeypatch.setattr(sec, "complete_revenue", lambda *a: set())      # needs SEC frames; tested in test_full_revenue.py
    monkeypatch.setattr(sec, "tickers", lambda: [dict(cik_str=c, ticker=f"T{c}", title="t") for c in range(listed)])
    return sec


def test_the_revenue_file_does_not_shrink_to_a_handful(tmp_path, monkeypatch):
    sec_job(tmp_path, monkeypatch, 1200).main()
    good = (tmp_path / "data/sec_revenue.csv").read_bytes()
    with pytest.raises(SystemExit):
        sec_job(tmp_path, monkeypatch, 20).main()
    with pytest.raises(SystemExit):
        sec_job(tmp_path, monkeypatch, 1200, with_income=False).main()
    assert (tmp_path / "data/sec_revenue.csv").read_bytes() == good


# ------------------------------------------------------------ found by the independent review
@pytest.mark.parametrize("script", ["fetch_market", "r6_backfill", "recheck", "gap_log", "fetch_tw", "sec_revenue",
                                    "us_universe", "check_public", "fin_tw", "fin_us"])
def test_every_script_starts_the_way_the_workflows_start_it(script):
    # Tests import `scripts.x`; the workflows run `python scripts/x.py`, where that import fails.
    import subprocess
    import sys
    code = f"import runpy, sys; sys.path[0] = 'scripts'; runpy.run_path('scripts/{script}.py')"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert "ModuleNotFoundError" not in out.stderr and out.returncode == 0, out.stderr


def test_a_margin_balance_ten_times_too_large_is_refused():
    day = dt.date(2026, 12, 18)
    rows = {day: {"financing_units": "7000000"}}
    with pytest.raises(ValueError):
        market.check_values("tw_margin", rows, {dt.date(2026, 12, 21): {"financing_units": "70000000"}})
    market.check_values("tw_margin", rows, {dt.date(2026, 12, 21): {"financing_units": "5600000"}})


def test_a_quarter_with_a_third_of_the_reports_is_not_ready(monkeypatch):
    from scripts import sec_revenue as sec
    old = {f"{con}{i}": 1.0 for con in "ab" for i in range(1000)}

    def frame(con, p):
        first, second = sec.REV[0], sec.REV[1]
        mine = {first: "a", second: "b"}.get(con)
        share = .35 if p == "CY2027Q1" else 1
        return {k: v for k, v in old.items() if k[0] == mine and int(k[1:]) < 1000 * share}
    monkeypatch.setattr(sec, "frame", frame)
    assert sec.choose_quarter([(2027, 1)], min_companies=1) is None
    assert sec.choose_quarter([(2026, 3)], min_companies=1)[0] == "CY2026Q3"
