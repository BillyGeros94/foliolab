from datetime import date

import pandas as pd

from pipeline.build_financials import company_metrics, pick, unit_kind

E24, E23 = date(2024, 12, 31), date(2023, 12, 31)
MAP = pd.DataFrame([("revenue", "ifrs-full", "Revenue", 1), ("revenue", "ifrs-full", "RevenueFromContractsWithCustomers", 2),
                    ("total_assets", "ifrs-full", "Assets", 1), ("total_equity", "ifrs-full", "Equity", 1),
                    ("total_liabilities", "ifrs-full", "Liabilities", 1), ("net_interest_income", "ifrs-full", "InterestRevenueExpense", 1)],
                   columns=["metric", "taxonomy", "concept", "priority"])
DEFS = pd.DataFrame([("revenue", "flow", "currency", "non-banks"), ("total_assets", "stock", "currency", "all"),
                     ("total_equity", "stock", "currency", "all"), ("total_liabilities", "stock", "currency", "all"),
                     ("net_interest_income", "flow", "currency", "banks")],
                    columns=["metric", "kind", "unit_kind", "applies_to"])


def fact(concept, end, value, filing, filed, current_end, start=None, unit="iso4217:EUR"):
    return {"taxonomy": "ifrs-full", "concept": concept, "period_type": "duration" if start else "instant", "start": start,
            "end": end, "unit": unit, "value": value, "filing_id": filing, "filed": filed, "current_end": current_end}


def test_unit_kind():
    assert unit_kind("iso4217:EUR") == "currency" and unit_kind("USD") == "currency"
    assert unit_kind("iso4217:EUR/xbrli:shares") == "currency_per_share" and unit_kind("USD/shares") == "currency_per_share"
    assert unit_kind("xbrli:shares") == "shares" and unit_kind("pure") == "other"


def test_reported_vs_latest_and_restatement():
    f = pd.DataFrame([fact("Assets", E23, 100.0, "r23", date(2024, 3, 1), E23),
                      fact("Assets", E23, 104.0, "r24", date(2025, 3, 1), E24)])       # restated in the next report
    r = pick(f, MAP[MAP.metric == "total_assets"], E23, "stock", "currency")
    assert (r["value"], r["value_reported"], r["value_latest"], r["restated"], r["value_source"]) == (100.0, 100.0, 104.0, True, "own_report")


def test_priority_and_twelve_month_rule():
    f = pd.DataFrame([fact("RevenueFromContractsWithCustomers", E24, 90.0, "r", date(2025, 3, 1), E24, start=date(2024, 1, 1)),
                      fact("Revenue", E24, 95.0, "r", date(2025, 3, 1), E24, start=date(2024, 1, 1)),
                      fact("Revenue", E24, 30.0, "r", date(2025, 3, 1), E24, start=date(2024, 10, 1))])   # a quarter: ignored
    r = pick(f, MAP[MAP.metric == "revenue"], E24, "flow", "currency")
    assert r["value"] == 95.0 and r["concept"] == "ifrs-full:Revenue"


def test_derived_values_and_bank_rules():
    f = pd.DataFrame([fact("CurrentAssets", E24, 30.0, "r", date(2025, 3, 1), E24), fact("NoncurrentAssets", E24, 70.0, "r", date(2025, 3, 1), E24),
                      fact("Equity", E24, 40.0, "r", date(2025, 3, 1), E24),
                      fact("Revenue", E24, 9.0, "r", date(2025, 3, 1), E24, start=date(2024, 1, 1)),
                      fact("InterestRevenueExpense", E24, 5.0, "r", date(2025, 3, 1), E24, start=date(2024, 1, 1))])
    rows = {r["metric"]: r for r in company_metrics(f, [E24], MAP, DEFS, is_bank=False)}
    assert rows["total_assets"]["value"] == 100.0 and rows["total_assets"]["derived"]
    assert rows["total_liabilities"]["value"] == 60.0 and rows["total_liabilities"]["derived"]
    assert "net_interest_income" not in rows and rows["revenue"]["value"] == 9.0
    bank = {r["metric"] for r in company_metrics(f, [E24], MAP, DEFS, is_bank=True)}
    assert "revenue" not in bank and "net_interest_income" in bank


def test_share_scale_correction_only_when_unambiguous():
    from pipeline.build_financials import correct_share_scale
    def rows(shares):
        return [{"fiscal_year_end": E24, "metric": "eps_basic", "value": 2.0},
                {"fiscal_year_end": E24, "metric": "net_income", "value": 2e9},
                {"fiscal_year_end": E24, "metric": "shares_weighted_basic", "value": shares, "value_reported": shares, "value_latest": shares}]
    fixed = {r["metric"]: r for r in correct_share_scale(rows(1e6))}            # tagged in thousands
    assert fixed["shares_weighted_basic"]["value"] == 1e9 and fixed["shares_weighted_basic"]["correction"] == "shares_x1000"
    left = {r["metric"]: r for r in correct_share_scale(rows(0.8e9))}           # 20% gap: not a scale error
    assert left["shares_weighted_basic"]["value"] == 0.8e9 and left["shares_weighted_basic"]["correction"] == ""


def test_report_scale_correction():
    from pipeline.build_financials import correct_report_scale
    def group(own, latest, later_filing=None):
        return [{"fiscal_year_end": E24, "metric": "total_assets", "value": own, "value_reported": own, "value_latest": latest,
                 "value_source": "own_report", "unit": "DKK", "correction": "", "filing_id": "own",
                 "filing_id_latest": later_filing or "own"},
                {"fiscal_year_end": E24, "metric": "revenue", "value": own / 10, "value_reported": own / 10, "value_latest": own / 10,
                 "value_source": "own_report", "unit": "DKK", "correction": "", "filing_id": "own"},
                {"fiscal_year_end": E24, "metric": "eps_basic", "value": 5.0, "value_reported": 5.0, "value_latest": 5.0,
                 "value_source": "own_report", "unit": "DKK/shares", "correction": "", "filing_id": "own"}]
    rows = {r["metric"]: r for r in correct_report_scale(group(9.9e6, 9.9e6), {"2024-12-31": 9.9e9})}   # thousands tagged as units
    assert rows["total_assets"]["value"] == 9.9e9 and rows["revenue"]["value"] == 9.9e8
    assert rows["eps_basic"]["value"] == 5.0 and "report_scale_x1000" in rows["revenue"]["correction"]
    ok = {r["metric"]: r for r in correct_report_scale(group(9.9e9, 9.9e9, "later"), {"2024-12-31": 9.9e6})}   # later report confirms: no change
    assert ok["total_assets"]["value"] == 9.9e9 and ok["total_assets"]["correction"] == ""


def _sec(concept, value, filing="f1", end=E24):
    return {"taxonomy": "us-gaap", "concept": concept, "period_type": "instant", "start": None, "end": end, "unit": "USD",
            "value": value, "filing_id": filing, "filed": date(2025, 2, 1), "current_end": end}


def _got(**metrics):
    return {m: {"value": v, "value_reported": v, "value_latest": v, "unit": "USD", "concept": f"us-gaap:{c}", "derived": False,
                "value_source": "own_report", "filing_id": fid, "filing_id_latest": fid, "correction": ""}
            for m, (c, v, fid) in metrics.items()}


def test_reconcile_adds_unmapped_mezzanine_tag():
    from pipeline.build_financials import reconcile_balance
    f = pd.DataFrame([_sec("Assets", 100.0), _sec("Liabilities", 50.0), _sec("RedeemableNoncontrollingInterestEquityFairValue", 8.0),
                      _sec("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", 42.0)])
    got = _got(total_assets=("Assets", 100.0, "f1"), total_liabilities=("Liabilities", 50.0, "f1"),
               total_equity=("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", 42.0, "f1"))
    reconcile_balance(got, f, E24)
    assert got["temporary_equity"]["value"] == 8.0 and "Redeemable" in got["temporary_equity"]["concept"]


def test_reconcile_drops_mezzanine_tag_already_inside_equity():
    from pipeline.build_financials import reconcile_balance
    f = pd.DataFrame([_sec("Assets", 100.0), _sec("Liabilities", 60.0), _sec("RedeemableNoncontrollingInterestEquityCarryingAmount", 5.0),
                      _sec("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", 40.0)])
    got = _got(total_assets=("Assets", 100.0, "f1"), total_liabilities=("Liabilities", 60.0, "f1"),
               total_equity=("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", 40.0, "f1"),
               temporary_equity=("RedeemableNoncontrollingInterestEquityCarryingAmount", 5.0, "f1"))
    reconcile_balance(got, f, E24)
    assert "temporary_equity" not in got and "dropped" in got["total_equity"]["correction"]


def test_reconcile_never_mixes_filings_and_fixes_bad_equity_tag():
    from pipeline.build_financials import reconcile_balance
    # own report: the 'including minorities' tag is wrong (-3), parent equity + minorities is right
    f = pd.DataFrame([_sec("Assets", 100.0), _sec("Liabilities", 70.0),
                      _sec("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", -3.0),
                      _sec("StockholdersEquity", 28.0), _sec("MinorityInterest", 2.0),
                      _sec("Liabilities", 90.0, filing="later")])
    got = _got(total_assets=("Assets", 100.0, "f1"), total_liabilities=("Liabilities", 90.0, "later"),
               total_equity=("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", -3.0, "f1"))
    reconcile_balance(got, f, E24)
    assert got["total_liabilities"]["value"] == 70.0 and got["total_liabilities"]["filing_id"] == "f1"
    assert got["total_equity"]["value"] == 30.0 and got["total_equity"]["derived"]


def test_reconcile_liabilities_tagged_as_total():
    from pipeline.build_financials import reconcile_balance
    f = pd.DataFrame([{**_sec("Assets", 100.0), "taxonomy": "ifrs-full"}, {**_sec("Liabilities", 100.0), "taxonomy": "ifrs-full"},
                      {**_sec("Equity", 30.0), "taxonomy": "ifrs-full"}])
    got = _got(total_assets=("Assets", 100.0, "f1"), total_liabilities=("Liabilities", 100.0, "f1"), total_equity=("Equity", 30.0, "f1"))
    reconcile_balance(got, f, E24)
    assert got["total_liabilities"]["value"] == 70.0 and got["total_liabilities"]["derived"]


def _ifrs(concept, value):
    return {**_sec(concept, value), "taxonomy": "ifrs-full"}


def test_reconcile_flips_a_slipped_sign_only_when_it_balances():
    from pipeline.build_financials import reconcile_balance
    # Coats 2021: liabilities tagged negative
    f = pd.DataFrame([_ifrs("Assets", 100.0), _ifrs("Liabilities", -60.0), _ifrs("Equity", 40.0)])
    got = _got(total_assets=("Assets", 100.0, "f1"), total_liabilities=("Liabilities", -60.0, "f1"), total_equity=("Equity", 40.0, "f1"))
    reconcile_balance(got, f, E24)
    assert got["total_liabilities"]["value"] == 60.0 and "sign_flipped" in got["total_liabilities"]["correction"]
    # Digital Bros 2022: liabilities, equity and the parent's equity all negative
    f = pd.DataFrame([_ifrs("Assets", 100.0), _ifrs("Liabilities", -60.0), _ifrs("Equity", -40.0)])
    got = _got(total_assets=("Assets", 100.0, "f1"), total_liabilities=("Liabilities", -60.0, "f1"), total_equity=("Equity", -40.0, "f1"),
               equity_parent=("Equity", -39.0, "f1"))
    reconcile_balance(got, f, E24)
    assert (got["total_liabilities"]["value"], got["total_equity"]["value"], got["equity_parent"]["value"]) == (60.0, 40.0, 39.0)
    # Edenred: genuinely negative equity balances as it is
    f = pd.DataFrame([_ifrs("Assets", 100.0), _ifrs("Liabilities", 110.0), _ifrs("Equity", -10.0)])
    got = _got(total_assets=("Assets", 100.0, "f1"), total_liabilities=("Liabilities", 110.0, "f1"), total_equity=("Equity", -10.0, "f1"))
    reconcile_balance(got, f, E24)
    assert got["total_equity"]["value"] == -10.0 and got["total_liabilities"]["correction"] == ""


def test_reconcile_liabilities_subtotal_replaced_when_the_filing_balances():
    from pipeline.build_financials import reconcile_balance
    # Alm. Brand 2024: Liabilities 4.5bn is a subtotal; the filing's equity + liabilities = assets
    f = pd.DataFrame([_ifrs("Assets", 35.4), _ifrs("Liabilities", 4.5), _ifrs("Equity", 13.4), _ifrs("EquityAndLiabilities", 35.4)])
    got = _got(total_assets=("Assets", 35.4, "f1"), total_liabilities=("Liabilities", 4.5, "f1"), total_equity=("Equity", 13.4, "f1"))
    reconcile_balance(got, f, E24)
    assert abs(got["total_liabilities"]["value"] - 22.0) < 1e-9 and "subtotal" in got["total_liabilities"]["correction"]
    # without the filing's own total nothing is derived
    f = pd.DataFrame([_ifrs("Assets", 35.4), _ifrs("Liabilities", 4.5), _ifrs("Equity", 13.4)])
    got = _got(total_assets=("Assets", 35.4, "f1"), total_liabilities=("Liabilities", 4.5, "f1"), total_equity=("Equity", 13.4, "f1"))
    reconcile_balance(got, f, E24)
    assert got["total_liabilities"]["value"] == 4.5


def test_net_income_sign_across_filings():
    from pipeline.build_financials import correct_net_income_sign
    def rows(rep, lat):
        """rep/lat: (net income, including minorities, eps, profit before tax) of each filing"""
        out = []
        for i, m in enumerate(("net_income", "net_income_incl_minorities", "eps_basic", "profit_before_tax")):
            r, l = rep[i], lat[i]
            if r is None and l is None:
                continue
            out.append({"fiscal_year_end": E24, "metric": m, "value": r if r is not None else l, "value_reported": r,
                        "value_latest": l, "correction": ""})
        return {r["metric"]: r for r in correct_net_income_sign(out)}
    # Gem Diamonds 2023: the later report has EPS in cents with the wrong sign; the own report agrees with itself
    gem = rows((-2.125, 1.594, -0.015, 5.7), (-2.125, 1.594, 1.5, 5.7))
    assert gem["net_income"]["value_reported"] == -2.125 and gem["net_income"]["value_latest"] == -2.125
    # Nostrum 2022: +116 next to a wrong EPS; the later report says -116 and agrees with itself
    nostrum = rows((116.4, -116.4, 690.0, -81.8), (-116.4, -116.4, -0.69, -81.8))
    assert nostrum["net_income"]["value"] == -116.4 and nostrum["net_income"]["correction"] == "sign_flipped"
    # Digital Bros: no EPS, a mirror image of profit including minorities, profit before tax agrees with it
    db = rows((10.9, -10.7, None, -14.7), (10.9, -10.7, None, -14.7))
    assert db["net_income"]["value"] == -10.9
    # Williams 2018: genuine - minorities earn more than the parent loses; EPS agrees with net income
    wmb = rows((-155.0, 193.0, -0.16, 331.0), (-155.0, 193.0, -0.16, 331.0))
    assert wmb["net_income"]["value"] == -155.0 and wmb["net_income"]["correction"] == ""
    # without EPS a looser mirror (|a/b| 0.81, B.F. 2021) is left for the check
    bf = rows((-0.509, 0.625, None, 0.328), (-0.509, 0.625, None, 0.328))
    assert bf["net_income"]["value"] == -0.509


def test_share_scale_both_directions_and_eps_in_cents():
    from pipeline.build_financials import correct_share_scale
    def rows(eps, shares, ni):
        return [{"fiscal_year_end": E24, "metric": "eps_basic", "value": eps, "value_reported": eps, "value_latest": eps},
                {"fiscal_year_end": E24, "metric": "net_income", "value": ni},
                {"fiscal_year_end": E24, "metric": "shares_weighted_basic", "value": shares, "value_reported": shares, "value_latest": shares}]
    millions = {r["metric"]: r for r in correct_share_scale(rows(1.2, 906.0, 1.097e9))}
    assert millions["shares_weighted_basic"]["value"] == 906e6
    too_big = {r["metric"]: r for r in correct_share_scale(rows(6.47, 3.065e11, 1.982e9))}
    assert too_big["shares_weighted_basic"]["correction"] == "shares_div1000"
    rounded = {r["metric"]: r for r in correct_share_scale(rows(-0.02, 710.3, -1.1e7))}       # EPS rounded to 2 decimals
    assert rounded["shares_weighted_basic"]["value"] == 710.3e6
    cents = {r["metric"]: r for r in correct_share_scale(rows(142.9, 7.851e8, 1.122e9))}
    assert abs(cents["eps_basic"]["value"] - 1.429) < 1e-9 and cents["shares_weighted_basic"]["correction"] == ""


def test_share_scale_one_filing_at_a_time():
    from pipeline.build_financials import correct_share_scale
    def rows(eps, shares, ni=8.5e8):
        """eps/shares: (reported, latest)"""
        mk = lambda m, v: {"fiscal_year_end": E24, "metric": m, "value": v[0] if v[0] is not None else v[1],
                           "value_reported": v[0], "value_latest": v[1], "correction": ""}
        return {r["metric"]: r for r in correct_share_scale([mk("eps_basic", eps), mk("shares_weighted_basic", shares),
                                                              mk("net_income", (ni, ni))])}
    # Atrium Ljungberg 2024: own EPS 6.74 (before a 5:1 split), shares only from the later report, in thousands
    atrium = rows((6.74, 1.35), (None, 630529.0))
    assert atrium["shares_weighted_basic"]["value"] == 630529000.0 and atrium["eps_basic"]["value"] == 6.74
    # Altareit 2022: the share count tag holds the EPS figure; the later report has the real count
    alt = rows((42.57, 42.57), (42.57, 1748412.0), ni=7.44e7)
    assert alt["shares_weighted_basic"]["value"] == 1748412.0 and "shares_tag_held_eps" in alt["shares_weighted_basic"]["correction"]
    # Fifth Third 2009: shares in millions; net income includes TARP preferred dividends (EPS x shares = 69% of it)
    ftb = rows((0.73, 0.73), (None, 696.0), ni=7.37e8)
    assert ftb["shares_weighted_basic"]["value"] == 696e6


def test_report_scale_not_overruled_by_later_report_when_consistent():
    from pipeline.build_financials import correct_report_scale
    g = [{"fiscal_year_end": E24, "metric": "total_assets", "value": 5e9, "value_reported": 5e9, "value_latest": 5e7,
          "value_source": "own_report", "unit": "EUR", "correction": "", "filing_id": "own", "filing_id_latest": "later"},
         {"fiscal_year_end": E24, "metric": "net_income", "value": 1.04e8, "value_reported": 1.04e8, "value_latest": 1.04e8,
          "value_source": "own_report", "unit": "EUR", "correction": ""},
         {"fiscal_year_end": E24, "metric": "eps_basic", "value": 1.6, "value_source": "own_report", "unit": "EUR/shares", "correction": ""},
         {"fiscal_year_end": E24, "metric": "shares_weighted_basic", "value": 6.529e7, "value_source": "own_report", "unit": "shares", "correction": ""}]
    out = {r["metric"]: r for r in correct_report_scale(g, {})}
    assert out["net_income"]["value"] == 1.04e8 and out["total_assets"]["correction"] == ""


def test_report_scale_is_per_filing_and_reaches_value_latest():
    """Netcompany pattern: 2025's report is in thousands tagged as units. It is corrected, and its
    2024 comparative (2024's value_latest) is corrected too - 2024's own report stays as it is."""
    from pipeline.build_financials import correct_report_scale
    E25 = date(2025, 12, 31)
    def ta(end, own, latest, fid, fid_latest):
        return {"fiscal_year_end": end, "metric": "total_assets", "value": own, "value_reported": own, "value_latest": latest,
                "value_source": "own_report", "unit": "DKK", "correction": "", "filing_id": fid, "filing_id_latest": fid_latest}
    rows = [ta(E24, 8.07e9, 8.07e6, "r24", "r25"), ta(E25, 9.9e6, 9.9e6, "r25", "r25")]
    out = {r["fiscal_year_end"]: r for r in correct_report_scale(rows, {"2025-12-31": 9.9e9, "2024-12-31": 8.07e9})}
    assert out[E25]["value"] == 9.9e9 and out[E25]["value_latest"] == 9.9e9
    assert out[E24]["value"] == 8.07e9 and out[E24]["value_latest"] == 8.07e9 and not out[E24]["restated"]


def test_net_income_sign_flip_needs_eps_and_minorities_to_agree():
    from pipeline.build_financials import correct_net_income_sign
    def rows(ni, nic, eps):
        mk = lambda m, v: {"fiscal_year_end": E24, "metric": m, "value": v, "value_reported": v, "value_latest": v, "correction": ""}
        return [mk("net_income", ni), mk("net_income_incl_minorities", nic)] + ([mk("eps_basic", eps)] if eps is not None else [])
    wrong = {r["metric"]: r for r in correct_net_income_sign(rows(-52.0, 54.0, 1.52))}
    assert wrong["net_income"]["value"] == 52.0 and wrong["net_income"]["correction"] == "sign_flipped"
    preferred = {r["metric"]: r for r in correct_net_income_sign(rows(57.0, 57.0, -0.04))}   # HPE: loss to common after preferred
    assert preferred["net_income"]["value"] == 57.0
    no_eps = {r["metric"]: r for r in correct_net_income_sign(rows(4.4, -5.0, None))}
    assert no_eps["net_income"]["value"] == 4.4                                              # left for the check


def test_derived_revenue_needs_confirmation():
    from pipeline.build_financials import validate_derived_revenue
    E23 = date(2023, 12, 31)
    rev = lambda end, v, c="derived:RevenueFromRenderingOfServices": {"fiscal_year_end": end, "metric": "revenue", "value": v, "concept": c}
    dropped = []
    out = validate_derived_revenue([rev(E24, 5.4e7), rev(E23, 6.2e7)], {"2024-12-31": 2.7e9}, dropped)
    assert out == [] and len(dropped) == 2            # a fragment, and a year with no Yahoo and no confirmed formula
    dropped = []
    out = validate_derived_revenue([rev(E24, 1.0e9), rev(E23, 0.9e9)], {"2024-12-31": 1.0e9}, dropped)
    assert len(out) == 2 and dropped == []            # the formula is confirmed in 2024, so 2023 is kept


def test_conflicting_values_in_one_filing():
    from pipeline.build_financials import resolve_in_filing
    rounding = pd.DataFrame({"value": [284.5e6, 284.0e6], "decimals": ["1", "-6"]})
    row, genuine = resolve_in_filing(rounding, pd.Series(dtype=float))
    assert row.value == 284.5e6 and not genuine
    slipped = pd.DataFrame({"value": [1.226e9, 12.159e9], "decimals": ["-6", "-6"]})
    row, genuine = resolve_in_filing(slipped, pd.Series([12.16e9]))      # the next report says 12.16bn
    assert row.value == 12.159e9 and genuine


def test_assets_tag_holding_equity_is_replaced_by_subtotals():
    from pipeline.build_financials import assets_equal_to_equity
    # Johnson Service Group 2025: 'Assets' = Equity = 275.1; current 103.7 + non-current 475.8 = 579.5
    f = pd.DataFrame([fact("Assets", E24, 275.1, "r", date(2025, 3, 1), E24), fact("Equity", E24, 275.1, "r", date(2025, 3, 1), E24),
                      fact("CurrentAssets", E24, 103.7, "r", date(2025, 3, 1), E24),
                      fact("NoncurrentAssets", E24, 475.8, "r", date(2025, 3, 1), E24)])
    got = {"total_assets": pick(f, MAP[MAP.metric == "total_assets"], E24, "stock", "currency"),
           "total_equity": pick(f, MAP[MAP.metric == "total_equity"], E24, "stock", "currency")}
    assets_equal_to_equity(got, f, E24)
    assert abs(got["total_assets"]["value"] - 579.5) < 1e-9 and got["total_assets"]["correction"] == "assets_tag_held_equity"
    # a holding with no liabilities: assets = equity = subtotals -> untouched
    h = f.assign(value=[100.0, 100.0, 10.0, 90.0])
    got = {"total_assets": pick(h, MAP[MAP.metric == "total_assets"], E24, "stock", "currency"),
           "total_equity": pick(h, MAP[MAP.metric == "total_equity"], E24, "stock", "currency")}
    assets_equal_to_equity(got, h, E24)
    assert got["total_assets"]["value"] == 100.0 and not got["total_assets"]["derived"]


def test_fact_without_value_is_ignored():
    f = pd.DataFrame([fact("Assets", E24, float("nan"), "r", date(2025, 3, 1), E24),
                      fact("Assets", E24, 100.0, "r", date(2025, 3, 1), E24),
                      fact("Assets", E24, 101.0, "r", date(2025, 3, 1), E24),
                      fact("Assets", E24, float("nan"), "later", date(2026, 3, 1), date(2025, 12, 31))])
    r = pick(f, MAP[MAP.metric == "total_assets"], E24, "stock", "currency")
    assert r["value"] in (100.0, 101.0)
    assert pick(f.iloc[[0]], MAP[MAP.metric == "total_assets"], E24, "stock", "currency") is None


def test_misdated_comparative_in_a_later_report_is_ignored():
    from pipeline.build_financials import ignore_misdated_comparatives
    E22, E23 = date(2022, 3, 31), date(2023, 3, 31)
    row = lambda end, rep, lat, fid: {"fiscal_year_end": end, "metric": "total_assets", "unit": "GBP", "value": rep,
                                      "value_reported": rep, "value_latest": lat, "restated": rep != lat,
                                      "filing_id": fid, "filing_id_latest": "fy24", "correction": ""}
    # Oxford Instruments: the FY2024 report dates its FY2023 balance sheet 2022-03-31
    out = {r["fiscal_year_end"]: r for r in ignore_misdated_comparatives([row(E22, 523.9e6, 572.0e6, "fy22"), row(E23, 572.0e6, 572.0e6, "fy23")])}
    assert out[E22]["value_latest"] == 523.9e6 and not out[E22]["restated"] and "mis-dated" in out[E22]["correction"]
    # a genuine restatement (not equal to next year's figure) stays
    out = {r["fiscal_year_end"]: r for r in ignore_misdated_comparatives([row(E22, 523.9e6, 530.0e6, "fy22"), row(E23, 572.0e6, 572.0e6, "fy23")])}
    assert out[E22]["value_latest"] == 530.0e6 and out[E22]["restated"]


def test_shift_dates_for_a_report_dated_a_year_early():
    from pipeline.build_financials import shift_dates
    s = pd.Series([date(2023, 1, 1), date(2023, 12, 31), None])
    assert shift_dates(s, 1).tolist() == [date(2024, 1, 1), date(2024, 12, 31), None]


def test_net_income_from_profit_minus_minorities_of_the_same_filing():
    from pipeline.build_financials import net_income_after_minorities
    dur = lambda c, v, fid: {"taxonomy": "us-gaap", "concept": c, "period_type": "duration", "start": date(2024, 1, 1), "end": E24,
                             "unit": "USD", "value": v, "filing_id": fid, "filed": date(2025, 2, 1), "current_end": E24}
    # Interactive Brokers: only ProfitLoss and the minorities' share are tagged
    f = pd.DataFrame([dur("ProfitLoss", 2812.0, "k24"), dur("NetIncomeLossAttributableToNoncontrollingInterest", 2212.0, "k24"),
                      dur("NetIncomeLossAttributableToNoncontrollingInterest", 999.0, "other")])
    got = {"net_income": {"value": 2812.0, "value_reported": 2812.0, "value_latest": 2812.0, "unit": "USD", "concept": "us-gaap:ProfitLoss",
                          "derived": False, "filing_id": "k24", "filing_id_latest": "k24", "correction": ""}}
    net_income_after_minorities(got, f, E24)
    assert got["net_income"]["value"] == 600.0 and got["net_income"]["derived"]
    # the parent's own tag: untouched
    got = {"net_income": {**got["net_income"], "value": 600.0, "value_reported": 600.0, "value_latest": 600.0,
                          "concept": "us-gaap:NetIncomeLoss", "derived": False}}
    net_income_after_minorities(got, f, E24)
    assert got["net_income"]["value"] == 600.0 and not got["net_income"]["derived"]


def test_net_income_minus_redeemable_or_continuing_minorities():
    """D85 filers tag the minorities' share under second-choice tags; the total tag still wins when both are there."""
    from pipeline.build_financials import net_income_after_minorities
    dur = lambda tax, c, v: {"taxonomy": tax, "concept": c, "period_type": "duration", "start": date(2024, 1, 1), "end": E24,
                             "unit": "USD", "value": v, "filing_id": "k24", "filed": date(2025, 2, 1), "current_end": E24}
    ni = lambda tax, v: {"net_income": {"value": v, "value_reported": v, "value_latest": v, "unit": "USD",
                                        "concept": f"{tax}:ProfitLoss", "derived": False, "filing_id": "k24",
                                        "filing_id_latest": "k24", "correction": ""}}
    # Hamilton 2024: redeemable minorities only
    got = ni("us-gaap", 613.2)
    net_income_after_minorities(got, pd.DataFrame([dur("us-gaap", "ProfitLoss", 613.2), dur(
        "us-gaap", "NetIncomeLossAttributableToRedeemableNoncontrollingInterest", 212.7)]), E24)
    assert abs(got["net_income"]["value"] - 400.5) < 1e-6 and got["net_income"]["derived"]
    # FEMSA 2024: the continuing-operations share
    got = ni("ifrs-full", 40236.0)
    net_income_after_minorities(got, pd.DataFrame([dur("ifrs-full", "ProfitLoss", 40236.0), dur(
        "ifrs-full", "ProfitLossFromContinuingOperationsAttributableToNoncontrollingInterests", 13501.0)]), E24)
    assert got["net_income"]["value"] == 26735.0
    # both: the total minorities' share is taken
    got = ni("us-gaap", 1000.0)
    net_income_after_minorities(got, pd.DataFrame([
        dur("us-gaap", "NetIncomeLossAttributableToNoncontrollingInterest", 300.0),
        dur("us-gaap", "NetIncomeLossAttributableToRedeemableNoncontrollingInterest", 100.0)]), E24)
    assert got["net_income"]["value"] == 700.0


def test_eps_off_by_1000_when_shares_come_from_the_other_filing():
    from pipeline.build_financials import correct_share_scale
    mk = lambda m, rep, lat: {"fiscal_year_end": E24, "metric": m, "value": rep if rep is not None else lat,
                              "value_reported": rep, "value_latest": lat, "correction": ""}
    out = {r["metric"]: r for r in correct_share_scale([mk("eps_basic", 1060.0, 1.06), mk("shares_weighted_basic", None, 11.522e6),
                                                         mk("net_income", 12.185e6, 12.185e6)])}
    assert abs(out["eps_basic"]["value"] - 1.06) < 1e-9 and out["shares_weighted_basic"]["value"] == 11.522e6


def test_misdated_rule_ignores_round_numbers_and_earlier_years():
    from pipeline.build_financials import ignore_misdated_comparatives
    E21, E22 = date(2021, 12, 31), date(2022, 12, 31)
    row = lambda end, rep, lat: {"fiscal_year_end": end, "metric": "capex", "unit": "USD", "value": rep, "value_reported": rep,
                                 "value_latest": lat, "restated": rep != lat, "filing_id": "f", "filing_id_latest": "g", "correction": ""}
    out = ignore_misdated_comparatives([row(E21, 25.322e6, 25.0e6), row(E22, 25.0e6, 25.0e6)])   # a rounding, not a mis-date
    assert out[0]["value_latest"] == 25.0e6
    out = ignore_misdated_comparatives([row(E21, 581.0e6, 581.0e6), row(E22, 615.0e6, 581.0e6)])  # matches an EARLIER year: kept
    assert out[1]["value_latest"] == 581.0e6


def test_report_currency_preferred_and_slipped_eps_unit_relabelled():
    from pipeline.build_financials import relabel_foreign_unit, reporting_currency
    f = pd.DataFrame({"unit": ["iso4217:SEK"] * 5 + ["iso4217:EUR"] * 2 + ["iso4217:SEK/xbrli:shares"]})
    cur, used = reporting_currency(f)
    assert cur == "SEK" and used == {"SEK", "EUR"}
    eps = {"unit": "AED/shares", "correction": ""}                 # no AED amount in the filing: a label slip
    relabel_foreign_unit(eps, cur, used)
    assert eps["unit"] == "SEK/shares" and "unit_relabelled" in eps["correction"]
    eur = {"unit": "EUR/shares", "correction": ""}                 # a real convenience translation: left alone
    relabel_foreign_unit(eur, cur, used)
    assert eur["unit"] == "EUR/shares"


def test_eps_in_the_currency_of_the_later_report_it_comes_from_keeps_its_label():
    from pipeline.financials.tags import filing_currencies, relabel_foreign_unit
    # Vipshop 2014: its own FY2014 report is in USD; the EPS exists only in the FY2016 report, in CNY
    f = pd.DataFrame({"unit": ["USD", "USD", "CNY", "CNY"], "filing_id": ["fy14", "fy14", "fy16", "fy16"]})
    by_filing = filing_currencies(f)
    eps = {"unit": "CNY/shares", "filing_id": "fy16", "correction": ""}
    relabel_foreign_unit(eps, "USD", {"USD"}, by_filing)
    assert eps["unit"] == "CNY/shares" and eps["correction"] == ""
    slip = {"unit": "AED/shares", "filing_id": "fy14", "correction": ""}   # a label no amount of its filing uses
    relabel_foreign_unit(slip, "USD", {"USD"}, by_filing)
    assert slip["unit"] == "USD/shares"
    # Lanakam 2021: a EUR report with one stray 'EGP' amount; that stray fact must not vouch for an EGP EPS
    g = pd.DataFrame({"unit": ["EUR", "EUR", "EUR", "EGP"], "filing_id": ["fy21"] * 4})
    egp = {"unit": "EGP/shares", "filing_id": "fy21", "correction": ""}
    relabel_foreign_unit(egp, "EUR", {"EUR"}, filing_currencies(g))
    assert egp["unit"] == "EUR/shares"


def test_sign_confirmed_by_the_filing_is_not_flipped():
    from pipeline.build_financials import correct_net_income_sign, net_income_after_minorities
    dur = lambda c, v: {"taxonomy": "ifrs-full", "concept": c, "period_type": "duration", "start": date(2024, 1, 1), "end": E24,
                        "unit": "iso4217:EUR", "value": v, "filing_id": "f", "filed": date(2025, 2, 1), "current_end": E24}
    f = pd.DataFrame([dur("ProfitLossAttributableToNoncontrollingInterests", 1134.0)])
    row = lambda m, v, c: {"fiscal_year_end": E24, "metric": m, "value": v, "value_reported": v, "value_latest": v, "unit": "EUR",
                           "concept": c, "derived": False, "filing_id": "f", "filing_id_latest": "f", "correction": ""}
    got = {"net_income": row("net_income", -509.0, "ifrs-full:ProfitLossAttributableToOwnersOfParent"),
           "net_income_incl_minorities": row("net_income_incl_minorities", 625.0, "ifrs-full:ProfitLoss"),
           "profit_before_tax": row("profit_before_tax", 328.0, "ifrs-full:ProfitLossBeforeTax")}
    net_income_after_minorities(got, f, E24)                       # B.F. 2021: -509 + 1,134 = 625
    assert "sign confirmed" in got["net_income"]["correction"]
    out = {r["metric"]: r for r in correct_net_income_sign(list(got.values()))}
    assert out["net_income"]["value"] == -509.0


def test_revenue_fragment_replaced_by_the_filing_total_but_net_totals_kept():
    from pipeline.build_financials import _choose, revenue_not_a_fragment
    dur = lambda c, v, p: {"taxonomy": "us-gaap", "concept": c, "period_type": "duration", "start": date(2024, 1, 1), "end": E24,
                           "unit": "USD", "value": v, "filing_id": "k", "filed": date(2025, 2, 1), "current_end": E24, "priority": p}
    # P&G FY2013: 'Revenues' 29.2bn next to SalesRevenueNet 84.2bn in the same 10-K
    c = pd.DataFrame([dur("Revenues", 29.2e9, 1), dur("SalesRevenueNet", 84.17e9, 4)])
    r = revenue_not_a_fragment(_choose(c, E24), c, E24)
    assert r["value"] == 84.17e9 and "fragment" in r["correction"]
    # Mastercard: net revenue 16.9bn below gross 25.0bn (0.68): a real net total, kept
    c = pd.DataFrame([dur("Revenues", 16.88e9, 1), dur("RevenueFromContractWithCustomerExcludingAssessedTax", 24.98e9, 2)])
    assert revenue_not_a_fragment(_choose(c, E24), c, E24)["value"] == 16.88e9
    # a reviewed override (priority 0) is never overruled: Nomura FY2025 net revenue 1.89tn, gross revenues 4.74tn
    c = pd.DataFrame([dur("NetRevenueSummaryOfBusinessResults", 1.892e12, 0), dur("Revenues", 4.737e12, 5)])
    assert revenue_not_a_fragment(_choose(c, E24), c, E24)["value"] == 1.892e12


def test_company_map_override_on_top():
    from pipeline import build_financials as bf
    mmap = pd.DataFrame([{"metric": "revenue", "taxonomy": "us-gaap", "concept": "Revenues", "priority": 1}])
    out = bf.company_map(mmap, "CIK:927066")
    assert out.iloc[0].concept == "HealthCareOrganizationRevenue" and out.iloc[0].priority == 0
    assert bf.company_map(mmap, "CIK:1").equals(mmap)


def test_clean_unit_ignores_prefix_case():
    """A few ESEF filers write the prefix in capitals (ISO4217:EUR/shares)."""
    from pipeline.build_financials import clean_unit, currency_of
    assert clean_unit("ISO4217:EUR/shares") == "EUR/shares"
    assert clean_unit("iso4217:USD") == "USD"
    assert currency_of("ISO4217:GBP") == "GBP"


def _eps_rows(end, eps, ni, unit="GBP/shares"):
    return [{"fiscal_year_end": end, "metric": "eps_basic", "value": eps, "value_reported": eps, "value_latest": None,
             "unit": unit, "correction": ""},
            {"fiscal_year_end": end, "metric": "net_income", "value": ni, "value_reported": ni, "value_latest": None,
             "unit": unit.split("/")[0], "correction": ""}]


def test_eps_rescaled_only_with_yahoo_and_never_raised_after_a_reverse_split():
    from pipeline.build_financials import correct_eps_vs_yahoo
    y = {"2024-12-31": {"Basic EPS": 0.236, "Basic Average Shares": 2.89e9, "currency": "GBP"}}
    rows = correct_eps_vs_yahoo(_eps_rows(date(2024, 12, 31), 23.6, 683e6), y)      # pence tagged as pounds
    assert abs(rows[0]["value"] - 0.236) < 1e-12 and "eps_in_pence_div100" in rows[0]["correction"]
    # EPS 100x below Yahoo with no own year to confirm the share count: a later 1-for-100
    # consolidation looks the same, so nothing changes
    y = {"2023-12-31": {"Basic EPS": 5.0, "currency": "EUR"}}
    rows = correct_eps_vs_yahoo(_eps_rows(date(2023, 12, 31), 0.05, 5e6, "EUR/shares"), y)
    assert rows[0]["value"] == 0.05
    # the same gap in a year next to a year that agrees with Yahoo: the slip is raised
    y = {"2022-12-31": {"Basic EPS": 7.91, "currency": "EUR"}, "2023-12-31": {"Basic EPS": 8.0, "currency": "EUR"}}
    rows = correct_eps_vs_yahoo(_eps_rows(date(2022, 12, 31), 0.0791, 20.5e9, "EUR/shares")
                                + _eps_rows(date(2023, 12, 31), 8.0, 20.8e9, "EUR/shares"), y)
    assert abs(rows[0]["value"] - 7.91) < 1e-9 and "eps_x100" in rows[0]["correction"]


def test_value_fix_drops_a_contradicted_figure(monkeypatch):
    import pipeline.build_financials as bf
    fixes = pd.DataFrame([{"company_id": "CIK:1", "fiscal_year_end": "2019-03-31", "metric": "dividends_paid",
                           "action": "drop", "value": None, "reason": "buyback tagged as dividends"}])
    monkeypatch.setattr("pipeline.financials.fixes._FIXES", fixes)
    rows = [{"fiscal_year_end": date(2019, 3, 31), "metric": "dividends_paid", "value": 5.0, "correction": ""},
            {"fiscal_year_end": date(2019, 3, 31), "metric": "revenue", "value": 9.0, "correction": ""}]
    assert [r["metric"] for r in bf.apply_value_fixes(rows, "CIK:1", pd.DataFrame())] == ["revenue"]


def test_printed_eps_replaces_only_a_power_of_ten_slip():
    from pipeline.build_financials import apply_printed_eps
    printed = {("F1", "2021-12-31", "BasicEarningsLossPerShare"): 7.82,
               ("F1", "2022-12-31", "BasicEarningsLossPerShare"): 7.82}
    rows = [{"fiscal_year_end": "2021-12-31", "metric": "eps_basic", "concept": "ifrs-full:BasicEarningsLossPerShare",
             "value": 7820.0, "value_reported": 7820.0, "value_latest": -7820.0, "filing_id": "F1", "filing_id_latest": "F9",
             "correction": None},
            {"fiscal_year_end": "2022-12-31", "metric": "eps_basic", "concept": "ifrs-full:BasicEarningsLossPerShare",
             "value": 7.5, "value_reported": 7.5, "value_latest": 7.5, "filing_id": "F1", "filing_id_latest": "F1",
             "correction": None}]
    out = apply_printed_eps(rows, printed)
    assert out[0]["value"] == 7.82 and out[0]["value_latest"] == -7820.0      # F9 was not read: unchanged
    assert "eps_as_printed (tagged x1e3)" in out[0]["correction"]
    assert out[1]["value"] == 7.5 and out[1]["correction"] is None             # not a power of ten: left to the checks


def test_incl_minorities_mirror_of_confirmed_net_income_is_flipped():
    from pipeline.build_financials import correct_net_income_sign

    def r(metric, v):
        return {"fiscal_year_end": "2021-12-31", "metric": metric, "value": v, "value_reported": v,
                "value_latest": v, "correction": None}
    almirall = [r("net_income", -40.859e6), r("net_income_incl_minorities", 40.859e6), r("eps_basic", -0.23)]
    nkt = [r("net_income", -4.0e6), r("net_income_incl_minorities", 4.1e6), r("eps_basic", -0.09)]   # hybrid coupon: real
    out = {x["metric"]: x for x in correct_net_income_sign(almirall)}
    assert out["net_income_incl_minorities"]["value"] == -40.859e6 and out["net_income"]["value"] == -40.859e6
    out = {x["metric"]: x for x in correct_net_income_sign(nkt)}
    assert out["net_income_incl_minorities"]["value"] == 4.1e6


def test_value_shown_is_the_latest_restatement():
    from pipeline.build_financials import choose_value
    rows = [{"value": 1.112e6, "value_reported": 1.112e6, "value_latest": -4.73e6},
            {"value": 5.0, "value_reported": 5.0, "value_latest": None}]
    out = choose_value(rows)
    assert out[0]["value"] == -4.73e6 and out[0]["value_reported"] == 1.112e6 and out[1]["value"] == 5.0


def test_latest_figure_that_is_a_slip_is_not_shown():
    from pipeline.build_financials import choose_value
    rows = [{"value": None, "value_reported": 732.2e6, "value_latest": -732.2e6, "correction": None},   # Pricer: mirror
            {"value": None, "value_reported": 54.98e6, "value_latest": 54980.0, "correction": None},    # Park Street: x1000
            {"value": None, "value_reported": 41.887e6, "value_latest": 0.0, "correction": None},      # Fast Ejendom: zero
            {"value": None, "value_reported": 100.0, "value_latest": 92.0, "correction": None}]        # a real restatement
    out = choose_value(rows)
    assert [r["value"] for r in out] == [732.2e6, 54.98e6, 41.887e6, 92.0]
    assert "latest_ignored" in out[0]["correction"] and out[3]["correction"] is None


def test_power_of_ten_dispute_goes_to_the_figure_in_line_with_other_years():
    from pipeline.build_financials import choose_value

    def eps(y, rep, lat):
        return {"fiscal_year_end": f"{y}-12-31", "metric": "eps_basic", "value": None, "value_reported": rep,
                "value_latest": lat, "correction": None}
    sc = [eps(2021, 61.3, 0.613), eps(2022, 0.859, 0.859), eps(2023, 1.086, 1.086), eps(2024, 1.413, 1.413)]
    assert choose_value(sc)[0]["value"] == 0.613                    # Standard Chartered: the later report is right
    ps = [{**eps(2022, 54.98e6, 54980.0), "metric": "net_income"}, {**eps(2023, 40e6, 40e6), "metric": "net_income"}]
    assert choose_value(ps)[0]["value"] == 54.98e6                  # Park Street: the original is right


def test_value_fix_negates_a_loss_tagged_without_its_sign(monkeypatch):
    import pipeline.build_financials as bf
    monkeypatch.setattr("pipeline.financials.fixes._FIXES", pd.DataFrame([{"company_id": "LEI:D", "fiscal_year_end": "2024-06-30",
                                                     "metric": "net_income", "action": "negate", "value": None, "reason": "x"}]))
    rows = [{"fiscal_year_end": "2024-06-30", "metric": "net_income", "value": 2.214e6, "value_reported": 2.214e6,
             "value_latest": 2.214e6, "correction": None}]
    out = bf.apply_value_fixes(rows, "LEI:D", pd.DataFrame())
    assert out[0]["value"] == out[0]["value_reported"] == out[0]["value_latest"] == -2.214e6


def test_value_fix_scale_all_corrects_the_year_and_its_later_restatement(monkeypatch):
    # Tatry Mountain Resorts 2024: shares x1000 in its own report and in the next report's comparative; EPS x0.01,
    # and the next report restates the loss: the restated figure must stay the restated one, corrected
    import pipeline.build_financials as bf
    monkeypatch.setattr("pipeline.financials.fixes._FIXES", pd.DataFrame([
        {"company_id": "LEI:T", "fiscal_year_end": "2024-10-31", "metric": "shares_weighted_basic", "action": "scale_all",
         "value": 0.001, "reason": "x"},
        {"company_id": "LEI:T", "fiscal_year_end": "2024-10-31", "metric": "eps_basic", "action": "scale_all",
         "value": 100, "reason": "x"}]))
    rows = [{"fiscal_year_end": "2024-10-31", "metric": "shares_weighted_basic", "value": 8.053186e9,
             "value_reported": 8.053186e9, "value_latest": 8.053186e9, "correction": None},
            {"fiscal_year_end": "2024-10-31", "metric": "eps_basic", "value": -0.00256, "value_reported": -0.00205,
             "value_latest": -0.00256, "correction": None}]
    out = {r["metric"]: r for r in bf.apply_value_fixes(rows, "LEI:T", pd.DataFrame())}
    assert abs(out["shares_weighted_basic"]["value"] - 8.053186e6) < 1e-3
    assert abs(out["eps_basic"]["value"] + 0.256) < 1e-9 and abs(out["eps_basic"]["value_reported"] + 0.205) < 1e-9


def test_derived_figure_keeps_its_value():
    from pipeline.build_financials import choose_value
    out = choose_value([{"value": 1.5e9, "value_reported": None, "value_latest": None, "correction": "derived"}])
    assert out[0]["value"] == 1.5e9


def test_parent_equity_is_total_equity_minus_minorities_when_the_tag_is_another_line():
    from pipeline.build_financials import correct_parent_equity

    def r(metric, v):
        return {"fiscal_year_end": "2023-03-31", "metric": metric, "value": v, "value_reported": v, "value_latest": v,
                "filing_id": "F1", "filing_id_latest": "F1", "correction": None,
                "concept": "ifrs-full:EquityAttributableToOwnersOfParent"}
    facts = pd.DataFrame([{"concept": "NoncontrollingInterests", "filing_id": "F1", "end": "2023-03-31", "value": 542_787.0},
                          {"concept": "Equity", "filing_id": "F1", "end": "2023-03-31", "value": 969_643_889.0},
                          {"concept": "EquityAttributableToOwnersOfParent", "filing_id": "F1", "end": "2023-03-31", "value": 105_071_928.0}])
    aedas = correct_parent_equity([r("equity_parent", 105_071_928.0), r("total_equity", 969_643_889.0)], facts)
    assert aedas[0]["value_reported"] == 969_643_889.0 - 542_787.0
    holding = [r("equity_parent", 400.0), r("total_equity", 1000.0)]            # minorities really own 60%
    facts2 = pd.DataFrame([{"concept": "NoncontrollingInterests", "filing_id": "F1", "end": "2023-03-31", "value": 600.0},
                           {"concept": "Equity", "filing_id": "F1", "end": "2023-03-31", "value": 1000.0},
                           {"concept": "EquityAttributableToOwnersOfParent", "filing_id": "F1", "end": "2023-03-31", "value": 400.0}])
    assert correct_parent_equity(holding, facts2)[0]["value_reported"] == 400.0


def _equity_year(owners_concept, owners, total, ni, ni_incl, end="2024-12-31"):
    r = lambda metric, v, concept: {"fiscal_year_end": end, "metric": metric, "value": v, "value_reported": v, "value_latest": v,
                                    "filing_id": "F1", "filing_id_latest": "F1", "correction": None, "concept": concept}
    return [r("equity_parent", owners, owners_concept), r("total_equity", total, "ifrs-full:Equity"),
            r("net_income", ni, "x"), r("net_income_incl_minorities", ni_incl, "y")]


def test_own_owners_line_is_kept_when_profit_shows_minorities_under_another_tag():
    from pipeline.build_financials import correct_parent_equity
    # Brookfield Renewable 2024: owners 3.6bn of 36.5bn; no standard minorities line; profit split shows minorities (D91)
    rows = _equity_year("ifrs-full:EquityAttributableToOwnersOfParent", 3.604e9, 36.456e9, 85e6, 3e6)
    facts = pd.DataFrame([{"concept": "Equity", "filing_id": "F1", "end": "2024-12-31", "value": 36.456e9},
                          {"concept": "EquityAttributableToOwnersOfParent", "filing_id": "F1", "end": "2024-12-31", "value": 3.604e9}])
    assert correct_parent_equity(rows, facts)[0]["value_reported"] == 3.604e9


def test_owners_equity_from_total_equity_subtracts_or_drops_the_minorities():
    from pipeline.build_financials import owners_equity_from_total
    eq = lambda n=None: pd.DataFrame([{"concept": "Equity", "filing_id": "F1", "end": "2024-12-31", "value": 1000.0}]
                                     + ([{"concept": "NoncontrollingInterests", "filing_id": "F1", "end": "2024-12-31", "value": n}]
                                        if n is not None else []))
    # minorities' equity tagged: subtracted
    out = owners_equity_from_total(_equity_year("ifrs-full:Equity", 1000.0, 1000.0, 90.0, 100.0), eq(80.0))
    ep = [r for r in out if r["metric"] == "equity_parent"][0]
    assert ep["value_reported"] == 920.0 and ep["derived"] and "D91" in ep["correction"]
    # minorities in profit, none tagged in the balance sheet: dropped (Brookfield Corp)
    out = owners_equity_from_total(_equity_year("ifrs-full:Equity", 1000.0, 1000.0, 37.0, 100.0), eq())
    assert not [r for r in out if r["metric"] == "equity_parent"]
    # no minorities in profit and none tagged: total equity is the owners'
    out = owners_equity_from_total(_equity_year("ifrs-full:Equity", 1000.0, 1000.0, 100.0, 100.0), eq())
    assert [r for r in out if r["metric"] == "equity_parent"][0]["value_reported"] == 1000.0


def test_eps_checked_against_the_shares_of_that_year():
    from pipeline.build_financials import correct_eps_vs_shares

    def year(y, eps, ni):
        return [{"fiscal_year_end": f"{y}-12-31", "metric": "eps_basic", "value": eps, "value_reported": eps,
                 "value_latest": eps, "correction": None},
                {"fiscal_year_end": f"{y}-12-31", "metric": "net_income", "value": ni, "value_reported": ni,
                 "value_latest": ni, "correction": None}]
    shares = pd.Series([1.78e8, 1.78e8, 5.8e7, 5.8e7],
                       index=pd.to_datetime(["2023-06-30", "2023-12-01", "2024-06-30", "2024-12-01"]))
    rows = year(2023, 0.0104, 1.849e8) + year(2024, -1.047, -6.078e7)       # Energean cents/100; DIA after a 1:1000 split
    out = {(r["fiscal_year_end"], r["metric"]): r for r in correct_eps_vs_shares(rows, shares)}
    assert abs(out[("2023-12-31", "eps_basic")]["value"] - 1.04) < 1e-9 and "share_count" in out[("2023-12-31", "eps_basic")]["correction"]
    assert out[("2024-12-31", "eps_basic")]["value"] == -1.047 and out[("2024-12-31", "eps_basic")]["correction"] is None


def test_value_fix_keeps_the_original_over_a_swapped_comparative(monkeypatch):
    import pipeline.build_financials as bf
    monkeypatch.setattr("pipeline.financials.fixes._FIXES", pd.DataFrame([{"company_id": "LEI:N", "fiscal_year_end": "2021-12-31",
                                                     "metric": "eps_basic", "action": "keep_original", "value": None, "reason": "x"}]))
    rows = [{"fiscal_year_end": "2021-12-31", "metric": "eps_basic", "value": 5.93, "value_reported": 5.93,
             "value_latest": 0.01, "correction": None}]
    out = bf.choose_value(bf.apply_value_fixes(rows, "LEI:N", pd.DataFrame()))
    assert out[0]["value"] == 5.93


def test_scale_slip_on_top_of_a_small_restatement_is_still_a_slip():
    from pipeline.build_financials import choose_value

    def ni(y, rep, lat):
        return {"fiscal_year_end": f"{y}-12-31", "metric": "net_income", "value": None, "value_reported": rep,
                "value_latest": lat, "correction": None}
    out = choose_value([ni(2021, 3.596e6, 3.596e6), ni(2022, 4.164907e6, 4005.0), ni(2024, 4.124e6, 4.124e6)])
    assert out[1]["value"] == 4.164907e6                     # Enervit: 4,005 (thousands) is not shown


def test_parent_equity_fixed_in_the_later_report_too():
    from pipeline.build_financials import correct_parent_equity, choose_value
    rows = [{"fiscal_year_end": "2023-03-31", "metric": "equity_parent", "value": 105e6, "value_reported": 105e6,
             "value_latest": 105e6, "filing_id": "F23", "filing_id_latest": "F24", "correction": None,
             "concept": "ifrs-full:EquityAttributableToOwnersOfParent"}]
    facts = pd.DataFrame([{"concept": c, "filing_id": f, "end": "2023-03-31", "value": v} for f in ("F23", "F24")
                          for c, v in (("Equity", 969.6e6), ("NoncontrollingInterests", 0.54e6), ("EquityAttributableToOwnersOfParent", 105e6))])
    out = choose_value(correct_parent_equity(rows, facts))
    assert abs(out[0]["value"] - 969.06e6) < 1                                  # Aedas: shown figure fixed


def test_parent_equity_rule_keeps_an_earlier_scale_correction():
    from pipeline.build_financials import correct_parent_equity
    # Afarak: report tagged x1,000 (raw 105.7bn), already corrected to 105.7m; the raw facts fit: no change
    rows = [{"fiscal_year_end": "2022-12-31", "metric": "equity_parent", "value": 105.7e6, "value_reported": 105.7e6,
             "value_latest": 105.7e6, "filing_id": "F", "filing_id_latest": "F", "correction": "report_scale_x0.001",
             "concept": "ifrs-full:EquityAttributableToOwnersOfParent"}]
    facts = pd.DataFrame([{"concept": c, "filing_id": "F", "end": "2022-12-31", "value": v}
                          for c, v in (("Equity", 106.0e9), ("NoncontrollingInterests", 0.3e9), ("EquityAttributableToOwnersOfParent", 105.7e9))])
    assert correct_parent_equity(rows, facts)[0]["value_reported"] == 105.7e6


def test_parent_equity_without_a_minority_line_equals_total_equity():
    from pipeline.build_financials import correct_parent_equity
    rows = [{"fiscal_year_end": "2022-12-31", "metric": "equity_parent", "value": 7.257e6, "value_reported": 7.257e6,
             "value_latest": 7.257e6, "filing_id": "F", "filing_id_latest": "F", "correction": None,
             "concept": "ifrs-full:EquityAttributableToOwnersOfParent"}]
    facts = pd.DataFrame([{"concept": c, "filing_id": "F", "end": "2022-12-31", "value": v}
                          for c, v in (("Equity", 88.35e6), ("EquityAttributableToOwnersOfParent", 7.257e6))])
    assert abs(correct_parent_equity(rows, facts)[0]["value_reported"] - 88.35e6) < 1     # InflaRx 2022


def test_balance_sheet_kept_whole_when_latest_figures_do_not_add_up():
    from pipeline.build_financials import keep_balance_sheet_whole
    def row(m, rep, val):
        return {"metric": m, "fiscal_year_end": date(2020, 12, 31), "value_reported": rep, "value": val, "derived": False}
    rows = [row("total_assets", 100.0, 100.0), row("total_liabilities", 60.0, 60.0), row("total_equity", 40.0, 400.0)]
    out = keep_balance_sheet_whole(rows)
    assert [r["value"] for r in out] == [100.0, 60.0, 40.0]
    assert "balance sheet kept whole" in out[2]["correction"]


def test_balance_sheet_restatement_that_adds_up_is_kept():
    from pipeline.build_financials import keep_balance_sheet_whole
    def row(m, rep, val):
        return {"metric": m, "fiscal_year_end": date(2020, 12, 31), "value_reported": rep, "value": val, "derived": False}
    rows = [row("total_assets", 100.0, 110.0), row("total_liabilities", 60.0, 65.0), row("total_equity", 40.0, 45.0)]
    assert [r["value"] for r in keep_balance_sheet_whole(rows)] == [110.0, 65.0, 45.0]


def test_balance_sheet_kept_whole_with_numpy_values():
    import numpy as np
    from pipeline.build_financials import keep_balance_sheet_whole
    def row(m, rep, val):
        return {"metric": m, "fiscal_year_end": date(2020, 12, 31), "value_reported": np.float64(rep), "value": np.float64(val), "derived": False}
    rows = [row("total_assets", 100.0, 100.0), row("total_liabilities", 60.0, 60.0), row("total_equity", 40.0, 400.0)]
    assert [float(r["value"]) for r in keep_balance_sheet_whole(rows)] == [100.0, 60.0, 40.0]


def test_draft_ifrs_prefix_is_read_as_ifrs_full():
    from pipeline.build_financials import esef_taxonomy
    assert esef_taxonomy(pd.Series(["ifrs", "ifrs-full", "cez"])).tolist() == ["ifrs-full", "ifrs-full", "cez"]


def test_sector_groups_from_yahoo_labels():
    from pipeline.build_financials import sector_group
    assert sector_group("Financial Services", "Insurance - Life") == "insurance"
    assert sector_group("Real Estate", "Real Estate Services") == "real_estate"
    assert sector_group("Financial Services", "Asset Management") == "asset_management"
    assert sector_group("Financial Services", "Capital Markets") is None
    assert sector_group("Healthcare", "Biotechnology") is None and sector_group(None, None) is None


def test_sector_revenue_tag_is_used_only_without_an_ordinary_revenue_tag():
    from pipeline.build_financials import sector_map
    table = pd.DataFrame([("real_estate", "ifrs-full", "RentalIncomeFromInvestmentProperty", 10)],
                         columns=["sector_group", "taxonomy", "concept", "priority"])
    base = pd.DataFrame([("revenue", "ifrs-full", "Revenue", 1)], columns=["metric", "taxonomy", "concept", "priority"])
    m = sector_map(base, "real_estate", table)
    assert m.sort_values("priority").concept.tolist() == ["Revenue", "RentalIncomeFromInvestmentProperty"]
    assert sector_map(base, None, table).equals(base)


def test_balance_sheet_whole_counts_rows_reconciled_from_the_original_report():
    from pipeline.build_financials import keep_balance_sheet_whole
    def row(m, rep, lat, val, fid="A", fidl="B"):
        return {"metric": m, "fiscal_year_end": date(2016, 12, 31), "value_reported": rep, "value_latest": lat, "value": val,
                "filing_id": fid, "filing_id_latest": fidl, "derived": False}
    rows = [row("total_assets", 100.0, 104.0, 104.0), row("total_liabilities", 50.0, 52.0, 52.0),
            row("total_equity", 40.0, 40.0, 40.0), row("temporary_equity", None, 10.0, 10.0, "A", "A")]
    assert [r["value"] for r in keep_balance_sheet_whole(rows)] == [100.0, 50.0, 40.0, 10.0]


def test_equity_sign_taken_from_later_report_when_original_exceeds_assets():
    from pipeline.build_financials import equity_sign_from_assets
    rows = [{"metric": "total_assets", "fiscal_year_end": date(2023, 12, 31), "value": 0.75},
            {"metric": "total_equity", "fiscal_year_end": date(2023, 12, 31), "value": 2.43, "value_latest": -2.43}]
    assert equity_sign_from_assets(rows)[1]["value"] == -2.43


def test_per_share_basis_kept_whole():
    from pipeline.build_financials import keep_per_share_basis_whole
    def row(m, rep, lat, val, fid="A", fidl="B"):
        return {"metric": m, "fiscal_year_end": date(2023, 12, 31), "value_reported": rep, "value_latest": lat, "value": val,
                "filing_id": fid, "filing_id_latest": fidl}
    # Viridien: EPS restated after a 1:100 reverse split, shares from the report before
    rows = [row("net_income", 12.9e6, 12.9e6, 12.9e6), row("eps_basic", 0.018, 1.81, 1.81),
            row("shares_weighted_basic", 713e6, 7.13e6, 713e6)]
    out = {r["metric"]: r["value"] for r in keep_per_share_basis_whole(rows)}
    assert out["shares_weighted_basic"] == 7.13e6 and out["eps_basic"] == 1.81
    # a pair that already reconciles is left alone
    rows = [row("net_income", 10.0, 10.0, 10.0), row("eps_basic", 1.0, 1.0, 1.0), row("shares_weighted_basic", 10.0, 10.0, 10.0)]
    assert [r["value"] for r in keep_per_share_basis_whole(rows)] == [10.0, 1.0, 10.0]


def test_derived_net_income_latest_needs_the_later_reports_minorities():
    from pipeline.build_financials import net_income_after_minorities
    end = date(2011, 12, 31)
    facts = pd.DataFrame([("us-gaap", "NetIncomeLossAttributableToNoncontrollingInterest", "duration", date(2011, 1, 1), end, "USD", 1187.0, "A", end, date(2012, 2, 1))],
                         columns=["taxonomy", "concept", "period_type", "start", "end", "unit", "value", "filing_id", "current_end", "filed"])
    got = {"net_income": {"concept": "us-gaap:ProfitLoss", "value": 5747.0, "value_reported": 5747.0, "value_latest": 5747.0,
                          "filing_id": "A", "filing_id_latest": "B", "unit": "USD", "correction": ""}}
    net_income_after_minorities(got, facts, end)
    assert got["net_income"]["value_reported"] == 4560.0 and got["net_income"]["value_latest"] == 4560.0


def test_per_share_slips_zero_shares_and_eps_sign():
    from pipeline.build_financials import per_share_slips
    end = date(2025, 12, 31)
    rows = [{"metric": "net_income", "fiscal_year_end": end, "value": -65.2},
            {"metric": "profit_before_tax", "fiscal_year_end": end, "value": -41.0},
            {"metric": "eps_basic", "fiscal_year_end": end, "value": 0.073},
            {"metric": "eps_diluted", "fiscal_year_end": end, "value": 0.073},
            {"metric": "shares_weighted_basic", "fiscal_year_end": end, "value": 895.7}]
    out = {r["metric"]: r["value"] for r in per_share_slips(rows)}
    assert out["eps_basic"] == -0.073 and out["eps_diluted"] == -0.073
    rows = [{"metric": "shares_weighted_basic", "fiscal_year_end": end, "value": 0.0},
            {"metric": "eps_basic", "fiscal_year_end": end, "value": 8.43}]
    assert [r["metric"] for r in per_share_slips(rows)] == ["eps_basic"]


def test_derived_net_income_disagreement_decided_by_eps():
    from pipeline.build_financials import derived_net_income_by_eps
    end = date(2017, 12, 31)
    rows = [{"metric": "net_income", "fiscal_year_end": end, "concept": "derived:us-gaap:ProfitLoss-minorities",
             "value": 2373.0, "value_reported": 2373.0, "value_latest": 1817.0},
            {"metric": "eps_basic", "fiscal_year_end": end, "value": 1.25},
            {"metric": "shares_weighted_basic", "fiscal_year_end": end, "value": 1447.0}]
    assert derived_net_income_by_eps(rows)[0]["value"] == 1817.0


def test_rental_income_of_a_developer_is_dropped():
    from pipeline.build_financials import validate_sector_revenue
    rows = [{"metric": "revenue", "fiscal_year_end": date(2022, 12, 31), "concept": "ifrs-full:RentalIncomeFromInvestmentProperty", "value": 210.0},
            {"metric": "net_income", "fiscal_year_end": date(2022, 12, 31), "concept": "ifrs-full:ProfitLoss", "value": 5.0}]
    lost = []
    out = validate_sector_revenue(rows, {"2022-12-31": 2958.0}, "real_estate", lost)
    assert [r["metric"] for r in out] == ["net_income"] and len(lost) == 1
    assert len(validate_sector_revenue(rows, {"2022-12-31": 300.0}, "real_estate", [])) == 2


def test_owners_equity_kept_when_minorities_are_under_a_company_tag():
    from pipeline.build_financials import correct_parent_equity
    end = date(2022, 12, 31)
    facts = pd.DataFrame([("EquityAttributableToOwnersOfParent", "F", end, 9694.0, ""), ("Equity", "F", end, 21920.0, "")],
                         columns=["concept", "filing_id", "end", "value", "dimensions"])
    rows = [{"metric": "equity_parent", "fiscal_year_end": end, "concept": "ifrs-full:EquityAttributableToOwnersOfParent",
             "value": 9694.0, "value_reported": 9694.0, "value_latest": None, "filing_id": "F", "filing_id_latest": None}]
    assert correct_parent_equity(rows, facts)[0]["value_reported"] == 9694.0


def test_owners_equity_kept_when_profit_split_matches():
    from pipeline.build_financials import correct_parent_equity
    end = date(2021, 12, 31)
    facts = pd.DataFrame([("EquityAttributableToOwnersOfParent", "F", end, 8593.0, ""), ("Equity", "F", end, 19700.0, ""),
                          ("NoncontrollingInterests", "F", end, 1500.0, "")], columns=["concept", "filing_id", "end", "value", "dimensions"])
    rows = [{"metric": "equity_parent", "fiscal_year_end": end, "concept": "ifrs-full:EquityAttributableToOwnersOfParent",
             "value": 8593.0, "value_reported": 8593.0, "value_latest": None, "filing_id": "F", "filing_id_latest": None},
            {"metric": "net_income", "fiscal_year_end": end, "value": 1343.0},
            {"metric": "net_income_incl_minorities", "fiscal_year_end": end, "value": 3039.0}]
    assert correct_parent_equity(rows, facts)[0]["value_reported"] == 8593.0


def test_partial_build_needs_its_own_output_file():
    import pytest
    from pipeline.build_financials import main
    with pytest.raises(SystemExit):
        main(["--only", "LEI:X"])


def test_currency_unit_prefix_in_any_case():
    assert unit_kind("ISO4217:RON") == unit_kind("iso4217:RON") == "currency"
    assert unit_kind("ISO4217:RON/xbrli:shares") == "currency_per_share"


def test_ifrs_named_extension_is_a_fallback_only():
    from pipeline.build_financials import ifrs_named_extensions
    f = pd.DataFrame([("athexgroup", "BasicAndDilutedEarningsLossPerShare", date(2023, 1, 1), date(2023, 12, 31), "EUR/shares", 0.211),
                      ("ifrs-full", "ProfitLoss", date(2023, 1, 1), date(2023, 12, 31), "EUR", 10.0),
                      ("ext", "ProfitLoss", date(2023, 1, 1), date(2023, 12, 31), "EUR", 99.0)],
                     columns=["taxonomy", "concept", "start", "end", "unit", "value"])
    out = ifrs_named_extensions(f)
    eps = out[(out.taxonomy == "ifrs-full") & (out.concept == "BasicAndDilutedEarningsLossPerShare")]
    assert eps.value.tolist() == [0.211]
    assert out[(out.taxonomy == "ifrs-full") & (out.concept == "ProfitLoss")].value.tolist() == [10.0]


def test_eps_with_a_plain_currency_unit_is_per_share():
    from pipeline.build_financials import eps_unit_slips
    f = pd.DataFrame({"concept": ["BasicEarningsLossPerShare", "Revenue"], "unit": ["EUR", "EUR"]})
    out = eps_unit_slips(f)
    assert unit_kind(out.unit[0]) == "currency_per_share" and out.unit[1] == "EUR"


def test_a_per_share_figure_copied_under_a_second_currency_is_dropped():
    from pipeline.financials.tags import per_share_label_copies
    # Volaris: the FY2022 report (in USD) tags 2020 EPS -0.191 as USD and again as MXN; the FY2021 report (in MXN)
    # gives -4.203 MXN and a real translation, 0.211 USD
    row = lambda fid, concept, unit, v: {"filing_id": fid, "concept": concept, "unit": unit, "start": "2020-01-01",
                                         "end": "2020-12-31", "value": v}
    f = pd.DataFrame([row("fy22", "ProfitLoss", "USD", -191.7e6), row("fy22", "Revenue", "USD", 2.0e9),
                      row("fy22", "BasicEarningsLossPerShare", "USD/shares", -0.191),
                      row("fy22", "BasicEarningsLossPerShare", "MXN/shares", -0.191),
                      row("fy21", "ProfitLoss", "MXN", -4.29e9),
                      row("fy21", "BasicEarningsLossPerShare", "MXN/shares", -4.203),
                      row("fy21", "BasicEarningsLossPerShare", "USD/shares", -0.211)])
    out = per_share_label_copies(f)
    eps = out[out.concept == "BasicEarningsLossPerShare"]
    assert sorted(zip(eps.filing_id, eps.unit, eps.value)) == [("fy21", "MXN/shares", -4.203), ("fy21", "USD/shares", -0.211),
                                                              ("fy22", "USD/shares", -0.191)]
    assert len(out) == len(f) - 1


def test_owners_equity_derived_only_without_minorities_in_profit():
    from pipeline.build_financials import owners_equity_without_minorities
    end = date(2022, 12, 31)
    base = [{"metric": "total_equity", "fiscal_year_end": end, "value": 100.0, "correction": ""},
            {"metric": "net_income", "fiscal_year_end": end, "value": 10.0},
            {"metric": "net_income_incl_minorities", "fiscal_year_end": end, "value": 10.0}]
    out = owners_equity_without_minorities(base)
    assert [r["value"] for r in out if r["metric"] == "equity_parent"] == [100.0]
    base[2] = {**base[2], "value": 23.0}          # minorities take a share of profit: nothing derived
    assert not [r for r in owners_equity_without_minorities(base) if r["metric"] == "equity_parent"]


def test_eps_from_continuing_plus_discontinued():
    from pipeline.build_financials import company_metrics
    end = date(2022, 12, 31)
    rows = [("ifrs-full", "Assets", "instant", None, 100.0, "EUR"),
            ("ifrs-full", "BasicEarningsLossPerShareFromContinuingOperations", "duration", date(2022, 1, 1), 1.10, "EUR/shares"),
            ("ifrs-full", "BasicEarningsLossPerShareFromDiscontinuedOperations", "duration", date(2022, 1, 1), -0.10, "EUR/shares")]
    facts = pd.DataFrame([dict(taxonomy=t, concept=c, period_type=p, start=s, end=end, value=v, unit=u, filing_id="F",
                               filed=date(2023, 3, 1), current_end=end) for t, c, p, s, v, u in rows])
    mmap = pd.read_csv("reference/metric_map.csv"); defs = pd.read_csv("reference/metric_definitions.csv")
    out = {r["metric"]: r for r in company_metrics(facts, [end], mmap, defs, False)}
    assert abs(out["eps_basic"]["value"] - 1.0) < 1e-9 and out["eps_basic"]["derived"]


def test_printed_eps_step_keeps_a_derived_value():
    from pipeline.build_financials import apply_printed_eps
    rows = [{"metric": "eps_basic", "fiscal_year_end": date(2024, 12, 31), "concept": "derived:X+Y", "value": 0.0976,
             "value_reported": None, "value_latest": None, "filing_id": "F", "filing_id_latest": "F"}]
    assert apply_printed_eps(rows, {("F", "2024-12-31", "Z"): 1.0})[0]["value"] == 0.0976


def test_continuing_eps_is_not_the_total_when_discontinued_profit_exists():
    from pipeline.build_financials import company_metrics
    end = date(2021, 12, 31)
    rows = [("ifrs-full", "Assets", "instant", None, 100.0, "EUR"),
            ("ifrs-full", "BasicEarningsLossPerShareFromContinuingOperations", "duration", date(2021, 1, 1), 0.022, "EUR/shares"),
            ("ifrs-full", "ProfitLossFromDiscontinuedOperations", "duration", date(2021, 1, 1), 190.0, "EUR")]
    facts = pd.DataFrame([dict(taxonomy=t, concept=c, period_type=p, start=s, end=end, value=v, unit=u, filing_id="F",
                               filed=date(2022, 3, 1), current_end=end) for t, c, p, s, v, u in rows])
    mmap = pd.read_csv("reference/metric_map.csv"); defs = pd.read_csv("reference/metric_definitions.csv")
    assert "eps_basic" not in {r["metric"] for r in company_metrics(facts, [end], mmap, defs, False)}


def test_merge_replaces_only_the_listed_companies():
    from pipeline.build_financials import merge_companies
    full = pd.DataFrame({"company_id": ["A", "A", "B", "C"], "metric": ["x", "y", "x", "x"], "value": [1.0, 2.0, 3.0, 4.0]})
    part = pd.DataFrame({"company_id": ["B", "B"], "metric": ["x", "z"], "value": [30.0, 31.0], "correction": ["fix", ""]})
    out = merge_companies(full, part, {"B"})
    assert out[out.company_id != "B"][["company_id", "metric", "value"]].reset_index(drop=True).equals(full[full.company_id != "B"].reset_index(drop=True))
    assert sorted(out[out.company_id == "B"].value) == [30.0, 31.0]


def test_merge_needs_a_company_list():
    import pytest
    from pipeline.build_financials import main
    with pytest.raises(SystemExit):
        main(["--merge"])


def _eps_facts(rows, end, filing="F"):
    return pd.DataFrame([dict(taxonomy=t, concept=c, period_type=p, start=s, end=end, value=v, unit=u, filing_id=filing,
                              filed=date(end.year + 1, 3, 1), current_end=end) for t, c, p, s, v, u in rows])


def test_derived_eps_parts_take_the_printed_value_and_keep_their_report(monkeypatch):
    import pipeline.build_financials as bf
    end = date(2022, 12, 31)
    facts = _eps_facts([("ifrs-full", "Assets", "instant", None, 100.0, "EUR"),
                        ("ifrs-full", "BasicEarningsLossPerShareFromContinuingOperations", "duration", date(2022, 1, 1), 530.0, "EUR/shares")], end)
    monkeypatch.setattr("pipeline.financials.fixes._PRINTED", {("F", "2022-12-31", "BasicEarningsLossPerShareFromContinuingOperations"): 0.53})
    mmap = pd.read_csv("reference/metric_map.csv"); defs = pd.read_csv("reference/metric_definitions.csv")
    eps = {r["metric"]: r for r in bf.company_metrics(facts, [end], mmap, defs, False)}["eps_basic"]
    assert eps["value"] == 0.53 and eps["value_reported"] == 0.53 and eps["derived"]
    assert "eps_as_printed" in eps["correction"]


def test_derived_eps_with_a_mislabelled_currency_is_relabelled():
    from pipeline.build_financials import company_metrics
    end = date(2024, 12, 31)
    facts = _eps_facts([("ifrs-full", "Assets", "instant", None, 100.0, "EUR"),
                        ("ifrs-full", "BasicEarningsLossPerShareFromContinuingOperations", "duration", date(2024, 1, 1), 1.083, "AED/xbrli:shares")], end)
    mmap = pd.read_csv("reference/metric_map.csv"); defs = pd.read_csv("reference/metric_definitions.csv")
    eps = {r["metric"]: r for r in company_metrics(facts, [end], mmap, defs, False)}["eps_basic"]
    assert eps["unit"].startswith("EUR") and "unit_relabelled" in eps["correction"]


def test_derived_eps_only_in_a_translation_currency_is_not_derived():
    from pipeline.build_financials import company_metrics
    end = date(2021, 12, 31)
    facts = _eps_facts([("ifrs-full", "Assets", "instant", None, 100.0, "UAH"),
                        ("ifrs-full", "Revenue", "duration", date(2021, 1, 1), 50.0, "EUR"),
                        ("ifrs-full", "BasicEarningsLossPerShareFromContinuingOperations", "duration", date(2021, 1, 1), 5.04, "EUR/shares")], end)
    mmap = pd.read_csv("reference/metric_map.csv"); defs = pd.read_csv("reference/metric_definitions.csv")
    assert "eps_basic" not in {r["metric"] for r in company_metrics(facts, [end], mmap, defs, False)}


def _yr(end, **m):
    return [{"metric": k, "fiscal_year_end": end, "value": v, "value_reported": v, "value_latest": v, "concept": c,
             "correction": ""} for k, (v, c) in m.items()]


def test_diluted_eps_slips():
    from pipeline.build_financials import diluted_eps_slips
    end = date(2022, 12, 31)
    shares = pd.Series([100.0], index=[pd.Timestamp("2022-06-30")])
    rows = _yr(end, net_income=(50.0, "x"), eps_basic=(0.5, "x"), eps_diluted=(50.0, "x"))
    d = {r["metric"]: r for r in diluted_eps_slips(rows, shares)}["eps_diluted"]
    assert d["value"] == 0.5 and "rescaled" in d["correction"]
    rows = _yr(end, net_income=(50.0, "x"), eps_basic=(0.5, "x"), eps_diluted=(0.0, "x"))
    assert "eps_diluted" not in {r["metric"] for r in diluted_eps_slips(rows, shares)}
    rows = _yr(end, net_income=(50.0, "x"), eps_basic=(0.5, "x"), eps_diluted=(-0.5, "x"))
    assert {r["metric"]: r for r in diluted_eps_slips(rows, shares)}["eps_diluted"]["value"] == 0.5
    rows = _yr(end, net_income=(50.0, "x"), eps_basic=(0.5, "x"), eps_diluted=(1748440.0, "x"))   # a share count
    assert "eps_diluted" not in {r["metric"] for r in diluted_eps_slips(rows, shares)}
    rows = _yr(end, net_income=(50.0, "x"), eps_basic=(0.5, "x"), eps_diluted=(0.48, "x"))       # normal dilution
    assert {r["metric"]: r for r in diluted_eps_slips(rows, shares)}["eps_diluted"]["value"] == 0.48


def test_derived_eps_must_fit_the_share_count():
    from pipeline.build_financials import validate_derived_eps
    end = date(2022, 12, 31)
    shares = pd.Series([100.0], index=[pd.Timestamp("2022-06-30")])
    ok = _yr(end, net_income=(50.0, "x"), eps_basic=(0.48, "derived:A+B"))
    assert "eps_basic" in {r["metric"] for r in validate_derived_eps(ok, shares)}
    wrong_sign = _yr(end, net_income=(50.0, "x"), eps_basic=(-0.5, "derived:A+B"))
    assert "eps_basic" not in {r["metric"] for r in validate_derived_eps(wrong_sign, shares)}
    off = _yr(end, net_income=(50.0, "x"), eps_basic=(1.2, "derived:A+B"))           # implies 42 shares, not 100
    assert "eps_basic" not in {r["metric"] for r in validate_derived_eps(off, shares)}
    tagged = _yr(end, net_income=(50.0, "x"), eps_basic=(1.2, "ifrs-full:BasicEarningsLossPerShare"))
    assert "eps_basic" in {r["metric"] for r in validate_derived_eps(tagged, shares)}      # a tagged figure goes to the checks


def test_a_later_split_moves_the_share_count():
    from pipeline.build_financials import share_counts
    end = date(2024, 12, 31)
    shares = pd.Series([249.0], index=[pd.Timestamp("2024-06-30")])
    splits = pd.Series([0.05], index=[pd.Timestamp("2025-07-03")])
    assert sorted(share_counts({}, end, shares, splits)) == [249.0 * 0.05, 249.0]


def test_derived_diluted_eps_stays_diluted():
    from pipeline.build_financials import company_metrics
    end = date(2022, 12, 31)
    facts = _eps_facts([("ifrs-full", "Assets", "instant", None, 100.0, "EUR"),
                        ("ifrs-full", "BasicEarningsLossPerShareFromContinuingOperations", "duration", date(2022, 1, 1), 0.50, "EUR/shares"),
                        ("ifrs-full", "DilutedEarningsLossPerShareFromContinuingOperations", "duration", date(2022, 1, 1), 0.48, "EUR/shares")], end)
    mmap = pd.read_csv("reference/metric_map.csv"); defs = pd.read_csv("reference/metric_definitions.csv")
    out = company_metrics(facts, [end], mmap, defs, False)
    assert sorted((r["metric"], r["value"]) for r in out if r["metric"].startswith("eps")) == [("eps_basic", 0.5), ("eps_diluted", 0.48)]


def test_derived_eps_confirmed_by_yahoo_is_kept():
    from pipeline.build_financials import validate_derived_eps
    end = date(2023, 12, 31)
    rows = [{**r, "unit": "SEK/shares"} for r in _yr(end, net_income=(33e6, "x"), eps_basic=(-0.09, "derived:A"))]
    shares = pd.Series([93e6], index=[pd.Timestamp("2023-06-30")])
    assert "eps_basic" not in {r["metric"] for r in validate_derived_eps(rows, shares)}
    yahoo = {"2023-12-31": {"Basic EPS": -0.09, "currency": "SEK"}}       # preference dividends: Yahoo agrees
    assert "eps_basic" in {r["metric"] for r in validate_derived_eps(rows, shares, None, yahoo)}


def test_derived_eps_without_a_share_count_is_judged_by_proved_years():
    from pipeline.build_financials import validate_derived_eps
    rows = (_yr(date(2021, 12, 31), net_income=(20.1e9, "x"), eps_basic=(2.59, "derived:A"))
            + _yr(date(2022, 12, 31), net_income=(42.3e9, "x"), eps_basic=(5.98, "ifrs-full:BasicEarningsLossPerShare")))
    kept = {(str(r["fiscal_year_end"]), r["metric"]) for r in validate_derived_eps(rows)}
    assert ("2021-12-31", "eps_basic") in kept
    rows[1]["value"] = 59.8                                    # the proved year implies 10x fewer shares
    assert ("2021-12-31", "eps_basic") not in {(str(r["fiscal_year_end"]), r["metric"]) for r in validate_derived_eps(rows)}


def test_implausible_diluted_eps_needs_yahoo():
    from pipeline.build_financials import diluted_eps_slips
    end = date(2020, 12, 31)
    rows = [{**r, "unit": "USD/shares"} for r in _yr(end, net_income=(76.0, "x"), eps_basic=(0.76, "x"), eps_diluted=(1.51, "x"))]
    assert "eps_diluted" not in {r["metric"] for r in diluted_eps_slips(rows)}
    rows = [{**r, "unit": "USD/shares"} for r in _yr(end, net_income=(76.0, "x"), eps_basic=(0.76, "x"), eps_diluted=(1.51, "x"))]
    yahoo = {"2020-12-31": {"Diluted EPS": 1.51, "currency": "USD"}}
    assert "eps_diluted" in {r["metric"] for r in diluted_eps_slips(rows, yahoo=yahoo)}
    rows = _yr(end, net_income=(2.0, "x"), eps_basic=(0.02, "x"), eps_diluted=(0.03, "x"))          # rounding
    assert "eps_diluted" in {r["metric"] for r in diluted_eps_slips(rows)}


def _eq_rows(owners, total, fid="F", end="2023-12-31"):
    return [{"fiscal_year_end": end, "metric": m, "value": v, "value_reported": v, "value_latest": v, "filing_id": fid,
             "filing_id_latest": fid, "correction": None, "concept": c}
            for m, v, c in (("equity_parent", owners, "us-gaap:StockholdersEquity"), ("total_equity", total, "us-gaap:StockholdersEquity"))]


def test_parent_equity_rule_ignores_a_total_tag_the_reconciliation_rejected():
    from pipeline.build_financials import correct_parent_equity
    # Agilent 2024: 'equity including minorities' tagged -305m; the balance sheet's equity is 5,898m
    facts = pd.DataFrame([{"concept": c, "filing_id": "F", "end": "2023-12-31", "value": v} for c, v in
                          (("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", -305e6), ("StockholdersEquity", 5898e6))])
    assert correct_parent_equity(_eq_rows(5898e6, 5898e6), facts)[0]["value"] == 5898e6


def test_parent_equity_rule_leaves_a_deficit_without_a_minorities_line():
    from pipeline.build_financials import correct_parent_equity
    # Masco 2023: owners -126m, minorities 224m (tagged with a dimension only), total 98m
    facts = pd.DataFrame([{"concept": c, "filing_id": "F", "end": "2023-12-31", "value": v} for c, v in
                          (("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", 98e6), ("StockholdersEquity", -126e6))])
    assert correct_parent_equity(_eq_rows(-126e6, 98e6), facts)[0]["value"] == -126e6


def test_a_report_counts_for_its_year_and_the_year_before_only():
    from pipeline.build_financials import statements_years_only
    d = lambda y: date(y, 12, 31)
    fid = "X-2025-12-31-ESEF-IS-0"
    facts = pd.DataFrame([
        ("ProfitLoss", "duration", d(2025), 7.0), ("ProfitLoss", "duration", d(2024), 2.6),
        ("ProfitLoss", "duration", d(2023), 4.6),                       # a multi-year table: not a restatement
        ("CashAndCashEquivalents", "instant", d(2023), 4.0),            # cash-flow statement's opening cash
        ("Assets", "instant", d(2025), 100.0)], columns=["concept", "period_type", "end", "value"]).assign(filing_id=fid, current_end=d(2025))
    out = statements_years_only(facts, [d(2023), d(2024), d(2025)])
    assert sorted(out.end.dt.year if hasattr(out.end, "dt") else [e.year for e in out.end]) == [2024, 2025, 2025]
    third = pd.concat([facts, pd.DataFrame([("Assets", "instant", d(2023), 90.0)], columns=["concept", "period_type", "end", "value"])
                      .assign(filing_id=fid, current_end=d(2025))])
    kept = statements_years_only(third, [d(2023), d(2024), d(2025)])
    assert {(c, e.year) for c, e in zip(kept.concept, kept.end)} >= {("CashAndCashEquivalents", 2023), ("Assets", 2023)}   # IAS 1.40A
    assert ("ProfitLoss", 2023) not in {(c, e.year) for c, e in zip(kept.concept, kept.end)}
    sec = facts.assign(filing_id="0001-25-000001")
    assert len(statements_years_only(sec, [d(2023), d(2024), d(2025)])) == len(sec)


def test_align_report_dates():
    from datetime import date as d
    from pipeline.build_financials import align_report_dates

    def facts(rows):
        return pd.DataFrame(rows, columns=["concept", "start", "end", "value"])

    # the index says 30 Sept; the report's 12-month figures and balance sheet end 27 Sept (Greencore FY2024)
    f = facts([("ifrs-full:Revenue", d(2023, 9, 30), d(2024, 9, 27), 1.0), ("ifrs-full:ProfitLoss", d(2023, 9, 30), d(2024, 9, 27), 1.0),
               ("ifrs-full:Revenue", d(2022, 10, 1), d(2023, 9, 29), 1.0), ("ifrs-full:Equity", None, d(2024, 9, 30), 1.0),
               ("ifrs-full:Assets", None, d(2024, 9, 27), 9.0)])
    g, cur = align_report_dates(f, "2024-09-30")
    assert cur == d(2024, 9, 27) and list(g.end) == list(f.end)
    # a stray balance-sheet date just before the year end (Recordati 2023: 13 Dec); income to 31 Dec
    f = facts([("ifrs-full:Revenue", d(2023, 1, 1), d(2023, 12, 31), 1.0), ("ifrs-full:Assets", None, d(2023, 12, 13), 9.0),
               ("ifrs-full:Assets", None, d(2022, 12, 31), 8.0)])
    g, cur = align_report_dates(f, "2023-12-31")
    assert cur == d(2023, 12, 31) and sorted(g.end) == [d(2022, 12, 31), d(2023, 12, 31), d(2023, 12, 31)]
    # flows tagged with start = end: a 12-month period, only for a reviewed report
    f = facts([("ifrs-full:Revenue", d(2022, 12, 31), d(2022, 12, 31), 1.0), ("ifrs-full:Assets", None, d(2022, 12, 31), 9.0)])
    assert align_report_dates(f, "2022-12-31")[0].start.iloc[0] == d(2022, 12, 31)
    assert align_report_dates(f, "2022-12-31", zero_length=True)[0].start.iloc[0] == d(2022, 1, 1)
    # a date more than 31 days away is another year, never relabelled
    f = facts([("ifrs-full:Revenue", d(2021, 1, 1), d(2021, 12, 31), 1.0), ("ifrs-full:Assets", None, d(2021, 12, 31), 9.0)])
    g, cur = align_report_dates(f, "2022-12-31")
    assert cur == d(2022, 12, 31) and list(g.end) == list(f.end)


def test_sec_year_end_is_not_an_opening_balance():
    from datetime import date as d
    from pipeline.build_financials import sec_year_ends
    f = pd.DataFrame([("Revenues", d(2017, 10, 1), d(2018, 9, 30), "A"), ("NetIncomeLoss", d(2017, 10, 1), d(2018, 9, 30), "A"),
                      ("Assets", None, d(2018, 9, 30), "A"), ("Assets", None, d(2018, 10, 1), "A"),
                      ("Revenues", d(2019, 1, 1), d(2019, 12, 31), "B"), ("Assets", None, d(2019, 12, 31), "B")],
                     columns=["concept", "start", "end", "accn"])
    cur = pd.Series({"A": d(2018, 10, 1), "B": d(2019, 12, 31)})
    out = sec_year_ends(f, cur)
    assert out["A"] == d(2018, 9, 30) and out["B"] == d(2019, 12, 31)    # Air Products FY2018: 1 Oct is the ASC 606 opening balance


def test_value_fix_relabels_a_wrong_currency_code_and_nothing_else(monkeypatch):
    import pipeline.build_financials as bf
    monkeypatch.setattr("pipeline.financials.fixes._FIXES", pd.DataFrame([{"company_id": "LEI:M", "fiscal_year_end": "2025-12-31",
                                                     "metric": "*", "action": "currency", "value": "EUR", "reason": "x"}]))

    def r(metric, v, unit):
        return {"fiscal_year_end": "2025-12-31", "metric": metric, "value": v, "value_reported": v, "value_latest": v,
                "unit": unit, "correction": None}
    rows = [r("total_assets", 166367000.0, "FJD"), r("eps_basic", 2.6, "FJD/shares"),
            r("shares_weighted_basic", 1.9e6, "shares"), r("revenue", 304316000.0, "EUR"),
            {**r("revenue", 1.0, "FJD"), "fiscal_year_end": "2024-12-31"}]                      # another year: untouched
    out = bf.apply_value_fixes(rows, "LEI:M", pd.DataFrame())
    assert [x["unit"] for x in out] == ["EUR", "EUR/shares", "shares", "EUR", "FJD"]
    assert [x["value"] for x in out] == [166367000.0, 2.6, 1.9e6, 304316000.0, 1.0]           # no number changes
    assert "tags FJD for EUR" in out[0]["correction"] and out[2]["correction"] is None and out[3]["correction"] is None


def test_value_fix_currency_refuses_a_bad_code(monkeypatch):
    import pytest
    import pipeline.build_financials as bf
    monkeypatch.setattr("pipeline.financials.fixes._FIXES", pd.DataFrame([{"company_id": "LEI:M", "fiscal_year_end": "2025-12-31",
                                                     "metric": "*", "action": "currency", "value": "Euro", "reason": "x"}]))
    rows = [{"fiscal_year_end": "2025-12-31", "metric": "total_assets", "value": 1.0, "unit": "FJD", "correction": None}]
    with pytest.raises(AssertionError, match="not a currency code"):
        bf.apply_value_fixes(rows, "LEI:M", pd.DataFrame())


def test_fiscal_year_name_early_january_is_the_year_before():
    from pipeline.financials.metrics import fiscal_year_of
    assert fiscal_year_of(date(2010, 1, 1)) == 2009          # Marriott: fiscal 2009 ended on 1 January 2010
    assert fiscal_year_of(date(2024, 1, 7)) == 2023
    assert fiscal_year_of(date(2024, 1, 28)) == 2024         # Nvidia: fiscal 2024 ended on 28 January 2024
    assert fiscal_year_of(date(2010, 12, 31)) == 2010


def test_a_summary_of_business_results_is_not_reconciled_as_a_balance_sheet():
    """D93: ORIX and Nomura (US GAAP) are read from the tagged summary: total assets and owners' equity only. The
    reconciliation must not make owners' equity the total equity nor derive liabilities from it."""
    from pipeline.build_financials import reconcile_balance
    s = lambda c, v: {**_sec(c, v), "taxonomy": "jpsum", "unit": "JPY"}
    f = pd.DataFrame([s("TotalAssets", 16.9e12), s("EquityAttributableToOwnersOfParent", 4.3e12)])
    got = {"total_assets": {"value": 16.9e12, "unit": "JPY", "concept": "jpsum:TotalAssets", "filing_id": "f1", "correction": ""},
           "equity_parent": {"value": 4.3e12, "unit": "JPY", "concept": "jpsum:EquityAttributableToOwnersOfParent",
                             "filing_id": "f1", "correction": ""}}
    reconcile_balance(got, f, E24)
    assert set(got) == {"total_assets", "equity_parent"}


def test_sec_years_are_shown_under_their_own_reports_standard():
    from pipeline.financials.sources import sec_one_standard_per_year
    d21, d22, d23 = date(2021, 12, 31), date(2022, 12, 31), date(2023, 12, 31)
    row = lambda a, tax, cur, end, v: {"accn": a, "taxonomy": tax, "concept": "X", "current_end": cur, "end": end, "value": v}
    f = pd.DataFrame([row("a", "ifrs-full", d22, d22, 3847.0), row("a", "ifrs-full", d22, d21, 2565.0),      # the IFRS report of 2022
                      row("b", "us-gaap", d23, d23, 3178.0), row("b", "us-gaap", d23, d22, 3862.0),           # the first under US GAAP
                      row("b", "us-gaap", d23, d21, 2621.0)])
    got = sec_one_standard_per_year(f)
    assert sorted(got[got.end == d22].value) == [3847.0]                                # its own report's, not the restated
    assert sorted(got[got.end == d21].value) == [2565.0, 2621.0]                        # no report of its own: nothing left out
    assert list(got[got.end == d23].value) == [3178.0]
    both = pd.concat([f, pd.DataFrame([row("c", "us-gaap", d22, d22, 3862.0)])], ignore_index=True)
    assert sorted(sec_one_standard_per_year(both)[lambda x: x.end == d22].value) == [3847.0, 3862.0, 3862.0]   # reports under both
    one = f[f.taxonomy == "us-gaap"]
    assert len(sec_one_standard_per_year(one)) == len(one)
