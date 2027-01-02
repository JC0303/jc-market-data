"""Say "not finished" in the freshness files before a run starts; the run replaces it with its verdict.

Review 2027-01-02: freshness was written only at the very end, so a run that crashed half-way, or never
got past installing packages, left yesterday's "OK" beside today's files. Standard library only.

Usage: python scripts/run_marker.py tw|market
"""
import csv
import datetime as dt
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
VERDICT = "INCOMPLETE"
NOTE = "this run started but did not finish; do not use these files as today's data"
TPE = dt.timezone(dt.timedelta(hours=8))


def write(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n" if len(row) == 3 else "\r\n")
        writer.writerows([row.keys(), row.values()])


def mark(kind, out, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    if kind == "market":
        write(out / "freshness.csv", dict(checked_utc=now.isoformat(timespec="seconds"), verdict=VERDICT, note=NOTE))
        return
    row = dict(checked_utc=now.strftime("%Y-%m-%d %H:%M UTC"), checked_taipei=now.astimezone(TPE).strftime("%Y-%m-%d %H:%M"),
               verdict=VERDICT, note=NOTE, expected_trading_day="", expected_revenue_month="")
    write(out / "freshness.csv", row)
    (out / "freshness.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:] not in (["tw"], ["market"]):
        sys.exit("usage: run_marker.py tw|market")
    mark(sys.argv[1], ROOT / "data" / sys.argv[1])
