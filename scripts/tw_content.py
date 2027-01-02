"""Is a downloaded Taiwan market file complete and readable?

Stress test 2026-12-22: fetch_tw.py read only the first date in each reply, so a
download cut off half-way, a page with older rows mixed in, a missing price column
or a future date was stored over the good file and reported "all sources fresh".
The same rules are used by check_public.py on what is already stored.

The row floors are about 5% under the smallest file seen from 2026-12-07 to 12-21
(1,395 / 1,085 / 896 / 896 / 1,075 / 898 rows), so normal listings and delistings
do not reach them. Kept identical in both repositories.
"""
import csv
import datetime as dt
import io
import re

PRICE = ("收盤價", "最低價", "最高價")
OTC_PRICE = ("收盤", "最低", "最高")
# source: (column with the date or None, code column, other columns the readers need, minimum rows)
SHAPE = {
    "stock_day_all": ("日期", "證券代號", ("證券名稱", "成交股數", "成交金額", "開盤價", *PRICE), 1320),
    "bwibbu_all": ("日期", "股票代號", ("股票名稱", "本益比", "殖利率(%)", "股價淨值比"), 1030),
    "tpex_close": (None, "代號", ("名稱", "開盤", "成交股數", "成交金額(元)", *OTC_PRICE), 850),
    "tpex_pe": (None, "股票代號", ("公司名稱", "本益比", "殖利率(%)", "股價淨值比"), 850),
    "mops_rev_L": ("資料年月", "公司代號", ("公司名稱", "營業收入-當月營收", "營業收入-去年當月營收"), 1020),
    "mops_rev_O": ("資料年月", "公司代號", ("公司名稱", "營業收入-當月營收", "營業收入-去年當月營收"), 850),
}
CODE = re.compile(r"[0-9]{4}[0-9A-Z]{0,3}")
# The last lines of the OTC files. Without them the download stopped early.
FOOTER = {"tpex_close": "上櫃家數", "tpex_pe": "共"}

MONTHLY = ("mops_rev_L", "mops_rev_O")
# A new month appears around the 10th with a few companies still to file: 1,075 of 1,091 on 2026-12-11.
# Until 2027-01-02 a file could lose 6% of the companies and still count as complete.
NEW_MONTH_FLOOR = 0.97


def _months(name, parsed):
    header, _, rows = parsed[:3]
    at = header.index(SHAPE[name][0]) if SHAPE[name][0] in header else len(header)
    return {r[at] for r in rows if len(r) > at}


def _text(name, body):
    if name.startswith("tpex"):
        try:
            return body.decode("utf-8")          # the public copy
        except UnicodeDecodeError:
            return body.decode("cp950", errors="replace")   # as TPEx serves it
    return body.decode("utf-8-sig", errors="replace")


def _number(value):
    try:
        return float(value.replace(",", ""))
    except ValueError:
        return None


def _table(name, body):
    """(header, code column, rows, codes of the companies and funds), or a sentence saying why not."""
    try:
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(_text(name, body))) if r]
    except csv.Error as exc:                      # a long page without a line break
        return f"not a readable table: {exc}"
    code_col = SHAPE[name][1]
    start = next((i for i, r in enumerate(rows[:10]) if code_col in r), None)
    if start is None:
        return "header row not found"
    header = rows[start]
    code_at, body_rows, last = header.index(code_col), rows[start + 1:], rows[-15:]
    if name in FOOTER:
        body_rows = [r for r in body_rows if CODE.fullmatch(r[0]) and len(r) > 2]
    codes = [r[code_at] for r in body_rows if len(r) > code_at]
    counted = [c for c in codes if len(c) == 4] if name in FOOTER else codes   # leave out OTC warrants
    return header, code_at, body_rows, codes, len(counted), last


def content_problem(name, body, data_date=None, today=None, previous=None):
    """One sentence saying what is wrong, or None when the file looks complete.

    previous: the file it would replace. From one session to the next the row count
    never fell by more than 0.2%, so losing over 1% means the end is missing.
    """
    date_col, _, needed, floor = SHAPE[name]
    if data_date and today and data_date > today:
        return f"date {data_date} is in the future"
    parsed = _table(name, body)
    if isinstance(parsed, str):
        return parsed
    header, code_at, body_rows, codes, counted, last = parsed
    missing = [c for c in (date_col, *needed) if c and c not in header]
    if missing:
        return "columns missing: " + "/".join(missing)
    if name in FOOTER and not any(r[0].startswith(FOOTER[name]) for r in last):
        return "closing lines missing, download cut off"
    for r in body_rows:
        if len(r) != len(header):
            return f"row with {len(r)} columns instead of {len(header)}: cut off or altered"
        if not CODE.fullmatch(r[code_at]):
            return "row without a security code"
    if len(set(codes)) != len(codes):
        return "the same security appears twice"
    if counted < floor:
        return f"only {counted} rows, at least {floor} expected"
    before = _table(name, previous) if previous else None
    if isinstance(before, tuple):
        new_month = name in MONTHLY and _months(name, parsed) != _months(name, before)
        if counted < before[4] * (NEW_MONTH_FLOOR if new_month else 0.99):
            return f"only {counted} rows, the file it would replace has {before[4]}"
    if date_col and len({r[header.index(date_col)] for r in body_rows}) != 1:
        return "rows from different dates in one file"
    price = PRICE if name == "stock_day_all" else OTC_PRICE if name == "tpex_close" else None
    if price:
        at = [header.index(c) for c in price]
        for r in body_rows:
            close, low, high = (_number(r[i]) for i in at)
            if close is None:
                continue                          # not traded that day
            if low is None or high is None or not 0 < low <= close <= high:
                return f"{r[code_at]}: close is not between the day's low and high"
        stocks = [_number(r[at[0]]) for r in body_rows if len(r[code_at]) == 4]   # most warrants never trade
        if sum(v is not None for v in stocks) < len(stocks) * 0.8:   # over 95% on every stored day
            return "too many closing prices are blank"
    return None


def not_filed_yet(name, body, previous):
    """"12 of 1,091 companies ..." when a monthly file has fewer companies than the one it replaces, else None."""
    if name not in MONTHLY or not previous:
        return None
    now, before = _table(name, body), _table(name, previous)
    if isinstance(now, str) or isinstance(before, str):
        return None
    gone = set(before[3]) - set(now[3])
    return f"{name}: {len(gone)} of {len(before[3])} companies in the previous file are missing" if gone else None
