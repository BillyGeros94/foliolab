"""The serving database: EUR at the right rate (D60, D65), usable monthly prices, descriptions inside."""
from datetime import date, timedelta

import duckdb
import pandas as pd
import pytest

from pipeline import build_serving as bs


def _days(start, end):
    d, out = start, []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


@pytest.fixture
def serving(tmp_path):
    src = tmp_path / "full.duckdb"
    con = duckdb.connect(str(src))
    rates = [(d, "USD", 1.0 if d.month <= 6 else 1.2) for d in _days(date(2024, 1, 1), date(2024, 12, 31))]
    rates += [(d, "RUB", 90.0) for d in _days(date(2022, 1, 1), date(2022, 3, 1))]        # stops in March 2022
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    con.executemany("INSERT INTO fx_rates VALUES (?, ?, ?)", rates)

    def fig(cid, end, metric, value, unit):
        return (cid, "sec", False, end, int(end[:4]), metric, value, False, False, "F1", "2025-02-01", unit)
    fin = [fig("A", "2024-12-31", "revenue", 110.0, "USD"), fig("A", "2024-12-31", "total_assets", 120.0, "USD"),
           fig("A", "2024-12-31", "eps_basic", 2.2, "USD/shares"), fig("A", "2024-12-31", "shares_weighted_basic", 10.0, "shares"),
           fig("B", "2024-12-31", "revenue", 50.0, "EUR"),
           fig("C", "2022-12-31", "revenue", 900.0, "RUB"),
           fig("D", "2024-12-31", "total_assets", 7.0, "GEL")]
    con.execute("""CREATE TABLE financials (company_id VARCHAR, source VARCHAR, is_bank BOOLEAN, fiscal_year_end DATE,
                   fiscal_year INTEGER, metric VARCHAR, value DOUBLE, restated BOOLEAN, derived BOOLEAN, filing_id VARCHAR,
                   filed DATE, unit VARCHAR)""")
    con.executemany("INSERT INTO financials VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", fin)
    con.execute("""CREATE TABLE companies (company_id VARCHAR, name VARCHAR, country VARCHAR, sector VARCHAR, industry VARCHAR,
                   yf_ticker VARCHAR, financials_source VARCHAR, trading_currency VARCHAR, link_basis VARCHAR)""")
    con.executemany("INSERT INTO companies VALUES (?,?,?,?,?,?,?,?,?)",
                    [("A", "Alpha", "US", "Tech", "Software", "ALP", "sec", "USD", "figures"),
                     ("E", "Echo", "US", "Tech", "Software", "ECH", "sec", "USD", "unconfirmed")])
    con.execute("""CREATE TABLE prices_daily (company_id VARCHAR, yf_ticker VARCHAR, date DATE, close DOUBLE,
                   currency VARCHAR, quality_flag VARCHAR)""")
    con.executemany("INSERT INTO prices_daily VALUES (?,?,?,?,?,?)",
                    [("A", "ALP", date(2024, 7, 30), 120.0, "USD", ""), ("A", "ALP", date(2024, 7, 31), 132.0, "USD", ""),
                     ("A", "ALP", date(2024, 8, 30), 999.0, "USD", "glitch"),          # flagged: never used
                     ("A", "ALP", date(2024, 8, 29), 144.0, "USD", ""),
                     ("E", "ECH", date(2024, 7, 31), 50.0, "USD", "")])                 # unconfirmed link: never used
    con.execute("""CREATE TABLE filings (company_id VARCHAR, source VARCHAR, filing_id VARCHAR, form VARCHAR,
                   period_end DATE, filed DATE, url VARCHAR)""")
    con.execute("INSERT INTO filings VALUES ('A', 'sec', 'F1', '10-K', '2024-12-31', '2025-02-01', 'https://x')")
    con.close()
    metrics = tmp_path / "metrics.csv"
    pd.DataFrame([("revenue", "Revenue", "flow", "currency", "non-banks", "Top line"),
                  ("total_assets", "Total assets", "stock", "currency", "all", "Assets"),
                  ("eps_basic", "Basic EPS", "flow", "currency_per_share", "all", "EPS"),
                  ("shares_weighted_basic", "Shares", "flow", "shares", "all", "Shares")],
                 columns=["metric", "label", "kind", "unit_kind", "applies_to", "definition"]).to_csv(metrics, index=False)
    out = tmp_path / "serving.duckdb"
    counts = bs.build(src, out, metrics)
    db = duckdb.connect(str(out), read_only=True)
    yield db, counts
    db.close()


def _fig(db, cid, metric):
    return db.execute("SELECT value_eur, eur_rate, eur_rate_basis FROM figures WHERE company_id = ? AND metric = ?",
                      [cid, metric]).fetchone()


def test_flows_at_the_fiscal_year_average_and_stocks_at_the_year_end(serving):
    db, _ = serving
    avg = sum(1.0 if d.month <= 6 else 1.2 for d in _days(date(2024, 1, 1), date(2024, 12, 31))) / len(_days(date(2024, 1, 1), date(2024, 12, 31)))
    v, rate, basis = _fig(db, "A", "revenue")
    assert basis == "fy_average" and abs(rate - avg) < 1e-12 and abs(v - 110.0 / avg) < 1e-9
    assert _fig(db, "A", "total_assets") == (100.0, 1.2, "year_end")         # 120 USD at 1.2 on 31 Dec
    v, _, basis = _fig(db, "A", "eps_basic")
    assert basis == "fy_average" and abs(v - 2.2 / avg) < 1e-12                # per share: the average, like a flow


def test_shares_eur_and_missing_rates(serving):
    db, _ = serving
    assert _fig(db, "A", "shares_weighted_basic") == (None, None, "not_converted")
    assert _fig(db, "B", "revenue") == (50.0, 1.0, "eur")
    assert _fig(db, "C", "revenue") == (None, None, "no_rate")      # rouble rates stop in March: no average for the year
    assert _fig(db, "D", "total_assets") == (None, None, "no_rate")  # no ECB rate for the lari


def test_every_figure_kept_with_its_reported_value(serving):
    db, counts = serving
    assert counts["figures"] == 7
    assert db.execute("SELECT value, currency FROM figures WHERE company_id = 'A' AND metric = 'eps_basic'").fetchone() == (2.2, "USD")
    assert db.execute("SELECT currency FROM figures WHERE metric = 'shares_weighted_basic'").fetchone() == (None,)


def test_monthly_prices_last_usable_day_only(serving):
    db, _ = serving
    rows = db.execute("SELECT company_id, month, price_date, close, close_eur FROM prices_monthly ORDER BY month").fetchall()
    assert rows == [("A", date(2024, 7, 1), date(2024, 7, 31), 132.0, 110.0),     # 132 USD at 1.2
                    ("A", date(2024, 8, 1), date(2024, 8, 29), 144.0, 120.0)]     # the flagged 30 Aug is skipped


def test_companies_and_descriptions(serving):
    db, _ = serving
    a = db.execute("SELECT name, reporting_currency, first_year, last_year, is_bank FROM companies WHERE company_id = 'A'").fetchone()
    assert a == ("Alpha", "USD", 2024, 2024, False)
    assert db.execute("SELECT iso3, region FROM countries WHERE country = 'JP'").fetchone() == ("JPN", "Asia")
    comment = db.execute("SELECT comment FROM duckdb_columns() WHERE table_name = 'figures' AND column_name = 'value_eur'").fetchone()[0]
    assert comment.startswith("The figure in EUR")
    assert all(db.execute(f"SELECT comment FROM duckdb_tables() WHERE table_name = '{t}'").fetchone()[0] for t in bs.DOCS)


def test_a_failed_build_keeps_the_previous_database(tmp_path):
    out = tmp_path / "serving.duckdb"
    out.write_bytes(b"previous")
    with pytest.raises(Exception):
        bs.build(tmp_path / "missing.duckdb", out, tmp_path / "missing.csv")
    assert out.read_bytes() == b"previous" and not out.with_suffix(".building.duckdb").exists()


def test_one_sector_scheme_for_all_companies(tmp_path):
    src = tmp_path / "full.duckdb"
    con = duckdb.connect(str(src))
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    con.execute("""CREATE TABLE financials (company_id VARCHAR, source VARCHAR, is_bank BOOLEAN, fiscal_year_end DATE,
                   fiscal_year INTEGER, metric VARCHAR, value DOUBLE, restated BOOLEAN, derived BOOLEAN, filing_id VARCHAR,
                   filed DATE, unit VARCHAR)""")
    con.execute("""CREATE TABLE companies (company_id VARCHAR, name VARCHAR, country VARCHAR, sector VARCHAR, industry VARCHAR,
                   yf_ticker VARCHAR, financials_source VARCHAR, trading_currency VARCHAR, link_basis VARCHAR)""")
    con.executemany("INSERT INTO companies VALUES (?,?,?,?,?,?,?,?,?)",
                    [("A", "Apple", "US", "Information Technology", "x", "AAPL", "sec", "USD", "figures"),
                     ("S", "SAP", "DE", "Technology", "x", "SAP", "sec", "EUR", "figures"),
                     ("J", "JPM", "US", "Financials", "x", "JPM", "sec", "USD", "figures"),
                     ("N", "Nameless", "GB", "", "x", "N.L", "esef", "GBP", "figures")])
    con.execute("CREATE TABLE prices_daily (company_id VARCHAR, yf_ticker VARCHAR, date DATE, close DOUBLE, currency VARCHAR, quality_flag VARCHAR)")
    con.execute("CREATE TABLE filings (company_id VARCHAR, source VARCHAR, filing_id VARCHAR, form VARCHAR, period_end DATE, filed DATE, url VARCHAR)")
    con.close()
    metrics = tmp_path / "m.csv"
    metrics.write_text("metric,label,kind,unit_kind,applies_to,definition\nrevenue,Revenue,flow,currency,all,x\n")
    out = tmp_path / "s.duckdb"
    bs.build(src, out, metrics)
    db = duckdb.connect(str(out), read_only=True)
    got = dict(db.execute("SELECT company_id, sector FROM companies").fetchall())
    assert got == {"A": "Technology", "S": "Technology", "J": "Financial Services", "N": None}
    assert db.execute("SELECT sector_as_classified FROM companies WHERE company_id = 'A'").fetchone() == ("Information Technology",)
    db.close()
