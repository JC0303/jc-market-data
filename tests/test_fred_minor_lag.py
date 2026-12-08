"""FRED 晚一兩天不該讓整個工作失敗（2026-12-08）。

2026-12-08 00:00 UTC 那次排程（紐約 19:00 剛過）又失敗了一次：SP500 在 FRED 上還停在 12/03
（預期 12/07，落後 2 個交易日），DEXTAUS 停在 11/23（H.10 12/07 發布後預期變成 12/04，落後 8 個交易日）。
這是第四封失敗信。這五個系列只是研究用的背景資料，不進任何買賣判斷。
規則：落後在 FRED_FAIL_AFTER 個交易日以內 → 狀態照樣寫 STALE、留警告，但不以非零結束；
超過才失敗。抓不到／讀不懂（FAIL）與台股來源不適用。
"""
import csv
import datetime as dt

import pytest

from scripts import fetch_market as market
from tests.test_market import NOW, fixture, getter, read_status

UTC = dt.timezone.utc
DEC8 = dt.datetime(2026, 12, 8, 0, 0, 50, tzinfo=UTC)      # run 的實際抓取時間


@pytest.fixture
def fred_only(monkeypatch):
    monkeypatch.setattr(market, "COLUMNS", {name: ("value",) for name in market.FRED})


def series(name, last, first=dt.date(2026, 11, 23)):
    """固定檔（到 11/20）往後補到 last，跳過 11/26 感恩節。"""
    lines = [fixture(name).rstrip(b"\n")]
    day = first
    while day <= last:
        if day.weekday() < 5 and day != dt.date(2026, 11, 26):
            lines.append(f"{day},1.00".encode())
        day += dt.timedelta(days=1)
    return b"\n".join(lines) + b"\n"


def morning(sp500=dt.date(2026, 12, 3), dextaus=dt.date(2026, 11, 23), **override):
    changes = {"SP500": series("SP500", sp500), "DEXTAUS": series("DEXTAUS", dextaus)}
    for name in ("VIXCLS", "DGS10", "DFF"):
        changes[name] = series(name, dt.date(2026, 12, 4))
    changes.update(override)
    return getter(changes)


def freshness(out):
    with (out / "freshness.csv").open() as f:
        return next(csv.DictReader(f))


def test_sessions_behind_counts_business_days_and_skips_holidays():
    assert market.sessions_behind("SP500", "2026-12-03", "2026-12-07") == 2          # 12/04、12/07
    assert market.sessions_behind("DEXTAUS", "2026-11-23", "2026-12-04") == 8        # 11/26 感恩節不算
    assert market.sessions_behind("SP500", "2026-12-07", "2026-12-07") == 0
    assert market.sessions_behind("SP500", "", "2026-12-07") is None


def test_the_dec_8_run_is_reproduced_and_no_longer_fails(tmp_path, fred_only, capsys, monkeypatch):
    # 舊規則（每個 STALE 都失敗）在同一份資料上的答案是 1：這就是今天早上那封失敗信
    monkeypatch.setattr(market, "FRED_FAIL_AFTER", {name: 0 for name in market.FRED})
    assert market.daily(tmp_path / "old", DEC8, morning()) == 1
    monkeypatch.undo()
    monkeypatch.setattr(market, "COLUMNS", {name: ("value",) for name in market.FRED})

    assert market.daily(tmp_path, DEC8, morning()) == 0
    s = read_status(tmp_path)
    # 標準沒有放寬：兩個都還是 STALE、不新鮮，日期照實寫
    assert (s["SP500"]["result"], s["SP500"]["fresh"], s["SP500"]["observed_date"], s["SP500"]["expected_date"]) == (
        "STALE", "no", "2026-12-03", "2026-12-07")
    assert (s["DEXTAUS"]["result"], s["DEXTAUS"]["observed_date"], s["DEXTAUS"]["expected_date"]) == (
        "STALE", "2026-11-23", "2026-12-04")
    f = freshness(tmp_path)
    assert f["verdict"] == "STALE" and "SP500（落後 2 個交易日" in f["note"] and "DEXTAUS（落後 8 個交易日" in f["note"]
    out = capsys.readouterr().out
    assert "::warning::SP500 落後 2 個交易日" in out and "::warning::DEXTAUS 落後 8 個交易日" in out


def test_daily_series_more_than_five_sessions_behind_fails(tmp_path, fred_only):
    assert market.daily(tmp_path, DEC8, morning(sp500=dt.date(2026, 11, 30))) == 0     # 落後 5：還在寬限內
    assert read_status(tmp_path)["SP500"]["result"] == "STALE"
    assert market.daily(tmp_path, DEC8, morning(sp500=dt.date(2026, 11, 27))) == 1     # 落後 6：失敗
    assert "SP500（落後" not in freshness(tmp_path)["note"]


def test_weekly_series_more_than_three_weeks_behind_fails(tmp_path, fred_only):
    def stuck(last):
        rows = fixture("DEXTAUS").splitlines()
        body = b"\n".join([rows[0]] + [r for r in rows[1:] if r.split(b",")[0].decode() <= str(last)]) + b"\n"
        return morning(DEXTAUS=body)

    assert market.sessions_behind("DEXTAUS", "2026-11-12", "2026-12-04") == 15
    assert market.daily(tmp_path, DEC8, stuck(dt.date(2026, 11, 12))) == 0
    assert market.sessions_behind("DEXTAUS", "2026-11-10", "2026-12-04") == 16         # 11/11 退伍軍人節不算
    assert market.daily(tmp_path, DEC8, stuck(dt.date(2026, 11, 10))) == 1


def test_fetch_or_parse_failure_still_fails(tmp_path, fred_only):
    assert market.daily(tmp_path, DEC8, morning(SP500=b"observation_date,SP500\n")) == 1
    assert read_status(tmp_path)["SP500"]["result"] == "FAIL"


def test_another_problem_next_to_a_minor_lag_still_fails(tmp_path, fred_only):
    assert market.daily(tmp_path, DEC8, morning(VIXCLS=b"observation_date,VIXCLS\n")) == 1
    note = freshness(tmp_path)["note"]
    assert "VIXCLS=FAIL" in note and "SP500（落後 2 個交易日" in note


def test_taiwan_sources_get_no_grace(tmp_path):
    # 台股來源一天都不能晚：同樣是 STALE，仍然失敗
    assert market.daily(tmp_path, NOW, getter()) == 0
    path = tmp_path / "status.csv"
    with path.open() as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        if row["source"] == "tw_margin":
            row["pending_dates"] = "2026-11-20"
    market.write_csv(path, market.STATUS, rows)
    assert market.daily(tmp_path, NOW, getter()) == 1
    assert read_status(tmp_path)["tw_margin"]["result"] == "STALE"
    assert market.minor_fred_lag(read_status(tmp_path)) == {}


def test_limits_are_the_documented_ones():
    assert market.FRED_FAIL_AFTER == {"SP500": 5, "VIXCLS": 5, "DGS10": 5, "DFF": 5, "DEXTAUS": 15}
    assert set(market.FRED_FAIL_AFTER) == set(market.FRED)


def test_a_failure_that_still_carries_recent_dates_gets_no_grace(tmp_path, fred_only):
    # 抓得到但存檔出錯：那一列是 FAIL，卻仍帶著觀測日與預期日（落後只有 8 個交易日）。這不是「晚一點」，要失敗。
    assert market.daily(tmp_path, DEC8, morning()) == 0
    f = tmp_path / "DEXTAUS.csv"
    lines = f.read_text().splitlines()
    extra = "2026-01-02,31.5,https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXTAUS&cosd=2026-01-01,2026-01-03T00:00:00+00:00,1"
    f.write_text("\n".join([lines[0] + ",x", extra] + [line + ",1" for line in lines[1:]]) + "\n")
    code = market.daily(tmp_path, DEC8, morning())
    s = read_status(tmp_path)["DEXTAUS"]
    assert s["result"] == "FAIL" and s["observed_date"] == "2026-11-23" and s["expected_date"] == "2026-12-04"
    assert code == 1
