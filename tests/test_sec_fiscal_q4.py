"""Companies whose fiscal year does not end in December (AAPL, MU, AVGO, ...) file Q1-Q3
as single quarters (10-Q) but their fourth quarter only inside the full-year 10-K figure.
SEC's calendar frame for that quarter therefore has no entry for them, and the old script
left them out of data/sec_revenue.csv with no revenue YoY.

The fourth quarter is derived as reported full year minus the three reported quarters,
only when those three quarters tile the fiscal year from its start, the remainder is
80-120 days long and positive. Otherwise the company stays without a value.

The numbers below are SEC-reported values (every frame row has start/end/val), except
AVGO's FY2026 total, which is a hypothetical placeholder.
"""
import csv
import datetime as dt
import importlib.util
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sec_revenue_fq4", ROOT / "scripts/sec_revenue.py")
sec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sec)

AAPL, COST, NVDA, MU, AVGO = 320193, 909832, 1045810, 723125, 1730168
R0, R1 = sec.REV[0], sec.REV[1]
FACTS = {
    (R0, "CY2026"): {AAPL: ("2025-09-28", "2026-09-26", 478834000000),
                     COST: ("2025-09-01", "2026-08-30", 303154000000),
                     MU: ("2025-08-29", "2026-09-03", 133188000000)},
    (R0, "CY2025Q4"): {AAPL: ("2025-09-28", "2025-12-27", 143756000000),
                       COST: ("2025-09-01", "2025-11-23", 67307000000),
                       MU: ("2025-08-29", "2025-11-27", 13643000000),
                       AVGO: ("2025-11-03", "2026-02-01", 19311000000)},
    (R0, "CY2026Q1"): {AAPL: ("2025-12-28", "2026-03-28", 111184000000),
                       COST: ("2026-02-16", "2026-05-10", 70527000000),   # COST's second quarter has no frame
                       MU: ("2025-11-28", "2026-02-26", 23860000000),
                       AVGO: ("2026-02-02", "2026-05-03", 22187000000)},
    (R0, "CY2026Q2"): {AAPL: ("2026-03-29", "2026-06-27", 109417000000),
                       MU: ("2026-02-27", "2026-05-28", 41456000000),
                       AVGO: ("2026-05-04", "2026-08-02", 29591000000)},
    (R0, "CY2025"): {AAPL: ("2024-09-29", "2025-09-27", 416161000000),
                     COST: ("2024-09-02", "2025-08-31", 275235000000),
                     MU: ("2024-08-30", "2025-08-28", 37378000000),
                     AVGO: ("2024-11-04", "2025-11-02", 63887000000)},
    (R0, "CY2024Q4"): {AAPL: ("2024-09-29", "2024-12-28", 124300000000),
                       MU: ("2024-08-30", "2024-11-28", 8709000000),
                       AVGO: ("2024-11-04", "2025-02-02", 14916000000)},
    (R0, "CY2025Q1"): {AAPL: ("2024-12-29", "2025-03-29", 95359000000),
                       MU: ("2024-11-29", "2025-02-27", 8053000000),
                       AVGO: ("2025-02-03", "2025-05-04", 15004000000),
                       COST: ("2025-02-17", "2025-05-11", 63205000000)},
    (R0, "CY2025Q2"): {AAPL: ("2025-03-30", "2025-06-28", 94036000000),
                       MU: ("2025-02-28", "2025-05-29", 9301000000),
                       AVGO: ("2025-05-05", "2025-08-03", 15952000000)},
    # NVIDIA: this quarter's 10-Q not filed yet; last year's quarter exists
    (R1, "CY2025Q3"): {NVDA: ("2025-07-28", "2025-10-26", 57006000000)},
}
FILLER = 20   # calendar-quarter companies so the quarter passes the completeness check


def fake_sec(facts, filler=FILLER):
    facts = {k: dict(v) for k, v in facts.items()}
    for i in range(filler):
        cik = 10_000_000 + i
        facts.setdefault((R0, "CY2026Q3"), {})[cik] = ("2026-07-01", "2026-09-30", 110)
        facts.setdefault((R0, "CY2025Q3"), {})[cik] = ("2025-07-01", "2025-09-30", 100)
    names = {AAPL: "AAPL", COST: "COST", NVDA: "NVDA", MU: "MU", AVGO: "AVGO"}
    names.update({10_000_000 + i: f"F{i}" for i in range(filler)})
    tick = {str(n): {"cik_str": c, "ticker": t, "title": t + " Inc"} for n, (c, t) in enumerate(names.items())}

    def get(url):
        if url.endswith("company_tickers.json"):
            return tick
        m = re.search(r"/frames/us-gaap/(\w+)/USD/(CY\d{4}(?:Q\d)?)\.json$", url)
        rows = facts.get((m.group(1), m.group(2))) if m else None
        if not rows:
            return None
        return {"data": [{"cik": c, "start": s, "end": e, "val": v} for c, (s, e, v) in rows.items()]}
    return get


def run_main(tmp_path, monkeypatch, get):
    monkeypatch.setattr(sec, "get", get)
    if sec.statements.__name__ == "statements":       # a test may bring its own
        monkeypatch.setattr(sec, "statements", lambda today: ([], None))
    monkeypatch.setattr(sec, "MIN_STATEMENTS", 0)
    monkeypatch.setattr(sec, "MIN_COMPANIES", 1)   # 20 filler companies stand in for the usual ~3,500
    monkeypatch.chdir(tmp_path)

    class Clock(dt.datetime):
        @classmethod
        def utcnow(cls):
            return dt.datetime(2026, 12, 7, 2, 32)
    monkeypatch.setattr(sec.dt, "datetime", Clock)
    sec.main()
    with open(tmp_path / "data/sec_revenue.csv", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        header = reader.fieldnames
        return header, {r["ticker"]: r for r in reader}


def test_fiscal_q4_companies_get_yoy_from_annual_minus_three_quarters(tmp_path, monkeypatch):
    header, rows = run_main(tmp_path, monkeypatch, fake_sec(FACTS))
    assert header == ["ticker", "cik", "name", "quarter", "revenue", "revenue_prior_year",
                      "revenue_yoy_pct", "revenue_concept", "net_income", "net_income_prior_year", "updated"]
    aapl = rows.get("AAPL")
    assert aapl is not None, "AAPL (September fiscal year) silently missing from the US revenue file"
    # 478,834 - (143,756 + 111,184 + 109,417) = 114,477; prior 416,161 - 313,695 = 102,466
    assert int(aapl["revenue"]) == 114477000000 and int(aapl["revenue_prior_year"]) == 102466000000
    assert float(aapl["revenue_yoy_pct"]) == round((114477 / 102466 - 1) * 100, 2)
    assert aapl["quarter"] == "CY2026Q3"
    assert aapl["revenue_concept"].endswith("(FY minus Q1-Q3)")   # labelled as derived
    mu = rows.get("MU")
    assert mu is not None and int(mu["revenue"]) == 133188000000 - 78959000000
    # not derivable (COST Q2 has no frame) or not filed yet (NVDA, AVGO without its 10-K): no value
    assert "COST" not in rows and "NVDA" not in rows and "AVGO" not in rows
    # calendar-quarter companies unchanged
    assert rows["F0"]["revenue_concept"] == R0 and rows["F0"]["revenue_yoy_pct"] == "10.0"


def test_fiscal_year_ending_early_in_a_quarter_gets_q4_after_its_10k(tmp_path, monkeypatch):
    """AVGO-style year ending 2026-11-01: Q4 = Aug 3 - Nov 1, midpoint Sep 17 = calendar Q3."""
    facts = {k: dict(v) for k, v in FACTS.items()}
    facts[(R0, "CY2026")][AVGO] = ("2025-11-03", "2026-11-01", 104000000000)
    _, rows = run_main(tmp_path, monkeypatch, fake_sec(facts))
    avgo = rows.get("AVGO")
    assert avgo is not None, "FY2026 10-K filed but still no fiscal Q4 / YoY"
    assert int(avgo["revenue"]) == 104000000000 - (19311 + 22187 + 29591) * 10**6
    assert int(avgo["revenue_prior_year"]) == 18015000000   # 63,887 - (14,916 + 15,004 + 15,952)
    assert avgo["revenue_concept"].endswith("(FY minus Q1-Q3)")


def test_quarters_that_do_not_tile_the_year_are_not_derived(tmp_path, monkeypatch):
    """A missing middle quarter means FY minus Q1-Q3 would be wrong: leave the company out."""
    facts = {k: dict(v) for k, v in FACTS.items()}
    del facts[(R0, "CY2026Q1")][AAPL]
    _, rows = run_main(tmp_path, monkeypatch, fake_sec(facts))
    assert "AAPL" not in rows
    assert rows["MU"]["revenue_concept"].endswith("(FY minus Q1-Q3)")
