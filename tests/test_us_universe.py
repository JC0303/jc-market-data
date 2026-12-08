"""S&P 1500 constituent lists (2026-12-07).

The spreadsheet's direct import of the Wikipedia S&P 400 page started failing with
"Resource at url contents exceeded maximum size", and the US screen lost every
mid-cap without saying so (1,506 names on 2026-11-12, 1,106 on 2026-12-07).
The lists are now produced here as small files. These tests pin the properties
that matter: only the constituents table is taken, a bad page never replaces a good
file, and trouble is said out loud.
"""
import csv
import datetime as dt
import json

import pytest
import requests

from scripts import us_universe as uni

NOW = dt.datetime(2026, 12, 7, 15, 0, tzinfo=dt.timezone.utc)
SECTORS = sorted(uni.SECTORS)


def symbols(n, prefix=""):
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    out = []
    for i in range(n):
        out.append(prefix + letters[i // 676 % 26] + letters[i // 26 % 26] + letters[i % 26])
    return out


def page(n, prefix="", extra_columns=("SEC filings",), mutate=None, changes_rows=300):
    """HTML shaped like the API's rendering: intro, constituents table, then the long 'changes' table."""
    header = ["Symbol", "Security", "GICS Sector", "GICS Sub-Industry", "Headquarters Location", *extra_columns]
    rows = []
    for i, symbol in enumerate(symbols(n, prefix)):
        cells = [
            f'<a rel="nofollow" class="external text" href="https://www.nyse.com/quote/XNYS:{symbol}">{symbol}</a>',
            f'<a href="/wiki/X{i}" title="X{i}">Company {i}, Inc.</a><sup id="cite_ref-{i}" class="reference"><a href="#cite_note-{i}">[{i}]</a></sup>',
            SECTORS[i % len(SECTORS)], "Sub &amp; Industry",
            '<a href="/wiki/Tulsa,_Oklahoma" title="Tulsa, Oklahoma">Tulsa, Oklahoma</a>',
            *('<a class="external text" href="https://www.sec.gov/">reports</a>' for _ in extra_columns),
        ]
        rows.append(cells)
    if mutate:
        mutate(header, rows)
    table = ('<table class="wikitable sortable" id="constituents"><tbody><tr>'
             + "".join(f"<th>{h}\n</th>" for h in header) + "</tr>"
             + "".join("<tr>" + "".join(f"<td>{c}\n</td>" for c in r) + "</tr>" for r in rows)
             + "</tbody></table>")
    changes = ('<table class="wikitable" id="changes"><tbody><tr><th rowspan="2">Date</th><th colspan="2">Added</th>'
               '<th colspan="2">Removed</th><th rowspan="2">Reason</th></tr><tr><th>Ticker</th><th>Security</th>'
               '<th>Ticker</th><th>Security</th></tr>'
               + "".join(f"<tr><td>December {i % 28 + 1}, 2026</td><td>ZZZ</td><td>New Co</td><td>YYY</td><td>Old Co</td>"
                         f"<td>Market capitalization change.<sup>[{i}]</sup></td></tr>" for i in range(changes_rows))
               + "</tbody></table>")
    return ('<div class="mw-content-ltr mw-parser-output" lang="en" dir="ltr"><style>.x{color:red}</style>'
            '<p>This is a list of companies.</p>' + table + '<h2>Recent changes</h2>' + changes + "</div>")


SIZES = {"List of S&P 500 companies": (503, "", ("Date added", "CIK", "Founded")),
         "List of S&P 400 companies": (400, "M", ("SEC filings",)),
         "List of S&P 600 companies": (603, "S", ("SEC filings", "CIK"))}

ICB = ["Technology", "Consumer Discretionary", "Health Care", "Industrials", "Telecommunications",
       "Consumer Staples", "Utilities", "Energy", "Financials", "Real Estate", "Basic Materials"]


def ndx_page(n=101, header=("Ticker", "Company", "ICB Industry", "ICB Subsector"), sectors=ICB, mutate=None):
    """Shaped like the Wikipedia Nasdaq-100 article (2026-11-30): an 'All-Time Highs' table and a
    yearly table come first, the constituents table uses Ticker / Company / ICB columns, and both
    Alphabet share classes (GOOG, GOOGL) are listed, which is why it has 101 rows for 100 companies."""
    rows = [["GOOGL", "Alphabet Inc. (Class A)", sectors[0], "Software"],
            ["GOOG", "Alphabet Inc. (Class C)", sectors[0], "Software"]]
    rows += [[f"N{s}", f"Nasdaq Co {i}", sectors[i % len(sectors)], "Sub"] for i, s in enumerate(symbols(n - 2))]
    if mutate:
        mutate(list(header), rows)
    highs = ('<table class="wikitable"><tbody><tr><th>Category</th><th>All-Time Highs</th></tr>'
             '<tr><td>Closing</td><td>26,000.00</td></tr></tbody></table>')
    years = ('<table class="wikitable"><tbody><tr><th>Year</th><th>Closing level</th><th>Change in Index in Points</th></tr>'
             '<tr><td>2025</td><td>25,000</td><td>4,000</td></tr></tbody></table>')
    table = ('<table class="wikitable sortable" id="constituents"><tbody><tr>'
             + "".join(f"<th>{h}<sup>[1]</sup>\n</th>" for h in header) + "</tr>"
             + "".join("<tr>" + "".join(f"<td>{c}\n</td>" for c in r) + "</tr>" for r in rows)
             + "</tbody></table>")
    return '<div class="mw-parser-output"><p>The Nasdaq-100 is a stock market index.</p>' + highs + years + table + "</div>"


def good(title):
    if title == "Nasdaq-100":
        return ndx_page()
    n, prefix, extra = SIZES[title]
    return page(n, prefix, extra)


def read(path):
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def status(out):
    return {r["list"]: r for r in read(out / "status.csv")}


def test_takes_the_constituents_table_and_not_the_changes_table():
    rows = uni.constituents(page(400), 390, 410)
    assert len(rows) == 400
    assert rows[0] == {"Symbol": "AAA", "Security": "Company 0, Inc.", "GICS Sector": SECTORS[0],
                       "GICS Sub-Industry": "Sub & Industry", "Headquarters Location": "Tulsa, Oklahoma"}
    assert not any(r["Symbol"] in ("ZZZ", "YYY") for r in rows)          # those are only in the changes table
    assert all("[" not in r["Security"] for r in rows)                      # footnote markers dropped


def test_all_three_lists_are_written_small_and_in_the_layout_the_sheet_reads(tmp_path):
    assert uni.run(tmp_path, NOW, good) == 0
    for name, n in (("sp500", 503), ("sp400", 400), ("sp600", 603)):
        path = tmp_path / f"{name}.csv"
        rows = read(path)
        assert len(rows) == n
        # The sheet looks names up in column B and sectors in column C of the list tab.
        assert tuple(rows[0]) == ("Symbol", "Security", "GICS Sector", "GICS Sub-Industry", "Headquarters Location")
        # The whole point: far below the import size limit that the full page exceeded.
        assert path.stat().st_size < 100_000
        assert status(tmp_path)[name]["result"] == "OK" and status(tmp_path)[name]["count"] == str(n)
    assert len(page(400, changes_rows=300)) > (tmp_path / "sp400.csv").stat().st_size * 3   # the page is the heavy part


def test_the_three_lists_together_reach_the_1500_the_screen_requires(tmp_path):
    uni.run(tmp_path, NOW, good)
    total = sum(len(read(tmp_path / f"{n}.csv")) for n in uni.PAGES)
    assert total >= 1500


@pytest.mark.parametrize("fault", ["too_few", "too_many", "duplicate", "bad_symbol", "no_symbol_column",
                                   "unknown_sector", "empty_name", "ragged_row", "no_table"])
def test_a_bad_page_never_replaces_a_good_file(tmp_path, fault):
    assert uni.run(tmp_path, NOW, good) == 0
    before = (tmp_path / "sp400.csv").read_bytes()

    def broken(title):
        if "400" not in title:
            return good(title)
        if fault == "too_few":
            return page(120, "M")
        if fault == "too_many":
            return page(520, "M")
        if fault == "no_table":
            return "<div><p>Wikipedia is having a problem.</p></div>"

        def mutate(header, rows):
            if fault == "duplicate":
                rows[5][0] = rows[4][0]
            elif fault == "bad_symbol":
                rows[5][0] = "see note 3"
            elif fault == "no_symbol_column":
                header[0] = "Ticker symbol"
            elif fault == "unknown_sector":
                rows[5][2] = "Banks and things"
            elif fault == "empty_name":
                rows[5][1] = ""
            elif fault == "ragged_row":
                rows[5].pop()
        return page(400, "M", mutate=mutate)

    later = NOW + dt.timedelta(days=7)
    assert uni.run(tmp_path, later, broken) == 0            # one bad week is a warning, not a failure
    assert (tmp_path / "sp400.csv").read_bytes() == before
    s = status(tmp_path)["sp400"]
    assert s["result"] == "KEPT_PREVIOUS" and s["error"] and s["last_ok_utc"].startswith("2026-12-07")
    assert status(tmp_path)["sp500"]["result"] == "OK"      # the other lists still refresh


def test_a_list_that_stays_broken_fails_the_run_after_five_weeks(tmp_path, capsys):
    assert uni.run(tmp_path, NOW, good) == 0

    def broken(title):
        return page(120, "M") if "400" in title else good(title)

    assert uni.run(tmp_path, NOW + dt.timedelta(days=35), broken) == 0
    assert uni.run(tmp_path, NOW + dt.timedelta(days=36), broken) == 1
    assert "::error::sp400" in capsys.readouterr().out


def test_no_previous_file_fails_at_once(tmp_path):
    def broken(title):
        raise ValueError("download failed after 3 tries")

    assert uni.run(tmp_path, NOW, broken) == 1
    assert {r["result"] for r in status(tmp_path).values()} == {"MISSING"}


def test_kept_file_that_is_itself_damaged_is_not_called_kept(tmp_path):
    assert uni.run(tmp_path, NOW, good) == 0
    (tmp_path / "sp400.csv").write_text("Symbol,Name\n")

    def broken(title):
        return page(120, "M") if "400" in title else good(title)

    assert uni.run(tmp_path, NOW + dt.timedelta(days=1), broken) == 1
    assert status(tmp_path)["sp400"]["result"] == "MISSING"


class Reply:
    def __init__(self, code, body=b""):
        self.status_code, self.content = code, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


def test_download_reads_the_api_envelope_and_identifies_itself():
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return Reply(200, json.dumps({"parse": {"title": "x", "text": "<p>hello</p>"}}).encode())

    assert uni.download("List of S&P 400 companies", get=get) == "<p>hello</p>"
    url, kwargs = calls[0]
    assert url == uni.API and kwargs["params"]["page"] == "List of S&P 400 companies"
    assert kwargs["params"]["action"] == "parse" and kwargs["params"]["format"] == "json"
    assert "jc-market-data" in kwargs["headers"]["User-Agent"] and kwargs["timeout"]


def test_download_retries_server_errors_then_gives_up_clearly():
    waits, codes = [], iter([503, 502, 200])

    def get(url, **kwargs):
        code = next(codes)
        return Reply(code, json.dumps({"parse": {"text": "ok"}}).encode() if code == 200 else b"")

    assert uni.download("x", get=get, sleep=waits.append) == "ok"
    assert len(waits) == 2

    def down(url, **kwargs):
        raise requests.ConnectionError("no route")

    with pytest.raises(ValueError, match="after 3 tries"):
        uni.download("x", get=down, sleep=lambda s: None)


def test_download_does_not_retry_a_refusal():
    calls = []

    def get(url, **kwargs):
        calls.append(1)
        return Reply(403)

    with pytest.raises(requests.HTTPError):
        uni.download("x", get=get, sleep=lambda s: None)
    assert len(calls) == 1


def test_api_error_is_reported_not_parsed(tmp_path):
    def get(url, **kwargs):
        return Reply(200, json.dumps({"error": {"code": "missingtitle"}}).encode())

    with pytest.raises(ValueError, match="missingtitle"):
        uni.download("x", get=get)


def test_weekly_job_refreshes_the_lists_and_commits_them_even_if_one_step_failed():
    import pathlib
    text = (pathlib.Path(__file__).resolve().parents[1] / ".github/workflows/sec.yml").read_text(encoding="utf-8")
    assert "python scripts/us_universe.py" in text and "git add data/sec_revenue.csv data/us" in text
    # the SEC fetch and the commit must still run when the list refresh failed, and the other way round
    assert text.count('if: "!cancelled()"') >= 2
    assert "scripts/us_universe.py" in text.split("paths:")[1].split("\n")[0]


def test_list_files_are_approved_public_data_and_nothing_else_under_data_us():
    from scripts import check_public
    for name in ("sp500", "sp400", "sp600", "status"):
        assert f"data/us/{name}.csv" in check_public.ALLOWED_DATA
    assert "data/us/notes.csv" not in check_public.ALLOWED_DATA


# ---- Nasdaq-100 (2026-12-09, OPEN_ITEMS 29(a), JC agreed 2026-12-08) ----
# The US screen only covered the S&P 1500. Large Nasdaq-100 members outside it (foreign
# filers such as ASML or ARM, and new members such as ANT from 2026-12-21) were never
# screened. A fourth list fills that gap.

NDX_HEADER = ("Symbol", "Security", "Sector", "Sub-Industry", "Classification")


def test_nasdaq100_list_is_written_in_its_own_small_file(tmp_path):
    assert uni.run(tmp_path, NOW, good) == 0
    path = tmp_path / "ndx.csv"
    assert path.exists(), "no Nasdaq-100 list was produced"
    rows = read(path)
    assert len(rows) == 101
    # The sheet reads columns A-C (symbol, name, sector); the sector scheme is said, not hidden
    # under a 'GICS Sector' heading, because Wikipedia uses ICB for this index.
    assert tuple(rows[0]) == NDX_HEADER
    by_symbol = {r["Symbol"]: r for r in rows}
    assert {"GOOG", "GOOGL"} <= set(by_symbol)                 # two share classes, not a duplicate
    assert by_symbol["GOOGL"]["Classification"] == "ICB" and by_symbol["GOOGL"]["Sector"] == "Technology"
    assert path.stat().st_size < 20_000
    assert status(tmp_path)["ndx"]["result"] == "OK" and status(tmp_path)["ndx"]["count"] == "101"
    # the S&P files are untouched in layout
    assert tuple(read(tmp_path / "sp500.csv")[0]) == uni.COLUMNS


def test_nasdaq100_still_read_if_wikipedia_switches_to_gics_headings(tmp_path):
    gics = sorted(uni.SECTORS)

    def fetch(title):
        if title == "Nasdaq-100":
            return ndx_page(header=("Company", "Symbol", "GICS Sector", "GICS Sub-Industry"), sectors=gics,
                            mutate=lambda h, rows: [r.__setitem__(slice(0, 2), [r[1], r[0]]) for r in rows])
        return good(title)

    assert uni.run(tmp_path, NOW, fetch) == 0
    rows = read(tmp_path / "ndx.csv")
    assert len(rows) == 101 and rows[0]["Symbol"] == "GOOGL" and rows[0]["Security"].startswith("Alphabet")
    assert rows[0]["Classification"] == "GICS"


@pytest.mark.parametrize("fault", ["too_few", "duplicate", "unknown_sector", "no_table", "highs_table_only"])
def test_a_bad_nasdaq100_page_never_replaces_a_good_file(tmp_path, fault):
    assert uni.run(tmp_path, NOW, good) == 0
    before = (tmp_path / "ndx.csv").read_bytes()

    def broken(title):
        if title != "Nasdaq-100":
            return good(title)
        if fault == "too_few":
            return ndx_page(50)
        if fault == "no_table":
            return "<p>Wikipedia is having a problem.</p>"
        if fault == "highs_table_only":
            return ndx_page().split('<table class="wikitable sortable"')[0]
        if fault == "duplicate":
            return ndx_page(mutate=lambda h, rows: rows[5].__setitem__(0, rows[4][0]))
        return ndx_page(mutate=lambda h, rows: rows[5].__setitem__(2, "Shipping and things"))

    assert uni.run(tmp_path, NOW + dt.timedelta(days=7), broken) == 0
    assert (tmp_path / "ndx.csv").read_bytes() == before
    assert status(tmp_path)["ndx"]["result"] == "KEPT_PREVIOUS"
    assert status(tmp_path)["sp400"]["result"] == "OK"


def test_nasdaq100_list_may_be_committed_to_the_public_repo():
    from scripts import check_public
    assert "data/us/ndx.csv" in check_public.ALLOWED_DATA


def test_a_missing_table_says_which_tables_were_seen(tmp_path, capsys):
    # 2026-12-09: the first real run said only "no table with Ticker / Company / ICB Industry columns",
    # which does not tell anyone what the page actually had.
    def fetch(title):
        return "<table><tr><th>Category</th><th>All-Time Highs</th></tr></table>" if title == "Nasdaq-100" else good(title)

    uni.run(tmp_path, NOW, fetch)
    out = capsys.readouterr().out
    assert "Category|All-Time Highs" in out
    assert len(status(tmp_path)["ndx"]["error"]) <= 300


def test_nasdaq100_table_is_found_on_its_own_list_page_when_the_index_article_drops_it(tmp_path, capsys):
    # 2026-12-09 real run: the 'Nasdaq-100' article no longer carries the components table
    # (only All-Time Highs, yearly and milestone tables and a 'List of NASDAQ-100 companies' navbox).
    asked = []

    def fetch(title):
        asked.append(title)
        if title == "Nasdaq-100":
            return ndx_page().split('<table class="wikitable sortable"')[0]
        if title == "List of Nasdaq-100 companies":
            return ndx_page()
        if title in uni.PAGES["sp500"][0] or title.startswith("List of S&P"):
            return good(title)
        raise ValueError("API error missingtitle")

    assert uni.run(tmp_path, NOW, fetch) == 0
    assert len(read(tmp_path / "ndx.csv")) == 101
    assert "List of Nasdaq-100 companies" in asked
    assert "ndx OK 101 (List of Nasdaq-100 companies)" in capsys.readouterr().out


def test_nasdaq100_every_candidate_page_failing_keeps_all_reasons(tmp_path):
    def fetch(title):
        if title.startswith("List of S&P"):
            return good(title)
        raise ValueError(f"API error missingtitle for {title}")

    assert uni.run(tmp_path, NOW, fetch) == 1          # no list yet at all
    error = status(tmp_path)["ndx"]["error"]
    assert "List of Nasdaq-100 companies" in error and "Nasdaq-100" in error


def test_a_heading_broken_by_a_line_break_still_matches():
    # Review 2026-12-09: '<br>' inside a heading was joined without a space ('ICBIndustry'),
    # as the real log already showed for 'Change in Index<br>in Points'.
    html = ndx_page().replace("<th>ICB Industry", "<th>ICB<br>Industry")
    rows = uni.constituents(html, 97, 106, uni.NDX)
    assert len(rows) == 101 and rows[0]["Classification"] == "ICB"


def test_an_unnamed_column_never_leaks_into_an_optional_field():
    # Review 2026-12-09: with no 'Headquarters Location' heading, a column with an empty heading
    # was copied into it.
    def mutate(header, rows):
        header[4] = ""
        for r in rows:
            r[4] = "LEAKED"
    rows = uni.constituents(page(400, mutate=mutate), 390, 410)
    assert {r["Headquarters Location"] for r in rows} == {""}
