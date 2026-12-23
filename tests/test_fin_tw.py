import datetime as dt
import pathlib
import sys
import zipfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import fin_common as fc  # noqa: E402
import fin_tw as tw  # noqa: E402


def ctx(cid, *days, extra=""):
    body = f"<xbrli:instant>{days[0]} \r\n</xbrli:instant>" if len(days) == 1 else \
        f"<xbrli:startDate>{days[0]} \r\n</xbrli:startDate><xbrli:endDate>{days[1]} \r\n</xbrli:endDate>"
    return f'<xbrli:context id="{cid}"><xbrli:entity>x</xbrli:entity>{extra}{body}</xbrli:context>'


def fact(name, cid, text, scale="3", sign=""):
    s = f' sign="{sign}"' if sign else ""
    return f'<ix:nonFraction name="{name}" contextRef="{cid}" format="ixt:numdotdecimal" scale="{scale}"{s} decimals="-3" unitRef="TWD">{text}</ix:nonFraction>'


def report(y, rev, ocf_sign="", capex="7", seg=True):
    return "".join([
        '<ix:nonNumeric name="tifrs-notes:CompanyChineseName" contextRef="q">測試公司</ix:nonNumeric>',
        ctx("q", f"{y}-07-01", f"{y}-09-30"), ctx("ytd", f"{y}-01-01", f"{y}-09-30"), ctx("now", f"{y}-09-30"),
        ctx("seg", f"{y}-07-01", f"{y}-09-30", extra='<xbrldi:explicitMember dimension="d">m</xbrldi:explicitMember>'),
        fact("ifrs-full:Revenue", "seg", "1") if seg else "",
        fact("ifrs-full:Revenue", "q", rev), fact("tifrs-notes:Revenue", "q", "5"),
        fact("ifrs-full:CashFlowsFromUsedInOperatingActivities", "ytd", "1,050", sign=ocf_sign),
        fact("ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "ytd", capex, sign="-"),
        fact("ifrs-full:DilutedEarningsLossPerShare", "q", "7.51", scale="0"),
        fact("ifrs-full:Inventories", "now", "-"), fact("ifrs-full:Assets", "now", "2,000")])


def test_scale_sign_and_segments():
    info, flows, inst = tw.parse(report(2026, "1,234", ocf_sign="-"))
    q, y = (dt.date(2026, 7, 1), dt.date(2026, 9, 30)), (dt.date(2026, 1, 1), dt.date(2026, 9, 30))
    assert info["CompanyChineseName"] == "測試公司"
    assert flows["Revenue"] == {q: 1234000}                                   # not the segment or the note
    assert flows["CashFlowsFromUsedInOperatingActivities"] == {y: -1050000}   # a real outflow stays negative
    assert flows["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"] == {y: 7000}
    assert flows["DilutedEarningsLossPerShare"] == {q: 7.51}
    assert inst == {"Assets": {dt.date(2026, 9, 30): 2000000}}                # a dash is not a zero


def test_consolidated_report_is_preferred():
    names = ["tifrs-fr1-m1-ci-cr-1101-2026Q3.html", "tifrs-fr1-m1-ci-ir-1101-2026Q3.html", "readme.txt"]
    for order in (names, names[::-1]):
        assert tw.choose(order) == {"1101": (names[0], "ci")}


def test_only_quarters_past_their_deadline_are_expected():
    assert tw.due_quarters(dt.date(2026, 12, 22), 2) == [(2026, 3), (2026, 2)]
    assert tw.due_quarters(dt.date(2027, 3, 31), 1) == [(2026, 3)]
    assert tw.due_quarters(dt.date(2027, 4, 1), 2) == [(2026, 4), (2026, 3)]


def test_early_filers_are_looked_for_only_after_the_quarter_ended():
    assert tw.early_quarter(dt.date(2026, 12, 22)) is None
    assert tw.early_quarter(dt.date(2027, 2, 1)) == (2026, 4)
    assert tw.early_quarter(dt.date(2027, 4, 20)) == (2027, 1)


def store(*reports):
    s = {}
    for r in reports:
        tw.merge(s, [("1101", "ci", *tw.parse(r))])
    return s


def test_company_that_stopped_filing_is_behind_and_one_never_filing_is_listed():
    s = store(report(2025, "10"))
    _, latest = tw.build(s, {"1101": ("台泥", "上市"), "9999": ("無報表", "上櫃")}, dt.date(2026, 12, 22))
    assert {r["ticker"]: r["status"] for r in latest} == {"1101": "BEHIND", "9999": "NO_DATA"}


def test_later_archive_wins_over_the_original_figure():
    s = store(report(2026, "20"), report(2026, "10"))
    assert s["1101"]["flows"]["Revenue"][(dt.date(2026, 7, 1), dt.date(2026, 9, 30))] == 20000


def test_archive_failure_keeps_old_files(tmp_path, monkeypatch):
    monkeypatch.setattr(tw, "OUT", tmp_path)
    monkeypatch.setattr(tw, "listed", lambda: {str(n): ("x", "上市") for n in range(1800)})
    (tmp_path / "tw_latest.csv").write_text("old")

    def refuse(y, q, folder, *a):
        raise tw.SourceError("only 240 bytes")
    monkeypatch.setattr(tw, "download", refuse)
    assert tw.main() == 1
    assert (tmp_path / "tw_latest.csv").read_text() == "old"
    assert fc.read_csv(tmp_path / "status.csv")[0]["result"] == "FAIL"


def test_banks_holdings_and_insurers_have_revenue():
    # 淨收益 and 保險收入 are filed under their own names, so mapping only Revenue left them blank.
    for tag in ("tifrs-bsci-basi:NetIncome", "tifrs-bsci-fh:NetIncomeLoss", "tifrs-bsci-ins:InsuranceRevenue"):
        html = report(2026, "9").replace("ifrs-full:Revenue", tag)
        s = {}
        tw.merge(s, [("2801", "basi", *tw.parse(html))])
        _, latest = tw.build(s, {"2801": ("x", "上市")}, dt.date(2026, 12, 22))
        assert latest[0]["revenue"] == 9000, tag


@pytest.mark.parametrize("broken", ["crash", "killed", "newest archive half empty"])
def test_no_failure_leaves_an_old_ok(tmp_path, monkeypatch, broken):
    codes = [str(n) for n in range(1000, 1040)]
    fc.update_status(tmp_path / "status.csv", {"market": "TW", "result": "OK", "checked_utc": "x", "last_ok_utc": "last week"})
    monkeypatch.setattr(tw, "OUT", tmp_path)
    monkeypatch.setattr(tw, "MIN_COMPANIES", 10)
    monkeypatch.setattr(tw, "listed", lambda: {c: ("x", "上市") for c in codes})
    monkeypatch.setattr(tw, "early_quarter", lambda d: None)
    monkeypatch.setattr(tw, "due_quarters", lambda d, n: [(2026, 3), (2025, 3)][:n])

    def download(y, q, folder, *a):
        if broken == "crash":
            raise TypeError("x")
        if broken == "killed":
            raise KeyboardInterrupt
        path = tmp_path / f"{y}.zip"
        with zipfile.ZipFile(path, "w") as z:
            for c in codes[::2] if y == 2026 else codes:
                z.writestr(f"tifrs-fr1-m1-ci-cr-{c}-{y}Q{q}.html", report(y, "10"))
        return path
    monkeypatch.setattr(tw, "download", download)
    try:
        assert tw.main() == 1
    except KeyboardInterrupt:
        pass
    row = fc.read_csv(tmp_path / "status.csv")[0]
    assert broken != "newest archive half empty" or "20 of 40" in row["note"], row["note"]
    assert (row["result"], row["last_ok_utc"]) == ("FAIL", "last week") and not (tmp_path / "tw_latest.csv").exists()


def test_emerging_company_with_only_a_half_year_report_is_current():
    # Their second-quarter report has January to June only; the year before used to be shown as the newest.
    def half(y, rev):
        return "".join(['<ix:nonNumeric name="tifrs-notes:Market" contextRef="h">Emerging stock market</ix:nonNumeric>',
                        ctx("h", f"{y}-01-01", f"{y}-06-30"), ctx("p", f"{y - 1}-01-01", f"{y - 1}-06-30"),
                        ctx("fy", f"{y - 1}-01-01", f"{y - 1}-12-31"),
                        fact("ifrs-full:Revenue", "h", rev), fact("ifrs-full:Revenue", "p", "40"),
                        fact("ifrs-full:Revenue", "fy", "100")])
    row = tw.build(store(half(2026, "60")), {}, dt.date(2026, 12, 22))[1][0]
    assert (row["market"], row["status"], row["basis"], row["period_end"]) == ("興櫃", "OK", "H", "2026-06-30")
    assert (row["revenue"], row["revenue_prior_year"], row["revenue_ttm"]) == (60000, 40000, 120000)


def _year_to_date(y, now, before=None, full=None):
    """A third-quarter report (nine months, and the year before when given) or an annual report (`full`)."""
    out = [ctx("ytd", f"{y}-01-01", f"{y}-09-30"), ctx("p", f"{y - 1}-01-01", f"{y - 1}-09-30"), ctx("fy", f"{y}-01-01", f"{y}-12-31"),
           ctx("q", f"{y}-07-01", f"{y}-09-30")]
    for cid, v in (("ytd", now), ("p", before), ("fy", full), ("q", now and "30")):
        if v:
            out += [fact("ifrs-full:ProfitLossAttributableToOwnersOfParent", cid, v), fact("ifrs-full:Revenue", cid, v)]
    return "".join(out)


@pytest.mark.parametrize("before, ttm", [("75", 130000), ("40", None)])
def test_restated_nine_months_are_not_subtracted_from_the_original_full_year(before, ttm):
    """2883 (2026-12-23): nine months of 2025 were restated in the 2026 reports, the full year was not.
    Full year minus restated nine months gave a fourth quarter larger than the whole year."""
    s = store(_year_to_date(2026, "105", before), _year_to_date(2025, None, full="100"), _year_to_date(2025, "75"))
    periods, latest = tw.build(s, {"1101": ("x", "上市")}, dt.date(2026, 12, 22))
    q4 = [r.get("net_income") for r in periods if r["period_type"] == "Q" and r["period_end"] == "2025-12-31"]
    assert q4 == ([25000] if ttm else [])
    row = latest[0]
    assert row.get("net_income_ttm") == ttm
    if not ttm:
        assert "net_income_ttm" in row["missing"]
