from datetime import date

import pandas as pd

from pipeline.check_financials import check_eps_scale, check_identity, check_plausibility

E = date(2024, 12, 31)


def rows(*items):
    return pd.DataFrame([{"company_id": "C", "fiscal_year_end": E, "metric": m, "value": v, "unit": u, "derived": d}
                         for m, v, u, d in items])


def test_identity():
    ok = rows(("total_assets", 100.0, "EUR", False), ("total_liabilities", 60.0, "EUR", False), ("total_equity", 40.0, "EUR", False))
    assert check_identity(ok) == []
    bad = rows(("total_assets", 100.0, "EUR", False), ("total_liabilities", 70.0, "EUR", False), ("total_equity", 40.0, "EUR", False))
    assert len(check_identity(bad)) == 1
    derived = rows(("total_assets", 100.0, "EUR", False), ("total_liabilities", 70.0, "EUR", True), ("total_equity", 40.0, "EUR", False))
    assert check_identity(derived) == []                       # a derived value cannot test the identity


def test_eps_scale_error_vs_small_gap():
    scale = rows(("eps_basic", 2.0, "EUR/shares", False), ("shares_weighted_basic", 1e9, "shares", False), ("net_income", 2e6, "EUR", False))
    assert check_eps_scale(scale)[0]["severity"] == "error"     # x1000: net income in thousands
    gap = rows(("eps_basic", 2.0, "EUR/shares", False), ("shares_weighted_basic", 1e9, "shares", False), ("net_income", 2.2e9, "EUR", False))
    assert check_eps_scale(gap)[0]["severity"] == "warning"
    fine = rows(("eps_basic", 2.0, "EUR/shares", False), ("shares_weighted_basic", 1e9, "shares", False), ("net_income", 2.01e9, "EUR", False))
    assert check_eps_scale(fine) == []


def test_plausibility():
    bad = rows(("total_assets", -5.0, "EUR", False), ("revenue", -1.0, "EUR", False), ("cash", 5e14, "EUR", False))
    issues = check_plausibility(bad)
    assert {i["metric"] for i in issues} == {"total_assets", "revenue", "cash"}
    assert next(i for i in issues if i["metric"] == "revenue")["severity"] == "warning"
    assert check_plausibility(rows(("cash", -3.9e6, "GBP", False)))[0]["severity"] == "warning"     # net of overdrafts (IAS 7)
    assert check_plausibility(rows(("cash", 5e14, "JPY", False))) == []
    assert check_plausibility(rows(("total_assets", 1.18e14, "COP", False))) == []       # Ecopetrol: about EUR 25bn
    assert check_plausibility(rows(("total_assets", 1.18e14, "USD", False)))[0]["severity"] == "error"


def test_identity_includes_temporary_equity():
    ok = rows(("total_assets", 100.0, "USD", False), ("total_liabilities", 55.0, "USD", False),
              ("temporary_equity", 5.0, "USD", False), ("total_equity", 40.0, "USD", False))
    assert check_identity(ok) == []


def test_scale_break():
    from pipeline.check_financials import check_scale_breaks
    w = pd.DataFrame([{"company_id": "C", "fiscal_year_end": date(y, 12, 31), "metric": "total_assets", "value": v}
                      for y, v in [(2021, 10e9), (2022, 10e6), (2023, 11e9), (2024, 12e9)]])
    issues = check_scale_breaks(w)
    assert len(issues) == 1 and issues[0]["fiscal_year_end"] == date(2022, 12, 31) and issues[0]["severity"] == "error"
    # equity scaled with assets: still a scale error; equity turning negative: a real collapse
    eq = lambda vals: pd.DataFrame([{"company_id": "C", "fiscal_year_end": date(y, 12, 31), "metric": "total_equity", "value": v}
                                    for y, v in zip((2021, 2022, 2023, 2024), vals)])
    assert check_scale_breaks(pd.concat([w, eq([5e9, 5e6, 5e9, 6e9])]))[0]["severity"] == "error"
    assert check_scale_breaks(pd.concat([w, eq([5e9, -4e6, 5e9, 6e9])]))[0]["severity"] == "warning"


def test_identity_gap_in_a_balancing_filing_is_a_warning():
    w = rows(("total_assets", 100.0, "EUR", False), ("total_liabilities", 55.0, "EUR", False), ("total_equity", 40.0, "EUR", False))
    w["balance_total"] = [100.0, None, None]
    assert check_identity(w)[0]["severity"] == "warning"
    w.loc[1, "value"] = 30.0                                     # 30% gap: a subtotal tagged as total liabilities
    assert check_identity(w)[0]["severity"] == "error"


def test_sign_check():
    from pipeline.check_financials import check_sign
    bad = rows(("net_income", 4.4, "EUR", False), ("net_income_incl_minorities", -5.0, "EUR", False))
    assert len(check_sign(bad)) == 1
    ok = rows(("net_income", -1.0, "EUR", False), ("net_income_incl_minorities", 9.0, "EUR", False))   # big minorities: possible
    assert check_sign(ok) == []
    backed = rows(("net_income", -10.2, "EUR", False), ("net_income_incl_minorities", 9.9, "EUR", False), ("eps_basic", -0.013, "EUR", False))
    assert check_sign(backed)[0]["severity"] == "warning"                       # SSP 2022: minorities in joint ventures
    mixed = rows(("net_income", 40.0, "EUR", False), ("net_income_incl_minorities", -30.0, "EUR", False))
    mixed["value_reported"] = [None, -30.0]                                      # Arima 2024: net income only from the later report
    mixed["value_latest"] = [40.0, 40.0]
    assert check_sign(mixed) == []


def test_currency_check_and_confirmed_sign():
    from pipeline.check_financials import check_currency, check_sign
    w = rows(("total_assets", 100.0, "SEK", False), ("eps_basic", 1.21, "EUR/shares", False), ("revenue", 50.0, "SEK", False))
    issues = check_currency(w)
    assert len(issues) == 1 and issues[0]["metric"] == "eps_basic"
    s = rows(("net_income", -509.0, "EUR", False), ("net_income_incl_minorities", 625.0, "EUR", False))
    s["correction"] = ["sign confirmed: owners + minorities = total in the filing", ""]
    assert check_sign(s) == []
    # FEMSA 2020: no EPS tagged; a reviewed value fix sets the figure: a warning that still needs its review, no more an error
    s["correction"] = ["value_fix: the filing's own fact under a swapped context (reference/value_fixes.csv)", ""]
    assert [i["severity"] for i in check_sign(s)] == ["warning"]
    s["correction"] = ["scaled x1000", ""]
    assert [i["severity"] for i in check_sign(s)] == ["error"]


def test_jump_check():
    from pipeline.check_financials import check_jumps
    w = pd.DataFrame([{"company_id": "C", "fiscal_year_end": date(y, 6, 30), "metric": "revenue", "value": v}
                      for y, v in [(2011, 82.6e9), (2012, 28.4e9), (2013, 84.2e9), (2014, 83.1e9)]])
    issues = check_jumps(w)
    assert len(issues) == 1 and issues[0]["fiscal_year_end"] == date(2012, 6, 30)


def test_eps_implied_flags_a_year_off_the_company_s_other_years():
    from pipeline.check_financials import check_eps_implied
    rows = []
    for y, eps in ((2021, 1.0), (2022, 1.1), (2023, 1100.0), (2024, 1.2)):
        rows += [{"company_id": "LEI:X", "fiscal_year_end": f"{y}-12-31", "metric": "eps_basic", "value": eps, "unit": "EUR/shares"},
                 {"company_id": "LEI:X", "fiscal_year_end": f"{y}-12-31", "metric": "net_income", "value": eps * 1e6 if eps < 100 else 1.1e6, "unit": "EUR"}]
    out = check_eps_implied(pd.DataFrame(rows), {})
    assert [(o["fiscal_year_end"], o["severity"]) for o in out] == [("2023-12-31", "error")]


def test_eps_implied_does_not_flag_correct_years_next_to_one_wrong_year():
    """Aegon: 2022 EPS is 100x too small; 2021 and 2023 are right and must not be flagged."""
    from pipeline.check_financials import check_eps_implied
    rows = []
    for y, eps, ni in ((2021, 0.78, 1.651e9), (2022, -0.0127, -2.533e9), (2023, -0.12, -1.79e8)):
        rows += [{"company_id": "LEI:A", "fiscal_year_end": f"{y}-12-31", "metric": "eps_basic", "value": eps, "unit": "EUR/shares"},
                 {"company_id": "LEI:A", "fiscal_year_end": f"{y}-12-31", "metric": "net_income", "value": ni, "unit": "EUR"}]
    out = check_eps_implied(pd.DataFrame(rows), {})
    assert [(o["fiscal_year_end"], o["severity"]) for o in out] == [("2022-12-31", "error")]


def test_eps_restated_for_a_later_split_is_confirmed_by_the_split():
    from pipeline.build_financials import split_factors
    splits = pd.Series([20.0], index=pd.to_datetime(["2022-03-28"]))       # ALK-Abelló 1:20
    ks = split_factors(splits, "2021-12-31")
    implied, shares_2021 = 219_000_000, 10_928_300
    assert any(1 / 1.6 <= implied / (shares_2021 * k) <= 1.6 for k in ks)
    assert split_factors(splits, "2023-12-31") == [1.0]                   # a split before the year does not count


def test_eps_identical_to_the_printed_report_is_not_an_error(monkeypatch):
    import pipeline.build_financials as bf
    from pipeline.check_financials import check_eps_implied
    monkeypatch.setattr(bf, "load_printed_eps", lambda: {("F21", "2021-12-31", "BasicEarningsLossPerShare"): 38.5719})
    rows = []
    for y, eps, ni in ((2021, -38.5719, -1.05045e8), (2023, 0.0668, 2.762e7), (2024, -0.7871, -3.255e8)):
        rows += [{"company_id": "LEI:C", "fiscal_year_end": f"{y}-12-31", "metric": "eps_basic", "value": eps, "unit": "EUR/shares",
                  "value_latest": eps, "filing_id": f"F{str(y)[2:]}", "filing_id_latest": f"F{str(y)[2:]}",
                  "concept": "ifrs-full:BasicEarningsLossPerShare"},
                 {"company_id": "LEI:C", "fiscal_year_end": f"{y}-12-31", "metric": "net_income", "value": ni, "unit": "EUR"}]
    out = check_eps_implied(pd.DataFrame(rows), {})
    assert [o for o in out if o["severity"] == "error"] == []       # CrediaBank 2021: as printed after consolidations


def test_very_few_shares_is_flagged_even_if_printed(monkeypatch):
    import pipeline.build_financials as bf
    from pipeline.check_financials import check_eps_implied
    monkeypatch.setattr(bf, "load_printed_eps", lambda: {("F25", "2025-12-31", "BasicEarningsLossPerShare"): 19966.0})
    rows = [{"company_id": "LEI:I", "fiscal_year_end": "2025-12-31", "metric": "eps_basic", "value": -19966.0, "unit": "USD/shares",
             "value_latest": -19966.0, "filing_id": "F25", "filing_id_latest": "F25", "concept": "ifrs-full:BasicEarningsLossPerShare"},
            {"company_id": "LEI:I", "fiscal_year_end": "2025-12-31", "metric": "net_income", "value": -1.996e6, "unit": "USD"}]
    assert check_eps_implied(pd.DataFrame(rows), {}) == []           # iFOREX: exactly as printed
    monkeypatch.setattr(bf, "load_printed_eps", lambda: {})
    out = check_eps_implied(pd.DataFrame(rows), {})
    assert [o["severity"] for o in out] == ["warning"]               # not printed: 100 shares is flagged, not an error


def test_negative_total_liabilities_is_an_error():
    from pipeline.check_financials import check_plausibility
    w = pd.DataFrame([{"company_id": "LEI:R", "fiscal_year_end": "2023-12-31", "metric": "total_liabilities",
                       "value": -1.684e6, "unit": "GBP"}])
    assert [i["severity"] for i in check_plausibility(w)] == ["error"]


def test_warnings_get_an_explanation_or_stay_open():
    from pipeline.check_financials import explain
    issues = pd.DataFrame([("jump", "warning", "A", "2020-12-31", "capex", "1 -> 9 -> 1"),
                           ("jump", "warning", "A", "2020-12-31", "revenue", "1 -> 9 -> 1"),
                           ("vs_yahoo", "warning", "A", "2021-12-31", "revenue", "ours vs Yahoo"),
                           ("identity", "error", "A", "2021-12-31", "total_assets", "gap")],
                          columns=["check", "severity", "company_id", "fiscal_year_end", "metric", "detail"])
    w = pd.DataFrame([("A", "2020-12-31", "revenue", 9.0, 9.0, 9.0, "f1", "f1"),
                      ("A", "2021-12-31", "revenue", 5.0, 4.0, 5.0, "f2", "f3")],
                     columns=["company_id", "fiscal_year_end", "metric", "value", "value_reported", "value_latest", "filing_id", "filing_id_latest"])
    y = pd.DataFrame([("A", "2021-12-31", "revenue", 5.0, 4.0, 0.25)], columns=["company_id", "fiscal_year_end", "metric", "ours", "yahoo", "diff"])
    reviewed = pd.DataFrame([("jump", "A", "2020-12-31", "revenue", "reviewed: a real acquisition")],
                            columns=["check", "company_id", "fiscal_year_end", "metric", "explanation"])
    out = explain(issues, w, y, reviewed).explanation.tolist()
    assert out[0].startswith("a volatile line") and out[1] == "reviewed: a real acquisition"
    assert out[2].startswith("Yahoo uses the other report's figure") and out[3] is None


def test_diluted_eps_against_basic():
    from pipeline.check_financials import check_eps_diluted
    rows = []
    for cid, b, d in [("A", 0.5, 0.48), ("B", 0.5, 50.0), ("C", 0.5, 0.0), ("D", 0.5, -0.5), ("E", 0.5, 0.15)]:
        rows += [{"company_id": cid, "fiscal_year_end": "2022-12-31", "metric": "eps_basic", "value": b},
                 {"company_id": cid, "fiscal_year_end": "2022-12-31", "metric": "eps_diluted", "value": d}]
    out = {i["company_id"]: i["severity"] for i in check_eps_diluted(pd.DataFrame(rows))}
    assert out == {"B": "error", "C": "error", "D": "error", "E": "warning"}


def test_opposite_sign_diluted_eps_confirmed_by_yahoo(tmp_path, monkeypatch):
    import json
    import pipeline.check_financials as cf
    monkeypatch.setattr("pipeline.financial_checks.eps.YAHOO", tmp_path)   # check_eps_diluted reads it there
    (tmp_path / "EVTL.json").write_text(json.dumps({"income": {"2025-12-31": {"Diluted EPS": -0.57}}}), encoding="utf-8")
    rows = [{"company_id": c, "fiscal_year_end": "2025-12-31", "metric": m, "value": v}
            for c in ("V", "W") for m, v in (("eps_basic", 2.63), ("eps_diluted", -0.57))]
    out = {i["company_id"]: (i["severity"], i["detail"]) for i in cf.check_eps_diluted(pd.DataFrame(rows), {"V": "EVTL"})}
    assert out["V"] == ("warning", "diluted -0.57 vs basic 2.63 (Yahoo shows the same diluted EPS)")
    assert out["W"][0] == "error"                       # no Yahoo figure: still an error


def test_review_reopens_when_the_figure_changes():
    """D52: a review holds only for the figure it was checked against."""
    from pipeline.check_financials import explain
    issues = pd.DataFrame([("vs_yahoo", "warning", "A", "2022-12-31", "cash", "ours vs Yahoo"),
                           ("vs_yahoo", "warning", "B", "2022-12-31", "cash", "ours vs Yahoo"),
                           ("vs_yahoo", "warning", "C", "2022-12-31", "cash", "ours vs Yahoo")],
                          columns=["check", "severity", "company_id", "fiscal_year_end", "metric", "detail"])
    w = pd.DataFrame([(c, "2022-12-31", "cash", 100.0, 100.0, 100.0, "f", "f") for c in "ABC"],
                     columns=["company_id", "fiscal_year_end", "metric", "value", "value_reported", "value_latest", "filing_id", "filing_id_latest"])
    reviewed = pd.DataFrame([("vs_yahoo", "A", "2022-12-31", "cash", "Yahoo adds deposits", "100.0"),
                             ("vs_yahoo", "B", "2022-12-31", "cash", "Yahoo adds deposits", "90.0"),
                             ("vs_yahoo", "C", "2022-12-31", "cash", "Yahoo adds deposits", None)],
                            columns=["check", "company_id", "fiscal_year_end", "metric", "explanation", "checked_value"])
    out = explain(issues, w, pd.DataFrame(), reviewed)
    assert out.explanation.tolist() == ["Yahoo adds deposits", None, "Yahoo adds deposits"]
    assert "reviewed against 90" in out.detail[1]


def test_stamp_reviews_fills_only_empty_values():
    from pipeline.check_financials import stamp_reviews
    w = pd.DataFrame([("A", "2022-12-31", "cash", 100.0), ("B", "2022-12-31", "cash", 50.0)],
                     columns=["company_id", "fiscal_year_end", "metric", "value"])
    reviewed = pd.DataFrame([("vs_yahoo", "A", "2022-12-31", "cash", "x", None),
                             ("vs_yahoo", "B", "2022-12-31", "cash", "x", "40.0")],
                            columns=["check", "company_id", "fiscal_year_end", "metric", "explanation", "checked_value"])
    out, n = stamp_reviews(reviewed, w)
    assert n == 1 and float(out.checked_value[0]) == 100.0 and out.checked_value[1] == "40.0"


def test_yahoo_comparison_takes_the_closest_of_its_alternative_lines(monkeypatch):
    """Bradesco 2022: our net income is the parent's 21.2bn, Yahoo's "Net Income"; Yahoo's "common stockholders" line is
    the ordinary share class alone (10.1bn). Agreeing with either listed line is agreement; a figure matching neither
    still shows its gap."""
    from pipeline.financial_checks import yahoo as yc
    y = {"info": {"financialCurrency": "BRL"},
         "income": {"2022-12-31": {"Net Income Common Stockholders": 10106323000.0, "Net Income": 21223264000.0}}}
    monkeypatch.setattr(yc, "read_yahoo", lambda folder, ticker: y)
    w = rows(("net_income", 21223264000.0, "BRL", False))
    w["fiscal_year_end"] = date(2022, 12, 31)
    d = yc.compare_yahoo(w, {"C": "BBD"})
    assert abs(d["diff"].iloc[0]) < 1e-9
    w["value"] = 30e9
    assert abs(yc.compare_yahoo(w, {"C": "BBD"})["diff"].iloc[0] - (30e9 / 21223264000.0 - 1)) < 1e-9


def test_bank_cash_below_yahoos_wider_line_is_explained_only_for_banks():
    from pipeline.check_financials import explain
    issues = pd.DataFrame([("vs_yahoo", "warning", c, "2024-10-31", "cash", "ours vs Yahoo") for c in ("BANK", "SHOP", "HIGH")],
                          columns=["check", "severity", "company_id", "fiscal_year_end", "metric", "detail"])
    w = pd.DataFrame([(c, "2024-10-31", "cash", 56.7, 56.7, 56.7, "f", "f", "ifrs-full:CashAndCashEquivalents", b)
                      for c, b in (("BANK", True), ("SHOP", False), ("HIGH", True))],
                     columns=["company_id", "fiscal_year_end", "metric", "value", "value_reported", "value_latest",
                              "filing_id", "filing_id_latest", "concept", "is_bank"])
    y = pd.DataFrame([(c, "2024-10-31", "cash", 56.7, yv, 56.7 / yv - 1) for c, yv in (("BANK", 122.7), ("SHOP", 122.7),
                                                                                      ("HIGH", 30.0))],
                     columns=["company_id", "fiscal_year_end", "metric", "ours", "yahoo", "diff"])
    out = explain(issues, w, y, pd.DataFrame()).explanation.tolist()
    assert out[0].startswith("a bank's cash") and out[1] is None and out[2] is None   # not a bank; above Yahoo's


def test_revenue_restated_alone():
    from pipeline.check_financials import check_revenue_restated

    def years(rev24, first24, rev25, ni24=(10.0, 10.0)):
        out = []
        for e, (v, r) in ((date(2024, 12, 31), (rev24, first24)), (date(2025, 12, 31), (rev25, rev25))):
            out += [{"company_id": "C", "fiscal_year_end": e, "metric": "revenue", "value": v, "value_reported": r}]
            out += [{"company_id": "C", "fiscal_year_end": e, "metric": m, "value": a, "value_reported": b}
                    for m, (a, b) in (("net_income", ni24), ("total_assets", (500.0, 500.0)))]
        return pd.DataFrame(out)
    # Lumo (battery): the new report makes last year's revenue 1.3x, nothing else moves, the new year is normal
    assert [i["check"] for i in check_revenue_restated(years(130.0, 100.0, 104.0))] == ["revenue_restated"]
    # gross to net (Computacenter, Atea): the restated year fits the next year's basis
    assert check_revenue_restated(years(70.0, 100.0, 75.0)) == []
    # other lines restated too: a real restatement of the year; small or power-of-ten moves belong elsewhere
    assert check_revenue_restated(years(130.0, 100.0, 104.0, ni24=(13.0, 10.0))) == []
    assert check_revenue_restated(years(115.0, 100.0, 104.0)) == []
    assert check_revenue_restated(years(100000.0, 100.0, 104.0)) == []
    assert check_revenue_restated(years(130.0, 100.0, 104.0).drop(columns="value_reported")) == []


def test_a_scale_taken_against_yahoo_in_another_currency_is_flagged(monkeypatch):
    """D103 (Pexip): kroner divided by 10 against Yahoo's dollars. Same currency, or a reviewed fix: not flagged."""
    from pipeline.financial_checks import yahoo as yc
    monkeypatch.setattr(yc, "read_yahoo", lambda folder, t: {"info": {"financialCurrency": {"P": "USD", "S": "NOK"}[t]}})
    w = pd.DataFrame([
        ("P", "2024-12-31", "net_income", 20.8, "NOK", "report_scale_x0.1 (vs Yahoo)"),
        ("P", "2023-12-31", "net_income", -8.0, "NOK", "report_scale_x0.1 (vs Yahoo); value_fix: every report covering the year carries the slip, x10"),
        ("S", "2024-12-31", "net_income", 20.8, "NOK", "report_scale_x0.1 (vs Yahoo)"),
        ("P", "2022-12-31", "revenue", 99.0, "NOK", "")],
        columns=["company_id", "fiscal_year_end", "metric", "value", "unit", "correction"])
    got = yc.check_scale_vs_other_currency(w, {"P": "P", "S": "S"})
    assert [(i["company_id"], str(i["fiscal_year_end"])[:10]) for i in got] == [("P", "2024-12-31")]
    assert got[0]["check"] == "scale_vs_other_currency" and "USD" in got[0]["detail"]


def test_profit_restated_alone_is_a_mixed_year():
    """D99's lasting check: a later report moves the profit while revenue, operating income and equity stand."""
    from pipeline.financial_checks.statements import check_profit_restated

    def year(ni, ni_first, equity=(500.0, 500.0), revenue=(100.0, 100.0)):
        e = date(2024, 12, 31)
        return pd.DataFrame([{"company_id": "C", "fiscal_year_end": e, "metric": m, "value": a, "value_reported": b,
                              "filing_id": "first", "filing_id_latest": "later"}
                             for m, (a, b) in (("net_income", (ni, ni_first)), ("revenue", revenue),
                                               ("operating_income", (20.0, 20.0)), ("total_equity", equity))])
    found = check_profit_restated(year(13.0, 10.0))
    assert [i["check"] for i in found] == ["profit_restated"] and found[0]["severity"] == "warning"
    assert check_profit_restated(year(-133.0, 0.0))                      # a first report with no profit at all (SRP Groupe)
    assert check_profit_restated(year(10.5, 10.0)) == []                 # 5%: corrections of the last digits
    assert check_profit_restated(year(13.0, 10.0, equity=(503.0, 500.0))) == []    # equity moved too: a real restatement
    assert check_profit_restated(year(13.0, 10.0, revenue=(90.0, 100.0))) == []
    assert check_profit_restated(year(10000.0, 10.0)) == []              # a power of ten: restated_scale's finding
    assert check_profit_restated(year(13.0, 10.0).drop(columns="value_reported")) == []
