"""補抓之後重新判定每日資料，並決定這次工作要不要算失敗。

2026-12-24 上市法人第一次請求逾時，同一輪一分鐘後補抓到了，狀態檔卻仍寫 FAIL，工作也標成失敗。
fetch_market.py 現在只把「哪些來源沒過」交出來，由這一步在補抓之後決定：
預期交易日那一列真的是這一輪補進檔案的，才改成 OK 並註明第一次沒成功的原因；其餘一律維持原判定並以非零結束。
只看 r6_backfill 會補抓的來源（PAGES），其他來源的失敗不受影響。
"""
import csv
import datetime as dt
import os

if __package__:
    from . import fetch_market as market
    from .r6_backfill import PAGES
else:
    import fetch_market as market
    from r6_backfill import PAGES


def recovered_row(out, row):
    """這一輪補抓到、而且驗證得過的預期交易日那一列；不成立就丟 ValueError 說明原因。"""
    name = row["source"]
    if not int(row["backfill_added"] or 0):
        raise ValueError("這一輪沒有補到任何一天")
    day = dt.date.fromisoformat(row["expected_date"])
    rows = market.read_series(out, name)
    waiting = [d for d in (row["pending_dates"] or "").split() if dt.date.fromisoformat(d) not in rows]
    if day not in rows or waiting:
        raise ValueError(f"仍然缺 {' '.join(waiting) or day}")
    new = rows[day]
    for column in market.COLUMNS[name]:
        market.number(new[column])
    market.check_values(name, rows, {day: new})
    if new["source_url"] != market.endpoint(name, day, day):
        raise ValueError(f"{day} 那一列不是來自當天的官方網址")
    if dt.datetime.fromisoformat(new["fetched_utc"]) < dt.datetime.fromisoformat(row["fetched_utc"]):
        raise ValueError(f"{day} 那一列不是這一輪抓到的")
    return new


def recheck(out, blocking):
    """blocking：fetch_market.py 判定會讓工作失敗的來源。回傳補抓後仍然不行的來源。"""
    with (out / "status.csv").open(encoding="utf-8", newline="") as handle:
        status = {r["source"]: r for r in csv.DictReader(handle)}
    absent = sorted(set(market.COLUMNS) - set(status))
    if absent:
        raise ValueError(f"status.csv 缺少來源 {absent}")
    with (out / "freshness.csv").open(encoding="utf-8", newline="") as handle:
        note = next(csv.DictReader(handle))["note"].split(" / ")
    recovered = []
    for name, row in status.items():
        if name not in PAGES or row["result"] not in ("FAIL", "STALE", "WAITING"):
            continue
        try:
            new = recovered_row(out, row)
            at = note.index(f"{name}={row['result']}")
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            print(f"{name} 維持 {row['result']}：{exc}")
            continue
        note[at] = f"{name}=OK（第一次抓取沒成功，同一輪補抓後已有 {row['expected_date']} 的資料）"
        row.update(result="OK", data_date=row["expected_date"], observed_date=row["expected_date"], fresh="yes",
                   stale_kept="no", source_url=new["source_url"], fetched_utc=new["fetched_utc"], pending_dates="",
                   error=f"同一輪補抓成功；第一次沒成功的原因：{row['error']}")
        recovered.append(name)
        print(f"::notice::{note[at]}")
    if recovered:
        market.write_csv(out / "status.csv", market.STATUS, status.values())
        market.write_csv(out / "freshness.csv", ("checked_utc", "verdict", "note"),
                         [dict(checked_utc=market.utc_stamp(), verdict=market.overall(status), note=" / ".join(note))])
    # 台股來源沒有寬限，直接再看一次狀態檔；FRED 的寬限與重複警示只有 fetch_market.py 知道，照它交出來的名單。
    still = {n for n, r in status.items() if r["result"] == "FAIL" or (r["result"] == "STALE" and n not in market.FRED)}
    return sorted(still | set(blocking) - set(recovered))


def main():
    first = os.environ.get("BLOCKING", "").split()   # 沒有來源要處理時是 none；空白代表判定沒有傳過來
    if not first:
        print("::error::沒有收到第一次抓取的判定，不能當成沒事")
        return 1
    left = recheck(market.OUT, [n for n in first if n != "none"])
    if left:
        print("::error::補抓之後仍然沒有當天資料: " + " ".join(left))
    return 1 if left else 0


if __name__ == "__main__":
    raise SystemExit(main())
