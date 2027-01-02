"""官方市場統計。每日只合併通過驗證的資料，歷史模式逐個官方回應核對。"""
import argparse
import calendar
import csv
import datetime as dt
import io
import json
import os
import tempfile
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

import requests
import holidays
from functools import lru_cache

if __package__:
    from .market_sources import COLUMNS, DAILY, FRED, FRED_FAIL_AFTER, FRED_GRACE, INDEX, endpoint
    from . import run_marker, tw_calendar
    from .fetch_tw import TPE, expected_trading_day
else:
    from market_sources import COLUMNS, DAILY, FRED, FRED_FAIL_AFTER, FRED_GRACE, INDEX, endpoint
    import run_marker
    import tw_calendar
    from fetch_tw import TPE, expected_trading_day

OUT = Path(__file__).resolve().parents[1] / "data/market"
STATUS = ("source", "result", "data_date", "observed_date", "expected_date", "fresh", "stale_kept",
          "source_url", "fetched_utc", "error", "history_start", "history_rows", "missing_tw_sessions", "pending_dates",
          "backfill_result", "backfill_attempted", "backfill_added", "backfill_error")


def number(value):
    try:
        result = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation as exc:
        raise ValueError(f"數值欄無效 {value!r}") from exc
    if not result.is_finite():
        raise ValueError(f"非有限數值 {value!r}")
    return result


class EmptyTable(ValueError):
    """官方正常回應，但指定期間沒有任何資料（例如當月第一個平日就是假日）。"""


def table_rows(fields, records, required):
    if not records and fields and not set(required) - set(fields):
        raise EmptyTable("空表")
    if not records or not fields or len(set(fields)) != len(fields) or set(required) - set(fields):
        raise ValueError(f"空表或缺少必要欄位 {sorted(set(required) - set(fields or []))}")
    return [dict(zip(fields, row, strict=True)) for row in records]


def roc_day(s):
    y, m, d = map(int, s.split("/"))
    return dt.date(y + 1911, m, d)


def insert(rows, day, values):
    if day in rows:
        raise ValueError(f"重複觀測 {day}")
    rows[day] = tuple(number(v) for v in values)


def parse_indices(name, table):
    otc = name == "otc_index"
    close, change, amount = (("櫃買指數", "漲/跌", "金額（仟元）") if otc else
                             ("發行量加權股價指數", "漲跌點數", "成交金額"))
    rows = {}
    for row in table_rows(table["fields"], table["data"], ("日期", close, change, amount)):
        insert(rows, roc_day(row["日期"]), (row[close], row[change], number(row[amount]) * (1000 if otc else 1)))
    return rows


def categories(table, key, column):
    rows = table_rows(table["fields"], table["data"], (key, column))
    values = {r[key].strip(): number(r[column]) for r in rows}
    if len(rows) != len(values):
        raise ValueError("分類重複")
    return values


def institutions(name, table):
    if name == "tw_institution":
        v = categories(table, "單位名稱", "買賣差額")
        return (v["自營商(自行買賣)"] + v["自營商(避險)"], v["投信"],
                v["外資及陸資(不含外資自營商)"], v["合計"])
    v = categories(table, "單位名稱", "買賣超(元)")
    # 自營商合計已包含外資自營商，三類並列時排除重複。
    return v["自營商合計"], v["投信"], v["外資及陸資(不含自營商)"], v["三大法人合計*"]


def margin(name, table):
    if name == "tw_margin":
        v = categories(table, "項目", "今日餘額")
        return v["融資(交易單位)"], v["融券(交易單位)"], v["融資金額(仟元)"]
    if not table["data"]:
        raise ValueError("上櫃融資融券回空表")
    rows = table_rows(table["fields"], table["summary"], ("名稱", "資餘額", "券餘額"))
    totals = {r["名稱"]: r for r in rows}
    if len(totals) != len(rows):
        raise ValueError("融資融券合計列重複")
    return totals["合計(張)"]["資餘額"], totals["合計(張)"]["券餘額"], totals["融資金(仟元)"]["資餘額"]


def parse_exchange(name, body):
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("交易所未回傳資料表物件")
    if str(payload.get("stat", "")).lower() != "ok":
        kind = EmptyTable if "沒有符合條件的資料" in str(payload.get("stat")) else ValueError
        raise kind(f"交易所狀態 {payload.get('stat')}")
    table = payload["tables"][0] if "tables" in payload else payload
    if name in INDEX:
        return parse_indices(name, table)
    day = dt.datetime.strptime(payload["date"], "%Y%m%d").date()
    if name.startswith("otc_") and roc_day(table["date"]) != day:
        raise ValueError("回應日期與表格日期不符")
    values = institutions(name, table) if name.endswith("institution") else margin(name, table)
    return {day: tuple(number(v) for v in values)}


def parse_futures(body):
    fields = ("多方未平倉口數", "空方未平倉口數", "多空未平倉口數淨額")
    try:
        text = body.decode("cp950")
    except UnicodeDecodeError as exc:
        raise ValueError(f"期交所回傳的不是 CSV（cp950 解碼失敗：{exc.reason}），可能是查詢範圍外的說明頁") from exc
    reader = csv.DictReader(io.StringIO(text))
    if set(("日期", "商品名稱", "身份別", *fields)) - set(reader.fieldnames or ()):
        raise ValueError("期貨 CSV 缺少必要欄位")
    days = {}
    for row in reader:
        if row["商品名稱"] != "臺股期貨":
            continue
        day = dt.datetime.strptime(row["日期"], "%Y/%m/%d").date()
        groups = days.setdefault(day, {})
        group = row["身份別"]
        if group in groups:
            raise ValueError(f"{day} 法人重複 {group}")
        groups[group] = tuple(number(row[field]) for field in fields)
    rows = {}
    for day, groups in days.items():
        labels = ("自營商", "投信", "外資及陸資")
        if set(groups) != set(labels):
            raise ValueError(f"{day} 三大法人不完整")
        rows[day] = sum((groups[label] for label in labels), ())
    if not rows:
        raise ValueError("臺股期貨回空表")
    return rows


def parse_fred(name, body):
    reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
    if reader.fieldnames != ["observation_date", name]:
        raise ValueError(f"FRED 欄名異常 {reader.fieldnames}")
    rows = {}
    for row in reader:
        if None in row or row[name] is None:
            raise ValueError("FRED CSV 欄數異常")
        day = dt.date.fromisoformat(row["observation_date"])
        if row[name] not in ("", "."):
            insert(rows, day, (row[name],))
    if not rows:
        raise ValueError("FRED 回空表或全部缺值")
    return rows


def utc_stamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


FRED_GRAPH = "https://fred.stlouisfed.org/graph/fredgraph.csv?"
FRED_API = "https://api.stlouisfed.org/fred/series/observations"


def fred_api_csv(name, body):
    """把官方 API 的 JSON 轉成與 fredgraph.csv 相同的兩欄格式，交給 parse_fred 做同一套驗證。"""
    lines = [f"observation_date,{name}"]
    for obs in json.loads(body)["observations"]:
        lines.append(f"{obs['date']},{obs['value']}")
    return ("\n".join(lines) + "\n").encode()


def download(url, client=requests, headers=None):
    """有 FRED_API_KEY 時改走 FRED 官方 API；公開檔案與錯誤訊息只記公開的 fredgraph 網址，不含金鑰。"""
    is_fred = url.startswith(FRED_GRAPH)
    key = os.environ.get("FRED_API_KEY", "").strip() if is_fred else ""
    if not key:
        return _download(url, url, None, is_fred, client, headers)
    query = dict(parse_qsl(urlsplit(url).query))
    params = dict(series_id=query["id"], observation_start=query["cosd"], file_type="json", api_key=key)
    try:
        body, stamp = _download(FRED_API, url, params, True, client, headers)
    except requests.RequestException as exc:
        # 只保留遮掉金鑰的訊息與回應狀態碼；原例外的 request 物件含金鑰網址，不往外傳。
        raise type(exc)(str(exc).replace(key, "***"), response=exc.response) from None
    return fred_api_csv(query["id"], body), stamp


def _download(target, url, params, is_fred, client, headers):
    for attempt in range(3):
        time.sleep(2)
        try:
            response = client.get(target, params=params, timeout=(10, 90 if is_fred else 35), allow_redirects=False,
                                  headers=headers or {"User-Agent": "jc-market-data public research"})
        except (requests.ReadTimeout, requests.ConnectTimeout):
            if not is_fred or attempt == 2:
                raise
            time.sleep(10 * (attempt + 1))
            continue
        except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
            # 2026-12-08 22:04 UTC: TWSE reset the connection once (ConnectionResetError 104);
            # a rerun 15 minutes later worked. Up to three tries, then the error stands.
            if attempt == 2:
                raise
            time.sleep(10 * (attempt + 1))
            continue
        if 500 <= response.status_code < 600 and attempt < 2:
            # 2026-12-02: TPEx's CDN returned 525 once and the next request worked.
            time.sleep(10 * (attempt + 1))
            continue
        if response.status_code not in (307, 429) or attempt == 2:
            break
        wait = response.headers.get("Retry-After", "")
        if wait and (not wait.isdigit() or int(wait) > 120):
            break
        time.sleep(max(5 * 2 ** attempt, int(wait or 0)))
    if response.status_code != 200:
        detail = ""
        if params:
            try:
                detail = " " + str(json.loads(response.content).get("error_message", ""))[:200]
            except (ValueError, AttributeError):
                pass
        raise requests.HTTPError(f"HTTP {response.status_code} at {url}{detail}", response=response)
    return response.content, utc_stamp()


def observations(name, start, end, getter=download):
    url = endpoint(name, start, end)
    body, stamp = getter(url)
    if name in FRED:
        rows = parse_fred(name, body)
    elif name == "tx_oi":
        rows = parse_futures(body)
    else:
        rows = parse_exchange(name, body)
    if name in DAILY and set(rows) != {start}:
        raise ValueError(f"要求 {start}，官方表日期 {sorted(rows)}")
    if name in INDEX and any(day.replace(day=1) != start.replace(day=1) for day in rows):
        raise ValueError(f"指數月份不符 {start:%Y-%m}")
    if name == "tx_oi" and any(not start <= day <= end for day in rows):
        raise ValueError("未平倉資料超出查詢區間")
    return {day: dict(date=day.isoformat(), **dict(zip(COLUMNS[name], vals, strict=True)),
                      source_url=url, fetched_utc=stamp)
            for day, vals in rows.items() if start <= day <= end}


@lru_cache(maxsize=16)
def closures(name, year):
    if name in ("SP500", "VIXCLS"):
        return holidays.financial_holidays("NYSE", years=year)
    # Federal Reserve Banks remain open Friday before a Saturday holiday.
    return {d for d in holidays.US(years=year) if not (
        d.weekday() == 4 and "observed" in holidays.US(years=year)[d].lower())}


def us_business(name, day):
    return day.weekday() < 5 and day not in closures(name, day.year)


def prior_session(name, day):
    while not us_business(name, day):
        day -= dt.timedelta(days=1)
    return day


def sessions_behind(name, observed, expected):
    """observed 之後、到 expected 為止（含）有幾個該系列的營業日。讀不懂日期時回傳 None。"""
    try:
        day, end = dt.date.fromisoformat(str(observed)), dt.date.fromisoformat(str(expected))
    except ValueError:
        return None
    count = 0
    while day < end:
        day += dt.timedelta(days=1)
        count += us_business(name, day)
    return count


def minor_fred_lag(status):
    """{名稱: 落後幾個交易日}：FRED 系列的 STALE，而且落後天數還在 FRED_FAIL_AFTER 以內。"""
    minor = {}
    for name, row in status.items():
        if name in FRED and row["result"] == "STALE":
            behind = sessions_behind(name, row["observed_date"], row["expected_date"])
            if behind is not None and behind <= FRED_FAIL_AFTER[name]:
                minor[name] = behind
    return minor


def expected_date(name, now):
    if name not in FRED:
        return expected_trading_day(now.astimezone(TPE))
    ny = now.astimezone(ZoneInfo("America/New_York"))
    cutoff = {"DFF": dt.time(9), "DEXTAUS": dt.time(16, 15)}.get(name, dt.time(19))
    day = ny.date() - dt.timedelta(days=ny.time() < cutoff)
    release = prior_session(name, day)
    if name == "DEXTAUS":
        monday = release - dt.timedelta(days=release.weekday())
        return prior_session(name, monday - dt.timedelta(days=1))
    if name == "DFF":
        return release - dt.timedelta(days=1)
    return release


def tolerated_date(name, now):
    local = now.astimezone(ZoneInfo("America/New_York"))
    day = local.date()
    for _ in range(FRED_GRACE[name]):
        day = prior_session(name, day - dt.timedelta(days=1))
    return expected_date(name, dt.datetime.combine(day, local.time(), local.tzinfo))


def read_series(out, name):
    path = out / f"{name}.csv"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        return {dt.date.fromisoformat(r["date"]): r for r in csv.DictReader(f)}


def write_csv(path, fields, rows):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8",
                                     newline="", delete=False) as handle:
        tmp = Path(handle.name)
        try:
            w = csv.DictWriter(handle, fields, lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    os.replace(tmp, path)


# 收盤價與匯率：和前一個觀測相比超過這個倍數就不是行情。美股 1987/10/19 單日 −20%，台股有 10% 漲跌幅。
MAX_STEP = {"tw_index": 1.25, "otc_index": 1.25, "SP500": 1.35, "DEXTAUS": 1.15,
            "tw_margin": 3, "otc_margin": 3}    # 融資餘額三年內單日最大變動 1.27 倍
STEP_COLUMN = {"tw_index": "close", "otc_index": "close",
               "tw_margin": "financing_units", "otc_margin": "financing_units"}
# 利率與波動率可以跳得很快，只擋不可能的數字（VIX 收盤歷史最高 82.69）。
BOUNDS = {"VIXCLS": (5, 150), "DGS10": (-2, 25), "DFF": (-1, 25)}


def check_values(name, rows, new):
    """新觀測的數字要說得過去才可以存（2026-12-22 壓力測試：整批放大 10 或 100 倍仍顯示 OK）。"""
    column = STEP_COLUMN.get(name, "value")
    if name in BOUNDS:
        low, high = BOUNDS[name]
        for day in new:
            if not low <= float(new[day][column]) <= high:
                raise ValueError(f"數值不合理 {day}: {new[day][column]}")
    if name in MAX_STEP:
        for day in new:
            if float(new[day][column]) <= 0:
                raise ValueError(f"數值不合理 {day}: {new[day][column]}")
            before = max((d for d in (*rows, *new) if d < day and (day - d).days <= 15), default=None)
            for other in (rows.get(day), new.get(before) or rows.get(before)):
                if other and not 1 / MAX_STEP[name] < float(new[day][column]) / float(other[column]) < MAX_STEP[name]:
                    raise ValueError(f"數值不合理 {day}: {new[day][column]}，前一筆 {other[column]}")


def save_series(out, name, rows, new):
    check_values(name, rows, new)
    rows.update(new)
    write_csv(out / f"{name}.csv", ("date", *COLUMNS[name], "source_url", "fetched_utc"),
              (rows[d] for d in sorted(rows)))


def daily(out, now, getter=download, history_problems=None, scheduled=None):
    """回傳結束碼：0 正常，1 有來源沒過。"""
    return 1 if collect(out, now, getter, history_problems, scheduled) else 0


def overall(status):
    results = {r["result"] for r in status.values()}
    return next(v for v in ("FAIL", "STALE", "HOLIDAY_SUSPECT", "OK") if v in results or v == "OK")


def collect(out, now, getter=download, history_problems=None, scheduled=None):
    """抓一輪並寫出狀態檔，回傳會讓工作失敗的來源。

    scheduled：這一輪是不是 GitHub 排程啟動的（預設讀 GITHUB_EVENT_NAME）。
    只有排程啟動的執行才會略過「已通報過的同一落後」；手動重跑不略過，
    這樣有人手動檢查「修好了沒」時，不會因為綠燈而誤以為資料已經新了。
    另一條規則和怎麼啟動無關：FRED 系列落後在 FRED_FAIL_AFTER 個交易日以內只記錄、不失敗
    （排程與手動都一樣；狀態檔與輸出仍寫 STALE 並留警告）。"""
    if scheduled is None:
        scheduled = os.environ.get("GITHUB_EVENT_NAME") == "schedule"
    out.mkdir(parents=True, exist_ok=True)
    run_marker.mark("market", out)      # 中途當掉時留下 INCOMPLETE，不會還寫著前一天的 OK（2027-01-02）
    pending = set()
    previous = {}
    unreadable_previous = False
    if (out / "status.csv").exists():
        with (out / "status.csv").open() as handle:
            for row in csv.DictReader(handle):
                if not row.get("source"):
                    unreadable_previous = True
                    continue
                previous[row["source"]] = row
                if row["source"] == "tw_margin":
                    pending.update(dt.date.fromisoformat(d) for d in (row.get("pending_dates") or "").split() if d)
        unreadable_previous = unreadable_previous or not previous
    status, index_days = {}, {}
    for name in COLUMNS:
        expected = expected_date(name, now)
        start = expected.replace(day=1)
        if name in FRED:
            start = expected - dt.timedelta(days=35)
        elif name in (*DAILY, "tx_oi"):
            start = index_days.get("tw" if name == "tx_oi" else name.split("_")[0], expected)
        path = out / f"{name}.csv"
        old = read_series(out, name)
        r = status[name] = dict(source=name, result="FAIL", data_date=max(old, default=""),
                                observed_date="", expected_date=expected, fresh="no",
                                stale_kept="yes" if path.exists() else "no",
                                source_url=endpoint(name, start, expected), fetched_utc=utc_stamp(), error="")
        if history_problems and name in history_problems:
            errors = history_problems[name]
            r["error"] = f"回補失敗 {len(errors)} 個請求；首筆 {errors[0]}"
            continue
        retry_errors = []
        if name == "tw_margin":
            # 指數日曆已經走過那天、而那天不是交易日，就不會有餘額可補；
            # 否則休市日會永遠留在待補名單，每天都報落後（2026-12-22 檢查發現）。
            calendar_days = read_series(out, "tw_index").keys()
            pending -= {d for d in pending if calendar_days and min(calendar_days) <= d < max(calendar_days)
                        and d not in calendar_days}
            for day in sorted(d for d in pending if d < expected):
                try:
                    recovered = observations(name, day, day, getter)
                    save_series(out, name, old, recovered)
                    pending.remove(day)
                except (ValueError, KeyError, TypeError, IndexError, AttributeError, csv.Error, requests.RequestException) as exc:
                    retry_errors.append(f"{day}: {exc}")
        try:
            end = now.astimezone(ZoneInfo("America/New_York")).date() if name in FRED else expected
            earlier = {}
            if name in INDEX and old and max(old) < start:
                # 跨月後補回上個月還沒收到的日子。指數是缺日的日曆，這裡漏掉就永遠不會被算成缺日。
                for first, last in months(max(old), start - dt.timedelta(days=1)):
                    earlier.update(observations(name, first, last, getter))
            try:
                new = observations(name, start, end, getter)
            except EmptyTable:
                # 當月還沒有交易日（1/1、3/1 休市）：用上個月剛抓到的最後一天當最新觀測，
                # 讓下面照平常的「預期日期還沒有資料」處理，而不是當成來源壞掉。
                if not (name in INDEX and earlier):
                    raise
                new = earlier
            if not new:
                raise ValueError("指定區間回空表")
            latest = max(new)
            new = {**earlier, **new}
            r.update(observed_date=latest, fetched_utc=new[latest]["fetched_utc"])
            if name in INDEX:
                index_days[name.split("_")[0]] = latest
            if name in FRED:
                save_series(out, name, old, new)
                r.update(data_date=max(old), stale_kept="no")
                if latest < expected:
                    result = "NORMAL_LAG" if latest >= tolerated_date(name, now) else "STALE"
                    r.update(result=result, error=f"最新觀測 {latest}，預期 {expected}")
                else:
                    r.update(result="OK", fresh="yes")
                continue
            if latest != expected:
                r.update(result="STALE", error=f"最新觀測 {latest}，預期 {expected}")
                continue
            save_series(out, name, old, new)
            r.update(result="OK", data_date=latest, fresh="yes", stale_kept="no")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, csv.Error, requests.RequestException) as exc:
            r["error"] = f"{type(exc).__name__}: {exc}"
            if (name == "tw_margin" and start == expected == now.astimezone(TPE).date()
                    and str(exc).rstrip("!！") == "交易所狀態 很抱歉，沒有符合條件的資料"):
                pending.add(expected)
                r.update(result="WAITING", error="證交所尚未發布當日餘額")
            if (name == "tx_oi" and "HTTP 403" in str(exc) and max(old, default=None) == expected
                    and not tw_calendar.is_session(now.astimezone(TPE).date())):
                # 期交所休市日一律拒絕查詢（12/25、1/1、1/2）；最後一個交易日的資料早就收到了，沒有缺。
                r.update(result="OK", observed_date=expected, fresh="yes", stale_kept="no",
                         error="今天休市，期交所拒絕查詢；最後一個交易日的資料已經有了")
        if name == "tw_margin":
            if r["result"] == "OK":
                pending.discard(expected)
            if retry_errors:
                if r["result"] in ("OK", "WAITING"):
                    r.update(result="STALE", fresh="no")
                r["error"] += " 補抓未完成 " + " / ".join(retry_errors)
            r["pending_dates"] = " ".join(map(str, sorted(pending)))
            r["data_date"] = max(old, default="")
    tw = [status[n] for n in COLUMNS if n not in FRED]
    holiday = all(r["result"] == "STALE" for r in tw) and len({r["observed_date"] for r in tw}) == 1
    # 只少一個交易日才可能是臨時休市；少兩個以上是來源停了（2027-01-02 審查：整週沒更新也顯示可能休市）。
    if holiday and tw_calendar.maybe_closed(tw[0]["observed_date"], tw[0]["expected_date"]):
        for r in tw:
            r["result"] = "HOLIDAY_SUSPECT"
    verdict = overall(status)
    calendars = {n: read_series(out, n).keys() for n in INDEX}
    for name, r in status.items():
        dates = read_series(out, name).keys()
        missing = ""
        if name in (*DAILY, "tx_oi"):
            calendar_name = "otc_index" if name.startswith("otc_") else "tw_index"
            if calendars[calendar_name]:
                missing = len(calendars[calendar_name] - dates)
        r.update(history_start=min(dates, default=""), history_rows=len(dates), missing_tw_sessions=missing)
    write_csv(out / "status.csv", STATUS, status.values())
    issues = " / ".join(f"{n}={r['result']}" for n, r in status.items() if r["result"] != "OK")
    repeated = already_reported(previous, status) if scheduled else []
    minor = minor_fred_lag(status)
    blocking = [n for n, r in status.items()
                if r["result"] in ("FAIL", "STALE") and n not in repeated and n not in minor]
    if minor:
        issues += " / FRED 短期落後，只記錄不讓工作失敗: " + " ".join(
            f"{n}（落後 {d} 個交易日，超過 {FRED_FAIL_AFTER[n]} 才失敗）" for n, d in minor.items())
        for name, behind in minor.items():
            print(f"::warning::{name} 落後 {behind} 個交易日（觀測 {status[name]['observed_date']}，預期 "
                  f"{status[name]['expected_date']}）；{FRED_FAIL_AFTER[name]} 個交易日以內只記錄")
    repeated = [n for n in repeated if n not in minor]
    if repeated:
        issues += " / 同一落後上一輪已通報，本次不重複警示: " + " ".join(repeated)
        for name in repeated:   # 綠燈的執行紀錄上仍然看得到
            print(f"::warning::{name} 仍然落後（觀測 {status[name]['observed_date']}，預期 "
                  f"{status[name]['expected_date']}）；同一落後已通報過，本次不讓工作失敗")
    if unreadable_previous:
        issues += " / 上一輪的 status.csv 讀不到或沒有內容，本輪當成第一次"
    write_csv(out / "freshness.csv", ("checked_utc", "verdict", "note"),
              [dict(checked_utc=utc_stamp(), verdict=verdict, note=issues)])
    print(verdict, issues)
    return blocking


def already_reported(previous, status):
    """FRED 系列這一輪的 STALE，如果和上一輪寫下的是同一個（觀測日、預期日都相同），回傳這些名稱。

    只影響這支工作要不要再失敗一次（＝再寄一封內容相同的失敗信）；status.csv 與 freshness.csv
    照樣寫 STALE。H.10 一週才發布一次，預期日整週不變，同一個落後會被每天重複通報。
    落後擴大（預期日往前）、觀測日改變、FAIL、上一輪不是 STALE、或上一輪的狀態檔讀不到，都不算已通報。
    台股來源每天都該有新資料，不適用。
    """
    names = []
    for name, row in status.items():
        before = previous.get(name) or {}
        if (name in FRED and row["result"] == "STALE" and before.get("result") == "STALE"
                and row["observed_date"] and row["expected_date"]
                and (before.get("observed_date"), before.get("expected_date"))
                == (str(row["observed_date"]), str(row["expected_date"]))):
            names.append(name)
    return names


def months(start, end):
    first = start.replace(day=1)
    while first <= end:
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        yield first, min(last, end)
        first = last + dt.timedelta(days=1)


def backfill(out, start, end, getter=download, delay=1):
    """回補只合併可核對日期的觀測。後續執行只請求仍有缺口的交易日。"""
    out.mkdir(parents=True, exist_ok=True)
    history = {name: read_series(out, name) for name in COLUMNS}
    problems = {}
    blocked = set()

    def ingest(name, first, last):
        try:
            new = observations(name, first, last, getter)
            if not new:
                raise ValueError("指定區間回空表")
            history[name].update({d: r for d, r in new.items() if start <= d <= end})
        except (requests.RequestException, ValueError, TypeError, KeyError, IndexError, AttributeError, csv.Error) as exc:
            problems.setdefault(name, []).append(f"{first}..{last} {exc}")
            if isinstance(exc, requests.HTTPError) and exc.response.status_code in (307, 403, 429):
                blocked.add(name)
        finally:
            if delay:
                time.sleep(delay)

    for name in FRED:
        ingest(name, start, end)
    for first, last in months(start, end):
        for name in (*INDEX, "tx_oi"):
            if name not in blocked:
                ingest(name, max(start, first) if name == "tx_oi" else first, last)
    for name in DAILY:
        sessions = history[name.split("_")[0] + "_index"]
        for day in sorted(sessions.keys() - history[name].keys()):
            if name in blocked:
                break
            if start <= day <= end:
                ingest(name, day, day)
    for name, series in history.items():
        if series:
            save_series(out, name, series, {})
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill-from", type=dt.date.fromisoformat, help="以 YYYY-MM-DD 指定歷史回補起點")
    parser.add_argument("--verdict-after-backfill", action="store_true",
                        help="狀態檔有寫出來就以 0 結束，由補抓之後的 recheck.py 決定成敗")
    args = parser.parse_args()
    now = dt.datetime.now(dt.timezone.utc)
    problems = {}
    if args.backfill_from:
        end = expected_date("tw_index", now)
        if args.backfill_from > end:
            parser.error("歷史起點晚於預期交易日")
        problems = backfill(OUT, args.backfill_from, end)
        now = dt.datetime.now(dt.timezone.utc)
    blocking = collect(OUT, now, history_problems=problems)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("status_written=true", file=output)
            print("blocking=" + (" ".join(blocking) or "none"), file=output)
    return 1 if blocking and not args.verdict_after_backfill else 0


if __name__ == "__main__":
    raise SystemExit(main())
