"""Rules that turn filed facts into periods. Every expected number is hand-computed."""
import datetime as dt
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import fin_common as fc  # noqa: E402

D = dt.date


def ytd(y, a, b, c, full):
    """Year-to-date figures as Taiwan and US cash-flow statements report them."""
    s = D(y, 1, 1)
    out = {(s, D(y, 3, 31)): a, (s, D(y, 6, 30)): b, (s, D(y, 9, 30)): c, (s, D(y, 12, 31)): full}
    return {k: v for k, v in out.items() if v is not None}


def test_year_to_date_figures_become_single_quarters():
    q = fc.quarters_of(ytd(2025, 10, 25, 45, 100))
    assert [(q[e][1], q[e][2]) for e in sorted(q)] == [(10, False), (15, True), (20, True), (55, True)]


def test_a_missing_quarter_is_not_spread_over_its_neighbours():
    q = fc.quarters_of(ytd(2025, 10, None, 45, 100))     # half-year figure never filed
    assert sorted(q) == [D(2025, 3, 31), D(2025, 12, 31)]  # Q3 = 45-10 would be two quarters


def test_filed_quarter_beats_the_subtraction():
    f = ytd(2025, 10, 25, None, None)
    f[(D(2025, 4, 1), D(2025, 6, 30))] = 14              # restated single quarter
    assert fc.quarters_of(f)[D(2025, 6, 30)] == (D(2025, 4, 1), 14, False)


def test_ttm_is_year_plus_ytd_minus_prior_ytd():
    f = {**ytd(2025, None, None, 45, 100), **ytd(2026, None, None, 70, None)}
    assert fc.ttm_of(f)[D(2026, 9, 30)][1] == 125        # 100 + 70 - 45


def test_ttm_blank_when_last_years_ytd_is_absent():
    f = {**ytd(2025, None, None, None, 100), **ytd(2026, None, None, 70, None)}
    assert D(2026, 9, 30) not in fc.ttm_of(f)


def test_ttm_from_four_quarters_needs_all_four_consecutive():
    q = [(D(2025, 10, 1), D(2025, 12, 31)), (D(2026, 1, 1), D(2026, 3, 31)),
         (D(2026, 4, 1), D(2026, 6, 30)), (D(2026, 7, 1), D(2026, 9, 30))]
    f = dict(zip(q, (1, 2, 3, 4)))
    assert fc.ttm_of(f)[D(2026, 9, 30)][1] == 10
    del f[q[1]]
    assert D(2026, 9, 30) not in fc.ttm_of(f)


FLOW = {"revenue": [["Total", "Customers"], ["WithTax"]], "net_income": [["NI"]],
        "operating_cash_flow": [["OCF"]], "capex": [["Capex"]]}
SHARE = {"eps_diluted": ["EPS"], "diluted_shares": ["SH"]}
INST = {"total_assets": [[(["A"], True)]], "equity": [[(["E"], True)]],
        "debt_current": [[(["DC"], True)], [(["LTC"], True), (["CP"], False)]]}


def company(**over):
    f = {"Total": {**ytd(2025, 10, 25, 45, 100), **ytd(2026, 20, 45, 75, None)},
         "Customers": {**ytd(2025, 9, 9, 9, 9), **ytd(2026, 9, 9, 9, None)},
         "NI": {**ytd(2025, 1, 3, 6, 10), **ytd(2026, 2, 5, 9, None)},
         "OCF": {**ytd(2025, 1, 2, 3, 4), **ytd(2026, 2, 4, 7, None)},
         "Capex": {**ytd(2025, 1, 1, 1, 2), **ytd(2026, 1, 2, 3, None)}}
    f.update(over)
    return f


def rows(flows, inst=None):
    return fc.period_rows(flows, inst or {}, FLOW, SHARE, INST)


def test_latest_row_numbers():
    r = fc.latest_row(rows(company(), {"A": {D(2026, 9, 30): 500}}), "2026-09-30")
    assert (r["revenue"], r["revenue_prior_year"], r["revenue_yoy_pct"]) == (30, 20, 50.0)
    assert (r["revenue_ttm"], r["operating_cash_flow_ttm"], r["capex_ttm"], r["free_cash_flow_ttm"]) == (130, 8, 4, 4)
    assert r["status"] == "OK" and "equity" in r["missing"].split("/")


def test_a_company_with_a_newer_report_than_our_numbers_is_never_ok():
    """The failure this guards against: utilities whose Q3 was filed but absent from the bulk
    file looked exactly like up-to-date companies."""
    assert fc.latest_row(rows(company()), "2026-12-31")["status"] == "BEHIND"
    assert fc.latest_row(rows(company()), None)["status"] == "UNKNOWN"


def test_total_revenue_is_used_not_the_customer_contract_part():
    assert rows(company())[0]["revenue_concept"] == "Total"


def test_missing_cash_flow_stays_blank_and_is_named():
    r = fc.latest_row(rows(company(OCF={})), "2026-09-30")
    assert "operating_cash_flow_ttm" not in r and "free_cash_flow_ttm" not in r
    assert "operating_cash_flow_ttm" in r["missing"].split("/")


def test_growth_blank_after_a_loss_making_or_zero_base():
    f = company(Total=ytd(2026, 20, 45, 75, None))
    assert "revenue_yoy_pct" not in fc.latest_row(rows(f), "2026-09-30")


def test_short_term_debt_rules():
    e = D(2026, 9, 30)
    rule = INST["debt_current"]
    assert fc.instant_value({"LTC": {e: 5}, "CP": {e: 2}}, rule, e) == (7, True)
    assert fc.instant_value({"LTC": {e: 5}}, rule, e) == (5, False)
    assert fc.instant_value({"CP": {e: 2}}, rule, e) == (None, False)   # incomplete, so blank
    assert fc.instant_value({"DC": {e: 0}}, rule, e) == (0, False)      # a filed zero is a number


def test_rolling_twelve_months_is_not_a_fiscal_year():
    f = company()
    f["Total"][(D(2025, 10, 1), D(2026, 9, 30))] = 130
    got = fc.period_rows(f, {}, FLOW, SHARE, INST, year_ends={D(2025, 12, 31)})
    assert [r["period_end"] for r in got if r["period_type"] == "FY"] == ["2025-12-31"]


def test_failed_run_keeps_last_ok_date(tmp_path):
    p = tmp_path / "status.csv"
    fc.update_status(p, {"market": "US", "result": "OK", "checked_utc": "a", "last_ok_utc": "a", "companies_with_data": 5})
    fc.update_status(p, {"market": "US", "result": "FAIL", "checked_utc": "b", "note": "x"})
    r = fc.read_csv(p)[0]
    assert (r["result"], r["checked_utc"], r["last_ok_utc"], r["companies_with_data"]) == ("FAIL", "b", "a", "5")


def test_a_sold_business_does_not_create_a_false_quarter():
    """Full year filed before the sale (100), nine months restated after it (45 -> 30)."""
    f, revised = ytd(2025, 10, 20, 30, 100), {(D(2025, 1, 1), D(2025, 9, 30))}
    assert D(2025, 12, 31) in fc.quarters_of(f)                  # the old rule: 100 - 30 = 70
    assert D(2025, 12, 31) not in fc.quarters_of(f, revised)
    f.update(ytd(2026, None, None, 40, None))
    assert D(2026, 9, 30) not in fc.ttm_of(f, revised)


def test_figure_filed_in_the_wrong_scale_is_not_subtracted():
    f = {**ytd(2025, None, None, 144133000, 195382), **ytd(2026, None, None, 151311000, None)}
    assert D(2026, 9, 30) not in fc.ttm_of(f)


def test_two_ttm_routes_that_disagree_give_a_blank():
    f = {**ytd(2025, None, None, 45, 100), **ytd(2026, None, None, 70, None)}
    for a, b, v in (((2025, 10, 1), (2025, 12, 31), 20), ((2026, 1, 1), (2026, 3, 31), 20),
                    ((2026, 4, 1), (2026, 6, 30), 25), ((2026, 7, 1), (2026, 9, 30), 25)):
        f[(D(*a), D(*b))] = v                                    # 90, but the other route says 125
    assert D(2026, 9, 30) not in fc.ttm_of(f)


def test_fee_income_alone_is_not_shown_as_revenue():
    f = company()
    del f["Total"][(D(2026, 1, 1), D(2026, 9, 30))]              # newest total not filed
    r = rows(f)[0]
    assert r["period_end"] == "2026-09-30" and "revenue" not in r


def test_one_balance_tagged_twice_is_counted_once():
    e = D(2026, 9, 30)
    assert fc.instant_value({"LTC": {e: 683}, "CP": {e: 683}}, INST["debt_current"], e) == (683, False)


def test_year_that_disagrees_with_its_quarters_is_flagged():
    f = company()
    assert "revenue_basis_conflict" not in fc.latest_row(rows(f), "2026-09-30")["missing"]
    for a, b, v in (((2025, 1, 1), (2025, 3, 31), 8), ((2025, 4, 1), (2025, 6, 30), 9),
                    ((2025, 7, 1), (2025, 9, 30), 9), ((2025, 10, 1), (2025, 12, 31), 9)):
        f["Total"][(D(*a), D(*b))] = v                           # 35 against a filed year of 100
    r = fc.latest_row(rows(f), "2026-09-30")
    assert "revenue_basis_conflict" in r["missing"]
    assert "revenue_ttm" not in r and "revenue_ttm" in r["missing"]     # Honeywell: would mix two bases


def test_year_end_quarter_uses_the_filed_full_year_share_count():
    # The fourth quarter is a subtraction, so it has no share count of its own.
    q = {"period_type": "Q", "period_start": "2026-07-01", "period_end": "2026-09-30", "revenue": 1, "_ttm": {}, "_prior": {}}
    y = {**q, "period_type": "FY", "period_start": "2025-10-01", "diluted_shares": 4883}
    assert fc.latest_row([q, y])["diluted_shares"] == 4883
    older = {**y, "period_end": "2025-09-30"}
    assert "diluted_shares" not in fc.latest_row([q, older])
