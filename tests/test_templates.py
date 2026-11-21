"""The templates (agent step 5) on a small serving database: the rules, not the real numbers (those are the
evaluation set's: python -m evaluation.score --agent templates)."""
from datetime import date, timedelta

import duckdb
import pytest

from agent import charts
from agent.catalog import TEMPLATES, ParamError, Values, candidates, validate
from agent.templates import run
from pipeline.build_serving import build_company_years


def _fig(cid, fy, metric, value, cur="USD", rate=1.25, basis="fy_average", split=1.0, filing="F"):
    end = date(fy, 12, 31)
    eur = None if metric == "shares_weighted_basic" else (value if cur == "EUR" else value / rate)
    return (cid, "sec", fy, date(fy, 1, 1), end, metric, value, None if metric == "shares_weighted_basic" else cur, eur,
            None if eur is None else (1.0 if cur == "EUR" else rate),
            "not_converted" if eur is None else ("eur" if cur == "EUR" else basis), False, False, f"{filing}{fy}",
            end + timedelta(days=60), "us-gaap:X", "", split)


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute("""CREATE TABLE countries AS SELECT * FROM (VALUES ('US', 'USA', 'United States', 'North America'),
                   ('GR', 'GRC', 'Greece', 'Europe')) t(country, iso3, name, region)""")
    con.execute("""CREATE TABLE companies (company_id VARCHAR, name VARCHAR, country VARCHAR, sector VARCHAR, ticker VARCHAR,
                   is_bank BOOLEAN, reporting_currency VARCHAR, trading_currency VARCHAR, canonical_id VARCHAR, listed_shares DOUBLE,
                   source VARCHAR, first_year BIGINT, last_year BIGINT)""")
    con.executemany("INSERT INTO companies VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("A", "Alpha", "US", "Technology", "ALP", False, "USD", "USD", "A", 100.0, "sec", 2020, 2023),
        ("A2", "Alpha (second ID)", "GR", "Technology", None, False, "USD", None, "A", None, "esef", 2023, 2023),
        ("B", "Beta", "GR", "Technology", "BET.AT", False, "EUR", "EUR", "B", 50.0, "esef", 2021, 2023),
        ("C", "Gamma ADR", "GR", "Energy", "GAM", False, "EUR", "USD", "C", 10.0, "sec", 2023, 2023),
        ("D", "Delta", "US", "Energy", "DEL", False, "USD", "USD", "D", 20.0, "sec", 2022, 2023),
        ("E", "Epsilon", "GR", "Energy", "EPS.AT", False, "EUR", "EUR", "E", None, "esef", 2022, 2023)])
    con.execute("""CREATE TABLE metrics AS SELECT * FROM (VALUES
        ('revenue', 'Revenue', 'flow', 'currency', 'non-banks'), ('net_income', 'Net income', 'flow', 'currency', 'all'),
        ('total_assets', 'Total assets', 'stock', 'currency', 'all'), ('total_equity', 'Total equity', 'stock', 'currency', 'all'),
        ('operating_income', 'Operating income', 'flow', 'currency', 'non-banks'),
        ('eps_basic', 'Basic EPS', 'flow', 'currency_per_share', 'all'),
        ('shares_weighted_basic', 'Weighted shares', 'flow', 'shares', 'all')) t(metric, label, kind, unit_kind, applies_to)""")
    figs = [_fig("A", y, "revenue", 100.0 * (y - 2019)) for y in (2020, 2021, 2022, 2023)]           # 100..400
    figs += [_fig("A", y, "net_income", 10.0 * (y - 2019)) for y in (2020, 2021, 2022, 2023)]
    figs += [_fig("A", 2023, "total_assets", 1000.0, basis="year_end", rate=1.10),
             _fig("A", 2023, "total_equity", 400.0, basis="year_end", rate=1.10),
             _fig("A", 2022, "eps_basic", 8.0, split=4.0), _fig("A", 2023, "eps_basic", 2.5),       # a 4:1 split in 2023
             _fig("A", 2022, "shares_weighted_basic", 25.0, split=4.0), _fig("A", 2023, "shares_weighted_basic", 100.0)]
    figs += [_fig("A2", 2023, "revenue", 400.0)]                                                      # the same company again
    figs += [_fig("B", y, "revenue", v, cur="EUR") for y, v in ((2021, 50.0), (2022, 60.0), (2023, 72.0))]
    figs += [_fig("B", 2023, "net_income", -5.0, cur="EUR"), _fig("B", 2022, "net_income", 4.0, cur="EUR"),
             _fig("B", 2023, "total_equity", 100.0, cur="EUR"), _fig("B", 2023, "shares_weighted_basic", 50.0)]
    figs += [_fig("C", 2023, "revenue", 30.0, cur="EUR"), _fig("C", 2023, "net_income", 3.0, cur="EUR"),
             _fig("C", 2023, "total_equity", 20.0, cur="EUR"), _fig("C", 2023, "shares_weighted_basic", 40.0)]  # 4 per ADR
    figs += [_fig("D", 2022, "revenue", 10.0), _fig("D", 2023, "revenue", 20.0)]
    figs += [_fig("E", 2022, "revenue", 8.0, cur="EUR"), _fig("E", 2023, "revenue", 10.0, cur="EUR")]
    con.execute("""CREATE TABLE figures (company_id VARCHAR, source VARCHAR, fiscal_year BIGINT, fiscal_year_start DATE,
                   fiscal_year_end DATE, metric VARCHAR, value DOUBLE, currency VARCHAR, value_eur DOUBLE, eur_rate DOUBLE,
                   eur_rate_basis VARCHAR, restated BOOLEAN, derived BOOLEAN, filing_id VARCHAR, filed DATE, concept VARCHAR,
                   correction VARCHAR, split_factor DOUBLE)""")
    con.executemany("INSERT INTO figures VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", figs)
    con.execute("""CREATE TABLE filings AS SELECT DISTINCT company_id, source, filing_id, '10-K' AS form, fiscal_year_end AS period_end,
                   filed, 'https://example.org/' || filing_id AS url FROM figures""")
    # USD 1.25 per EUR all year; GBP 0.8; on 31 Dec 2023 USD 1.10
    days = [date(2020, 1, 1) + timedelta(days=i) for i in range(4 * 366)]
    rates = [(d, "USD", 1.10 if d == date(2023, 12, 31) else 1.25) for d in days] + [(d, "GBP", 0.8) for d in days]
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    con.executemany("INSERT INTO fx_rates VALUES (?, ?, ?)", rates)
    con.execute("""CREATE TABLE prices_monthly (company_id VARCHAR, ticker VARCHAR, month DATE, price_date DATE, close DOUBLE,
                   currency VARCHAR, close_eur DOUBLE, split_factor DOUBLE, share_basis_factor DOUBLE)""")
    con.executemany("INSERT INTO prices_monthly VALUES (?,?,?,?,?,?,?,?,?)", [
        ("A", "ALP", date(2022, 12, 1), date(2022, 12, 30), 50.0, "USD", 40.0, 4.0, 1.0),   # split-adjusted close (a real split)
        ("A", "ALP", date(2023, 12, 1), date(2023, 12, 29), 60.0, "USD", 48.0, 1.0, 1.0),
        ("B", "BET.AT", date(2023, 12, 1), date(2023, 12, 29), 3.0, "EUR", 3.0, 1.0, 1.0),
        ("C", "GAM", date(2023, 12, 1), date(2023, 12, 29), 2.0, "USD", 1.6, 1.0, 1.0)])
    build_company_years(con)
    return con, Values.load(con)


def go(db, template, **params):
    con, vals = db
    return run(con, vals, template, params)


def test_eur_by_default_other_currencies_through_eur_at_the_figures_basis(db):
    a = go(db, "metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023)
    assert a.rows == [("2023", 400.0 / 1.25)]                                   # EUR at the fiscal-year average
    a = go(db, "metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023, currency="USD")
    assert a.rows == [("2023", 400.0)]                                          # its own currency: as reported
    a = go(db, "metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023, currency="GBP")
    assert a.rows[0][1] == pytest.approx(400.0 / 1.25 * 0.8)                    # through EUR, the year's average
    a = go(db, "metric_trend", company="A", metric="total_assets", currency="GBP")
    assert a.rows[0][1] == pytest.approx(1000.0 / 1.10 * 0.8)                   # a balance: the year-end rate


def test_per_share_figures_on_todays_share_basis(db):
    a = go(db, "metric_trend", company="A", metric="eps_basic", from_year=2022, to_year=2023, currency="USD")
    assert a.rows == [("2022", 2.0), ("2023", 2.5)]                             # 8.0 before a 4:1 split = 2.0 today
    assert "on today's share basis" in a.table.Notes.iloc[0]
    a = go(db, "metric_trend", company="A", metric="shares_weighted_basic", from_year=2022, to_year=2023)
    assert a.rows == [("2022", 100.0), ("2023", 100.0)]                         # share counts never converted, split-adjusted


def test_missing_figures_are_said_never_filled(db):
    a = go(db, "metric_trend", company="D", metric="net_income")
    assert a.kind == "no_data" and "reports no net income" in a.text
    a = go(db, "ratio_trend", companies=["D"], ratio="operating_margin")
    assert a.kind == "no_data" and "no operating income" in a.text
    a = go(db, "compare_companies", companies=["A", "D"], metric="net_income", from_year=2023, to_year=2023)
    assert [k for k, _ in a.rows] == ["A|2023"] and any("Delta reports no net income" in n for n in a.notes)


def test_ranking_canonical_companies_in_eur(db):
    a = go(db, "ranking", metric="revenue", year=2023)
    assert [k for k, _ in a.rows] == ["A", "B", "C", "D", "E"]                  # A2 (Alpha's second ID) is not ranked twice
    assert a.rows[0][1] == pytest.approx(320.0)
    a = go(db, "ranking", metric="revenue", year=2023, region="Europe", n=1, order="asc")
    assert [k for k, _ in a.rows] == ["E"]
    a = go(db, "ranking", metric="net_margin", year=2023)                        # a ratio, from company_years
    assert [k for k, _ in a.rows] == ["A", "C", "B"] and a.rows[0][1] == pytest.approx(0.1)


def test_ratios_from_the_same_years_reported_figures(db):
    a = go(db, "ratio_trend", companies=["A", "B"], ratio="net_margin", from_year=2023, to_year=2023)
    assert dict(a.rows) == {"A|2023": pytest.approx(0.1), "B|2023": pytest.approx(-5.0 / 72.0)}


def test_growth_one_year_and_average_annual(db):
    a = go(db, "growth_compare", companies=["A", "B"], metric="revenue", from_year=2021, to_year=2023)
    assert dict(a.rows) == {"A": pytest.approx(2 ** 0.5 - 1), "B": pytest.approx(1.2 - 1)}   # 200->400, 50->72 over 2 years
    a = go(db, "growth_compare", country="US", metric="revenue", from_year=2022, to_year=2023, n=5)
    assert [k for k, _ in a.rows] == ["D", "A"]                                 # 100% and 33%: ranked
    a = go(db, "growth_compare", companies=["B"], metric="net_income", from_year=2022, to_year=2023)
    assert a.rows == [("B", pytest.approx(-2.25))]                              # one year: from a positive base
    a = go(db, "growth_compare", companies=["A", "B"], metric="net_income", from_year=2021, to_year=2023)
    assert [k for k, _ in a.rows] == ["A"] and any("Beta: no growth" in n for n in a.notes)   # no 2021 base: said, not guessed


def test_valuation_split_basis_and_the_adr_guard(db):
    a = go(db, "valuation", companies=["A", "C"], from_year=2022, to_year=2023)
    got = dict(a.rows)
    # 2022: adjusted price 40 EUR x 100 shares today's basis = 4000 EUR = 5000 USD; net income 30 USD -> P/E 166.7
    assert got["A|2022"] == pytest.approx(40.0 * 100 * 1.25 / 30.0)
    assert got["A|2023"] == pytest.approx(48.0 * 100 * 1.25 / 40.0)             # at the price day's rate (29 Dec), not 31 Dec's
    assert "C|2023" not in got and any("Gamma ADR: no valuation" in n for n in a.notes)    # 40 shares vs 10 listed


def test_snapshot_rows_and_the_latest_year(db):
    a = go(db, "company_snapshot", company="B")
    assert a.params["year"] == 2023 and dict(a.rows)["revenue"] == 72.0 and dict(a.rows)["shares_weighted_basic"] == 50.0


def test_price_history_currencies(db):
    a = go(db, "price_history", companies=["A"], from_date="2023-01-01", to_date="2023-12-31")
    assert a.rows == [("2023-12", 48.0)] and a.params["frequency"] == "monthly"
    a = go(db, "price_history", companies=["A"], from_date="2023-01-01", to_date="2023-12-31", currency="USD")
    assert a.rows == [("2023-12", 60.0)]
    a = go(db, "price_history", companies=["A"], from_date="2023-12-01", to_date="2023-12-31", frequency="daily")
    assert a.params["frequency"] == "monthly" and any("Daily prices are not available" in n for n in a.notes)


def test_validation_asks_back_instead_of_guessing(db):
    _, vals = db
    with pytest.raises(ParamError) as e:
        validate("metric_trend", {"company": "A", "metric": "ebitda", "from_year": 1990}, vals)
    assert {p.split(":")[0] for p in e.value.problems} == {"metric", "from_year"}
    with pytest.raises(ParamError, match="two or more"):
        validate("compare_companies", {"companies": ["A"], "metric": "revenue"}, vals)
    with pytest.raises(ParamError, match="not a parameter"):
        validate("ranking", {"metric": "revenue", "sql": "DROP TABLE figures"}, vals)
    with pytest.raises(ParamError, match="unknown company"):
        validate("company_snapshot", {"company": "A2"}, vals)       # only canonical IDs reach a template


def test_charts_one_axis_per_panel_and_fixed_colours():
    fig = charts.bars_and_line(["2023", "2024"], [1e9, 2e9], "Revenue", [0.1, 0.2], "Net margin", "t")
    assert {tr.yaxis for tr in fig.data} == {"y", "y2"} and fig.layout.yaxis2.domain[1] < fig.layout.yaxis.domain[0]
    assert all(getattr(fig.layout.yaxis, "overlaying", None) is None for _ in [0])   # two panels, never two scales on one
    fig = charts.line({"A": [("1", 1.0)], "B": [("1", 2.0)]}, "t", "y")
    assert [tr.line.color for tr in fig.data] == charts.THEMES["light"]["series"][:2]
    with pytest.raises(ValueError):
        charts.line({str(i): [("1", 1.0)] for i in range(9)}, "t", "y")
    assert charts.scale([3.2e9]) == (1e9, "bn") and charts.scale([12.0]) == (1.0, "")


def test_several_share_prices_from_a_common_start(db):
    a = go(db, "price_history", companies=["A", "B"], from_date="2022-01-01", to_date="2023-12-31")
    assert dict(a.rows) == {"A|2023-12": 100.0, "B|2023-12": 100.0}         # B's prices start in Dec 2023: so does the index


def test_shares_of_a_total_and_market_value_today(db):
    a = go(db, "ranking", metric="revenue", year=2023, n=2, show_share=True)
    total = 320 + 72 + 30 + 16 + 10
    assert list(a.table["Share of the total"]) == [f"{320 / total:.1%}", f"{72 / total:.1%}"]
    assert a.chart is not None and a.chart.data[0].type == "bar" and a.chart.layout.barmode == "stack"   # one segmented bar
    a = go(db, "ranking", metric="market_value")                                # today: price x the listing's shares
    assert dict(a.rows) == {"A": 4800.0, "B": 150.0, "C": 16.0}                 # the ADR is ranked today (1.6 x 10)


def test_screen_meets_every_condition(db):
    a = go(db, "screen", year=2023, conditions=[{"measure": "revenue", "op": ">", "value": 25, "unit": ""},
                                                 {"measure": "net_margin", "op": ">=", "value": 5, "unit": "%"}])
    assert [k for k, _ in a.rows] == ["A", "C"]                                 # B: a loss; D, E: below 25
    with pytest.raises(ParamError, match="percentage"):
        go(db, "screen", conditions=[{"measure": "net_margin", "op": ">", "value": 0.05, "unit": ""}])


def test_group_total_over_the_same_companies(db):
    a = go(db, "group_trend", metric="revenue", from_year=2022, to_year=2023)
    assert dict(a.rows) == {"2022": pytest.approx(240 + 60 + 8 + 8), "2023": pytest.approx(320 + 72 + 16 + 10)}
    assert list(a.table.Companies) == [4, 4]                                    # C (2023 only) never counted
    a = go(db, "group_trend", metric="net_margin", stat="median", from_year=2022, to_year=2023)
    assert a.kind == "no_data"                                                  # 2 companies with both years: fewer than 3


def test_benchmark_against_peers(db):
    a = go(db, "peer_benchmark", company="A", metric="revenue", year=2023, region="Europe")
    assert dict(a.rows) == {"A": 320.0, "median": 30.0, "rank": 1}              # peers B 72, C 30, E 10
    a = go(db, "peer_benchmark", company="A", metric="revenue", year=2023)       # own sector/region: too few peers
    assert a.kind == "no_data" and "Fewer than 3" in a.text


def test_coverage_counts_and_lists(db):
    a = go(db, "coverage", by="country")
    assert dict(a.rows) == {"Greece": 3, "United States": 2}                    # canonical companies only
    a = go(db, "coverage", country="GR")
    assert a.rows == [("count", 3)] and set(a.table.Company) == {"Beta", "Gamma ADR", "Epsilon"}


def test_statements_several_years(db):
    a = go(db, "company_snapshot", company="A", from_year=2022, to_year=2023)
    rows = dict(a.rows)
    assert rows["revenue|2022"] == pytest.approx(240.0) and rows["eps_basic|2022"] == pytest.approx(8.0 / 1.25 / 4)
    assert list(a.table.columns) == ["Metric", "2022", "2023"]


def test_routing_by_the_companies_named():
    assert set(candidates(0)) == {"ranking", "screen", "group_trend", "growth_compare", "peer_scatter", "coverage"}
    assert "ranking" not in candidates(2) and "company_snapshot" not in candidates(0)
    assert set(candidates(2)) == {"compare_companies", "ratio_trend", "growth_compare", "price_history", "valuation"}
    assert set().union(*(candidates(n) for n in range(7))) == set(TEMPLATES)   # every template reachable
    for name, spec in TEMPLATES.items():                                         # the catalog is complete for the router
        assert spec["answers"] and len(spec["use_when"]) >= 2 and spec["not_when"] and spec["params"], name


def test_coverage_top_n_by_country(db):
    a = go(db, "coverage", by="country", n=1)
    assert a.rows == [("Greece", 3)] and len(a.table) == 1 and "most from Greece (3)." in a.text


def test_growth_of_one_company_shows_every_year(db):
    a = go(db, "growth_compare", companies=["A"], metric="revenue", from_year=2021, to_year=2023)
    assert a.rows == [("A", pytest.approx(2 ** 0.5 - 1))]                      # the headline: average annual growth
    assert list(a.table.columns) == ["Fiscal year", "Reported", "Growth"]
    assert list(a.table["Fiscal year"]) == ["2021", "2022", "2023"] and a.table["Growth"][0] == "-"   # no base for 2021
    assert all(g.endswith("%") for g in a.table["Growth"][1:])
