"""The serving database: EUR at the right rate (D60, D65), usable monthly prices, descriptions inside."""
from datetime import date, timedelta

import duckdb
import pandas as pd
import pytest

from pipeline import build_serving as bs


def _no_reference(tmp_path):
    """Never the real reference files or Yahoo data in a test."""
    return {"cross_listings": tmp_path / "none.csv", "aliases": tmp_path / "none.csv", "links": tmp_path / "none.csv",
            "yahoo": tmp_path}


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
        return (cid, "sec", False, end, int(end[:4]), metric, value, False, False, "F1", "2025-02-01", unit,
                f"us-gaap:{metric}", "eps_in_pence_div100" if metric == "eps_basic" else "", value, value, "F1")
    fin = [fig("A", "2024-12-31", "revenue", 110.0, "USD"), fig("A", "2024-12-31", "total_assets", 120.0, "USD"),
           fig("A", "2024-12-31", "eps_basic", 2.2, "USD/shares"), fig("A", "2024-12-31", "shares_weighted_basic", 10.0, "shares"),
           fig("B", "2024-12-31", "revenue", 50.0, "EUR"),
           fig("C", "2022-12-31", "revenue", 900.0, "RUB"),
           fig("D", "2024-12-31", "total_assets", 7.0, "GEL"),
           # a 52/53-week year ending on 1 January is the year before; a year-end move keeps one period a year
           fig("M", "2010-01-01", "revenue", 1.0, "USD"), fig("M", "2010-12-31", "revenue", 2.0, "USD"),
           fig("T", "2018-09-30", "revenue", 3.0, "USD"), fig("T", "2018-09-30", "total_assets", 4.0, "USD"),
           fig("T", "2018-12-31", "total_assets", 5.0, "USD"),       # a 3-month transition period: balance sheet only
           # filed before both splits (4:1 on 15 Aug 2024, 2:1 on 2 Sep 2024): EPS on the old basis
           ("A", "sec", False, "2023-12-31", 2023, "eps_basic", 8.0, False, False, "F0", "2024-02-01", "USD/shares",
            "us-gaap:EarningsPerShareBasic", "", 8.0, 8.0, "F0"),
           # restated by the later report F1 (filed after the splits): the later report's figure and basis
           ("A", "sec", False, "2023-12-31", 2023, "shares_weighted_basic", 80.0, True, False, "F0", "2024-02-01", "shares",
            "us-gaap:WeightedAverageNumberOfSharesOutstandingBasic", "", 10.0, 80.0, "F1")]
    con.execute("""CREATE TABLE financials (company_id VARCHAR, source VARCHAR, is_bank BOOLEAN, fiscal_year_end DATE,
                   fiscal_year INTEGER, metric VARCHAR, value DOUBLE, restated BOOLEAN, derived BOOLEAN, filing_id VARCHAR,
                   filed DATE, unit VARCHAR, concept VARCHAR, correction VARCHAR, value_reported DOUBLE, value_latest DOUBLE,
                   filing_id_latest VARCHAR)""")
    con.executemany("INSERT INTO financials VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", fin)
    con.execute("""CREATE TABLE companies (company_id VARCHAR, name VARCHAR, country VARCHAR, sector VARCHAR, industry VARCHAR,
                   yf_ticker VARCHAR, financials_source VARCHAR, trading_currency VARCHAR, link_basis VARCHAR)""")
    con.executemany("INSERT INTO companies VALUES (?,?,?,?,?,?,?,?,?)",
                    [("A", "Alpha", "US", "Tech", "Software", "ALP", "sec", "USD", "figures"),
                     ("E", "Echo", "US", "Tech", "Software", "ECH", "sec", "USD", "unconfirmed")])
    con.execute("""CREATE TABLE prices_daily (company_id VARCHAR, yf_ticker VARCHAR, date DATE, close DOUBLE,
                   currency VARCHAR, quality_flag VARCHAR, split_ratio DOUBLE)""")
    con.executemany("INSERT INTO prices_daily VALUES (?,?,?,?,?,?,?)",
                    [("A", "ALP", date(2024, 7, 30), 120.0, "USD", "", 0.0), ("A", "ALP", date(2024, 7, 31), 132.0, "USD", "", 0.0),
                     ("A", "ALP", date(2024, 8, 30), 999.0, "USD", "glitch", 0.0),     # flagged: never used
                     ("A", "ALP", date(2024, 8, 29), 144.0, "USD", "", 0.0),
                     ("A", "ALP", date(2024, 8, 15), 150.0, "USD", "", 4.0),            # a 4:1 split in August
                     ("A", "ALP", date(2024, 9, 2), 140.0, "USD", "glitch", 2.0),      # a later 2:1 split (a flagged price still records it)
                     ("E", "ECH", date(2024, 7, 31), 50.0, "USD", "", 0.0)])            # unconfirmed link: never used
    con.execute("""CREATE TABLE filings (company_id VARCHAR, source VARCHAR, filing_id VARCHAR, form VARCHAR,
                   period_end DATE, filed DATE, url VARCHAR, viewer_url VARCHAR, published DATE)""")
    con.execute("INSERT INTO filings VALUES ('A', 'sec', 'F1', '10-K', '2024-12-31', '2025-02-01', 'https://x', NULL, NULL)")
    con.execute("INSERT INTO filings VALUES ('A', 'sec', 'F0', '10-K', '2023-12-31', '2024-02-01', NULL, NULL, NULL)")
    con.execute("INSERT INTO filings VALUES ('CIK:0000320193', 'sec', '0000320193-24-000123', '10-K', '2024-09-28', '2024-11-01', NULL, NULL, NULL)")
    con.execute("INSERT INTO filings VALUES ('LEI:X', 'esef', 'X-1', 'annual report (ESEF)', '2024-12-31', '2025-03-01', '/X/2024-12-31/ESEF/NL/0/x.json', NULL, NULL)")
    # an older report the site added years late: its viewer link and the company's publication date are known
    con.execute("INSERT INTO filings VALUES ('LEI:X', 'esef', 'X-0', 'annual report (ESEF)', '2023-12-31', '2026-10-20', "
                "'/X/2023-12-31/ESEF/NL/0/x.json', '/X/2023-12-31/ESEF/NL/0/x/reports/ixbrlviewer.html', '2024-02-24')")
    con.execute("CREATE TABLE company_identifiers (company_id VARCHAR, name_as_filed VARCHAR)")
    con.execute("INSERT INTO company_identifiers VALUES ('A', 'ALPHA CORP')")
    con.close()
    metrics = tmp_path / "metrics.csv"
    pd.DataFrame([("revenue", "Revenue", "flow", "currency", "non-banks", "Top line"),
                  ("total_assets", "Total assets", "stock", "currency", "all", "Assets"),
                  ("eps_basic", "Basic EPS", "flow", "currency_per_share", "all", "EPS"),
                  ("shares_weighted_basic", "Shares", "flow", "shares", "all", "Shares")],
                 columns=["metric", "label", "kind", "unit_kind", "applies_to", "definition"]).to_csv(metrics, index=False)
    out = tmp_path / "serving.duckdb"
    counts = bs.build(src, out, metrics, **_no_reference(tmp_path))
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
    assert counts["figures"] == 13
    assert db.execute("SELECT value, currency FROM figures WHERE company_id = 'A' AND metric = 'eps_basic'").fetchone() == (2.2, "USD")
    assert db.execute("SELECT currency FROM figures WHERE metric = 'shares_weighted_basic'").fetchone() == (None,)
    assert db.execute("SELECT concept, correction FROM figures WHERE company_id = 'A' AND metric = 'eps_basic'").fetchone() \
        == ("us-gaap:eps_basic", "eps_in_pence_div100")


def test_monthly_prices_last_usable_day_only(serving):
    db, _ = serving
    rows = db.execute("SELECT company_id, month, price_date, close, close_eur, split_factor FROM prices_monthly ORDER BY month").fetchall()
    assert rows == [("A", date(2024, 7, 1), date(2024, 7, 31), 132.0, 110.0, 8.0),  # 132 USD at 1.2; both splits came later
                    ("A", date(2024, 8, 1), date(2024, 8, 29), 144.0, 120.0, 2.0)]  # the flagged 30 Aug is skipped; one split later


def test_companies_and_descriptions(serving):
    db, _ = serving
    a = db.execute("SELECT name, reporting_currency, first_year, last_year, is_bank FROM companies WHERE company_id = 'A'").fetchone()
    assert a == ("Alpha", "USD", 2023, 2024, False)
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
                   filed DATE, unit VARCHAR, concept VARCHAR, correction VARCHAR, value_reported DOUBLE, value_latest DOUBLE,
                   filing_id_latest VARCHAR)""")
    con.execute("""CREATE TABLE companies (company_id VARCHAR, name VARCHAR, country VARCHAR, sector VARCHAR, industry VARCHAR,
                   yf_ticker VARCHAR, financials_source VARCHAR, trading_currency VARCHAR, link_basis VARCHAR)""")
    con.executemany("INSERT INTO companies VALUES (?,?,?,?,?,?,?,?,?)",
                    [("A", "Apple", "US", "Information Technology", "x", "AAPL", "sec", "USD", "figures"),
                     ("S", "SAP", "DE", "Technology", "x", "SAP", "sec", "EUR", "figures"),
                     ("J", "JPM", "US", "Financials", "x", "JPM", "sec", "USD", "figures"),
                     ("N", "Nameless", "GB", "", "x", "N.L", "esef", "GBP", "figures")])
    con.execute("CREATE TABLE prices_daily (company_id VARCHAR, yf_ticker VARCHAR, date DATE, close DOUBLE, currency VARCHAR, quality_flag VARCHAR, split_ratio DOUBLE)")
    con.execute("CREATE TABLE filings (company_id VARCHAR, source VARCHAR, filing_id VARCHAR, form VARCHAR, period_end DATE, filed DATE, url VARCHAR)")
    con.execute("CREATE TABLE company_identifiers (company_id VARCHAR, name_as_filed VARCHAR)")
    con.close()
    metrics = tmp_path / "m.csv"
    metrics.write_text("metric,label,kind,unit_kind,applies_to,definition\nrevenue,Revenue,flow,currency,all,x\n")
    out = tmp_path / "s.duckdb"
    bs.build(src, out, metrics, **_no_reference(tmp_path))
    db = duckdb.connect(str(out), read_only=True)
    got = dict(db.execute("SELECT company_id, sector FROM companies").fetchall())
    assert got == {"A": "Technology", "S": "Technology", "J": "Financial Services", "N": None}
    assert db.execute("SELECT sector_as_classified FROM companies WHERE company_id = 'A'").fetchone() == ("Information Technology",)
    db.close()


def test_canonical_id_longest_history_then_home_market():
    comp = pd.DataFrame({"company_id": ["CIK:1", "LEI:A", "LEI:M1", "LEI:M2", "LEI:X"],
                         "financials_source": ["sec", "esef", "esef", "esef", "esef"]})
    years = pd.Series({"CIK:1": 9, "LEI:A": 5, "LEI:M1": 5, "LEI:M2": 1, "LEI:X": 3})
    got = bs.canonical_ids(comp, years, [("CIK:1", "LEI:A"), ("LEI:M2", "LEI:M1")])
    assert got == {"CIK:1": "CIK:1", "LEI:A": "CIK:1",          # Ericsson: the SEC ID has more years
                   "LEI:M1": "LEI:M1", "LEI:M2": "LEI:M1",       # Metlen: the Athens ID has the history
                   "LEI:X": "LEI:X"}
    tie = bs.canonical_ids(comp.iloc[:2], pd.Series({"CIK:1": 5, "LEI:A": 5}), [("CIK:1", "LEI:A")])
    assert tie["CIK:1"] == "LEI:A"                              # a tie: European filings, the home market


def test_aliases_from_names_tickers_yahoo_filed_and_reviewed(tmp_path):
    import json
    (tmp_path / "ITX.MC.json").write_text(json.dumps({"info": {"shortName": "INDUSTRIA DE DISE...O TEXTIL S.",
                                                               "longName": "Industria de Diseno Textil, S.A."}}))
    comp = pd.DataFrame({"company_id": ["LEI:I", "LEI:D"], "name": ["Industria de Diseno Textil, S.A.", "Dup"],
                         "yf_ticker": ["ITX.MC", None], "financials_source": ["esef", "esef"]})
    filed = pd.DataFrame({"company_id": ["LEI:I", "LEI:D"], "name_as_filed": ["INDUSTRIA DE DISENO TEXTIL, S.A.", None]})
    reviewed = pd.DataFrame({"alias": ["Inditex", "Ghost"], "yf_ticker": ["ITX.MC", "NOPE.XX"], "note": [None, None]})
    a = bs.alias_rows(comp, filed, {"LEI:I": "LEI:I", "LEI:D": "LEI:I"}, reviewed, tmp_path)
    got = set(zip(a.alias, a.kind))
    assert ("Inditex", "reviewed") in got and ("ITX.MC", "ticker") in got
    assert ("INDUSTRIA DE DISE...O TEXTIL S.", "yahoo_name") in got and ("INDUSTRIA DE DISENO TEXTIL, S.A.", "filed_name") in got
    assert set(a.company_id) == {"LEI:I"}                      # the duplicate's name points to the canonical ID
    assert "Ghost" not in set(a.alias)                         # a reviewed alias for a ticker not in the data is dropped


def test_listed_shares_implied_then_outstanding(tmp_path):
    import json
    (tmp_path / "A.json").write_text(json.dumps({"info": {"impliedSharesOutstanding": 4.4e9, "sharesOutstanding": 3.3e9}}))
    (tmp_path / "B.json").write_text(json.dumps({"info": {"sharesOutstanding": 5e8}}))
    (tmp_path / "C.json").write_text(json.dumps({"info": {}}))
    comp = pd.DataFrame({"company_id": ["a", "b", "c", "d"], "yf_ticker": ["A", "B", "C", None]})
    got = bs.listed_shares(comp, tmp_path)
    assert list(zip(got.company_id, got.listed_shares)) == [("a", 4.4e9), ("b", 5e8)]


def test_report_basis_and_split_factor(serving):
    db, _ = serving
    eps = db.execute("""SELECT value, filing_id, filed, split_factor FROM figures WHERE company_id = 'A'
                        AND metric = 'eps_basic' AND fiscal_year = 2023""").fetchone()
    assert eps == (8.0, "F0", date(2024, 2, 1), 8.0)          # both splits came after: 1.0 on today's basis
    sh = db.execute("""SELECT value, filing_id, filed, split_factor FROM figures WHERE company_id = 'A'
                       AND metric = 'shares_weighted_basic' AND fiscal_year = 2023""").fetchone()
    assert sh == (80.0, "F1", date(2025, 2, 1), 1.0)          # the restated figure is the later report's, after the splits
    assert db.execute("SELECT DISTINCT split_factor FROM figures WHERE metric IN ('revenue', 'total_assets')").fetchall() == [(1.0,)]
    assert db.execute("SELECT count(*), sum(ratio) FROM splits").fetchone() == (2, 6.0)


def test_filing_links(serving):
    db, _ = serving
    links = dict(db.execute("SELECT filing_id, url FROM filings").fetchall())
    assert links["0000320193-24-000123"] == ("https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/"
                                             "0000320193-24-000123-index.htm")
    assert links["X-1"] == "https://filings.xbrl.org/X/2024-12-31/ESEF/NL/0/x.json"           # no viewer link yet
    assert links["X-0"] == "https://filings.xbrl.org/X/2023-12-31/ESEF/NL/0/x/reports/ixbrlviewer.html"
    dates = {r[0]: r[1:] for r in db.execute("SELECT filing_id, filed, published FROM filings").fetchall()}
    assert dates["X-0"] == (date(2026, 10, 20), date(2024, 2, 24)) and dates["X-1"] == (date(2025, 3, 1), None)
    assert links["F1"] == "https://x"                         # not a CIK: kept as it was


def test_fiscal_year_names_and_one_period_a_year(serving):
    db, _ = serving
    assert db.execute("SELECT fiscal_year, fiscal_year_end, value FROM figures WHERE company_id = 'M' ORDER BY 1").fetchall() \
        == [(2009, date(2010, 1, 1), 1.0), (2010, date(2010, 12, 31), 2.0)]
    assert db.execute("SELECT DISTINCT fiscal_year_end FROM figures WHERE company_id = 'T'").fetchall() == [(date(2018, 9, 30),)]
    assert db.execute("SELECT count(*) FROM (SELECT company_id, fiscal_year, metric FROM figures GROUP BY ALL HAVING count(*) > 1)").fetchone() == (0,)


def test_company_years_ratios_and_market_measures():
    con = duckdb.connect()
    con.execute("""CREATE TABLE metrics AS SELECT * FROM (VALUES ('revenue', 'Revenue', 'flow', 'currency'),
        ('net_income', 'Net income', 'flow', 'currency'), ('total_equity', 'Total equity', 'stock', 'currency'),
        ('dividends_paid', 'Dividends paid', 'flow', 'currency'),
        ('shares_weighted_basic', 'Shares', 'flow', 'shares')) t(metric, label, kind, unit_kind)""")
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, currency VARCHAR, value_eur DOUBLE, split_factor DOUBLE)""")
    rows = []
    for cid, shares in (("A", 100.0), ("ADR", 400.0), ("X", 100.0)):
        rows += [(cid, 2024, date(2024, 12, 31), "revenue", 1000.0, "USD", 800.0, 1.0),
                 (cid, 2024, date(2024, 12, 31), "net_income", -50.0 if cid == "X" else 100.0, "USD", 80.0, 1.0),
                 (cid, 2024, date(2024, 12, 31), "total_equity", 0.01 if cid == "X" else 500.0, "USD", 400.0, 1.0),
                 (cid, 2024, date(2024, 12, 31), "dividends_paid", 40.0, "USD", 32.0, 1.0),
                 (cid, 2024, date(2024, 12, 31), "shares_weighted_basic", shares / 4, None, None, 4.0)]   # a 4:1 split since
    con.executemany("INSERT INTO figures VALUES (?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE TABLE companies (company_id VARCHAR, listed_shares DOUBLE)")
    con.executemany("INSERT INTO companies VALUES (?, ?)", [("A", 100.0), ("ADR", 100.0), ("X", 100.0)])  # ADR: 4 per listed
    con.execute("""CREATE TABLE prices_monthly (company_id VARCHAR, month DATE, price_date DATE, close_eur DOUBLE, split_factor DOUBLE, share_basis_factor DOUBLE)""")
    con.executemany("INSERT INTO prices_monthly VALUES (?,?,?,?,?,?)",     # the 4:1 split since: in price and shares
                    [(c, date(2024, 12, 1), date(2024, 12, 30), 16.0, 4.0, 1.0) for c in ("A", "ADR", "X")])
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    con.execute("INSERT INTO fx_rates VALUES ('2024-12-30', 'USD', 1.25)")
    bs.build_company_years(con)
    a = con.execute("""SELECT revenue_eur, net_margin, roe, payout_ratio, shares, market_value, pe, pb, ps, dividend_yield
                       FROM company_years WHERE company_id = 'A'""").fetchone()
    # market value 16 EUR x 100 shares = 1600 EUR = 2000 USD at the price day's rate
    assert a == pytest.approx((800.0, 0.1, 0.2, 0.4, 100.0, 1600.0, 20.0, 4.0, 2.0, 0.02))
    adr = con.execute("SELECT net_margin, market_value, pe FROM company_years WHERE company_id = 'ADR'").fetchone()
    assert adr == (0.1, None, None)                       # 400 reported shares vs 100 listed: no market measures
    x = con.execute("SELECT payout_ratio, market_value, pe, pb FROM company_years WHERE company_id = 'X'").fetchone()
    assert x == (None, None, None, None)                  # a loss: no payout; P/B 200,000x: market measures dropped
    assert con.execute("SELECT market_value FROM companies WHERE company_id = 'A'").fetchone() == (1600.0,)
    assert con.execute("SELECT shares_source FROM company_years WHERE company_id = 'A'").fetchone() == ("reported",)
    # today's value: price x the listing's own count - so the ADR has one (16 x 100 listed units)
    assert con.execute("SELECT market_value FROM companies WHERE company_id = 'ADR'").fetchone() == (1600.0,)


def test_market_measures_need_a_stable_share_count():
    con = duckdb.connect()
    con.execute("""CREATE TABLE metrics AS SELECT * FROM (VALUES ('net_income', 'Net income', 'flow', 'currency'),
        ('total_equity', 'Total equity', 'stock', 'currency'), ('revenue', 'Revenue', 'flow', 'currency'),
        ('dividends_paid', 'Dividends paid', 'flow', 'currency'), ('shares_weighted_basic', 'Shares', 'flow', 'shares'))
        t(metric, label, kind, unit_kind)""")
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, currency VARCHAR, value_eur DOUBLE, split_factor DOUBLE)""")
    rows = []
    for y, sh in ((2023, 100.0), (2024, 110.0), (2025, 1000.0)):        # a bulk issue during 2025's count change
        end = date(y, 12, 31)
        rows += [("D", y, end, "net_income", 10.0, "EUR", 10.0, 1.0), ("D", y, end, "total_equity", 100.0, "EUR", 100.0, 1.0),
                 ("D", y, end, "dividends_paid", 1.0, "EUR", 1.0, 1.0), ("D", y, end, "shares_weighted_basic", sh, None, None, 1.0)]
    con.executemany("INSERT INTO figures VALUES (?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE TABLE companies AS SELECT 'D' AS company_id, 1000.0 AS listed_shares")
    con.execute("CREATE TABLE prices_monthly (company_id VARCHAR, month DATE, price_date DATE, close_eur DOUBLE, split_factor DOUBLE, share_basis_factor DOUBLE)")
    con.executemany("INSERT INTO prices_monthly VALUES ('D', ?, ?, 1.0, 1.0, 1.0)",
                    [(date(y, 12, 1), date(y, 12, 31)) for y in (2023, 2024, 2025)])
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    bs.build_company_years(con)
    got = dict(con.execute("SELECT fiscal_year, market_value FROM company_years ORDER BY 1").fetchall())
    # 2023: stable (100 -> 110), and 100 shares were the count then: kept. 2024 and 2025 border a 9x issue: the
    # weighted average cannot say where in the year it happened, so neither is a market value
    assert got == {2023: 100.0, 2024: None, 2025: None}


def test_shares_from_net_income_and_eps_when_not_reported():
    con = duckdb.connect()
    con.execute("""CREATE TABLE metrics AS SELECT * FROM (VALUES ('net_income', 'Net income', 'flow', 'currency'),
        ('eps_basic', 'Basic EPS', 'flow', 'currency_per_share'), ('total_equity', 'Total equity', 'stock', 'currency'),
        ('revenue', 'Revenue', 'flow', 'currency'), ('dividends_paid', 'Dividends paid', 'flow', 'currency'))
        t(metric, label, kind, unit_kind)""")
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, currency VARCHAR, value_eur DOUBLE, split_factor DOUBLE)""")
    end = date(2024, 12, 31)
    con.executemany("INSERT INTO figures VALUES (?,?,?,?,?,?,?,?)", [
        ("E", 2024, end, "net_income", 200.0, "EUR", 200.0, 1.0), ("E", 2024, end, "total_equity", 1000.0, "EUR", 1000.0, 1.0),
        ("E", 2024, end, "eps_basic", 8.0, "EUR", 8.0, 4.0),          # 8.0 before a later 4:1 split = 2.0 today
        ("L", 2024, end, "net_income", -50.0, "EUR", -50.0, 1.0), ("L", 2024, end, "eps_basic", 0.5, "EUR", 0.5, 1.0)])
    con.execute("CREATE TABLE companies AS SELECT * FROM (VALUES ('E', 100.0), ('L', 100.0)) t(company_id, listed_shares)")
    con.execute("CREATE TABLE prices_monthly (company_id VARCHAR, month DATE, price_date DATE, close_eur DOUBLE, split_factor DOUBLE, share_basis_factor DOUBLE)")
    con.execute("INSERT INTO prices_monthly VALUES ('E', '2024-12-01', '2024-12-31', 30.0, 4.0, 1.0)")
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    bs.build_company_years(con)
    e = con.execute("SELECT shares, shares_source, market_value, pe FROM company_years WHERE company_id = 'E'").fetchone()
    assert e == (100.0, "net income / EPS", 3000.0, 15.0)            # 200 / 2.0 = 100 shares; P/E = 30 / 2.0
    assert con.execute("SELECT shares FROM company_years WHERE company_id = 'L'").fetchone() == (None,)   # signs disagree


def test_market_value_with_a_spin_off_a_split_yahoo_misses_and_an_ads_ratio_change():
    """D82: a spin-off adjusts Yahoo's close but not the shares; a split Yahoo misses changes the shares but not
    its close; an ADS ratio change changes the listing's unit only. Market value = the price per share then x the
    shares then, in all three."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE metrics AS SELECT * FROM (VALUES ('net_income', 'Net income', 'flow', 'currency'),
        ('total_equity', 'Total equity', 'stock', 'currency'), ('revenue', 'Revenue', 'flow', 'currency'),
        ('dividends_paid', 'Dividends paid', 'flow', 'currency'), ('shares_weighted_basic', 'Shares', 'flow', 'shares'))
        t(metric, label, kind, unit_kind)""")
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, currency VARCHAR, value_eur DOUBLE, split_factor DOUBLE)""")
    end = date(2012, 12, 31)
    rows = []
    # S: 1,000 shares, a later spin-off Yahoo records as 2.0: shares unchanged (factor 1), close halved
    # M: 1,000 shares, a later 1-for-20 Yahoo misses: shares x0.05 on today's basis, close as quoted
    # U: 1,000 shares, a later ADS ratio change (1 ADS = 5 shares -> 1): Yahoo's close is per share already
    for cid, sf in (("S", 1.0), ("M", 0.05), ("U", 1.0)):
        rows += [(cid, 2012, end, "net_income", 100.0, "EUR", 100.0, 1.0), (cid, 2012, end, "total_equity", 1000.0, "EUR", 1000.0, 1.0),
                 (cid, 2012, end, "shares_weighted_basic", 1000.0, None, None, sf)]
    con.executemany("INSERT INTO figures VALUES (?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE TABLE companies AS SELECT * FROM (VALUES ('S', 1000.0), ('M', 50.0), ('U', 1000.0)) t(company_id, listed_shares)")
    con.execute("""CREATE TABLE prices_monthly (company_id VARCHAR, month DATE, price_date DATE, close_eur DOUBLE,
                   split_factor DOUBLE, share_basis_factor DOUBLE)""")
    con.executemany("INSERT INTO prices_monthly VALUES (?, '2012-12-01', '2012-12-31', ?, ?, ?)",
                    [("S", 1.0, 2.0, 2.0),        # quoted 2.0: Yahoo's close is halved for the spin-off
                     ("M", 2.0, 1.0, 20.0),       # quoted 2.0: Yahoo never adjusted it; 50 shares today = 1,000 then
                     ("U", 2.0, 5.0, 1.0)])       # quoted 10.0 per ADS of 5 shares = 2.0 per share
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    bs.build_company_years(con)
    got = dict(con.execute("SELECT company_id, market_value FROM company_years").fetchall())
    assert got == pytest.approx({"S": 2000.0, "M": 2000.0, "U": 2000.0})     # 2.0 a share x 1,000 shares then
    pe = dict(con.execute("SELECT company_id, pe FROM company_years").fetchall())
    assert pe == pytest.approx({"S": 20.0, "M": 20.0, "U": 20.0})


def test_a_locked_database_leaves_no_temporary_file(serving, tmp_path, monkeypatch):
    from pathlib import Path as P
    db, _ = serving
    src = tmp_path / "full.duckdb"
    out = tmp_path / "locked.duckdb"

    def locked(self, target):
        raise PermissionError("in use")
    monkeypatch.setattr(P, "replace", locked)
    with pytest.raises(PermissionError):
        bs.build(src, out, tmp_path / "metrics.csv", **_no_reference(tmp_path))
    assert not out.with_suffix(".building.duckdb").exists() and not (tmp_path / "locked.building.duckdb").exists()


def test_share_basis_from_the_year_end_only_when_the_figures_say_so():
    """D83: a split between the year end and the filed date. N (Novo-like): the report was 'filed' (uploaded) after
    the 2:1 split, its EPS is on the old basis: the year end fits. U (a US 10-K): restated before filing, the filed
    date fits. T: a 3:2 split, too close to tell: the rule stands."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE splits (company_id VARCHAR, date DATE, ratio DOUBLE, share_ratio DOUBLE,
                   kind VARCHAR, basis VARCHAR)""")
    con.executemany("INSERT INTO splits VALUES (?, ?, ?, ?, 'split', 'rule')",
                    [("N", date(2021, 2, 1), 2.0, 2.0), ("U", date(2021, 2, 1), 2.0, 2.0), ("T", date(2021, 2, 1), 1.5, 1.5)])
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, filing_id VARCHAR, filed DATE, split_factor DOUBLE)""")
    rows = []
    for cid, ni, eps2020, filed2020 in (("N", 1000.0, 10.0, date(2023, 11, 15)),    # 100 old shares = 200 today
                                         ("U", 1000.0, 5.0, date(2021, 2, 20)),      # 10-K restated: 200 today
                                         ("T", 1000.0, 10.0, date(2021, 2, 20))):    # 100 or 150: too close to 120
        later = 200.0 if cid != "T" else 120.0
        for y, e, filed, k in ((2020, eps2020, filed2020, 1.0 if cid != "T" else 1.0),
                               (2021, ni / later, date(2024, 3, 1), 1.0), (2022, ni / later, date(2024, 3, 1), 1.0)):
            end = date(y, 12, 31)
            rows += [(cid, y, end, "net_income", ni, f"{cid}{y}", filed, 1.0),
                     (cid, y, end, "eps_basic", e, f"{cid}{y}", filed, k),
                     (cid, y, end, "eps_diluted", e, f"{cid}{y}", filed, k)]
    con.executemany("INSERT INTO figures VALUES (?,?,?,?,?,?,?,?)", rows)
    bs.resolve_share_basis(con)
    got = {(c, m): (b, k) for c, m, b, k in con.execute(
        "SELECT company_id, metric, split_basis, split_factor FROM figures WHERE fiscal_year = 2020 AND metric <> 'net_income'").fetchall()}
    assert got[("N", "eps_basic")] == ("year end", 2.0) and got[("N", "eps_diluted")] == ("year end", 2.0)
    assert got[("U", "eps_basic")] == ("filed", 1.0)
    assert got[("T", "eps_basic")] == ("filed", 1.0)
    assert con.execute("SELECT DISTINCT split_basis FROM figures WHERE metric = 'net_income'").fetchall() == [(None,)]


def test_a_reviewed_share_basis_counts_the_events_after_its_date(tmp_path):
    """D103 (Banca Transilvania FY2022): EPS printed on the basis before a 1-for-10 consolidation that came before the
    year end. Neither D83 reading counts it; the reviewed basis date does. Other reports keep the rule's factor."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE splits (company_id VARCHAR, date DATE, ratio DOUBLE, share_ratio DOUBLE,
                   kind VARCHAR, basis VARCHAR)""")
    con.executemany("INSERT INTO splits VALUES ('B', ?, ?, ?, 'split', 'rule')",
                    [(date(2022, 8, 16), 0.1, 0.1), (date(2023, 7, 20), 1.2, 1.2)])
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, filing_id VARCHAR, filed DATE, split_factor DOUBLE, split_basis VARCHAR)""")
    con.executemany("INSERT INTO figures VALUES ('B', ?, ?, ?, ?, ?, ?, 1.2, 'filed')",
                    [(2022, date(2022, 12, 31), "eps_basic", 0.34, "B-2022", date(2023, 5, 9)),
                     (2022, date(2022, 12, 31), "net_income", 2404.0, "B-2022", date(2023, 5, 9)),
                     (2023, date(2023, 12, 31), "eps_basic", 4.0, "B-2023", date(2024, 5, 9))])
    rv = tmp_path / "share_basis.csv"
    rv.write_text("filing_id,basis_date,evidence\nB-2022,2022-08-15,printed on the old basis\n", encoding="utf-8")
    bs.reviewed_share_basis(con, rv)
    got = dict(((r[0], r[1]), (r[2], r[3])) for r in con.execute(
        "SELECT filing_id, metric, split_basis, round(split_factor, 6) FROM figures").fetchall())
    assert got[("B-2022", "eps_basic")] == ("reviewed", 0.12)                 # 0.1 x 1.2: today's EPS 0.34 / 0.12
    assert got[("B-2022", "net_income")] == ("filed", 1.2)                   # not a per-share figure: untouched
    assert got[("B-2023", "eps_basic")] == ("filed", 1.2)                    # another report: the rule's factor
    bs.reviewed_share_basis(con, tmp_path / "missing.csv")                   # no file: nothing changes


def test_a_derived_share_count_that_spikes_for_one_year_is_not_shown():
    """Point 4 of the share review (2026-11-21): 100, 360, 102 derived shares - the middle year's EPS, not its shares."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE metrics AS SELECT * FROM (VALUES ('net_income', 'Net income', 'flow', 'currency'),
        ('eps_basic', 'Basic EPS', 'flow', 'currency_per_share'), ('total_equity', 'Total equity', 'stock', 'currency'),
        ('revenue', 'Revenue', 'flow', 'currency'), ('dividends_paid', 'Dividends paid', 'flow', 'currency'))
        t(metric, label, kind, unit_kind)""")
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, currency VARCHAR, value_eur DOUBLE, split_factor DOUBLE)""")
    rows = []
    for y, ni, eps in ((2021, 300.0, 3.0), (2022, 18.0, 0.05), (2023, 306.0, 3.0)):
        end = date(y, 12, 31)
        rows += [("G", y, end, "net_income", ni, "EUR", ni, 1.0), ("G", y, end, "eps_basic", eps, "EUR", eps, 1.0)]
    con.executemany("INSERT INTO figures VALUES (?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE TABLE companies AS SELECT 'G' AS company_id, 100.0 AS listed_shares")
    con.execute("""CREATE TABLE prices_monthly (company_id VARCHAR, month DATE, price_date DATE, close_eur DOUBLE,
                   split_factor DOUBLE, share_basis_factor DOUBLE)""")
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    bs.build_company_years(con)
    got = con.execute("SELECT fiscal_year, shares, shares_source FROM company_years ORDER BY 1").fetchall()
    assert got == [(2021, 100.0, "net income / EPS"), (2022, None, None), (2023, 102.0, "net income / EPS")]


def _valuation_db(listed, history=None, ads=None, withheld=None):
    """One company, years 2022-2023 (100 shares, profit 50, price 10), for the D103 share checks."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE metrics AS SELECT * FROM (VALUES ('net_income', 'Net income', 'flow', 'currency'),
        ('shares_weighted_basic', 'Shares', 'flow', 'shares'), ('total_equity', 'Total equity', 'stock', 'currency'),
        ('revenue', 'Revenue', 'flow', 'currency'), ('dividends_paid', 'Dividends paid', 'flow', 'currency'))
        t(metric, label, kind, unit_kind)""")
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, currency VARCHAR, value_eur DOUBLE, split_factor DOUBLE)""")
    rows = []
    for y in (2022, 2023):
        end = date(y, 12, 31)
        rows += [("C", y, end, "net_income", 50.0, "EUR", 50.0, 1.0), ("C", y, end, "shares_weighted_basic", 100.0, "EUR", None, 1.0),
                 ("C", y, end, "total_equity", 400.0, "EUR", 400.0, 1.0)]
    con.executemany("INSERT INTO figures VALUES (?,?,?,?,?,?,?,?)", rows)
    con.execute(f"CREATE TABLE companies AS SELECT 'C' AS company_id, {listed} AS listed_shares")
    con.execute("""CREATE TABLE prices_monthly (company_id VARCHAR, month DATE, price_date DATE, close_eur DOUBLE,
                   split_factor DOUBLE, share_basis_factor DOUBLE)""")
    for y in (2022, 2023):
        con.execute("INSERT INTO prices_monthly VALUES ('C', ?, ?, 10.0, 1.0, 1.0)", [date(y, 12, 1), date(y, 12, 30)])
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    con.execute("CREATE TEMP TABLE shares_hist (company_id VARCHAR, date DATE, shares DOUBLE)")
    for d, n in (history or []):
        con.execute("INSERT INTO shares_hist VALUES ('C', ?, ?)", [d, n])
    con.execute("CREATE TEMP TABLE ads (company_id VARCHAR, ratio DOUBLE)")
    if ads:
        con.execute("INSERT INTO ads VALUES ('C', ?)", [ads])
    con.execute("CREATE TEMP TABLE withheld_years (company_id VARCHAR, fiscal_year INTEGER)")
    for y in (withheld or []):
        con.execute("INSERT INTO withheld_years VALUES ('C', ?)", [y])
    bs.build_company_years(con)
    return dict(((y, (pe, mv)) for y, pe, mv in con.execute(
        "SELECT fiscal_year, round(pe, 6), round(market_value, 6) FROM company_years ORDER BY 1").fetchall()))


def test_valuations_by_the_share_count_of_each_year_end():
    """D103: the company issued shares after 2023 (today's listing 200 against its 100): the listing alone left every year
    out; Yahoo's own count at each year end (100) lets them in, and a year whose count disagrees stays out."""
    assert _valuation_db(200.0) == {2022: (None, None), 2023: (None, None)}                       # before: all out
    got = _valuation_db(200.0, history=[(date(2022, 12, 28), 100.0), (date(2023, 12, 29), 102.0)])
    assert got == {2022: (20.0, 1000.0), 2023: (20.0, 1000.0)}                                  # 10 x 100 / 50
    got = _valuation_db(200.0, history=[(date(2022, 12, 28), 100.0), (date(2023, 12, 29), 300.0)])
    assert got[2022] == (20.0, 1000.0) and got[2023] == (None, None)                            # 2023's count disagrees


def test_no_valuation_from_a_price_far_from_the_year_end():
    """D103 slip caught by its own trial: a join put between the price join and its date window let a year take the
    nearest price of any year (Sony Financial's 2017 from 2025). Only a price within PRICE_DAYS counts, ADR or not."""
    for ads in (None, 5.0):
        con = duckdb.connect()
        _ = _valuation_db  # the same tables, with the prices moved two years on
        got = _valuation_db(100.0 if ads is None else 20.0, ads=ads)
        assert got[2022][1] is not None                                         # near prices: valued
    con = duckdb.connect()
    con.execute("""CREATE TABLE metrics AS SELECT * FROM (VALUES ('net_income', 'Net income', 'flow', 'currency'),
        ('shares_weighted_basic', 'Shares', 'flow', 'shares')) t(metric, label, kind, unit_kind)""")
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, currency VARCHAR, value_eur DOUBLE, split_factor DOUBLE)""")
    con.executemany("INSERT INTO figures VALUES ('C', 2022, ?, ?, ?, 'EUR', ?, 1.0)",
                    [(date(2022, 12, 31), "net_income", 50.0, 50.0), (date(2022, 12, 31), "shares_weighted_basic", 100.0, None)])
    con.execute("CREATE TABLE companies AS SELECT 'C' AS company_id, 100.0 AS listed_shares")
    con.execute("""CREATE TABLE prices_monthly (company_id VARCHAR, month DATE, price_date DATE, close_eur DOUBLE,
                   split_factor DOUBLE, share_basis_factor DOUBLE)""")
    con.execute("INSERT INTO prices_monthly VALUES ('C', '2024-12-01', '2024-12-30', 10.0, 1.0, 1.0)")
    con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
    con.execute("CREATE TEMP TABLE ads (company_id VARCHAR, ratio DOUBLE)")
    bs.build_company_years(con)
    assert con.execute("SELECT market_value FROM company_years").fetchall() == [(None,)]


def test_a_split_yahoo_left_unadjusted_is_found():
    """D103 (DIA, 1-for-1,000 of 2025-02-05: 0.0167 -> 17.20): an unadjusted history jumps by 1 / ratio across the split,
    an adjusted one does not; only the unadjusted split goes into prices_unadjusted."""
    from datetime import timedelta
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS src")
    con.execute("CREATE TABLE src.prices_daily (company_id VARCHAR, date DATE, close DOUBLE)")
    rows = []
    for cid, day, before, after in (("D", date(2025, 2, 5), 0.0167, 17.2), ("A", date(2024, 6, 10), 50.0, 51.0)):
        for k in range(-20, 21):
            rows.append((cid, day + timedelta(days=k), before if k < 0 else after))
    con.executemany("INSERT INTO src.prices_daily VALUES (?, ?, ?)", rows)
    con.execute("""CREATE TABLE splits AS SELECT * FROM (VALUES ('D', DATE '2025-02-05', 0.001, 0.001, 'split'),
                   ('A', DATE '2024-06-10', 2.0, 2.0, 'split')) t(company_id, date, ratio, share_ratio, kind)""")
    bs.unadjusted_splits(con)
    got = con.execute("SELECT company_id, CAST(ratio AS DOUBLE), round(jump) FROM prices_unadjusted").fetchall()
    assert got == [("D", 0.001, 1030.0)]


def test_share_count_fallbacks_diluted_eps_then_yahoo():
    """D103: no shares and no basic EPS: net income / diluted EPS (Tyson); neither: Yahoo's count at the year end (Visa),
    which must be stable against its neighbouring years, since Yahoo's own count cannot confirm it."""
    def db(rows, history):
        con = duckdb.connect()
        con.execute("""CREATE TABLE metrics AS SELECT * FROM (VALUES ('net_income', 'Net income', 'flow', 'currency'),
            ('eps_diluted', 'Diluted EPS', 'flow', 'currency_per_share'), ('total_equity', 'Total equity', 'stock', 'currency'))
            t(metric, label, kind, unit_kind)""")
        con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                       value DOUBLE, currency VARCHAR, value_eur DOUBLE, split_factor DOUBLE)""")
        con.executemany("INSERT INTO figures VALUES ('C', ?, ?, ?, ?, 'EUR', ?, 1.0)",
                        [(y, date(y, 12, 31), m, v, v) for y, m, v in rows])
        con.execute("CREATE TABLE companies AS SELECT 'C' AS company_id, 100.0 AS listed_shares")
        con.execute("""CREATE TABLE prices_monthly (company_id VARCHAR, month DATE, price_date DATE, close_eur DOUBLE,
                       split_factor DOUBLE, share_basis_factor DOUBLE)""")
        for y in (2022, 2023, 2024):
            con.execute("INSERT INTO prices_monthly VALUES ('C', ?, ?, 10.0, 1.0, 1.0)", [date(y, 12, 1), date(y, 12, 30)])
        con.execute("CREATE TABLE fx_rates (date DATE, currency VARCHAR, per_eur DOUBLE)")
        con.execute("CREATE TEMP TABLE shares_hist (company_id VARCHAR, date DATE, shares DOUBLE)")
        if history:
            con.executemany("INSERT INTO shares_hist VALUES ('C', ?, ?)", history)
        bs.build_company_years(con)
        return con.execute("SELECT fiscal_year, shares, shares_source, round(market_value, 6) FROM company_years ORDER BY 1").fetchall()
    eq = [(y, "total_equity", 400.0) for y in (2022, 2023, 2024)]
    got = db([(y, "net_income", 50.0) for y in (2022, 2023, 2024)] + [(y, "eps_diluted", 0.5) for y in (2022, 2023, 2024)] + eq, [])
    assert [g[2] for g in got] == ["net income / diluted EPS"] * 3 and got[0][3] == 1000.0
    hist = [(date(2022, 12, 30), 100.0), (date(2023, 12, 29), 101.0), (date(2024, 12, 31), 102.0)]
    got = db([(y, "net_income", 50.0) for y in (2022, 2023, 2024)] + eq, hist)
    assert [g[2] for g in got] == ["Yahoo at the year end"] * 3 and got[1][3] == 1010.0
    jump = [(date(2022, 12, 30), 100.0), (date(2023, 12, 29), 300.0), (date(2024, 12, 31), 301.0)]
    got = db([(y, "net_income", 50.0) for y in (2022, 2023, 2024)] + eq, jump)
    # a jump, and Yahoo's latest count (301) against its own listing count (100): nothing confirms the counts, none valued
    assert [g[3] for g in got] == [None, None, None]


def test_an_adr_is_valued_per_ordinary_share():
    """D103: the listing counts 20 depositary shares at 10 each, each for 5 ordinary shares (100 in the report): the
    price per ordinary share is 2, the market value 200, never 10 x 100."""
    assert _valuation_db(20.0) == {2022: (None, None), 2023: (None, None)}                        # 100 / 20: left out
    assert _valuation_db(20.0, ads=5.0) == {2022: (4.0, 200.0), 2023: (4.0, 200.0)}
    # Yahoo's history counts depositary shares: never used for an ADR
    assert _valuation_db(20.0, history=[(date(2023, 12, 29), 100.0)], ads=5.0)[2023] == (4.0, 200.0)
    # a reviewed withheld year stays without market measures, the other years keep theirs
    got = _valuation_db(20.0, ads=5.0, withheld=[2022])
    assert got[2022] == (None, None) and got[2023] == (4.0, 200.0)


def test_per_share_figures_withheld_when_no_basis_holds():
    """D83: two reverse splits in our years and a share count spanning x10,000 on today's basis (a serial
    reverse-splitter): EPS and shares go; revenue stays. One reverse split and a steady count: kept."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE splits (company_id VARCHAR, date DATE, ratio DOUBLE, share_ratio DOUBLE,
                   kind VARCHAR, basis VARCHAR)""")
    con.executemany("INSERT INTO splits VALUES (?, ?, ?, ?, 'split', 'rule')",
                    [("R", date(2022, 6, 1), 0.1, 0.1), ("R", date(2024, 6, 1), 0.01, 0.01), ("K", date(2022, 6, 1), 0.1, 0.1)])
    con.execute("""CREATE TABLE figures (company_id VARCHAR, fiscal_year INT, fiscal_year_end DATE, metric VARCHAR,
                   value DOUBLE, filing_id VARCHAR, filed DATE, split_factor DOUBLE)""")
    rows = []
    for cid, counts in (("R", (1e6, 1e8, 1e10)), ("K", (1e7, 1.1e6, 1.2e6))):
        for i, (y, sh) in enumerate(zip((2021, 2023, 2025), counts)):
            filed = date(y + 1, 3, 1)
            k = 1.0 if cid == "K" and y > 2021 else (0.1 if cid == "K" else [0.001, 0.01, 1.0][i])
            rows += [(cid, y, date(y, 12, 31), "revenue", 50.0, f"{cid}{y}", filed, 1.0),
                     (cid, y, date(y, 12, 31), "shares_weighted_basic", sh, f"{cid}{y}", filed, k)]
    con.executemany("INSERT INTO figures VALUES (?,?,?,?,?,?,?,?)", rows)
    bs.withhold_per_share(con)
    assert con.execute("SELECT company_id FROM per_share_withheld").fetchall() == [("R",)]
    left = dict(con.execute("SELECT company_id || ' ' || metric, count(*) FROM figures GROUP BY 1").fetchall())
    assert left == {"R revenue": 3, "K revenue": 3, "K shares_weighted_basic": 3}
