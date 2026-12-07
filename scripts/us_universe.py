"""S&P 500 / MidCap 400 / SmallCap 600 constituent lists, as three small CSV files.

Why this exists (2026-12-07): the spreadsheet that screens US stocks read the three
lists straight from Wikipedia with IMPORTHTML. The S&P 400 page grew past Google's
import size limit ("Resource at url contents exceeded maximum size"), so the whole
mid-cap 400 silently dropped out of the US screen: 1,506 names on 2026-11-12,
1,106 on 2026-12-07, and nothing reported it. A page that only grows will do the
same to the other two lists one day.

This script fetches each page through the MediaWiki API, keeps only the constituents
table, checks it, and writes data/us/<list>.csv (about 30 KB each). A list that
cannot be fetched or does not pass the checks keeps its previous file; the reason
goes to data/us/status.csv. The run only fails when a list has no usable file or its
file is more than MAX_AGE_DAYS old, because a one-week-old membership list is still
good enough for a monthly screen and a failure e-mail every week would be noise.

Source: https://en.wikipedia.org/wiki/List_of_S%26P_400_companies (and _500_, _600_),
text under CC BY-SA. Wikipedia is a secondary source for index membership; the
official lists are S&P Dow Jones Indices' and are not free.
"""
import csv
import datetime as dt
import json
import os
import re
import sys
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parents[1] / "data/us"
API = "https://en.wikipedia.org/w/api.php"
AGENT = "jc-market-data/1.0 (https://github.com/JC0303/jc-market-data; public market data mirror)"
# list name -> (page title, fewest and most rows that can be right)
PAGES = {
    "sp500": ("List of S&P 500 companies", 495, 510),
    "sp400": ("List of S&P 400 companies", 390, 410),
    "sp600": ("List of S&P 600 companies", 590, 610),
}
COLUMNS = ("Symbol", "Security", "GICS Sector", "GICS Sub-Industry", "Headquarters Location")
REQUIRED = COLUMNS[:3]
SECTORS = {
    "Communication Services", "Consumer Discretionary", "Consumer Staples", "Energy", "Financials",
    "Health Care", "Industrials", "Information Technology", "Materials", "Real Estate", "Utilities",
}
SYMBOL = re.compile(r"^[A-Z]{1,5}([.\-][A-Z]{1,2})?$")
STATUS = ("list", "result", "count", "last_ok_utc", "checked_utc", "error")
MAX_AGE_DAYS = 35
MAX_BYTES = 200_000   # far below the spreadsheet import limit that the full page exceeded


class Tables(HTMLParser):
    """Collects every top-level table as rows of plain-text cells."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.depth, self.row, self.cell, self.skip = [], 0, None, None, 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.depth += 1
            if self.depth == 1:
                self.tables.append([])
        elif self.depth == 1 and tag == "tr":
            self.row = []
        elif self.depth == 1 and tag in ("td", "th") and self.row is not None:
            self.cell = []
        elif tag in ("sup", "style", "script"):   # footnote markers and inline CSS are not cell text
            self.skip += 1

    def handle_endtag(self, tag):
        if tag == "table":
            self.depth = max(0, self.depth - 1)
        elif self.depth == 1 and tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif self.depth == 1 and tag == "tr" and self.row is not None:
            if self.row:
                self.tables[-1].append(self.row)
            self.row = None
        elif tag in ("sup", "style", "script"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if self.cell is not None and not self.skip and self.depth == 1:
            self.cell.append(data)


def constituents(html, low, high):
    """Rows of the constituents table as dicts keyed by COLUMNS, or ValueError."""
    parser = Tables()
    parser.feed(html)
    for table in parser.tables:
        if table and set(REQUIRED) <= set(table[0]):
            header, body = table[0], table[1:]
            break
    else:
        raise ValueError("no table with Symbol / Security / GICS Sector columns")
    rows, seen = [], set()
    for cells in body:
        if len(cells) != len(header):
            raise ValueError(f"row has {len(cells)} cells, header has {len(header)}: {cells[:2]}")
        record = dict(zip(header, cells))
        row = {name: record.get(name, "") for name in COLUMNS}
        symbol = row["Symbol"]
        if not SYMBOL.match(symbol):
            raise ValueError(f"unexpected symbol {symbol!r}")
        if symbol in seen:
            raise ValueError(f"duplicate symbol {symbol}")
        if not row["Security"]:
            raise ValueError(f"{symbol} has no name")
        if row["GICS Sector"] not in SECTORS:
            raise ValueError(f"{symbol} has unknown sector {row['GICS Sector']!r}")
        seen.add(symbol)
        rows.append(row)
    if not low <= len(rows) <= high:
        raise ValueError(f"{len(rows)} rows, expected {low} to {high}")
    return rows


def download(title, get=requests.get, sleep=time.sleep):
    """Rendered page HTML from the MediaWiki API. Network errors and 5xx are tried three times."""
    params = {"action": "parse", "page": title, "prop": "text", "format": "json",
              "formatversion": "2", "redirects": "1"}
    last = None
    for attempt in range(3):
        if attempt:
            sleep(20 * attempt)
        try:
            response = get(API, params=params, headers={"User-Agent": AGENT}, timeout=(10, 90))
            if response.status_code >= 500:
                last = ValueError(f"HTTP {response.status_code}")
                continue
            response.raise_for_status()
            data = json.loads(response.content)
            if "error" in data:
                raise ValueError(f"API error {data['error'].get('code')}")
            return data["parse"]["text"]
        except (requests.ConnectionError, requests.Timeout) as exc:
            last = exc
    raise ValueError(f"download failed after 3 tries: {type(last).__name__}: {last}")


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", newline="", delete=False) as handle:
        tmp = Path(handle.name)
        try:
            writer = csv.DictWriter(handle, fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    os.replace(tmp, path)


def read_status(out):
    try:
        with (out / "status.csv").open(encoding="utf-8", newline="") as handle:
            return {row["list"]: row for row in csv.DictReader(handle) if row.get("list")}
    except (OSError, csv.Error, KeyError):
        return {}


def usable(path):
    """True when the kept file is itself still a well-formed list (it is what the sheet will read)."""
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            return tuple(reader.fieldnames or ()) == COLUMNS and sum(1 for _ in reader) > 0
    except (OSError, csv.Error):
        return False


def run(out=OUT, now=None, fetch=download):
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    before, status, failed = read_status(out), [], False
    for name, (title, low, high) in PAGES.items():
        path = out / f"{name}.csv"
        last_ok = (before.get(name) or {}).get("last_ok_utc", "")
        try:
            rows = constituents(fetch(title), low, high)
            size = sum(len(",".join(row.values()).encode("utf-8")) + 1 for row in rows)
            if size > MAX_BYTES:
                raise ValueError(f"list would be about {size} bytes, over the {MAX_BYTES} limit")
            write_csv(path, COLUMNS, rows)
            status.append(dict(list=name, result="OK", count=len(rows), last_ok_utc=stamp, checked_utc=stamp, error=""))
            print(f"{name} OK {len(rows)}")
            continue
        except (ValueError, KeyError, TypeError, requests.RequestException) as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]
        kept = usable(path)
        try:
            age = (now - dt.datetime.fromisoformat(last_ok)).days
        except ValueError:
            age = None
        too_old = not kept or age is None or age > MAX_AGE_DAYS
        failed = failed or too_old
        result = "KEPT_PREVIOUS" if kept else "MISSING"
        status.append(dict(list=name, result=result, count="", last_ok_utc=last_ok, checked_utc=stamp, error=error))
        level = "error" if too_old else "warning"
        print(f"::{level}::{name} {result}: {error} (last good list: {last_ok or 'never'})")
    write_csv(out / "status.csv", STATUS, status)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
