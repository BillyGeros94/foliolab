"""D95's remaining measures (2026-11-29): a note when compared companies' fiscal years end in different months (and its
Greek), the currency effect beside growth in the reporting currency, and the market-cap rank in the region."""
from datetime import date

import duckdb

from agent import i18n
from agent.insights import _currency_effect, _mcap_rank
from agent.templates import Answer, fiscal_year_note
from tests.test_templates import db  # noqa: F401 - the small serving database, as a fixture


def _db():
    con = duckdb.connect()
    con.execute("""CREATE TABLE companies AS SELECT * FROM (VALUES
        ('T', 'Toyota', 'JP', 'T', 300.0), ('B', 'BMW', 'DE', 'B', 50.0), ('M', 'Mercedes', 'DE', 'M', 60.0),
        ('V', 'Volkswagen', 'DE', 'V', 40.0)) t(company_id, name, country, canonical_id, market_value)""")
    con.execute("CREATE TABLE countries AS SELECT * FROM (VALUES ('JP', 'Asia'), ('DE', 'Europe')) t(country, region)")
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, value_eur DOUBLE, currency VARCHAR)""")
    con.executemany("INSERT INTO figures VALUES (?, ?, ?, 'revenue', ?, ?, ?)", [
        ("T", 2020, date(2021, 3, 31), 100.0, 0.80, "JPY"), ("T", 2024, date(2025, 3, 31), 146.4, 0.90, "JPY"),
        ("B", 2020, date(2020, 12, 31), 100.0, 100.0, "EUR"), ("B", 2024, date(2024, 12, 31), 120.0, 120.0, "EUR")])
    return con


def test_fiscal_year_ends_in_different_months_are_said():
    con = _db()
    note = fiscal_year_note(con, ["T", "B"])
    assert note == ("Fiscal years end in different months: Toyota (March), BMW (December); each company's own fiscal "
                    "years are compared.")
    assert i18n.note(note, "el").startswith("Οι οικονομικές χρήσεις λήγουν σε διαφορετικούς μήνες: Toyota (Μάρτιος)")
    con.execute("DELETE FROM figures WHERE company_id = 'T'")
    assert fiscal_year_note(con, ["T", "B"]) == ""                     # one month left: nothing to say


def test_the_currency_effect_is_named_beside_growth_in_the_reporting_currency():
    con = _db()
    a = Answer("growth_compare", {"metric": "revenue"}, "Revenue: average annual growth, 2020-2024")
    g = (146.4 / 100.0) ** 0.25 - 1                                   # about 10% a year in yen
    out = _currency_effect(a, [("T", g), ("B", 0.0466)], {"T": "Toyota", "B": "BMW"}, con)
    assert len(out) == 1 and out[0].startswith("In euros, Toyota's growth is +3.0% against +10.0% in JPY")
    assert "took away 7.0 percentage points" in out[0]                # BMW reports in euros: nothing to say


def test_slope_for_two_years_bump_for_many_companies_over_years(db):    # noqa: F811
    from tests.test_templates import go
    a = go(db, "compare_companies", companies=["A", "B"], metric="revenue", from_year=2022, to_year=2023)
    assert all("text" in tr.mode for tr in a.chart.data) and len(a.chart.data) == 2           # slope: values at both ends
    a = go(db, "compare_companies", companies=["A", "B", "D", "E"], metric="revenue", from_year=2021, to_year=2023)
    assert a.chart.layout.yaxis.autorange == "reversed" and "rank" in a.chart.layout.title.text   # bump: rank 1 on top
    a = go(db, "compare_companies", companies=["A", "B"], metric="revenue", from_year=2020, to_year=2023)
    assert all("text" not in tr.mode for tr in a.chart.data)                                  # otherwise lines, as before


def test_sparklines_in_a_ranking_and_never_in_the_writers_table(db):    # noqa: F811
    from agent.agent import _table_text
    from agent.templates import TREND
    from tests.test_templates import go
    a = go(db, "ranking", metric="revenue", year=2023)
    assert TREND in a.table and a.table[TREND].iloc[0] == sorted(a.table[TREND].iloc[0]) and len(a.table[TREND].iloc[0]) >= 2
    assert TREND not in _table_text(a.table)


def test_common_size_is_a_share_of_revenue():
    from agent import charts
    fig = charts.common_size([("Revenue", 1.0), ("Operating income", 0.25), ("Net income", 0.18)], "X as % of revenue")
    assert list(fig.data[0].x) == [1.0, 0.25, 0.18] and fig.layout.xaxis.tickformat.endswith("%")


def test_the_market_value_rank_in_the_region():
    con = _db()
    assert _mcap_rank(con, "M", {"M": "Mercedes"}) == "Mercedes's market value today ranks 1 of 3 companies in Europe."
    assert _mcap_rank(con, "V", {}) == "V's market value today ranks 3 of 3 companies in Europe."
