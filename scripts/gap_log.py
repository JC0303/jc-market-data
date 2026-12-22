"""每週一列，記錄台灣法人、信用交易與台指期的歷史缺日數。

2026-11-25 起原本要人每週記一次，結果 20 天沒有人記，所以改由 market.yml 在每次涓流回補後自動寫。
同一週重跑會更新同一列，留下的是該週最後一次成功寫入的狀態。整週沒有紀錄時補一列「量不到」，不填數字。
輸出 results/market_gap_weekly.csv。自動寫入的列，資料 commit 就是該列最後一次更動所在的 commit；
2026-11-23 到 2026-12-21 五週是事後從當時已提交的 status.csv 重播，資料 commit 要看 status.csv 的歷史。

缺日數以加權／櫃買指數的日期為日曆。指數當天沒更新時日曆不會變長，缺日數不可信，一樣算量不到。
出現新缺日（該週內持續顯示，直到缺日數下降）、讀不到缺日數、或回補連續 3 次以上沒成功時，
在 freshness.csv 的 note 加上 FAIL 說明。verdict 不變：它只判斷當日資料新不新鮮。
"""
import csv
import datetime as dt
from pathlib import Path

if __package__:
    from .fetch_market import OUT, write_csv
    from .market_sources import DAILY, INDEX
    from .r6_backfill import PAGES
else:
    from fetch_market import OUT, write_csv
    from market_sources import DAILY, INDEX
    from r6_backfill import PAGES

LOG = OUT.parents[1] / "results/market_gap_weekly.csv"
SOURCES = (*DAILY, "tx_oi")
FIELDS = ("week_start", "source", "source_result", "observed_date", "checked_utc", "missing_tw_sessions",
          "change_from_last", "backfill_result", "backfill_attempted", "backfill_added", "stalled_runs",
          "alert", "note")
WEEK = dt.timedelta(days=7)
NOT_MEASURED = "量不到：這一週沒有成功寫入的紀錄（沒有執行，或整週休市）"
STALL_ALERT = 3


def monday(text):
    day = dt.date.fromisoformat(text)
    return day - dt.timedelta(days=day.weekday())


def last_measured(rows):
    return next((int(r["missing_tw_sessions"]) for r in reversed(rows) if r["missing_tw_sessions"] != ""), None)


def record_source(rows, status, calendar):
    """rows：同一來源、依週排序的既有紀錄。calendar：對應指數在狀態檔的那一列。"""
    name, week = status["source"], monday(status["expected_date"])
    if rows and week < monday(rows[-1]["week_start"]):
        raise ValueError(f"{name} 狀態檔的週次 {week} 早於已有紀錄 {rows[-1]['week_start']}")
    text = status.get("missing_tw_sessions") or ""
    if text and int(text) < 0:
        raise ValueError(f"{name} 缺日數是負的 {text}")
    problem = ""
    if not text:
        problem = "狀態檔沒有缺日數"
    elif calendar["result"] not in ("OK", "HOLIDAY_SUSPECT"):
        problem = f"指數日曆沒有更新（{calendar['source']}={calendar['result']}），缺日數不可信"
    missing = None if problem else int(text)
    same_week = bool(rows) and rows[-1]["week_start"] == week.isoformat()

    backfill = status.get("backfill_result") or ""
    stalled = int(rows[-1]["stalled_runs"] or 0) if rows else 0
    if name in PAGES:  # 沒有結果代表回補那一步中途壞掉，和 FAIL 一樣算沒成功
        stalled = stalled + 1 if backfill in ("FAIL", "") else 0

    before = last_measured(rows)
    hole = rows[-1]["alert"] if same_week else ""
    if missing is not None and before is not None:
        if missing > before and status["result"] != "WAITING":
            # 只看補完後的淨增加：回補還在前進時，新缺日會排進去補，不需要警示。
            hole = f"{name} 歷史缺日由 {before} 天增加到 {missing} 天（{status['expected_date']}）"
        elif missing == 0 or missing < before:
            hole = ""
    alerts = [hole] if hole else []
    if not text:
        alerts.append(f"{name} 讀不到歷史缺日數")
    if stalled >= STALL_ALERT:
        alerts.append(f"{name} 歷史回補連續 {stalled} 次沒成功")

    if same_week and problem and rows[-1]["missing_tw_sessions"] != "":
        # 本週已有實測值，這次量不到就保留，只更新連續沒成功的次數。
        return [*rows[:-1], {**rows[-1], "stalled_runs": str(stalled)}], alerts

    earlier = rows[:-1] if same_week else list(rows)
    while earlier and monday(earlier[-1]["week_start"]) + WEEK < week:
        skipped = monday(earlier[-1]["week_start"]) + WEEK
        earlier.append({**dict.fromkeys(FIELDS, ""), "week_start": skipped.isoformat(), "source": name,
                        "note": NOT_MEASURED})
    base = last_measured(earlier)
    note = " / ".join(filter(None, (f"量不到：{problem}" if problem else "", status.get("backfill_error"))))
    row = dict(week_start=week.isoformat(), source=name, source_result=status["result"],
               observed_date=status.get("observed_date") or "", checked_utc=status["fetched_utc"],
               missing_tw_sessions="" if missing is None else str(missing),
               change_from_last="" if missing is None or base is None else str(missing - base),
               backfill_result=backfill, backfill_attempted=status.get("backfill_attempted") or "",
               backfill_added=status.get("backfill_added") or "", stalled_runs=str(stalled), alert=hole, note=note)
    return [*earlier, row], alerts


def record(rows, status):
    """把一次 status.csv 的內容併入紀錄。"""
    current = {r.get("source"): r for r in status}
    absent = [name for name in (*INDEX, *SOURCES) if name not in current]
    if absent:
        raise ValueError(f"status.csv 缺少來源 {absent}")
    result, alerts = [], []
    for name in SOURCES:
        calendar = current["otc_index" if name.startswith("otc_") else "tw_index"]
        updated, raised = record_source([r for r in rows if r["source"] == name], current[name], calendar)
        result += updated
        alerts += raised
    return sorted(result, key=lambda r: (r["week_start"], SOURCES.index(r["source"]))), alerts


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def read_log(path):
    """檔案不見、缺列、重複或週次不連續都要停下來，不可以默默重新開始。"""
    rows = read_csv(path)
    if not rows or tuple(rows[0]) != FIELDS:
        raise ValueError(f"{path.name} 是空的或欄位不符")
    first = monday(rows[0]["week_start"])
    expected = [((first + WEEK * (i // len(SOURCES))).isoformat(), SOURCES[i % len(SOURCES)]) for i in range(len(rows))]
    if len(rows) % len(SOURCES) or [(r["week_start"], r["source"]) for r in rows] != expected:
        raise ValueError(f"{path.name} 的週次或來源不連續，請從 git 歷史還原")
    return rows


def main(out=OUT, log=LOG):
    rows, alerts = record(read_log(log), read_csv(out / "status.csv"))
    for alert in alerts:
        print(f"::warning::{alert}")
    if alerts:
        # 先寫警示再存紀錄：警示寫不進去時紀錄也不更新，下一次還會再報。
        fresh = read_csv(out / "freshness.csv")
        if not fresh:
            raise ValueError("freshness.csv 沒有內容，警示寫不進去")
        fresh[-1]["note"] = " / ".join(filter(None, (fresh[-1]["note"], "歷史缺日 FAIL：" + "；".join(alerts))))
        write_csv(out / "freshness.csv", tuple(fresh[-1]), fresh)
    write_csv(log, FIELDS, rows)
    print(f"每週缺日紀錄已更新，共 {len(rows)} 列")


if __name__ == "__main__":
    main()
