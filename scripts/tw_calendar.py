"""When was the Taiwan stock exchange closed?

Review 2027-01-02: fetch_tw.py and fetch_market.py called any old date a "possible holiday" as long
as every source agreed on it, so a feed that stopped for a whole week still gave a green run.
The exchange publishes its closures a year ahead; a session that is missing from the data and is not
one of these days is a fault, except for a single day (a typhoon is announced the evening before).
A second typhoon day in a row (it happened twice in 2024) does show as STALE and a red run until the market
reopens or the day is added to TYPHOONS: an unneeded alarm is better than a silent week.

Weekdays only. Source: TWSE yearly holiday schedule; 2026 was compared with the real index dates in
data/market/tw_index.csv (the same 242 sessions) and both years with the `holidays` package (XTAI).
Add the next year's days every December. Until then a year that is not here uses the old length rule,
and freshness.csv says so. Standard library only: one workflow step runs before packages are installed.
"""
import datetime as dt

CLOSED = {2026: "01-01 02-12 02-13 02-16 02-17 02-18 02-19 02-20 02-27 04-03 04-06 05-01 06-19 09-25 09-28 "
                "10-09 10-26 12-25",
          2027: "01-01 02-02 02-03 02-04 02-05 02-08 02-09 02-10 03-01 04-05 04-06 04-30 06-09 09-15 09-28 10-11 "
                "10-25 12-24 12-31"}
TYPHOONS = {dt.date(2026, 7, 10), dt.date(2026, 10, 23)}     # unannounced closures; add new ones here
DAYS = TYPHOONS | {dt.date.fromisoformat(f"{year}-{day}") for year, days in CLOSED.items() for day in days.split()}
# The longest closure is Lunar New Year, 12 days between sessions in 2026 (stress test 2026-12-22).
MAX_HOLIDAY_GAP_DAYS = 14
ONE_DAY = dt.timedelta(days=1)


def is_session(day):
    return day.weekday() < 5 and day not in DAYS


def sessions_missed(data_day, expected):
    """Sessions after data_day, up to and including expected; None when a year is not in the table."""
    if {data_day.year, expected.year} - set(CLOSED):
        return None
    days = (data_day + ONE_DAY * i for i in range(1, (expected - data_day).days + 1))
    return sum(map(is_session, days))


def maybe_closed(data_day, expected):
    """Every source stops at data_day although expected was due. Could the exchange simply have been shut?"""
    missed = sessions_missed(data_day, expected)
    if missed is None:
        return 0 < (expected - data_day).days <= MAX_HOLIDAY_GAP_DAYS
    return data_day < expected and missed <= 1


def table_note(today):
    """A reminder while the closures of this year, or from December the next, are not in the table."""
    needed = {today.year, today.year + (today.month == 12)}
    missing = sorted(needed - set(CLOSED))
    return f"closures of {'/'.join(map(str, missing))} are not in scripts/tw_calendar.py yet" if missing else ""
