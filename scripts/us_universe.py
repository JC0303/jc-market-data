"""S&P 500 / MidCap 400 / SmallCap 600 and Nasdaq-100 constituent lists, as four small CSV files.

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

Nasdaq-100 (added 2026-12-09): the US screen only covered the S&P 1500, so large Nasdaq-100
members outside it (foreign filers such as ASML or ARM, and new members) were never screened.
data/us/ndx.csv adds them. Wikipedia lists this index with Ticker / Company / ICB columns, so
the file has its own heading (Symbol, Security, Sector, Sub-Industry, Classification) and says
whether the sector is ICB or GICS instead of passing ICB off under a GICS heading. Both Alphabet
share classes are listed, so 101 rows for 100 companies is normal.

Source: https://en.wikipedia.org/wiki/List_of_S%26P_400_companies (and _500_, _600_) and
https://en.wikipedia.org/wiki/Nasdaq-100, text under CC BY-SA. Wikipedia is a secondary source for index membership; the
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
COLUMNS = ("Symbol", "Security", "GICS Sector", "GICS Sub-Industry", "Headquarters Location")
REQUIRED = COLUMNS[:3]
SECTORS = {
    "Communication Services", "Consumer Discretionary", "Consumer Staples", "Energy", "Financials",
    "Health Care", "Industrials", "Information Technology", "Materials", "Real Estate", "Utilities",
}
ICB_INDUSTRIES = {
    "Technology", "Telecommunications", "Health Care", "Financials", "Real Estate", "Consumer Discretionary",
    "Consumer Staples", "Industrials", "Basic Materials", "Energy", "Utilities",
}
# How a list is read. "fields": output column -> page headings accepted for it, in order of preference;
# the first three output columns are required. "scheme": for a list whose sector heading can be
# ICB or GICS, the extra output column that records which one the page used.
SP = {"columns": COLUMNS, "fields": {name: (name,) for name in COLUMNS}, "sectors": SECTORS, "scheme": None}
NDX_COLUMNS = ("Symbol", "Security", "Sector", "Sub-Industry", "Classification")
NDX = {
    "columns": NDX_COLUMNS,
    "fields": {"Symbol": ("Ticker", "Symbol"), "Security": ("Company", "Security"),
               "Sector": ("ICB Industry", "GICS Sector"), "Sub-Industry": ("ICB Subsector", "GICS Sub-Industry")},
    "sectors": {"ICB": ICB_INDUSTRIES, "GICS": SECTORS},
    "scheme": "Classification",
}
# list name -> (page title, or titles tried in order, fewest and most rows that can be right, how to read it).
# Nasdaq-100: on 2026-12-09 the 'Nasdaq-100' article no longer carried the components table (only
# record, milestone and yearly tables and a 'List of NASDAQ-100 companies' navbox), so the list page
# is tried first and the article last.
PAGES = {
    "sp500": ("List of S&P 500 companies", 495, 510, SP),
    "sp400": ("List of S&P 400 companies", 390, 410, SP),
    "sp600": ("List of S&P 600 companies", 590, 610, SP),
    "ndx": (("List of Nasdaq-100 companies", "List of NASDAQ-100 companies", "Nasdaq-100"), 97, 106, NDX),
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
        elif tag == "br" and self.cell is not None and self.depth == 1:
            self.cell.append(" ")   # 'ICB<br>Industry' is 'ICB Industry', not 'ICBIndustry'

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


def _headings(header, spec):
    """Output column -> page heading, or None when a required column is missing from this table."""
    chosen = {}
    for position, (name, accepted) in enumerate(spec["fields"].items()):
        found = next((h for h in accepted if h in header), None)
        if found is None and position < 3:
            return None
        chosen[name] = found
    return chosen


def constituents(html, low, high, spec=SP):
    """Rows of the constituents table as dicts keyed by spec["columns"], or ValueError."""
    parser = Tables()
    parser.feed(html)
    for table in parser.tables:
        chosen = _headings(table[0], spec) if table else None
        if chosen:
            header, body = table[0], table[1:]
            break
    else:
        wanted = " / ".join("|".join(accepted) for accepted in list(spec["fields"].values())[:3])
        seen_headers = "; ".join("|".join(t[0][:6]) for t in parser.tables[:12] if t)
        raise ValueError(f"no table with {wanted} columns (first rows seen: {seen_headers or 'no tables'})")
    columns = spec["columns"]
    symbol_col, name_col, sector_col = columns[:3]
    scheme = None
    if spec["scheme"]:
        scheme = "ICB" if chosen[sector_col].startswith("ICB") else "GICS"
        allowed = spec["sectors"][scheme]
    else:
        allowed = spec["sectors"]
    rows, seen = [], set()
    for cells in body:
        if len(cells) != len(header):
            raise ValueError(f"row has {len(cells)} cells, header has {len(header)}: {cells[:2]}")
        record = dict(zip(header, cells))
        row = {name: record.get(chosen[name], "") if chosen.get(name) else "" for name in columns}
        if spec["scheme"]:
            row[spec["scheme"]] = scheme
        symbol = row[symbol_col]
        if not SYMBOL.match(symbol):
            raise ValueError(f"unexpected symbol {symbol!r}")
        if symbol in seen:
            raise ValueError(f"duplicate symbol {symbol}")
        if not row[name_col]:
            raise ValueError(f"{symbol} has no name")
        if row[sector_col] not in allowed:
            raise ValueError(f"{symbol} has unknown sector {row[sector_col]!r}")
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


def usable(path, columns=COLUMNS):
    """True when the kept file is itself still a well-formed list (it is what the sheet will read)."""
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            return tuple(reader.fieldnames or ()) == columns and sum(1 for _ in reader) > 0
    except (OSError, csv.Error):
        return False


def run(out=OUT, now=None, fetch=download):
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    before, status, failed = read_status(out), [], False
    for name, (titles, low, high, spec) in PAGES.items():
        path = out / f"{name}.csv"
        last_ok = (before.get(name) or {}).get("last_ok_utc", "")
        several = not isinstance(titles, str)
        errors = []
        for title in (titles if several else (titles,)):
            try:
                rows = constituents(fetch(title), low, high, spec)
                size = sum(len(",".join(row.values()).encode("utf-8")) + 1 for row in rows)
                if size > MAX_BYTES:
                    raise ValueError(f"list would be about {size} bytes, over the {MAX_BYTES} limit")
                break
            except (ValueError, KeyError, TypeError, requests.RequestException) as exc:
                errors.append(f"{title + ': ' if several else ''}{type(exc).__name__}: {exc}")
        else:
            rows = None
        if rows is not None:
            write_csv(path, spec["columns"], rows)
            status.append(dict(list=name, result="OK", count=len(rows), last_ok_utc=stamp, checked_utc=stamp, error=""))
            print(f"{name} OK {len(rows)}" + (f" ({title})" if several else ""))
            continue
        error = " | ".join(errors)
        kept = usable(path, spec["columns"])
        try:
            age = (now - dt.datetime.fromisoformat(last_ok)).days
        except ValueError:
            age = None
        too_old = not kept or age is None or age > MAX_AGE_DAYS
        failed = failed or too_old
        result = "KEPT_PREVIOUS" if kept else "MISSING"
        status.append(dict(list=name, result=result, count="", last_ok_utc=last_ok, checked_utc=stamp, error=error[:300]))
        level = "error" if too_old else "warning"
        print(f"::{level}::{name} {result}: {error} (last good list: {last_ok or 'never'})")
    write_csv(out / "status.csv", STATUS, status)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
