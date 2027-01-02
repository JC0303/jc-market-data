"""Refuse to publish anything personal from this PUBLIC repository.

This repo exists only so a Google Sheet can read official market data through
public URLs. Holdings, costs, rules, decisions and account details belong in the
private repository. Every workflow runs this before it commits, and the tests
run it too, so a personal file can never be pushed here by an automated job.
"""
import csv
import datetime as dt
import pathlib
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qsl, urlsplit
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
ALLOWED_DATA = {
    'data/tw/bwibbu_all.csv', 'data/tw/stock_day_all.csv', 'data/tw/tpex_close.csv',
    'data/tw/tpex_pe.csv', 'data/tw/mops_rev_L.csv', 'data/tw/mops_rev_O.csv',
    'data/tw/status.csv', 'data/tw/freshness.csv', 'data/tw/freshness.json',
    'data/sec_revenue.csv', 'data/sec_revenue_status.csv',
    'data/us/sp500.csv', 'data/us/sp400.csv', 'data/us/sp600.csv', 'data/us/ndx.csv',
    'data/us/status.csv',
    'data/fin/us_periods.csv', 'data/fin/us_latest.csv', 'data/fin/tw_periods.csv',
    'data/fin/tw_latest.csv', 'data/fin/status.csv',
    *(f'data/market/{name}.csv' for name in (
        'tw_index', 'otc_index', 'tw_institution', 'otc_institution', 'tw_margin', 'otc_margin',
        'tx_oi', 'SP500', 'VIXCLS', 'DGS10', 'DFF', 'DEXTAUS', 'status', 'freshness')),
}
# Words that only appear in personal records, never in official market files.
PERSONAL = re.compile(r'avg_cost|positions\.csv|SinoPac|永豐|帳戶|持股|成本均價|approved_for_execution'
                      r'|monthly_dca|OPEN_ITEMS|Claude invest', re.I)
# Stress test 2026-12-22: a table in results/, docs/ or the root, a line appended to an official
# file, an .html or a file without extension all passed. Every file is now read, and a data
# file outside data/ that is not plain code or text must be one of these.
PLAIN = {'.py', '.md', '.yml', '.yaml', '.txt', '.sh', '.html', ''}
ALLOWED_TABLES = {'results/market_gap_weekly.csv'}
FIXTURES = 'tests/fixtures/market/'
# These two must spell the words out to check for them.
WORD_LISTS = {'scripts/check_public.py', 'tests/test_public_only.py'}
HEADERS = {
    'data/sec_revenue.csv': 'ticker,cik,name,quarter,revenue,revenue_prior_year,revenue_yoy_pct,'
                            'revenue_concept,net_income,net_income_prior_year,updated',
    'data/sec_revenue_status.csv': 'result,checked_utc,last_ok_utc,quarter,companies,most_companies,index_members,'
                                   'index_without_revenue,names_without_revenue,only_part_known,note',
    'data/us/ndx.csv': 'Symbol,Security,Sector,Sub-Industry,Classification',
    **{f'data/us/{n}.csv': 'Symbol,Security,GICS Sector,GICS Sub-Industry,Headquarters Location'
       for n in ('sp400', 'sp500', 'sp600')},
    'data/us/status.csv': 'list,result,count,last_ok_utc,checked_utc,error',
    'data/tw/status.csv': 'source,result,checked_utc,bytes,url,error,data_date,expected,fresh,stale_kept',
    'data/tw/freshness.csv': 'checked_utc,checked_taipei,verdict,note,expected_trading_day,expected_revenue_month',
    'data/market/status.csv': 'source,result,data_date,observed_date,expected_date,fresh,stale_kept,source_url,'
                              'fetched_utc,error,history_start,history_rows,missing_tw_sessions,pending_dates,'
                              'backfill_result,backfill_attempted,backfill_added,backfill_error',
    'data/market/freshness.csv': 'checked_utc,verdict,note',
    'results/market_gap_weekly.csv': 'week_start,source,source_result,observed_date,checked_utc,'
                                     'missing_tw_sessions,change_from_last,backfill_result,'
                                     'backfill_attempted,backfill_added,stalled_runs,alert,note',
}


def check_series(path):
    # Only date, numbers, an official URL and a UTC timestamp may enter a public series.
    if __name__ == "__main__":
        from market_sources import COLUMNS, endpoint
    else:
        from scripts.market_sources import COLUMNS, endpoint
    name = path.stem
    expected = ("date", *COLUMNS[name], "source_url", "fetched_utc")
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if tuple(reader.fieldnames or ()) != expected:
            raise ValueError("unexpected CSV columns")
        previous = None
        for r in reader:
            day = dt.date.fromisoformat(r["date"])
            if previous and day <= previous:
                raise ValueError("dates are duplicated or unsorted")
            previous = day
            if (None in r or not all(Decimal(r[k]).is_finite() for k in COLUMNS[name])
                    or dt.datetime.fromisoformat(r["fetched_utc"]).utcoffset() != dt.timedelta(0)):
                raise ValueError("invalid numeric observation or UTC timestamp")
            url = urlsplit(r["source_url"])
            template = urlsplit(endpoint(name, day, day))
            if (url.scheme, url.netloc, url.path) != (template.scheme, template.netloc, template.path):
                raise ValueError("unexpected source URL")
            params = parse_qsl(url.query, keep_blank_values=True)
            expected_params = dict(parse_qsl(template.query))
            if url.fragment or sorted(k for k, _ in params) != sorted(expected_params):
                raise ValueError("unexpected source URL parameters")
            for key, value in params:
                if key == "cosd":
                    dt.date.fromisoformat(value)
                elif key in ("date", "dayDate", "queryStartDate", "queryEndDate"):
                    dt.datetime.strptime(value, "%Y/%m/%d" if "/" in expected_params[key] else "%Y%m%d")
                elif value != expected_params[key]:
                    raise ValueError("unexpected source URL value")



def check_table(path, header):
    """An approved table keeps its own columns, in every row."""
    with path.open(encoding="utf-8", newline="") as f:
        rows = [r for r in csv.reader(f) if r]
    if not rows or ",".join(rows[0]) != header:
        raise ValueError("unexpected CSV columns")
    if any(len(r) != len(rows[0]) for r in rows):
        raise ValueError("a row does not match the columns")


def official_problem(path):
    """The six exchange files name companies such as 永豐金, so their layout is checked, not their words."""
    if __name__ == "__main__":
        from tw_content import SHAPE, content_problem
    else:
        from scripts.tw_content import SHAPE, content_problem
    return content_problem(path.stem, path.read_bytes()) if path.stem in SHAPE else None


def readable(path):
    """Text in either encoding used here, so a Big5 note cannot hide a word."""
    raw = path.read_bytes()
    return raw.decode('utf-8', errors='replace') + '\n' + raw.decode('cp950', errors='replace')


def check_financials(path):
    # Exactly the approved columns, so no personal column can ride along in a large file.
    if __name__ == "__main__":
        import fin_common as fc
    else:
        import importlib.util
        spec = importlib.util.spec_from_file_location('fin_common', pathlib.Path(__file__).with_name('fin_common.py'))
        fc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fc)
    expected = (fc.STATUS_COLUMNS if path.stem == 'status'
                else fc.PERIOD_COLUMNS if path.stem.endswith('_periods') else fc.LATEST_COLUMNS)
    with path.open(encoding='utf-8', newline='') as f:
        reader = csv.reader(f)
        if next(reader, []) != expected:
            raise ValueError('unexpected CSV columns')
        if any(len(row) != len(expected) for row in reader):
            raise ValueError('row with a wrong number of columns')


def _secret_scan():
    if __name__ == "__main__":
        import secret_scan
    else:
        from scripts import secret_scan
    return secret_scan


def problems():
    found = []
    scan = _secret_scan()
    known = scan._known_values()
    for path in sorted(ROOT.rglob('*')):
        if '.git' in path.parts or not path.is_file():
            continue
        if {'__pycache__', '.pytest_cache'} & set(path.parts):
            continue  # local caches are git-ignored and never published
        rel = path.relative_to(ROOT).as_posix()
        # JC 2026-11-28: never leave an API key public. Checked in every file, data included.
        found.extend(f'{rel}: {msg}' for msg in scan.check_path(rel))
        if path.stat().st_size <= scan.MAX_BYTES:
            for no, kind in scan.find_secrets(path.read_text(encoding='utf-8', errors='replace'), known):
                found.append(f'{rel}:{no}: possible {kind} (API keys must never be public)')
        if rel.startswith('data/') and rel not in ALLOWED_DATA:
            found.append(f'{rel}: not an approved public market-data file')
        if rel.startswith('data/market/') and rel in ALLOWED_DATA and path.stem not in ('status', 'freshness'):
            try:
                check_series(path)
            except (ValueError, TypeError, KeyError, csv.Error, InvalidOperation) as exc:
                found.append(f'{rel}: {exc}')
        if ((path.suffix.lower() not in PLAIN or b"\0" in path.read_bytes()) and not rel.startswith(('data/', FIXTURES))
                and rel not in ALLOWED_TABLES and path.name != '.gitignore'):
            found.append(f'{rel}: not an approved public data file')
        if rel in HEADERS:
            try:
                check_table(path, HEADERS[rel])
            except (ValueError, csv.Error) as exc:
                found.append(f'{rel}: {exc}')
        financials = rel.startswith('data/fin/') and rel in ALLOWED_DATA     # names of companies, like the six files
        if financials:
            try:
                check_financials(path)
            except (ValueError, csv.Error) as exc:
                found.append(f'{rel}: {exc}')
        official = rel.startswith('data/tw/') and rel in ALLOWED_DATA and path.stem not in ('status', 'freshness')
        if official:
            problem = official_problem(path)
            if problem:
                found.append(f'{rel}: {problem}')
        elif rel not in WORD_LISTS and not financials:
            hit = PERSONAL.search(rel) or PERSONAL.search(readable(path))
            if hit:
                found.append(f'{rel}: contains "{hit.group(0)}", which belongs in the private repo')
    return found


if __name__ == '__main__':
    bad = problems()
    for line in bad:
        print('BLOCKED', line)
    sys.exit(1 if bad else 0)
