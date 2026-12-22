"""每週缺日紀錄：2026-11-25 說好每週記一次，之後 20 天沒有人記。改由既有的每日工作自動寫。"""
import csv
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def log_module():
    from scripts import gap_log
    return gap_log


def status_row(source, missing, expected="2026-12-07", backfill="OK", observed=None, result="OK", **extra):
    return dict(source=source, result=result, expected_date=expected, observed_date=expected if observed is None else observed,
                fetched_utc=f"{expected}T12:00:00+00:00", missing_tw_sessions=str(missing),
                backfill_result=backfill, backfill_attempted="20", backfill_added=extra.pop("added", "0"), backfill_error="", **extra)


def snap(expected, margin, backfill="OK", index="OK", **extra):
    return [status_row(name, "", expected, "", result=index) for name in ("tw_index", "otc_index")] + [
        status_row(name, 0, expected) for name in ("tw_institution", "otc_institution", "otc_margin", "tx_oi")] + [
        status_row("tw_margin", margin, expected, backfill, **extra)]


def margin(rows):
    return [r for r in rows if r["source"] == "tw_margin"]


def test_market_workflow_writes_the_weekly_log_without_a_new_schedule():
    text = (ROOT / ".github/workflows/market.yml").read_text(encoding="utf-8")
    assert "python scripts/gap_log.py" in text, "沒有任何自動步驟會記錄每週缺日"
    assert text.index("r6_backfill.py --trickle") < text.index("gap_log.py") < text.index("git add -- data/market")
    assert "git add -- results/market_gap_weekly.csv" in text
    assert text.count("cron:") == 1 and "'40 10 * * 1-5'" in text


def test_one_row_per_week_holding_the_last_run_and_the_weekly_change():
    g = log_module()
    rows, _ = g.record([], snap("2026-12-07", 370))
    rows, _ = g.record(rows, snap("2026-12-11", 250))
    rows, alerts = g.record(rows, snap("2026-12-14", 230))
    got = margin(rows)
    assert [(r["week_start"], r["missing_tw_sessions"], r["change_from_last"]) for r in got] == [
        ("2026-12-07", "250", ""), ("2026-12-14", "230", "-20")]
    rows, _ = g.record(rows, snap("2026-12-18", 130))
    assert margin(rows)[-1]["change_from_last"] == "-120" and not alerts


def test_skipped_week_is_written_as_not_measured_not_filled():
    g = log_module()
    rows, _ = g.record([], snap("2026-12-04", 390))
    rows, _ = g.record(rows, snap("2026-12-14", 230))
    gap = margin(rows)[1]
    assert gap["week_start"] == "2026-12-07" and gap["missing_tw_sessions"] == "" and "量不到" in gap["note"]
    assert margin(rows)[2]["change_from_last"] == "-160"


def test_blank_count_is_an_alert_and_keeps_the_measured_value():
    g = log_module()
    rows, _ = g.record([], snap("2026-12-14", 230))
    rows, alerts = g.record(rows, snap("2026-12-15", ""))
    assert margin(rows)[-1]["missing_tw_sessions"] == "230" and margin(rows)[-1]["observed_date"] == "2026-12-14"
    assert alerts and "tw_margin" in alerts[0]
    rows, _ = g.record([], snap("2026-12-14", ""))
    assert margin(rows)[-1]["missing_tw_sessions"] == "" and "量不到" in margin(rows)[-1]["note"]


def test_index_outage_is_not_measured_instead_of_a_frozen_count():
    # 審查 2026-12-22：指數也抓不到時日曆不會變長，缺日數停在舊值，看起來像「0 變化」。
    g = log_module()
    rows, _ = g.record([], snap("2026-12-24", 90))
    rows, _ = g.record(rows, snap("2026-12-28", 90, index="FAIL", result="FAIL", observed=""))
    last = margin(rows)[-1]
    assert last["week_start"] == "2026-12-28" and last["missing_tw_sessions"] == "" and "量不到" in last["note"]
    rows, _ = g.record(rows, snap("2026-12-29", 71, added="20"))
    rows, _ = g.record(rows, snap("2026-12-30", 71, index="STALE", result="FAIL", observed=""))
    assert margin(rows)[-1]["missing_tw_sessions"] == "71" and margin(rows)[-1]["observed_date"] == "2026-12-29"


def test_new_hole_stays_visible_for_the_week_even_after_a_rerun():
    g = log_module()
    rows, _ = g.record([], snap("2026-12-14", 0))
    rows, alerts = g.record(rows, snap("2026-12-15", 1))
    assert len(alerts) == 1 and "tw_margin" in alerts[0]
    rows, alerts = g.record(rows, snap("2026-12-15", 1))
    assert len(alerts) == 1
    rows, alerts = g.record(rows, snap("2026-12-16", 0, added="1"))
    assert alerts == []
    rows, alerts = g.record(rows, snap("2026-12-17", 2))
    rows, alerts = g.record(rows, snap("2026-12-21", 2))
    assert alerts == []


def test_hole_filled_in_the_same_run_or_not_yet_published_is_not_an_alert():
    g = log_module()
    rows, _ = g.record([], snap("2026-12-14", 17))
    _, alerts = g.record(rows, snap("2026-12-15", 17, added="1"))
    assert alerts == []
    _, alerts = g.record(rows, snap("2026-12-15", 18, result="WAITING"))
    assert alerts == [], "當日餘額還沒公布不是新缺日"


def test_stopped_or_crashed_backfill_is_reported_from_the_third_run():
    g = log_module()
    for broken in ("FAIL", ""):
        rows, seen = [], []
        for day in ("14", "15", "16", "17"):
            rows, alerts = g.record(rows, snap(f"2026-12-{day}", 100, broken))
            seen.append(len(alerts))
        assert seen == [0, 0, 1, 1]
        rows, alerts = g.record(rows, snap("2026-12-18", 80, "OK", added="20"))
        assert margin(rows)[-1]["stalled_runs"] == "0" and alerts == []


def test_negative_count_is_an_error():
    g = log_module()
    with pytest.raises(ValueError):
        g.record([], snap("2026-12-14", -5))


def test_missing_source_or_empty_status_is_an_error():
    g = log_module()
    with pytest.raises(ValueError):
        g.record([], [])
    with pytest.raises(ValueError):
        g.record([], [r for r in snap("2026-12-14", 1) if r["source"] != "tx_oi"])


def write_status(folder, rows):
    with (folder / "status.csv").open("w", encoding="utf-8", newline="") as handle:
        w = csv.DictWriter(handle, rows[0].keys())
        w.writeheader()
        w.writerows(rows)


def start_log(g, path, rows):
    g.write_csv(path, g.FIELDS, g.record([], rows)[0])


def test_alert_reaches_the_freshness_note_and_keeps_the_verdict(tmp_path):
    g = log_module()
    (tmp_path / "freshness.csv").write_text("checked_utc,verdict,note\n2026-12-15T12:00:00+00:00,OK,DFF=NORMAL_LAG\n",
                                            encoding="utf-8")
    log = tmp_path / "log.csv"
    start_log(g, log, snap("2026-12-11", 0))
    write_status(tmp_path, snap("2026-12-14", 0))
    g.main(tmp_path, log)
    assert "FAIL" not in (tmp_path / "freshness.csv").read_text(encoding="utf-8")
    write_status(tmp_path, snap("2026-12-15", 2))
    g.main(tmp_path, log)
    row = next(csv.DictReader((tmp_path / "freshness.csv").open(encoding="utf-8")))
    assert row["verdict"] == "OK" and row["note"].startswith("DFF=NORMAL_LAG / ") and "FAIL" in row["note"]


def test_unwritable_alert_does_not_save_the_log_first(tmp_path):
    g = log_module()
    log = tmp_path / "log.csv"
    start_log(g, log, snap("2026-12-14", 0))
    before = log.read_bytes()
    write_status(tmp_path, snap("2026-12-15", 2))
    for content in (None, "checked_utc,verdict,note\n"):
        if content is not None:
            (tmp_path / "freshness.csv").write_text(content, encoding="utf-8")
        with pytest.raises((OSError, ValueError)):
            g.main(tmp_path, log)
        assert log.read_bytes() == before


def test_damaged_log_stops_instead_of_starting_over(tmp_path):
    g = log_module()
    log = tmp_path / "log.csv"
    with pytest.raises(OSError):
        g.read_log(log)
    log.write_text("", encoding="utf-8")
    with pytest.raises(ValueError):
        g.read_log(log)
    rows = []
    for day in ("2026-12-04", "2026-12-11", "2026-12-18"):
        rows, _ = g.record(rows, snap(day, 0))
    for damaged in (rows[::-1], rows[:5] + rows[10:], rows[:-1], rows + rows[-5:]):
        g.write_csv(log, g.FIELDS, damaged)
        with pytest.raises(ValueError):
            g.read_log(log)
    g.write_csv(log, g.FIELDS, rows)
    assert g.read_log(log) == rows
