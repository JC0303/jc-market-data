"""同一個上游落後只警示一次（2026-12-07）。

實際發生的事：聯準會 11/30 的 H.10 已公布到 11/27，但 FRED 的 DEXTAUS 只更新到 11/23。
這個系列一週才發布一次，所以「預期 11/27、實得 11/23」整週不變，
舊程式 12/02、12/03、12/04 每天都讓整個工作失敗、各寄一封內容相同的失敗信。
修正後：狀態檔照樣寫 STALE（不放寬標準），但同一個落後第二次起不再讓工作失敗；
落後擴大（預期日往前）、換成別的問題、抓取失敗（FAIL）、或台股來源，一律照舊失敗。
"""
import csv
import datetime as dt

import pytest

from scripts import fetch_market as market
from tests.test_market import NOW, fixture, getter, read_status

UTC = dt.timezone.utc
# 三次真實的啟動時間（GitHub run 46839369279、47109796829、47408061608），以及前後各一次
NOV30 = dt.datetime(2026, 11, 30, 23, 39, tzinfo=UTC)     # run 46538515030，當時是 NORMAL_LAG
DEC2 = dt.datetime(2026, 12, 2, 8, 13, tzinfo=UTC)
DEC3 = dt.datetime(2026, 12, 3, 12, 51, tzinfo=UTC)
DEC4 = dt.datetime(2026, 12, 4, 19, 24, tzinfo=UTC)
NEXT_WEEK = dt.datetime(2026, 12, 8, 12, 0, tzinfo=UTC)   # 12/07 那次 H.10 發布之後


@pytest.fixture(autouse=True)
def as_scheduled_run(monkeypatch):
    """GitHub 排程啟動時 GITHUB_EVENT_NAME 是 schedule；只有這種執行才會略過已通報的落後。"""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")


@pytest.fixture(autouse=True)
def every_stale_counts(monkeypatch):
    """這個檔測的是「同一個落後只警示一次」。2026-12-08 另外加了「幾天內的 FRED 落後不失敗」
    （tests/test_fred_minor_lag.py），這裡把那個寬限關掉，才測得到重複警示本身的邏輯。"""
    monkeypatch.setattr(market, "FRED_FAIL_AFTER", {name: 0 for name in market.FRED})


@pytest.fixture
def fred_only(monkeypatch):
    """台股固定檔只有 2026-11-23 那一天，放到 12 月會全部失敗、蓋掉要測的東西，所以這裡只跑 FRED 五個系列。"""
    monkeypatch.setattr(market, "COLUMNS", {name: ("value",) for name in market.FRED})


def extended(name, last):
    """把固定檔往後補到 last（跳過 11/26 感恩節）。"""
    lines = [fixture(name).rstrip(b"\n")]
    day = dt.date(2026, 11, 23)
    while day <= last:
        if day.weekday() < 5 and day != dt.date(2026, 11, 26):
            lines.append(f"{day},".encode() + lines[-1].rsplit(b",", 1)[1].strip())  # 沿用最後一個真實數值
        day += dt.timedelta(days=1)
    return b"\n".join(lines) + b"\n"


def bodies(dextaus_last=dt.date(2026, 11, 23), **override):
    changes = {name: extended(name, dt.date(2026, 12, 9)) for name in ("SP500", "VIXCLS", "DGS10", "DFF")}
    changes["DEXTAUS"] = extended("DEXTAUS", dextaus_last)      # FRED 實際只到 11/23
    changes.update(override)
    return getter(changes)


def freshness(out):
    with (out / "freshness.csv").open() as f:
        return next(csv.DictReader(f))


def problems(out):
    return [n for n, r in read_status(out).items() if r["result"] in ("STALE", "FAIL")]


def test_first_stale_day_fails_and_only_this_series_is_the_cause(tmp_path, fred_only):
    assert market.daily(tmp_path, NOV30, bodies()) == 0
    assert read_status(tmp_path)["DEXTAUS"]["result"] == "NORMAL_LAG"      # 寬限一天，和當時一樣
    assert market.daily(tmp_path, DEC2, bodies()) == 1                     # 第一次 STALE：要失敗
    s = read_status(tmp_path)["DEXTAUS"]
    assert (s["result"], s["observed_date"], s["expected_date"]) == ("STALE", "2026-11-23", "2026-11-27")
    assert problems(tmp_path) == ["DEXTAUS"]


def test_same_lag_does_not_fail_the_run_again(tmp_path, fred_only):
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    for now in (DEC3, DEC4):
        assert market.daily(tmp_path, now, bodies()) == 0
        s = read_status(tmp_path)["DEXTAUS"]
        # 標準沒有放寬：狀態仍然是 STALE，不是 OK
        assert (s["result"], s["fresh"], s["observed_date"], s["expected_date"]) == (
            "STALE", "no", "2026-11-23", "2026-11-27")
        f = freshness(tmp_path)
        assert f["verdict"] == "STALE" and "DEXTAUS=STALE" in f["note"] and "已通報" in f["note"]


def test_lag_that_grows_fails_again(tmp_path, fred_only):
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    assert market.daily(tmp_path, DEC4, bodies()) == 0
    assert market.daily(tmp_path, NEXT_WEEK, bodies()) == 1     # 預期日變成 12/04，仍停在 11/23
    assert read_status(tmp_path)["DEXTAUS"]["expected_date"] == "2026-12-04"
    assert market.daily(tmp_path, NEXT_WEEK + dt.timedelta(days=1), bodies()) == 0


def test_recovery_clears_the_note_and_a_later_lag_is_new(tmp_path, fred_only):
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    assert market.daily(tmp_path, DEC3, bodies(dextaus_last=dt.date(2026, 11, 27))) == 0
    assert read_status(tmp_path)["DEXTAUS"]["result"] == "OK"
    assert "已通報" not in freshness(tmp_path)["note"]
    assert market.daily(tmp_path, DEC4, bodies()) == 1          # 又退回 11/23：是新的一次


def test_another_source_going_stale_still_fails(tmp_path, fred_only):
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    assert market.daily(tmp_path, DEC3, bodies(SP500=fixture("SP500"))) == 1      # SP500 停在 11/20
    assert problems(tmp_path) == ["SP500", "DEXTAUS"]
    # SP500 是每日系列，預期日每天往前，所以隔天仍然失敗
    assert market.daily(tmp_path, DEC4, bodies(SP500=fixture("SP500"))) == 1


def test_fetch_failure_is_never_silenced(tmp_path, fred_only):
    broken = bodies(DEXTAUS=b"observation_date,DEXTAUS\n")
    for now in (DEC2, DEC3, DEC4):
        assert market.daily(tmp_path, now, broken) == 1
        assert read_status(tmp_path)["DEXTAUS"]["result"] == "FAIL"


def test_reported_stale_that_turns_into_a_failure_fails(tmp_path, fred_only):
    # 已通報的 STALE 隔天變成抓不到／讀不懂（FAIL），是不同的問題，要失敗
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    assert market.daily(tmp_path, DEC3, bodies()) == 0
    assert market.daily(tmp_path, DEC4, bodies(DEXTAUS=b"observation_date,DEXTAUS\n")) == 1
    assert read_status(tmp_path)["DEXTAUS"]["result"] == "FAIL"


def test_failure_keeping_the_same_dates_as_the_reported_stale_still_fails(tmp_path, fred_only):
    # 審查者的探針：FAIL 那一列仍帶著和上一輪 STALE 相同的觀測日與預期日
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    f = tmp_path / "DEXTAUS.csv"
    lines = f.read_text().splitlines()
    extra = "2026-01-02,31.5,https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXTAUS&cosd=2026-01-01,2026-01-03T00:00:00+00:00,1"
    f.write_text("\n".join([lines[0] + ",x", extra] + [line + ",1" for line in lines[1:]]) + "\n")   # 舊檔多一欄 → 存檔時出錯
    code = market.daily(tmp_path, DEC3, bodies())
    s = read_status(tmp_path)["DEXTAUS"]
    assert s["result"] == "FAIL" and (s["observed_date"], s["expected_date"]) == ("2026-11-23", "2026-11-27")
    assert code == 1


def test_manual_or_local_rerun_stays_red_while_still_stale(tmp_path, fred_only, monkeypatch):
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    for event in ("workflow_dispatch", None):
        if event:
            monkeypatch.setenv("GITHUB_EVENT_NAME", event)
        else:
            monkeypatch.delenv("GITHUB_EVENT_NAME")
        assert market.daily(tmp_path, DEC3, bodies()) == 1
        assert "已通報" not in freshness(tmp_path)["note"]
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    assert market.daily(tmp_path, DEC4, bodies()) == 0


def test_suppressed_run_leaves_a_visible_warning(tmp_path, fred_only, capsys):
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    capsys.readouterr()
    assert market.daily(tmp_path, DEC3, bodies()) == 0
    out = capsys.readouterr().out
    assert "::warning::DEXTAUS" in out and "2026-11-23" in out and "2026-11-27" in out


def test_unreadable_previous_status_is_said_out_loud(tmp_path, fred_only):
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    (tmp_path / "status.csv").write_text("not,a,status\nfile,at,all\n")
    assert market.daily(tmp_path, DEC3, bodies()) == 1
    assert "讀不到" in freshness(tmp_path)["note"]


@pytest.mark.parametrize("damage", ["missing", "empty", "garbage", "other_dates", "was_fail", "was_ok"])
def test_unreadable_or_different_previous_status_fails(tmp_path, fred_only, damage):
    assert market.daily(tmp_path, DEC2, bodies()) == 1
    path = tmp_path / "status.csv"
    before = path.read_text() if path.exists() else ""
    if damage == "missing":
        path.unlink()
    elif damage == "empty":
        path.write_text("")
    elif damage == "garbage":
        path.write_text("not,a,status\nfile,at,all\n")
    elif damage == "other_dates":
        path.write_text(before.replace("2026-11-23,2026-11-23,2026-11-27", "2026-11-20,2026-11-20,2026-11-27"))
    elif damage == "was_fail":
        path.write_text(before.replace("DEXTAUS,STALE", "DEXTAUS,FAIL"))
    else:
        path.write_text(before.replace("DEXTAUS,STALE", "DEXTAUS,OK"))
    if damage not in ("missing", "empty", "garbage"):
        assert path.read_text() != before          # 確認真的改到了
    assert market.daily(tmp_path, DEC3, bodies()) == 1


def test_taiwan_sources_are_not_covered(tmp_path):
    # 台股來源每天都該有新資料；同一個 STALE（觀測日、預期日都相同）重跑幾次都該失敗。
    # 做法（審查者的探針）：讓上市融資有一個補不回來的舊日期，它每一輪都是同一個 STALE。
    assert market.daily(tmp_path, NOW, getter()) == 0
    path = tmp_path / "status.csv"
    with path.open() as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        if row["source"] == "tw_margin":
            row["pending_dates"] = "2026-11-20"
    market.write_csv(path, market.STATUS, rows)
    seen = []
    for _ in range(3):
        code = market.daily(tmp_path, NOW, getter())
        s = read_status(tmp_path)["tw_margin"]
        seen.append((code, s["result"], s["observed_date"], s["expected_date"]))
    assert seen[0][1] == "STALE"
    assert seen[0] == seen[1] == seen[2] and seen[0][0] == 1
