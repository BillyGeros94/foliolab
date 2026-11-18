"""Checks added after the bad-data battery (2026-11-17): the newest year, currencies, power-of-ten
restatements, and EPS broken by a later report."""
import json

import pandas as pd

from pipeline.check_financials import (check_currency_switch, check_currency_vs_yahoo, check_eps_scale,
                                       check_newest_year, check_restated_scale, explain)


def fig(cid, end, metric, value, unit="EUR", reported=None, latest=None):
    return {"company_id": cid, "fiscal_year_end": end, "metric": metric, "value": value, "unit": unit,
            "value_reported": value if reported is None else reported, "value_latest": value if latest is None else latest,
            "derived": False, "filing_id": "f", "filing_id_latest": "f", "concept": "x"}


def frame(*rows):
    return pd.DataFrame(list(rows))


def test_newest_year_x1000_is_flagged_but_older_years_are_left_to_the_two_sided_checks():
    w = frame(fig("A", "2023-12-31", "revenue", 10e6), fig("A", "2024-12-31", "revenue", 11e6),
              fig("A", "2025-12-31", "revenue", 11e9),                                      # the update's year x1000
              fig("B", "2023-12-31", "revenue", 10e6), fig("B", "2024-12-31", "revenue", 10e9),
              fig("B", "2025-12-31", "revenue", 11e6))
    got = check_newest_year(w)
    # B's wrong middle year (2024) is check_jumps' job; its newest year is flagged too, being 1/900 of 2024:
    # conservative (the review shows 2024 is the wrong one), never a middle year
    assert [(i["company_id"], i["fiscal_year_end"], i["metric"]) for i in got] == [("A", "2025-12-31", "revenue"),
                                                                                    ("B", "2025-12-31", "revenue")]
    assert {i["severity"] for i in got} == {"warning"}


def test_newest_year_ordinary_growth_and_sign_change_pass():
    w = frame(fig("A", "2024-12-31", "total_assets", 100.0), fig("A", "2025-12-31", "total_assets", 790.0),   # 7.9x: below 8
              fig("B", "2024-12-31", "total_equity", 50.0), fig("B", "2025-12-31", "total_equity", -900.0),   # turned negative
              fig("C", "2025-12-31", "revenue", 5.0))                                                       # first year only
    assert check_newest_year(w) == []


def test_newest_year_only_when_the_metric_has_the_company_s_newest_year():
    # revenue's last year is 2024 but the company's newest is 2025: 2024 has a later year elsewhere -> not newest
    w = frame(fig("A", "2023-12-31", "revenue", 1.0), fig("A", "2024-12-31", "revenue", 1000.0),
              fig("A", "2025-12-31", "total_assets", 5.0))
    assert check_newest_year(w) == []


def test_newest_jump_explained_when_yahoo_shows_the_same():
    w = frame(fig("A", "2024-12-31", "revenue", 1e6), fig("A", "2025-12-31", "revenue", 1e9))
    issues = pd.DataFrame(check_newest_year(w))
    y = pd.DataFrame([{"company_id": "A", "fiscal_year_end": "2025-12-31", "metric": "revenue", "ours": 1e9,
                       "yahoo": 1e9, "unit": "EUR", "diff": 0.0}])
    assert explain(issues, w, y, reviewed=pd.DataFrame()).explanation.tolist() == ["Yahoo shows the same figure"]
    assert explain(issues, w, y.iloc[0:0], reviewed=pd.DataFrame()).explanation.isna().all()     # no Yahoo: review


def test_restated_by_a_power_of_ten_but_not_eps_or_shares():
    w = frame(fig("A", "2022-12-31", "total_assets", 31.78e9, reported=31.78e9, latest=31.0e6),   # 1000x: the real case
              fig("A", "2022-12-31", "revenue", 100.0, reported=100.0, latest=130.0),            # a real restatement
              fig("A", "2022-12-31", "eps_basic", 3.0, reported=3.0, latest=0.3),                 # a 10:1 split
              fig("A", "2022-12-31", "cash", 5.0, reported=5.0, latest=500.0))                    # 100x
    got = {(i["metric"]) for i in check_restated_scale(w)}
    assert got == {"total_assets", "cash"}


def test_currency_switch_in_the_newest_year():
    w = frame(fig("A", "2024-12-31", "total_assets", 1.0, unit="NOK"), fig("A", "2025-12-31", "total_assets", 1.0, unit="USD"),
              fig("B", "2023-12-31", "total_assets", 1.0, unit="DKK"), fig("B", "2024-12-31", "total_assets", 1.0, unit="EUR"),
              fig("B", "2025-12-31", "total_assets", 1.0, unit="EUR"))                  # switched earlier: not the newest year
    got = check_currency_switch(w)
    assert [(i["company_id"], i["detail"]) for i in got] == [("A", "reported in USD; the year before in NOK")]


def test_currency_against_yahoo_finds_a_mislabelled_unit(tmp_path, monkeypatch):
    monkeypatch.setattr("pipeline.financial_checks.yahoo.YAHOO", tmp_path)
    (tmp_path / "MAN.VI.json").write_text(json.dumps({"info": {"financialCurrency": "EUR"},
                                                      "balance": {"2025-12-31": {"Total Assets": 166367000.0}}}))
    # as in the data: EUR for years, then one report tagged FJD; Yahoo has no 2021, so only 2025 is compared
    w = frame(fig("M", "2025-12-31", "total_assets", 166367000.0, unit="FJD"),
              fig("M", "2021-12-31", "total_assets", 1.0, unit="EUR"))
    got = check_currency_vs_yahoo(w, {"M": "MAN.VI"})
    assert len(got) == 1 and "one label is wrong" in got[0]["detail"]
    out = explain(pd.DataFrame(got), w, pd.DataFrame(), reviewed=pd.DataFrame())
    assert out.explanation.isna().all()                  # EUR then FJD is not a switch to Yahoo's currency: review


def test_currency_rules_explain_one_currency_and_one_clean_switch(tmp_path, monkeypatch):
    monkeypatch.setattr("pipeline.financial_checks.yahoo.YAHOO", tmp_path)
    monkeypatch.setattr("pipeline.financial_checks.statements.YAHOO", tmp_path)
    for t in ("SHIP.OL", "MOVE.L", "BLIP.CO"):
        (tmp_path / f"{t}.json").write_text(json.dumps({"info": {"financialCurrency": {"SHIP.OL": "NOK", "MOVE.L": "USD", "BLIP.CO": "DKK"}[t]},
                                                        "balance": {"2023-12-31": {"Total Assets": 100.0}}}))
    w = frame(fig("S", "2022-12-31", "total_assets", 90.0, unit="USD"), fig("S", "2023-12-31", "total_assets", 100.0, unit="USD"),
              fig("M", "2022-12-31", "total_assets", 80.0, unit="GBP"), fig("M", "2023-12-31", "total_assets", 100.0, unit="USD"),
              fig("B", "2022-12-31", "total_assets", 99.0, unit="DKK"), fig("B", "2023-12-31", "total_assets", 100.0, unit="EUR"),
              fig("B", "2024-12-31", "total_assets", 101.0, unit="DKK"))
    tickers = {"S": "SHIP.OL", "M": "MOVE.L", "B": "BLIP.CO"}
    got = pd.DataFrame(check_currency_vs_yahoo(w, tickers) + check_currency_switch(w, tickers))
    out = explain(got, w, pd.DataFrame(), reviewed=pd.DataFrame()).set_index(["check", "company_id"]).explanation
    assert "every year" in out[("currency_vs_yahoo", "S")]          # USD in every filing; Yahoo says NOK
    assert "switched" in out[("currency_switch", "M")]              # GBP then USD, Yahoo USD
    assert pd.isna(out[("currency_vs_yahoo", "B")])                 # DKK, EUR, DKK: a one-year blip, reviewed


def test_eps_broken_by_a_later_report_is_never_explained_away():
    # first report: EPS 8.13 x 163.9m shares = 1,332m net income; a 10-K/A shows 1,665m and the same EPS
    w = frame(fig("S", "2025-10-31", "eps_basic", 8.13), fig("S", "2025-10-31", "shares_weighted_basic", 163.947e6),
              fig("S", "2025-10-31", "net_income", 1665.275e6, reported=1332.22e6, latest=1665.275e6))
    issues = pd.DataFrame(check_eps_scale(w))
    assert len(issues) == 1 and "the first report fits" in issues.detail.iloc[0]
    out = explain(issues, w, pd.DataFrame(), reviewed=pd.DataFrame())
    assert out.explanation.isna().all()                  # 0.80 is inside the EPS-basis band, but not explained


def test_eps_basis_rule_still_explains_a_company_s_own_basis():
    # no later report: a 0.9 ratio is the company's own EPS basis (preference dividends), explained as before
    w = frame(fig("P", "2025-12-31", "eps_basic", 0.9), fig("P", "2025-12-31", "shares_weighted_basic", 100.0),
              fig("P", "2025-12-31", "net_income", 100.0))
    out = explain(pd.DataFrame(check_eps_scale(w)), w, pd.DataFrame(), reviewed=pd.DataFrame())
    assert out.explanation.notna().all()


def _explained(issues, w):
    return explain(pd.DataFrame(issues), w, pd.DataFrame(), reviewed=pd.DataFrame()).explanation


def test_newest_jump_scale_keeps_shape_but_a_real_change_does_not():
    # whole balance sheet x10, same shape: a scale error -> open
    scaled = frame(fig("A", "2024-12-31", "total_assets", 100.0), fig("A", "2024-12-31", "total_equity", 40.0),
                   fig("A", "2025-12-31", "total_assets", 1000.0), fig("A", "2025-12-31", "total_equity", 400.0))
    assert _explained(check_newest_year(scaled), scaled).isna().all()
    # a capital raise: assets x10, equity from 10% to 90% of assets -> explained
    raised = frame(fig("B", "2024-12-31", "total_assets", 100.0), fig("B", "2024-12-31", "total_equity", 10.0),
                   fig("B", "2025-12-31", "total_assets", 1000.0), fig("B", "2025-12-31", "total_equity", 900.0))
    got = check_newest_year(raised)
    assert len(got) == 2 and _explained(got, raised).str.contains("changed shape").all()


def test_newest_revenue_jump_is_never_explained_by_shape():
    w = frame(fig("A", "2024-12-31", "revenue", 1e6), fig("A", "2025-12-31", "revenue", 1e9),
              fig("A", "2024-12-31", "total_assets", 100.0), fig("A", "2024-12-31", "total_equity", 10.0),
              fig("A", "2025-12-31", "total_assets", 100.0), fig("A", "2025-12-31", "total_equity", 12.0))
    got = check_newest_year(w)
    assert [i["metric"] for i in got] == ["revenue"] and _explained(got, w).isna().all()


def test_restated_scale_explained_only_when_the_shown_figure_fits_the_other_years():
    years = [fig("A", f"{y}-12-31", "total_assets", 30e9) for y in (2020, 2021, 2023)]
    ok = frame(*years, fig("A", "2022-12-31", "total_assets", 31.78e9, reported=31.78e9, latest=31.0e6))
    assert _explained(check_restated_scale(ok), ok).str.contains("in line").all()
    bad = frame(*years, fig("A", "2022-12-31", "total_assets", 31.0e6, reported=31.78e9, latest=31.0e6))   # shows the slip
    assert _explained(check_restated_scale(bad), bad).isna().all()


def test_eps_small_restatement_follows_the_usual_rules():
    # net income restated by 10% with EPS as first reported: the usual EPS-basis band explains it
    w = frame(fig("R", "2020-12-31", "eps_basic", 1.0), fig("R", "2020-12-31", "shares_weighted_basic", 100.0),
              fig("R", "2020-12-31", "net_income", 110.0, reported=100.0, latest=110.0))
    issues = check_eps_scale(w)
    assert "first report fits" not in issues[0]["detail"] and _explained(issues, w).notna().all()


def test_currency_blip_in_any_year():
    from pipeline.check_financials import check_currency_blip
    w = frame(*[fig("A", f"{y}-12-31", "total_assets", 1.0, unit=u) for y, u in
                ((2015, "EUR"), (2016, "DKK"), (2017, "EUR"), (2018, "EUR"))],              # 2016: a blip, no Yahoo then
              *[fig("B", f"{y}-12-31", "total_assets", 1.0, unit=u) for y, u in
                ((2020, "NOK"), (2021, "USD"), (2022, "USD"))])                             # a switch: not a blip
    got = check_currency_blip(w)
    assert [(i["company_id"], i["fiscal_year_end"]) for i in got] == [("A", "2016-12-31")]


def test_market_value_finds_a_report_in_thousands_and_a_wrong_currency(tmp_path, monkeypatch):
    from pipeline.check_financials import check_market_value
    monkeypatch.setattr("pipeline.financial_checks.yahoo.YAHOO", tmp_path)
    caps = {"IMMO.BR": (13.5e6, "EUR"), "REITIR.IC": (556e6, "ISK"), "ABF.L": (14.36e9, "GBp"), "OK.PA": (2e9, "EUR")}
    for t, (mc, cur) in caps.items():
        (tmp_path / f"{t}.json").write_text(json.dumps({"info": {"marketCap": mc, "currency": cur}}))
    rates = {"EUR": 1.0, "ISK": 145.0, "GBP": 0.85, "GBp": 0.85}          # GBp caps are in pounds (eur_rates)
    w = frame(fig("M", "2022-03-31", "total_equity", 26186.0, unit="EUR"),          # Immo Moury: thousands as units
              fig("R", "2025-12-31", "total_equity", 75e9, unit="EUR"),             # Reitir: ISK tagged EUR
              fig("R", "2024-12-31", "total_equity", 70e9, unit="ISK"),
              fig("A", "2025-09-13", "total_equity", 11e9, unit="GBP"),             # a real company, cap in pounds
              fig("O", "2025-12-31", "total_equity", 1e9, unit="EUR"),
              fig("N", "2025-12-31", "total_equity", -5e6, unit="EUR"))             # negative equity: not compared
    tickers = {"M": "IMMO.BR", "R": "REITIR.IC", "A": "ABF.L", "O": "OK.PA", "N": "NONE"}
    got = check_market_value(w, tickers, rates)
    assert sorted(i["company_id"] for i in got) == ["M", "R"]
    assert all(i["severity"] == "warning" for i in got)


def test_cash_flow_figures_far_above_total_assets(tmp_path, monkeypatch):
    from pipeline.check_financials import check_vs_assets
    monkeypatch.setattr("pipeline.financial_checks.statements.YAHOO", tmp_path)
    (tmp_path / "SHELL.L.json").write_text(json.dumps({"balance": {"2024-12-31": {"Total Assets": 7585.0}}}))
    w = frame(fig("C", "2025-12-31", "total_assets", 200e6), fig("C", "2025-12-31", "capex", 40.7e9),        # capex x1000
              fig("O", "2025-12-31", "total_assets", 250e6), fig("O", "2025-12-31", "operating_cash_flow", 2.2e9),   # OCF x50
              fig("T", "2016-12-31", "total_assets", 74100.0), fig("T", "2016-12-31", "cash", 6.27e9),       # a shell's balance
              fig("S", "2024-12-31", "total_assets", 7585.0), fig("S", "2024-12-31", "operating_cash_flow", -161010.0),
              fig("D", "2022-12-31", "total_assets", 139e6), fig("D", "2023-12-31", "total_assets", 8.5e6),
              fig("D", "2023-12-31", "dividends_paid", 132e6),                                             # sale proceeds paid out
              fig("N", "2025-12-31", "total_assets", 100.0), fig("N", "2025-12-31", "capex", 90.0),          # normal
              fig("N", "2025-12-31", "operating_cash_flow", 400.0))                                         # 4x: within 5x
    got = pd.DataFrame(check_vs_assets(w, {"S": "SHELL.L"}))
    assert sorted(zip(got.company_id, got.metric)) == [("C", "capex"), ("D", "dividends_paid"), ("O", "operating_cash_flow"),
                                                       ("S", "operating_cash_flow"), ("T", "cash")]
    out = explain(got, w, pd.DataFrame(), reviewed=pd.DataFrame()).set_index("company_id").explanation
    assert pd.isna(out["C"]) and pd.isna(out["O"]) and pd.isna(out["T"])     # held for review
    assert "sale distributed" in out["D"] and "Yahoo shows the same total assets" in out["S"]


def test_newest_flows_flags_scale_sized_jumps_only():
    from pipeline.check_financials import check_newest_flows
    w = frame(fig("B", "2024-12-31", "capex", 347e3), fig("B", "2025-12-31", "capex", 347e6),            # x1000
              fig("K", "2024-12-31", "cash", 1.344e9), fig("K", "2025-12-31", "cash", 1.344e6),          # /1000
              fig("N", "2024-12-31", "operating_cash_flow", -1e6), fig("N", "2025-12-31", "operating_cash_flow", -40e6),  # 40x: normal swing
              fig("O", "2023-12-31", "capex", 1.0), fig("O", "2024-12-31", "capex", 1000.0),
              fig("O", "2025-12-31", "capex", 1100.0))                                                  # older jump: not the newest
    got = sorted((i["company_id"], i["metric"]) for i in check_newest_flows(w))
    assert got == [("B", "capex"), ("K", "cash")]


def test_a_sign_mirror_is_never_explained_by_a_rule():
    # battery round 4: net income +46.2m planted where the report and Yahoo say -46.2m; EPS stayed -1.03
    w = frame(fig("R", "2025-12-31", "eps_basic", -1.03), fig("R", "2025-12-31", "shares_weighted_basic", 45.017e6),
              fig("R", "2025-12-31", "net_income", 46.236851e6, reported=46.236851e6, latest=-46.236851e6))
    eps = pd.DataFrame(check_eps_scale(w))
    assert "opposite signs" in eps.detail.iloc[0]
    yv = pd.DataFrame([{"check": "vs_yahoo", "severity": "warning", "company_id": "R", "fiscal_year_end": "2025-12-31",
                        "metric": "net_income", "detail": "ours 46,236,851 vs Yahoo -46,236,851 (-200.0%) "
                                                           "(opposite signs: a sign slip, never explained by a rule)"}])
    y = pd.DataFrame([{"company_id": "R", "fiscal_year_end": "2025-12-31", "metric": "net_income", "ours": 46.236851e6,
                       "yahoo": -46.236851e6, "unit": "EUR", "diff": -2.0}])
    out = explain(pd.concat([eps, yv], ignore_index=True), w, y, reviewed=pd.DataFrame())
    assert out.explanation.isna().all()          # before: "Yahoo shows the same EPS" and "Yahoo uses the other report's figure"
