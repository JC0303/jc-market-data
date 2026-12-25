"""第一次抓取逾時、同一輪補抓成功，不該再報失敗（2026-12-25）。

實際發生的事：2026-12-24 17:26 UTC 上市法人（BFI82U）逾時一次，一分鐘後同一輪的補抓拿到 12/24 那一列，
但 status.csv、freshness.csv 仍寫 FAIL，整個工作也標成失敗、寄出失敗信。
這裡照 market.yml 寫的步驟順序整輪跑一次；補不到、補到的不是當天、或檔案壞掉，都必須照舊失敗。
"""
import csv
import datetime as dt
import importlib
import re
import sys
from pathlib import Path

import pytest
import requests

from scripts import fetch_market as market
from scripts import gap_log, r6_backfill
from tests.test_market import DAY, NOW, fixture, getter, read_status

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/market.yml").read_text(encoding="utf-8")
TIMEOUT = requests.ReadTimeout("Read timed out. (read timeout=35)")
NAME = "tw_institution"


@pytest.fixture
def job(tmp_path, monkeypatch):
    out = tmp_path / "market"
    out.mkdir()
    log = tmp_path / "gap.csv"
    sources = getter()
    expected = market.expected_date
    monkeypatch.setattr(market, "OUT", out)
    monkeypatch.setattr(market, "expected_date", lambda name, now: expected(name, NOW))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    monkeypatch.setattr(r6_backfill, "session_getter", lambda name, client: market.download)

    # 除了預期交易日，其他日子都已經有資料，和 12/24 那天一樣只差當天。
    index, _ = sources(market.endpoint("tw_index", DAY, DAY))
    calendar = [d for d in market.parse_exchange("tw_index", index) if d < DAY]
    for name in r6_backfill.PAGES:
        body, stamp = sources(market.endpoint(name, DAY, DAY))
        parsed = market.parse_futures(body) if name == "tx_oi" else market.parse_exchange(name, body)
        market.save_series(out, name, {}, {d: dict(
            date=d.isoformat(), **dict(zip(market.COLUMNS[name], parsed[DAY])),
            source_url=market.endpoint(name, d, d), fetched_utc=stamp) for d in calendar})
    market.write_csv(log, gap_log.FIELDS, [dict(
        dict.fromkeys(gap_log.FIELDS, ""), week_start="2026-11-16", source=name, stalled_runs="0",
        missing_tw_sessions="15" if name.startswith("otc_") else "0") for name in gap_log.SOURCES])

    def run(failures, damage=None, changes=None):
        """failures：{來源: 前幾次請求失敗}。回傳每個步驟的結束碼，任何一個不是 0 整個工作就是失敗。"""
        left = dict(failures)

        def download(target, url, *args):
            for name in left:
                if left[name] and url.split("?")[0] == market.endpoint(name, DAY, DAY).split("?")[0]:
                    left[name] -= 1
                    raise TIMEOUT
            return getter(changes)(url)[0], market.utc_stamp()

        monkeypatch.setattr(market, "_download", download)
        (tmp_path / "output").write_text("")
        codes = {}
        for script, args in re.findall(r"python scripts/(\w+)\.py *([^|\n]*)", WORKFLOW):
            if script == "check_public":
                continue
            monkeypatch.setattr(sys, "argv", [script, *args.split()])
            outputs = dict(line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines())
            if "blocking" in outputs:
                monkeypatch.setenv("BLOCKING", outputs["blocking"])
            if script == "r6_backfill":
                codes[script] = r6_backfill.trickle(out, tmp_path / "diagnosis.md") or 0
                if damage:
                    damage(out)
            elif script == "gap_log":
                codes[script] = gap_log.main(out, log) or 0
            else:
                codes[script] = importlib.import_module(f"scripts.{script}").main()
        return codes
    run.out = out
    return run


def fresh(out):
    with (out / "freshness.csv").open(encoding="utf-8") as f:
        return next(csv.DictReader(f))


def rewrite(out, change):
    """改掉補抓剛存下的當天那一列。"""
    rows = market.read_series(out, NAME)
    change(rows)
    market.write_csv(out / f"{NAME}.csv", ("date", *market.COLUMNS[NAME], "source_url", "fetched_utc"), rows.values())


def test_a_timeout_filled_by_the_backfill_is_ok_with_a_note(job):
    codes = job({NAME: 1})
    row = read_status(job.out)[NAME]
    assert row["backfill_added"] == "1" and DAY in market.read_series(job.out, NAME)
    assert not any(codes.values()), codes
    assert (row["result"], row["data_date"], row["observed_date"], row["fresh"], row["stale_kept"]) == (
        "OK", "2026-11-23", "2026-11-23", "yes", "no")
    assert "補抓" in row["error"] and "Read timed out" in row["error"]
    note = fresh(job.out)
    assert note["verdict"] == "OK" and NAME in note["note"] and "補抓" in note["note"] and "FAIL" not in note["note"]


def test_a_day_that_is_still_missing_keeps_failing(job):
    codes = job({NAME: 2})
    assert DAY not in market.read_series(job.out, NAME)
    assert any(codes.values())
    assert read_status(job.out)[NAME]["result"] == "FAIL" and fresh(job.out)["verdict"] == "FAIL"


def test_one_recovered_source_does_not_hide_another_failure(job):
    codes = job({NAME: 1, "otc_institution": 1})     # 上櫃沒有補抓
    status = read_status(job.out)
    assert any(codes.values())
    assert (status[NAME]["result"], status["otc_institution"]["result"]) == ("OK", "FAIL")
    note = fresh(job.out)
    assert note["verdict"] == "FAIL" and "otc_institution=FAIL" in note["note"] and f"{NAME}=FAIL" not in note["note"]


@pytest.mark.parametrize("change", [
    lambda rows: rows.pop(DAY),
    lambda rows: rows[DAY].update(total_net_twd=""),
    lambda rows: rows[DAY].update(total_net_twd="nan"),
    lambda rows: rows[DAY].update(fetched_utc="2026-11-22T11:00:00+00:00"),
    lambda rows: rows[DAY].update(source_url=market.endpoint(NAME, DAY - dt.timedelta(days=3), DAY)),
], ids=["row gone", "blank", "nan", "fetched before the failure", "another day's page"])
def test_a_row_that_does_not_hold_up_is_not_called_ok(job, change):
    codes = job({NAME: 1}, damage=lambda out: rewrite(out, change))
    assert any(codes.values())
    assert read_status(job.out)[NAME]["result"] == "FAIL" and fresh(job.out)["verdict"] == "FAIL"


def test_an_older_unpublished_margin_day_keeps_the_source_open(job):
    def older_day_waits(out):
        status = read_status(out)
        status["tw_margin"]["pending_dates"] = "2026-11-19"
        market.write_csv(out / "status.csv", market.STATUS, status.values())
        rows = market.read_series(out, "tw_margin")
        rows.pop(dt.date(2026, 11, 19))
        market.write_csv(out / "tw_margin.csv", ("date", *market.COLUMNS["tw_margin"], "source_url", "fetched_utc"),
                         rows.values())
    codes = job({"tw_margin": 1}, damage=older_day_waits)
    assert any(codes.values()) and read_status(job.out)["tw_margin"]["result"] == "FAIL"


def test_a_clean_run_is_unchanged(job):
    assert not any(job({}).values())
    assert {r["result"] for r in read_status(job.out).values()} <= {"OK", "NORMAL_LAG"}
    assert "補抓" not in fresh(job.out)["note"]


def test_a_long_fred_lag_still_fails_beside_a_recovered_source(job):
    old = fixture("SP500").split(b"2026-11-13")[0]      # 落後 6 個交易日，超過寬限
    codes = job({NAME: 1}, changes={"SP500": old})
    status = read_status(job.out)
    assert any(codes.values())
    assert (status[NAME]["result"], status["SP500"]["result"]) == ("OK", "STALE")
    assert fresh(job.out)["verdict"] == "STALE"


def edit_status(out, change):
    status = read_status(out)
    change(status)
    market.write_csv(out / "status.csv", market.STATUS, status.values())


def test_a_row_the_backfill_did_not_add_is_not_accepted(job):
    codes = job({NAME: 1}, damage=lambda out: edit_status(out, lambda s: s[NAME].update(backfill_added="0")))
    assert any(codes.values()) and read_status(job.out)[NAME]["result"] == "FAIL"


def test_a_source_that_vanished_from_the_status_file_is_an_error(job):
    with pytest.raises(ValueError, match="缺少來源"):
        job({}, damage=lambda out: edit_status(out, lambda s: s.pop("otc_margin")))


def test_an_impossible_margin_value_is_not_accepted(job):
    def ten_times(out):
        rows = market.read_series(out, "tw_margin")
        rows[DAY]["financing_units"] = str(int(rows[DAY]["financing_units"]) * 10)
        market.write_csv(out / "tw_margin.csv", ("date", *market.COLUMNS["tw_margin"], "source_url", "fetched_utc"),
                         rows.values())
    codes = job({"tw_margin": 1}, damage=ten_times)
    assert any(codes.values()) and read_status(job.out)["tw_margin"]["result"] == "FAIL"


def test_a_failure_in_the_status_file_counts_even_if_the_first_step_did_not_list_it(job):
    from scripts import recheck
    job({"otc_margin": 1})
    assert recheck.recheck(job.out, []) == ["otc_margin"]


@pytest.mark.parametrize("value", [None, ""])      # GitHub 把沒有的輸出傳成空字串
def test_without_the_first_verdict_the_recheck_fails(monkeypatch, value):
    from scripts import recheck
    monkeypatch.delenv("BLOCKING", raising=False)
    if value is not None:
        monkeypatch.setenv("BLOCKING", value)
    assert recheck.main() == 1


def test_the_workflow_rechecks_after_the_backfill_and_before_the_commit():
    order = [WORKFLOW.index(f"scripts/{step}") for step in (
        "fetch_market.py --verdict-after-backfill", "r6_backfill.py --trickle", "recheck.py", "gap_log.py", "check_public.py")]
    assert order == sorted(order)
    assert "BLOCKING: ${{ steps.fetch.outputs.blocking }}" in WORKFLOW and "run: python scripts/recheck.py\n" in WORKFLOW
    assert "continue-on-error" not in WORKFLOW
