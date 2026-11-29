"""The serving database the agent and the app query (D65, D66): data/serving.duckdb, built from the full
database (read-only) after every build_db. Small enough to download at the app's start (~100-200 MB) and
query locally; the raw facts and daily prices stay in the full database (read per question later).

Tables (each table and column carries a description inside the database, read by the model as its schema):
  countries       ISO codes, name and region of every country with companies (for joins with macro data)
  companies       one row per company: names, country, sector, ticker, reporting currency, years covered
  metrics         the 23 standard metrics: label, flow or stock, unit kind, definition
  figures         every figure with its value in the reported currency AND in EUR, the rate and its basis
  prices_monthly  month-end closing price (usable prices only, D43) and its EUR value
  fx_rates        daily rates, units of a currency per EUR: the ECB's; the IMF's and the Fed's for currencies it lacks
  filings         every report the figures come from, with its link

EUR conversion (D60, D65): flows and per-share figures at the average ECB rate over the fiscal year (the
rates must cover the whole year: within 10 days of its start and end, else 'no_rate' - the rouble's rates
stop in March 2022); stocks at the rate on the year-end date (or the last ECB day up to 10 days before);
share counts are not converted; a currency the ECB does not publish (GEL, EGP, PEN, UAH) gets 'no_rate'.
The fiscal year starts a year before its end date plus a day (52/53-week years differ by days).
Country codes and regions for future markets (JP, KR, CN, HK) are in the list already: Japan and Korea
come through the pipeline before release and need no change here.

Run from the repo root:  python -m pipeline.build_serving
"""

import logging
import sys
from pathlib import Path

import duckdb
import pandas as pd

from pipeline import logs, macro_tables, paths
from pipeline.financials.metrics import EARLY_JANUARY
from pipeline.measures import (MARKET, PB_RANGE, PE_MIN, PRICE_DAYS, RATIOS, SHARES_AGREE, SHARES_STABLE, YIELD_MAX,
                               ratio_sql)
from pipeline.splits import classify
from pipeline.yahoo_files import read_yahoo

SOURCE = paths.DB
OUT = Path("data/serving.duckdb")          # not in paths.py: that file is a build rule (D51)
METRICS = paths.METRIC_DEFINITIONS
CROSS_LISTINGS = paths.CROSS_LISTINGS
ALIASES = Path("reference/company_aliases.csv")      # reviewed brand and former names, by ticker
LINKS = Path("reference/company_links.csv")          # reviewed same-company links the pipeline does not detect
SPLIT_KINDS = Path("reference/split_kinds.csv")      # reviewed Yahoo events that are not what their ratio says (D82)
SHARE_BASIS = Path("reference/share_basis.csv")      # reviewed: a report's per-share figures on the basis of another date (D103)
ADS_RATIOS = Path("reference/ads_ratios.csv")        # reviewed: ordinary shares per depositary share of an ADR listing (D103)
VALUATION_WITHHELD = Path("reference/valuation_withheld.csv")   # reviewed: years whose share basis no source settles (D103)
HISTORY_DAYS = 120         # Yahoo's share count at a year end: the nearest within this many days
YAHOO = paths.YAHOO_INFO
RATE_GAP_DAYS = 10                          # rates must reach within this of a fiscal year's start and end

COUNTRIES = {  # iso2: (iso3, name, region)
    "AT": ("AUT", "Austria", "Europe"), "BE": ("BEL", "Belgium", "Europe"), "CH": ("CHE", "Switzerland", "Europe"),
    "CY": ("CYP", "Cyprus", "Europe"), "CZ": ("CZE", "Czechia", "Europe"), "DE": ("DEU", "Germany", "Europe"),
    "DK": ("DNK", "Denmark", "Europe"), "EE": ("EST", "Estonia", "Europe"), "ES": ("ESP", "Spain", "Europe"),
    "FI": ("FIN", "Finland", "Europe"), "FR": ("FRA", "France", "Europe"), "GB": ("GBR", "United Kingdom", "Europe"),
    "GG": ("GGY", "Guernsey", "Europe"), "GR": ("GRC", "Greece", "Europe"), "HU": ("HUN", "Hungary", "Europe"),
    "IE": ("IRL", "Ireland", "Europe"), "IM": ("IMN", "Isle of Man", "Europe"), "IS": ("ISL", "Iceland", "Europe"),
    "IT": ("ITA", "Italy", "Europe"), "JE": ("JEY", "Jersey", "Europe"), "LT": ("LTU", "Lithuania", "Europe"),
    "LU": ("LUX", "Luxembourg", "Europe"), "LV": ("LVA", "Latvia", "Europe"), "MC": ("MCO", "Monaco", "Europe"),
    "MT": ("MLT", "Malta", "Europe"), "NL": ("NLD", "Netherlands", "Europe"), "NO": ("NOR", "Norway", "Europe"),
    "PL": ("POL", "Poland", "Europe"), "PT": ("PRT", "Portugal", "Europe"), "RO": ("ROU", "Romania", "Europe"),
    "SE": ("SWE", "Sweden", "Europe"), "SI": ("SVN", "Slovenia", "Europe"), "SK": ("SVK", "Slovakia", "Europe"),
    "US": ("USA", "United States", "North America"),
    "JP": ("JPN", "Japan", "Asia"), "KR": ("KOR", "South Korea", "Asia"), "CN": ("CHN", "China", "Asia"),
    "HK": ("HKG", "Hong Kong", "Asia"),
    # D85: the SEC filers of the rest of the world; regions are continents (the Caribbean and Central America in
    # North America, the Middle East in Asia, as the UN's geoscheme)
    "GI": ("GIB", "Gibraltar", "Europe"),
    "CA": ("CAN", "Canada", "North America"), "MX": ("MEX", "Mexico", "North America"),
    "BM": ("BMU", "Bermuda", "North America"), "KY": ("CYM", "Cayman Islands", "North America"),
    "VG": ("VGB", "British Virgin Islands", "North America"), "BS": ("BHS", "Bahamas", "North America"),
    "PA": ("PAN", "Panama", "North America"), "CR": ("CRI", "Costa Rica", "North America"),
    "BR": ("BRA", "Brazil", "South America"), "CL": ("CHL", "Chile", "South America"),
    "CO": ("COL", "Colombia", "South America"), "PE": ("PER", "Peru", "South America"),
    "UY": ("URY", "Uruguay", "South America"),
    "TW": ("TWN", "Taiwan", "Asia"), "MO": ("MAC", "Macao", "Asia"), "SG": ("SGP", "Singapore", "Asia"),
    "MY": ("MYS", "Malaysia", "Asia"), "ID": ("IDN", "Indonesia", "Asia"), "TH": ("THA", "Thailand", "Asia"),
    "PH": ("PHL", "Philippines", "Asia"), "KH": ("KHM", "Cambodia", "Asia"), "IN": ("IND", "India", "Asia"),
    "KZ": ("KAZ", "Kazakhstan", "Asia"), "IL": ("ISR", "Israel", "Asia"), "AE": ("ARE", "United Arab Emirates", "Asia"),
    "JO": ("JOR", "Jordan", "Asia"),
    "ZA": ("ZAF", "South Africa", "Africa"),
    "AU": ("AUS", "Australia", "Oceania"), "MH": ("MHL", "Marshall Islands", "Oceania"),
}

DOCS = {
    "countries": ("Countries with companies in the database, with codes for joining macro data.", {
        "country": "Two-letter ISO 3166-1 code, as in companies.country.",
        "iso3": "Three-letter ISO 3166-1 code (World Bank, IMF).",
        "name": "Country name in English.",
        "region": "The continent: Europe, North America (with Central America and the Caribbean), South America, Asia (with the Middle East), Africa or Oceania."}),
    "companies": ("One row per company in the database.", {
        "company_id": "The company's ID: 'LEI:<LEI>' (European filings), 'CIK:<CIK>' (SEC filings), 'DART:<code>' (Korea) or 'EDINET:<code>' (Japan).",
        "canonical_id": "The ID to use for this company: a company filing in two places (Ericsson: European "
                        "filings and the SEC) or that moved its listing (Metlen) has two IDs with the same figures; "
                        "the one with the longest history is canonical. Rankings use canonical companies only.",
        "name": "Company name in English.",
        "country": "Two-letter country code (see countries).",
        "sector": "Sector, one scheme for all companies (Yahoo's names; GICS names of S&P 500 companies mapped to "
                  "them: Information Technology -> Technology, Financials -> Financial Services, Health Care -> "
                  "Healthcare, Consumer Discretionary -> Consumer Cyclical, Consumer Staples -> Consumer Defensive, "
                  "Materials -> Basic Materials); empty when unknown.",
        "sector_as_classified": "The sector as its source names it (GICS for S&P 500 companies, else Yahoo).",
        "industry": "Industry (Yahoo).",
        "ticker": "Yahoo Finance ticker of the company's main listing.",
        "source": "Where the figures come from: 'sec' (SEC filings), 'esef' (European ESEF reports), 'dart' (Korea, OpenDART) or 'edinet' (Japan, EDINET).",
        "is_bank": "True for banks: they report bank metrics (net interest income, loans, deposits), not revenue.",
        "reporting_currency": "Currency of the company's latest reported figures.",
        "trading_currency": "Currency of the share price.",
        "first_year": "First fiscal year with figures.",
        "last_year": "Latest fiscal year with figures.",
        "market_value": "Latest market value in EUR: the latest month-end price x the listing's own share count "
                        "(Yahoo, all classes, in the listing's units - right for ADRs and share classes too).",
        "market_value_date": "The day of that price.",
        "listed_shares": "Shares the main listing stands for, all share classes (Yahoo, latest). Against the reported "
                         "share count it shows whether price x shares is a market value: an ADR can stand for "
                         "several shares (Ryanair 2, Addex 120), so valuations are shown only where the two agree.",
        "per_share_withheld": "True when the company's EPS and share counts are left out: repeated reverse splits "
                              "left figures that cannot be put on one share basis (D83). Its statements are "
                              "complete."}),
    "aliases": ("Every name a company can be asked by: English and legal names, Yahoo's names, tickers, reviewed "
                "brand and former names (Inditex, Mytilineos); for matching a question to companies.", {
        "company_id": "The canonical company ID (see companies.canonical_id).",
        "alias": "The name as written.",
        "kind": "'name', 'filed_name', 'yahoo_name', 'ticker' or 'reviewed'."}),
    "metrics": ("The standard metrics every figure belongs to.", {
        "metric": "Metric code, as in figures.metric.",
        "label": "Metric name for display.",
        "kind": "'flow' (over a year: income, cash flow) or 'stock' (at the year end: balance sheet).",
        "unit_kind": "'currency', 'currency_per_share' (EPS) or 'shares'.",
        "applies_to": "Which companies report it (all, non-banks, banks).",
        "definition": "What the metric means and how definitions differ between companies."}),
    "figures": ("Every reported figure: one company, one fiscal year, one metric.", {
        "company_id": "The company (see companies).",
        "source": "'sec' (SEC filings), 'esef' (European ESEF reports), 'dart' (Korea, OpenDART) or 'edinet' (Japan, EDINET).",
        "fiscal_year": "The calendar year in which the fiscal year ends; a 52/53-week year ending on 1-7 January is "
                       "named after the year before, as companies name it (one period per company and year).",
        "fiscal_year_start": "First day of the fiscal year (a year before the end plus a day).",
        "fiscal_year_end": "Last day of the fiscal year.",
        "metric": "Metric code (see metrics).",
        "value": "The figure in the reported currency (or shares).",
        "currency": "Reported currency (ISO code); empty for share counts.",
        "value_eur": "The figure in EUR; empty for share counts and where no rate exists (see fx_rates).",
        "eur_rate": "Units of the reported currency per EUR used for value_eur.",
        "eur_rate_basis": "'fy_average' (flows, EPS), 'year_end' (stocks), 'eur' (already EUR), 'not_converted' (shares), 'no_rate'.",
        "restated": "True when a later report changed the figure (filing_id names the report value comes from).",
        "derived": "True when computed from other reported lines (e.g. liabilities = assets - equity).",
        "filing_id": "The report the value comes from (see filings): a later report's when its restated figure is the "
                     "one kept, else the company's own report for the year.",
        "filed": "Date that report was filed: the share basis of EPS and share counts (see split_factor).",
        "concept": "The line of the report the figure is (its XBRL concept, e.g. 'ifrs-full:Revenue'); "
                   "'derived:...' when computed from other lines.",
        "correction": "Empty when the figure is as reported; else what was corrected and why "
                      "(e.g. 'eps_in_pence_div100 (vs Yahoo)').",
        "split_factor": "Share splits since the report was filed, as one factor (1 for every metric but EPS and share "
                        "counts; spin-offs are not splits): share counts x split_factor and EPS / split_factor are on "
                        "today's share basis, comparable over years (Nvidia's 2023 EPS 1.76 was reported before its "
                        "10:1 split of 2024: 0.176 on today's basis). Prices on this basis: prices_monthly.close x "
                        "share_basis_factor (Yahoo's close is also adjusted for spin-offs).",
        "split_basis": "For EPS and share counts: 'filed' (split_factor counts the splits after the report was "
                       "filed) or 'year end' (after the fiscal year end: a split between the two, and the figure fits "
                       "the company's other years only on the basis before it, D83) or 'reviewed' (a report's own "
                       "basis date, proven from its figures: reference/share_basis.csv, D103). Empty for other metrics."}),
    "splits": ("Share splits, reverse splits and Yahoo's other price adjustments (spin-offs, ADS ratio changes), "
               "each with what it did to the price and to the number of shares (D82).", {
        "company_id": "The company (see companies).",
        "date": "The day the event took effect.",
        "ratio": "Yahoo's adjustment of the close for the event (4.0 = a 4-for-1 split; 0.1 = a 1-for-10 reverse "
                 "split; 2.084 = Abbott's AbbVie spin-off; 1 = a split Yahoo does not record).",
        "share_ratio": "New shares per old share (1 for a spin-off or an ADS ratio change: the shares did not change).",
        "kind": "'split' (the number of shares changed), 'adjustment' (a spin-off: the price only) or 'unit' (an "
                "ADS ratio change: the listing's unit, not the shares).",
        "basis": "'rule' (a ratio of whole numbers is a split, any other an adjustment), 'reviewed' "
                 "(reference/split_kinds.csv, with the filings' evidence) or 'reviewed, not in Yahoo'."}),
    "prices_monthly": ("Month-end closing share price, from usable daily prices only (D43).", {
        "company_id": "The company (see companies).",
        "ticker": "Yahoo Finance ticker.",
        "month": "First day of the month.",
        "price_date": "The last trading day of the month with a usable price.",
        "close": "Closing price in the trading currency (major units, e.g. GBP not pence).",
        "currency": "Trading currency.",
        "close_eur": "Closing price in EUR at that day's ECB rate (or the last one up to 10 days before).",
        "split_factor": "Yahoo's adjustments since the date as one factor (splits and spin-offs): close x split_factor "
                        "is the price as quoted on the day (close is adjusted, comparable over time).",
        "share_basis_factor": "close x share_basis_factor is the price per share on today's share basis, the basis "
                              "of EPS / figures.split_factor and shares x figures.split_factor: use it for price / "
                              "EPS and market values (1 unless a spin-off or a split Yahoo misses came later; see "
                              "splits)."}),
    "fx_rates": ("Daily exchange rates since 1999: the ECB's reference rates, and for the currencies the ECB does not "
                 "publish (Taiwan dollar, Peruvian sol, Chilean peso, Georgian lari, Kazakh tenge, Ukrainian hryvnia, "
                 "Egyptian pound, UAE dirham) the IMF's monthly rates or the Fed's daily Taiwan dollar rate, through "
                 "the ECB's USD rate of the day.", {
        "date": "Rate date (ECB working days; every day for the IMF's monthly rates, each carrying the month's average "
                "and its last day the end-of-month rate).",
        "currency": "ISO currency code.",
        "per_eur": "Units of the currency per 1 EUR (EUR/USD 1.08 means 1 EUR = 1.08 USD).",
        "source": "ECB, IMF or Fed H.10 (FRED)."}),
    "filings": ("Every report figures come from.", {
        "company_id": "The company (see companies).",
        "source": "'sec' (SEC filings), 'esef' (European ESEF reports), 'dart' (Korea, OpenDART) or 'edinet' (Japan, EDINET).",
        "filing_id": "Report ID: SEC accession number, filings.xbrl.org ID, 'DART-<receipt>' or 'EDINET-<document>'.",
        "form": "Report type (10-K, 20-F, ESEF annual report...).",
        "period_end": "End of the period the report covers.",
        "filed": "Date filed: the SEC's filing date; for ESEF the day filings.xbrl.org added the report, which can be "
                 "months or years after publication.",
        "published": "ESEF: the company's publication date where filings.xbrl.org has it (empty otherwise and for "
                     "the SEC). Figures take it as the report's date, and so its share basis.",
        "url": "Link to the report: the SEC filing index, or the report in filings.xbrl.org's viewer (its data "
               "where the viewer link is not known yet)."}),
    "company_years": ("One row per company and fiscal year: every currency metric in EUR (<metric>_eur), EPS and "
                      "shares on today's share basis, every ratio (pipeline/measures.py) and the market measures; "
                      "for rankings, screens, peer comparisons and group totals.", {
        "company_id": "The company (see companies).",
        "fiscal_year": "Fiscal year (see figures).",
        "fiscal_year_end": "Last day of the fiscal year.",
        "currency": "Reported currency of the year.",
        "eps_basic": "Basic EPS in the reported currency, on today's share basis.",
        "eps_diluted": "Diluted EPS in the reported currency, on today's share basis.",
        "shares": "Weighted average shares (basic), on today's share basis: as reported, or net income / EPS where the "
                  "report gives EPS only (most European reports).",
        "shares_source": "'reported', 'net income / EPS', 'net income / diluted EPS' (no basic EPS), or 'Yahoo at the "
                         "year end' (the reports give neither shares nor EPS: Yahoo's own count, the source of today's "
                         "market value; D103).",
        "price_date": "The day of the share price used for the market measures.",
        "market_value": "Market value in EUR at the fiscal year end: the split-adjusted month-end price nearest the year "
                        "end (within 10 days) x the year's shares on today's basis; only where the reported share count "
                        "agrees with the listing's (0.8-1.25x), the share count was stable around the year (0.8-1.25x "
                        "of the years before and after: no bulk issue or buyback) and price to book is within 0.02-200x.",
        "pe": "Price to earnings: market value / net income, both in the reported currency (a profit only; below 1 "
              "not shown).",
        "pb": "Price to book: market value / shareholders' equity (else total equity), positive equity only.",
        "ps": "Price to sales: market value / revenue.",
        "dividend_yield": "Dividends paid in the year / market value at its end (above 30% not shown: a special "
                          "payout or a wrong figure)."}),
}

DOCS |= macro_tables.DOCS

log = logging.getLogger("build_serving")


UNADJUSTED_BAND = 1.3      # a jump across a split within this factor of 1 / ratio: Yahoo left the history unadjusted


def unadjusted_splits(con: duckdb.DuckDBPyConnection) -> None:
    """Splits Yahoo did not adjust its price history for (D103: DIA's 1-for-1,000 of 2025-02-05, the close jumping from
    0.0167 to 17.20; ISU Specialty Chemical's 5-for-1 of 2024): the median close of the trading days 3-12 days before
    and after each split; an adjusted series barely moves, an unadjusted one jumps by 1 / ratio. Those splits go into
    prices_unadjusted, and the closes before them are put on the basis after, as Yahoo does for every other split
    (prices_monthly here; the daily path reads the same table). A small split (ratio within 0.67-1.5) is left alone:
    its jump cannot be told from a market move."""
    con.execute(f"""CREATE OR REPLACE TABLE prices_unadjusted AS
        WITH sp AS (SELECT company_id, date, ratio FROM splits WHERE kind = 'split' AND (ratio < 0.67 OR ratio > 1.5)),
             px AS (SELECT p.company_id, p.date::DATE AS date, p.close FROM src.prices_daily p
                    WHERE p.close > 0 AND p.company_id IN (SELECT company_id FROM sp)),
             j AS (SELECT sp.*,
                          (SELECT median(close) FROM px WHERE px.company_id = sp.company_id
                             AND px.date BETWEEN sp.date - 12 AND sp.date - 3) AS before,
                          (SELECT median(close) FROM px WHERE px.company_id = sp.company_id
                             AND px.date BETWEEN sp.date + 3 AND sp.date + 12) AS after
                   FROM sp)
        SELECT company_id, date, ratio, after / before AS jump FROM j
        WHERE before > 0 AND after > 0 AND abs(ln(after / before * ratio)) <= ln({UNADJUSTED_BAND})
        ORDER BY company_id, date""")
    n = con.execute("SELECT count(*), count(DISTINCT company_id) FROM prices_unadjusted").fetchone()
    log.info("splits Yahoo did not adjust its prices for: %d of %d companies (prices put on today's basis)", *n)


def shares_history(con: duckdb.DuckDBPyConnection) -> None:
    """Yahoo's share count over time (the full database's shares_outstanding), for the share check of each year (D103).
    A database without it gives an empty table: the check then falls back to the listing's count alone."""
    has = con.execute("SELECT count(*) FROM duckdb_tables() WHERE database_name = 'src' AND table_name = 'shares_outstanding'").fetchone()[0]
    con.execute("CREATE OR REPLACE TEMP TABLE shares_hist (company_id VARCHAR, date DATE, shares DOUBLE)")
    if has:
        con.execute("INSERT INTO shares_hist SELECT company_id, date::DATE, shares FROM src.shares_outstanding WHERE shares > 0")


def ads_ratios(con: duckdb.DuckDBPyConnection, path: Path = ADS_RATIOS) -> None:
    """Reviewed ADR ratios: the listing (and its price) is per depositary share, the report counts ordinary shares."""
    con.execute("CREATE OR REPLACE TEMP TABLE ads (company_id VARCHAR, ratio DOUBLE)")
    if path.exists():
        rv = pd.read_csv(path, dtype={"company_id": str}).dropna(subset=["company_id", "shares_per_ads"])
        rv = rv[rv.shares_per_ads.astype(float) > 0]
        con.executemany("INSERT INTO ads VALUES (?, ?)", [(c, float(r)) for c, r in zip(rv.company_id, rv.shares_per_ads)])


def valuation_withheld(con: duckdb.DuckDBPyConnection, path: Path = VALUATION_WITHHELD) -> None:
    """Reviewed company-years left without market measures: the share count behind them is not settled by any source
    (data quality over coverage). Columns: company_id, fiscal_year, reason."""
    con.execute("CREATE OR REPLACE TEMP TABLE withheld_years (company_id VARCHAR, fiscal_year INTEGER)")
    if path.exists():
        rv = pd.read_csv(path, dtype={"company_id": str}).dropna(subset=["company_id", "fiscal_year"])
        con.executemany("INSERT INTO withheld_years VALUES (?, ?)", [(c, int(y)) for c, y in zip(rv.company_id, rv.fiscal_year)])


def build_company_years(con: duckdb.DuckDBPyConnection) -> None:
    """company_years and companies.market_value from the tables already built (figures, prices, rates)."""
    cur_metrics = [m for m, u in con.execute("SELECT metric, unit_kind FROM metrics ORDER BY rowid").fetchall()
                   if u == "currency"]
    need = sorted({x for r in RATIOS.values() for x in (r.num, r.den)} | {"equity_parent", "revenue", "net_income",
                                                                         "total_equity", "dividends_paid"})
    eur = ",\n".join(f"max(value_eur) FILTER (WHERE metric = '{m}') AS {m}_eur" for m in cur_metrics)
    rep = ",\n".join(f"max(value) FILTER (WHERE metric = '{m}') AS r_{m}" for m in need)
    lo, hi = SHARES_AGREE
    con.execute(f"""CREATE TEMP TABLE w AS
        SELECT company_id, fiscal_year, any_value(fiscal_year_end) AS fiscal_year_end,
               any_value(currency) FILTER (WHERE currency IS NOT NULL) AS currency,
               {eur},
               max(value / split_factor) FILTER (WHERE metric = 'eps_basic') AS eps_basic,
               max(value / split_factor) FILTER (WHERE metric = 'eps_diluted') AS eps_diluted,
               max(value * split_factor) FILTER (WHERE metric = 'shares_weighted_basic') AS shares,
               {rep}
        FROM figures GROUP BY 1, 2""")
    # most European reports give EPS but no share count: the average shares follow from net income / EPS (the EPS
    # numerator), on today's basis as the EPS is; the same guards below then apply to them
    con.execute("ALTER TABLE w ADD COLUMN shares_source VARCHAR")
    con.execute("UPDATE w SET shares_source = 'reported' WHERE shares > 0")
    con.execute("""UPDATE w SET shares = r_net_income / eps_basic, shares_source = 'net income / EPS'
                   WHERE shares IS NULL AND eps_basic <> 0 AND r_net_income / eps_basic > 0""")
    # D103: no basic EPS (a US filer reporting it per share class, which the SEC's data leaves out: Tyson): diluted EPS,
    # within a few per cent of basic, gives the count the same way
    con.execute("""UPDATE w SET shares = r_net_income / eps_diluted, shares_source = 'net income / diluted EPS'
                   WHERE shares IS NULL AND eps_diluted <> 0 AND r_net_income / eps_diluted > 0""")
    # a derived count off both neighbours that agree with each other is the EPS's doing, not the shares' (a small EPS
    # rounded to two decimals, EPS after hybrid coupons: Engie 2022 216m / 0.06 = 3.6bn against 2.5bn): not shown
    con.execute(f"""UPDATE w SET shares = NULL, shares_source = NULL FROM (
        SELECT company_id, fiscal_year FROM (
            SELECT company_id, fiscal_year, shares, shares_source,
                   lag(shares) OVER s AS prev, lead(shares) OVER s AS next
            FROM w WHERE shares > 0 WINDOW s AS (PARTITION BY company_id ORDER BY fiscal_year))
        WHERE shares_source IN ('net income / EPS', 'net income / diluted EPS') AND next / prev BETWEEN 0.9 AND 1.11
          AND abs(ln(shares / prev)) > ln({SHARES_STABLE[1]})) x
        WHERE w.company_id = x.company_id AND w.fiscal_year = x.fiscal_year""")
    # optional inputs (D103): tests and old databases may lack them
    con.execute("CREATE TEMP TABLE IF NOT EXISTS shares_hist (company_id VARCHAR, date DATE, shares DOUBLE)")
    con.execute("CREATE TEMP TABLE IF NOT EXISTS ads (company_id VARCHAR, ratio DOUBLE)")
    con.execute("CREATE TEMP TABLE IF NOT EXISTS withheld_years (company_id VARCHAR, fiscal_year INTEGER)")
    con.execute("""CREATE TEMP TABLE IF NOT EXISTS prices_yearend (company_id VARCHAR, price_date DATE, close_eur DOUBLE,
                   share_basis_factor DOUBLE)""")
    has_splits = con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'splits' AND NOT temporary").fetchone()[0]
    # D103, the last fallback: a company whose reports give neither shares nor EPS (Visa's per-class EPS is not in the
    # SEC's data; Iberdrola tags only continuing-operations EPS; Mediobanca none): Yahoo's own count at the year end,
    # on today's basis, the source today's market value already uses. Never within HISTORY_DAYS of a split (the count
    # lags it), never for an ADR; labelled, and it must pass the stability guard (Yahoo's count never confirms itself).
    after_y = ("coalesce((SELECT product(s.share_ratio) FROM splits s WHERE s.company_id = x.company_id AND s.date > x.date), 1.0)"
               if has_splits else "1.0")
    near_y = (f"""AND NOT EXISTS (SELECT 1 FROM splits s WHERE s.company_id = x.company_id AND s.share_ratio <> 1
                                  AND s.date BETWEEN x.date - {HISTORY_DAYS} AND x.date + {HISTORY_DAYS})""" if has_splits else "")
    con.execute(f"""UPDATE w SET shares = y.sh, shares_source = 'Yahoo at the year end' FROM (
        SELECT company_id, fiscal_year, sh FROM (
            SELECT w.company_id, w.fiscal_year, x.shares * {after_y} AS sh,
                   row_number() OVER (PARTITION BY w.company_id, w.fiscal_year
                                      ORDER BY abs(date_diff('day', x.date, w.fiscal_year_end)), x.date) AS k
            FROM w JOIN shares_hist x ON x.company_id = w.company_id
                 AND x.date BETWEEN w.fiscal_year_end - {HISTORY_DAYS} AND w.fiscal_year_end + {HISTORY_DAYS}
            WHERE w.shares IS NULL AND w.company_id NOT IN (SELECT company_id FROM ads) {near_y}
              -- only a company whose reports give no count in any year: Yahoo's count beside reported ones can be one
              -- share class only (Bradesco: 7.4bn for 11.2bn) and makes reported years look unstable
              AND w.company_id NOT IN (SELECT company_id FROM w WHERE shares > 0))
        WHERE k = 1 AND sh > 0) y
        WHERE w.company_id = y.company_id AND w.fiscal_year = y.fiscal_year AND w.shares IS NULL""")
    # whose share count is a market value's: the latest shares against the listing's (an ADR's listing counts depositary
    # shares, each standing for `ratio` ordinary ones)
    # the latest count from the reports; Yahoo's only for a company whose reports give none (D103: a Yahoo count of a
    # later year must not take an ADR's or a company's reported years out: Bradesco 2020, Apollo 2018)
    con.execute(f"""CREATE TEMP TABLE shares_ok AS
        SELECT c.company_id FROM companies c
        JOIN (SELECT company_id,
                     coalesce(arg_max(shares, fiscal_year) FILTER (WHERE shares_source <> 'Yahoo at the year end'),
                              arg_max(shares, fiscal_year)) AS shares
              FROM w WHERE shares > 0 GROUP BY 1) s USING (company_id)
        LEFT JOIN ads a USING (company_id)
        WHERE c.listed_shares > 0 AND s.shares / (c.listed_shares * coalesce(a.ratio, 1.0)) BETWEEN {lo} AND {hi}""")
    # or, year by year, against Yahoo's own count at that year end on today's basis (D103: the listing's count of today
    # fails every company that issued, merged or split since; 681 had no valuations at all). Not for ADRs: Yahoo's
    # history counts depositary shares, whose unit may have changed.
    after = ("coalesce((SELECT product(s.share_ratio) FROM splits s WHERE s.company_id = h.company_id AND s.date > h.date), 1.0)"
             if has_splits else "1.0")
    # Yahoo's count lags a split (D103: Polestar's 1-for-30 of 2025-12-09 beside a year-end count still on the old basis,
    # EUR 50bn for 0.4bn): no year whose count is read within HISTORY_DAYS of a split
    near_split = (f"""AND NOT EXISTS (SELECT 1 FROM splits s WHERE s.company_id = h.company_id AND s.share_ratio <> 1
                                      AND s.date BETWEEN h.date - {HISTORY_DAYS} AND h.date + {HISTORY_DAYS})"""
                  if has_splits else "")
    con.execute(f"""CREATE TEMP TABLE year_ok AS
        WITH h AS (SELECT w.company_id, w.fiscal_year, w.shares, x.shares AS yahoo, x.date
                   FROM w JOIN shares_hist x ON x.company_id = w.company_id
                        AND x.date BETWEEN w.fiscal_year_end - {HISTORY_DAYS} AND w.fiscal_year_end + {HISTORY_DAYS}
                   WHERE w.shares > 0 AND w.company_id NOT IN (SELECT company_id FROM ads)
                     AND w.shares_source <> 'Yahoo at the year end'      -- Yahoo's count never confirms itself
                   QUALIFY row_number() OVER (PARTITION BY w.company_id, w.fiscal_year
                                              ORDER BY abs(date_diff('day', x.date, w.fiscal_year_end)), x.date) = 1)
        SELECT h.company_id, h.fiscal_year FROM h
        WHERE h.shares / (h.yahoo * {after}) BETWEEN {lo} AND {hi} {near_split}""")
    s_lo, s_hi = SHARES_STABLE
    con.execute(f"""CREATE TEMP TABLE stable AS
        WITH s AS (SELECT company_id, fiscal_year, shares,
                          lag(shares) OVER (PARTITION BY company_id ORDER BY fiscal_year) AS prev,
                          lead(shares) OVER (PARTITION BY company_id ORDER BY fiscal_year) AS next
                   FROM w WHERE shares > 0)
        SELECT company_id, fiscal_year FROM s
        WHERE (prev IS NULL OR shares / prev BETWEEN {s_lo} AND {s_hi})
          AND (next IS NULL OR next / shares BETWEEN {s_lo} AND {s_hi})""")
    con.execute(f"""CREATE TEMP TABLE mv AS
        WITH px AS (SELECT w.company_id, w.fiscal_year, w.currency, m.price_date,
                           -- the price per share on today's share basis, the basis of w.shares (D82); an ADR's price
                           -- is per depositary share: per ordinary share it is divided by the ratio (D103)
                           m.close_eur * m.share_basis_factor / coalesce(a.ratio, 1.0) AS close_eur
                    -- the month-end price nearest the year end (D66); a daily close only where no month end is within
                    -- the window (D104), so the values D66 gives are unchanged
                    FROM w JOIN (SELECT company_id, price_date, close_eur, share_basis_factor, 0 AS pick FROM prices_monthly
                                 UNION ALL
                                 SELECT company_id, price_date, close_eur, share_basis_factor, 1 AS pick FROM prices_yearend) m
                         ON m.company_id = w.company_id
                         AND m.price_date BETWEEN w.fiscal_year_end - {PRICE_DAYS} AND w.fiscal_year_end + {PRICE_DAYS}
                    LEFT JOIN ads a ON a.company_id = w.company_id
                    QUALIFY row_number() OVER (PARTITION BY w.company_id, w.fiscal_year
                                               ORDER BY m.pick, abs(date_diff('day', m.price_date, w.fiscal_year_end)),
                                                        m.price_date) = 1),
             rated AS (SELECT px.*, CASE WHEN px.currency = 'EUR' THEN 1.0 ELSE r.per_eur END AS rate
                       FROM px ASOF LEFT JOIN fx_rates r ON r.currency = px.currency AND r.date <= px.price_date)
        SELECT w.company_id, w.fiscal_year, rated.price_date,
               rated.close_eur * w.shares AS mv_eur, rated.close_eur * w.shares * rated.rate AS mv_rep,
               w.r_net_income, coalesce(w.r_equity_parent, w.r_total_equity) AS r_equity, w.r_revenue, w.r_dividends_paid
        FROM w JOIN rated USING (company_id, fiscal_year)
        WHERE w.shares > 0 AND rated.rate IS NOT NULL AND rated.close_eur > 0
          AND NOT EXISTS (SELECT 1 FROM withheld_years k WHERE k.company_id = w.company_id AND k.fiscal_year = w.fiscal_year)
          -- the average count stands for the year-end one: stable against both neighbouring years, or Yahoo's own count
          -- at the year end agrees with it (D103: what the stability guard infers, measured; a merger or listing year
          -- no longer takes every year out: Smurfit Westrock, Reddit)
          AND (EXISTS (SELECT 1 FROM stable k WHERE k.company_id = w.company_id AND k.fiscal_year = w.fiscal_year)
               OR EXISTS (SELECT 1 FROM year_ok k WHERE k.company_id = w.company_id AND k.fiscal_year = w.fiscal_year))
          AND (w.company_id IN (SELECT company_id FROM shares_ok)
               OR EXISTS (SELECT 1 FROM year_ok k WHERE k.company_id = w.company_id AND k.fiscal_year = w.fiscal_year))""")
    con.execute(f"""CREATE TABLE company_years AS
        WITH m AS (SELECT *, CASE WHEN r_equity > 0 THEN mv_rep / r_equity END AS pb_raw FROM mv)
        SELECT w.company_id, w.fiscal_year, w.fiscal_year_end, w.currency,
               {", ".join(f"w.{c}_eur" for c in cur_metrics)},
               w.eps_basic, w.eps_diluted, w.shares, w.shares_source,
               {", ".join(f"{ratio_sql(n, 'w.r_' + r.num, 'w.r_' + r.den)} AS {n}" for n, r in RATIOS.items())},
               m.price_date,
               CASE WHEN ok THEN m.mv_eur END AS market_value,
               CASE WHEN ok AND m.r_net_income > 0 AND m.mv_rep / m.r_net_income >= {PE_MIN}
                    THEN m.mv_rep / m.r_net_income END AS pe,
               CASE WHEN ok THEN m.pb_raw END AS pb,
               CASE WHEN ok AND m.r_revenue > 0 THEN m.mv_rep / m.r_revenue END AS ps,
               CASE WHEN ok AND m.r_dividends_paid >= 0 AND m.r_dividends_paid / m.mv_rep <= {YIELD_MAX}
                    THEN m.r_dividends_paid / m.mv_rep END AS dividend_yield
        FROM w LEFT JOIN (SELECT *, (pb_raw IS NULL OR pb_raw BETWEEN {PB_RANGE[0]} AND {PB_RANGE[1]}) AS ok FROM m) m
             USING (company_id, fiscal_year)
        ORDER BY 1, 2""")
    for c in cur_metrics:
        label = con.execute(f"SELECT label FROM metrics WHERE metric = '{c}'").fetchone()[0]
        con.execute(f"COMMENT ON COLUMN company_years.{c}_eur IS {_q(label + ' in EUR (see figures.value_eur).')}")
    for n, r in RATIOS.items():
        con.execute(f"COMMENT ON COLUMN company_years.{n} IS "
                    f"{_q(f'{r.label}: {r.num} / {r.den}, the same year reported figures' + (' (positive denominator only)' if r.positive_den else ''))}")
    # the latest market value: the latest month-end price x the listing's own share count (same units as the price)
    con.execute("ALTER TABLE companies ADD COLUMN market_value DOUBLE")
    con.execute("ALTER TABLE companies ADD COLUMN market_value_date DATE")
    con.execute("""UPDATE companies SET market_value = x.mv, market_value_date = x.price_date FROM (
        SELECT c.company_id, p.close_eur * c.listed_shares AS mv, p.price_date
        FROM companies c
        JOIN (SELECT company_id, arg_max(close_eur, price_date) AS close_eur, max(price_date) AS price_date
              FROM prices_monthly WHERE close_eur > 0 GROUP BY 1) p USING (company_id)
        WHERE c.listed_shares > 0) x
        WHERE companies.company_id = x.company_id""")
    assert set(MARKET) == {"market_value", "pe", "pb", "ps", "dividend_yield"}


PER_SHARE = ("eps_basic", "eps_diluted", "shares_weighted_basic")
BASIS_FIT = 1.5     # a reading fits the company's other years within this factor; the other must be off by more


def resolve_share_basis(con: duckdb.DuckDBPyConnection) -> None:
    """The share basis of a per-share figure when a split falls between its fiscal year end and its filed date (D83).
    The filed date cannot say then: ESEF's is the day filings.xbrl.org added the report, often months or years
    after the accounts were authorised (Novo Nordisk's 2020 EPS 18.05, 'filed' 2023-11-15, is on the basis before its
    2:1 split of 2023), and a later report can repeat a comparative unrestated (Aena's 2024 EPS in its FY2025
    report). Two readings: splits after the filed date (the rule) or after the year end. The year end is taken only
    when its implied share count (shares, or net income / EPS) fits the company's unambiguous years within 1-3
    years by BASIS_FIT and the rule's does not; every per-share figure of that report and year then follows."""
    con.execute("ALTER TABLE figures ADD COLUMN split_basis VARCHAR")
    con.execute(f"UPDATE figures SET split_basis = 'filed' WHERE metric IN {PER_SHARE}")
    con.execute(f"""CREATE TEMP TABLE basis AS
        WITH ps AS (SELECT f.company_id, f.fiscal_year, f.metric, f.value, f.filing_id, f.split_factor AS k_filed,
                           coalesce((SELECT product(s.share_ratio) FROM splits s WHERE s.company_id = f.company_id
                                     AND s.date > f.fiscal_year_end), 1.0) AS k_end
                    FROM figures f WHERE f.metric IN {PER_SHARE} AND f.value <> 0),
             ni AS (SELECT company_id, fiscal_year, value AS ni FROM figures WHERE metric = 'net_income'),
             sh AS (SELECT ps.*, abs(k_end / k_filed - 1) > 1e-9 AS ambiguous,
                           CASE WHEN metric = 'shares_weighted_basic' THEN value * k_filed ELSE ni * k_filed / value END AS sh_filed,
                           CASE WHEN metric = 'shares_weighted_basic' THEN value * k_end ELSE ni * k_end / value END AS sh_end
                    FROM ps LEFT JOIN ni USING (company_id, fiscal_year)),
             ref AS (SELECT company_id, fiscal_year, median(sh_filed) AS ref FROM sh
                     WHERE NOT ambiguous AND sh_filed > 0 GROUP BY 1, 2),
             near AS (SELECT a.company_id, a.fiscal_year, a.metric, a.filing_id, a.k_end, a.sh_filed, a.sh_end,
                             median(r.ref) AS ref
                      FROM sh a JOIN ref r ON r.company_id = a.company_id AND abs(r.fiscal_year - a.fiscal_year) BETWEEN 1 AND 3
                      WHERE a.ambiguous GROUP BY ALL)
        SELECT DISTINCT company_id, fiscal_year, filing_id FROM near
        WHERE sh_filed > 0 AND sh_end > 0 AND ref > 0
          AND abs(ln(sh_end / ref)) <= ln({BASIS_FIT})
          AND abs(ln(sh_filed / ref)) - abs(ln(sh_end / ref)) >= ln({BASIS_FIT})""")
    con.execute(f"""UPDATE figures SET split_basis = 'year end',
                       split_factor = coalesce((SELECT product(s.share_ratio) FROM splits s
                                                WHERE s.company_id = figures.company_id
                                                  AND s.date > figures.fiscal_year_end), 1.0)
                    FROM basis b
                    WHERE figures.company_id = b.company_id AND figures.fiscal_year = b.fiscal_year
                      AND figures.filing_id = b.filing_id AND figures.metric IN {PER_SHARE}""")
    n = con.execute("SELECT count(*), count(DISTINCT company_id) FROM figures WHERE split_basis = 'year end'").fetchone()
    log.info("share basis from the year end, not the filed date: %d figures of %d companies", *n)


def reviewed_share_basis(con: duckdb.DuckDBPyConnection, path: Path = SHARE_BASIS) -> None:
    """A report whose per-share figures are on the share basis of another date than either reading of D83 gives,
    proven from its own figures (D103: Banca Transilvania's FY2022 report prints EPS 0.3402 = 2,404m / 7.07bn shares,
    the count before the 1-for-10 consolidation of 2022-08-16, which came before its year end; the year-end price,
    about 20 lei, and Yahoo's own EPS are on the new basis). The printed figure stays as filed; only its factor to
    today's basis counts the events after basis_date. Columns: filing_id, basis_date, evidence."""
    if not path.exists():
        return
    rv = pd.read_csv(path, dtype=str).dropna(subset=["filing_id", "basis_date"])
    if rv.empty:
        return
    con.execute("CREATE OR REPLACE TEMP TABLE share_basis_rv (filing_id VARCHAR, basis_date VARCHAR)")
    con.executemany("INSERT INTO share_basis_rv VALUES (?, ?)", list(rv[["filing_id", "basis_date"]].itertuples(index=False)))
    con.execute(f"""UPDATE figures SET split_basis = 'reviewed',
                       split_factor = coalesce((SELECT product(s.share_ratio) FROM splits s
                                                WHERE s.company_id = figures.company_id
                                                  AND s.date > CAST(b.basis_date AS DATE)), 1.0)
                    FROM share_basis_rv b
                    WHERE figures.filing_id = b.filing_id AND figures.metric IN {PER_SHARE}""")
    con.execute("DROP TABLE share_basis_rv")
    n = con.execute("SELECT count(*) FROM figures WHERE split_basis = 'reviewed'").fetchone()[0]
    log.info("share basis reviewed (reference/share_basis.csv): %d figures", n)


WITHHOLD_SPREAD = 100    # a share count on today's basis that spans more than this cannot be one basis
WITHHOLD_OFF = 3         # reported shares against net income / EPS of the same year


def withhold_per_share(con: duckdb.DuckDBPyConnection) -> None:
    """EPS and share counts left out for companies whose per-share figures cannot be put on one basis (D83): two
    or more reverse splits within our years and either a share count on today's basis spanning more than
    WITHHOLD_SPREAD times or a year whose reported shares and net income / EPS differ by more than WITHHOLD_OFF times
    (Top Ships, 12 reverse splits; Biodexa, 9). Their statements stay; the full database keeps the per-share
    figures as filed. Recorded in companies.per_share_withheld."""
    con.execute(f"""CREATE TEMP TABLE per_share_withheld AS
        WITH first AS (SELECT company_id, min(filed) AS f0 FROM figures WHERE metric IN {PER_SHARE} GROUP BY 1),
             rs AS (SELECT s.company_id FROM splits s JOIN first USING (company_id)
                    WHERE s.kind = 'split' AND s.share_ratio < 1 AND s.date > first.f0 GROUP BY 1 HAVING count(*) >= 2),
             y AS (SELECT company_id, fiscal_year,
                          max(value * split_factor) FILTER (WHERE metric = 'shares_weighted_basic') AS rep,
                          max(value) FILTER (WHERE metric = 'net_income')
                            / max(value / split_factor) FILTER (WHERE metric = 'eps_basic') AS impl
                   FROM figures GROUP BY 1, 2),
             t AS (SELECT company_id, coalesce(rep, CASE WHEN impl > 0 THEN impl END) AS sh, rep, impl FROM y),
             m AS (SELECT company_id, max(sh) / min(sh) AS spread,
                          count(*) FILTER (WHERE rep > 0 AND impl > 0 AND abs(ln(rep / impl)) > ln({WITHHOLD_OFF})) AS off
                   FROM t WHERE sh > 0 GROUP BY 1)
        SELECT company_id FROM rs JOIN m USING (company_id) WHERE m.spread > {WITHHOLD_SPREAD} OR m.off >= 1""")
    n = con.execute(f"""SELECT count(*) FROM figures WHERE metric IN {PER_SHARE}
                        AND company_id IN (SELECT company_id FROM per_share_withheld)""").fetchone()[0]
    con.execute(f"""DELETE FROM figures WHERE metric IN {PER_SHARE}
                    AND company_id IN (SELECT company_id FROM per_share_withheld)""")
    log.info("per-share figures withheld: %d companies, %d figures",
             con.execute("SELECT count(*) FROM per_share_withheld").fetchone()[0], n)


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def canonical_ids(companies: pd.DataFrame, years: pd.Series, pairs: list[tuple[str, str]]) -> dict:
    """company_id -> canonical ID. Linked IDs form one company; the canonical one has the most years of figures,
    then European filings (the home market), then the smaller ID: always the same choice."""
    parent = {c: c for c in companies.company_id}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b in pairs:
        if a in parent and b in parent:
            parent[find(a)] = find(b)
    src = dict(zip(companies.company_id, companies.financials_source))
    groups: dict = {}
    for c in parent:
        groups.setdefault(find(c), []).append(c)
    out = {}
    for members in groups.values():
        best = sorted(members, key=lambda c: (-int(years.get(c, 0)), src.get(c) != "esef", c))[0]
        out.update({c: best for c in members})
    return out


def listed_shares(companies: pd.DataFrame, yahoo: Path) -> pd.DataFrame:
    """Yahoo's share count of each company's main listing: implied (all classes) where given, else outstanding."""
    rows = []
    for c in companies.itertuples():
        if isinstance(c.yf_ticker, str) and c.yf_ticker:
            info = (read_yahoo(yahoo, c.yf_ticker) or {}).get("info") or {}
            n = info.get("impliedSharesOutstanding") or info.get("sharesOutstanding")
            if isinstance(n, (int, float)) and n > 0:
                rows.append((c.company_id, float(n)))
    return pd.DataFrame(rows, columns=["company_id", "listed_shares"])


def alias_rows(companies: pd.DataFrame, filed: pd.DataFrame, canon: dict, reviewed: pd.DataFrame | None,
               yahoo: Path) -> pd.DataFrame:
    rows = []
    for c in companies.itertuples():
        cid = canon[c.company_id]
        rows.append((cid, c.name, "name"))
        if isinstance(c.yf_ticker, str) and c.yf_ticker:
            rows.append((cid, c.yf_ticker, "ticker"))
            y = read_yahoo(yahoo, c.yf_ticker) or {}
            for k in ("shortName", "longName"):
                v = (y.get("info") or {}).get(k)
                if isinstance(v, str) and v.strip():
                    rows.append((cid, v.strip(), "yahoo_name"))
    for f in filed.itertuples():
        if isinstance(f.name_as_filed, str) and f.company_id in canon:
            rows.append((canon[f.company_id], f.name_as_filed, "filed_name"))
    if reviewed is not None and len(reviewed):
        by_ticker = dict(zip(companies.yf_ticker, companies.company_id))
        for r in reviewed.itertuples():
            if r.yf_ticker in by_ticker:
                rows.append((canon[by_ticker[r.yf_ticker]], r.alias, "reviewed"))
    a = pd.DataFrame(rows, columns=["company_id", "alias", "kind"]).dropna()
    return a[a.alias.str.strip() != ""].drop_duplicates()


def _missing_by_company(con: duckdb.DuckDBPyConnection, missing: Path) -> pd.DataFrame | None:
    """reference/missing_splits.csv (by Yahoo ticker) as rows per company."""
    if not missing.exists():
        return None
    m = pd.read_csv(missing, dtype=str)
    if m.empty:
        return None
    tick = con.execute("SELECT company_id, yf_ticker FROM src.companies WHERE yf_ticker IS NOT NULL").df()
    out = m.merge(tick, on="yf_ticker")
    lost = set(m.yf_ticker) - set(out.yf_ticker)
    if lost:
        log.warning("missing_splits: no company with ticker %s", sorted(lost))
    return out[["company_id", "date", "ratio"]]


def build(source: Path = SOURCE, out: Path = OUT, metrics: Path = METRICS, cross_listings: Path = CROSS_LISTINGS,
          aliases: Path = ALIASES, links: Path = LINKS, yahoo: Path = YAHOO, split_kinds: Path = SPLIT_KINDS,
          missing_splits: Path = paths.MISSING_SPLITS) -> dict:
    tmp = out.with_suffix(".building.duckdb")
    tmp.unlink(missing_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(tmp))
    try:
        con.execute("SET memory_limit='1GB'; SET threads=2;")
        con.execute(f"ATTACH {_q(str(source))} AS src (READ_ONLY)")
        rows = [(k, *v) for k, v in COUNTRIES.items()]
        con.execute("CREATE TABLE countries (country VARCHAR, iso3 VARCHAR, name VARCHAR, region VARCHAR)")
        con.executemany("INSERT INTO countries VALUES (?, ?, ?, ?)", rows)
        con.execute(f"CREATE TABLE metrics AS SELECT metric, label, kind, unit_kind, applies_to, definition "
                    f"FROM read_csv({_q(str(metrics))}, all_varchar=true)")
        # rates with EUR itself (1.0 on every ECB day), for one join path
        con.execute("""CREATE TEMP TABLE r AS
            SELECT date::DATE AS date, currency, per_eur FROM src.fx_rates
            UNION ALL SELECT DISTINCT date::DATE, 'EUR', 1.0 FROM src.fx_rates""")
        con.execute(f"""CREATE TEMP TABLE f AS
            SELECT x.company_id, x.source,
                   CASE WHEN month(x.fiscal_year_end::DATE) = 1 AND day(x.fiscal_year_end::DATE) <= {EARLY_JANUARY}
                        THEN year(x.fiscal_year_end::DATE) - 1 ELSE year(x.fiscal_year_end::DATE) END AS fiscal_year,
                   x.fiscal_year_end::DATE AS fy_end,
                   (x.fiscal_year_end::DATE - INTERVAL 1 YEAR + INTERVAL 1 DAY)::DATE AS fy_start,
                   x.metric, x.value, x.restated, x.derived,
                   CASE WHEN x.value = x.value_latest AND x.value IS DISTINCT FROM x.value_reported
                        THEN x.filing_id_latest ELSE x.filing_id END AS filing_id,
                   CASE WHEN x.value = x.value_latest AND x.value IS DISTINCT FROM x.value_reported
                        THEN coalesce(l.filed, x.filed) ELSE x.filed END::DATE AS filed,
                   x.concept, coalesce(x.correction, '') AS correction, m.kind, m.unit_kind,
                   CASE WHEN m.unit_kind = 'shares' THEN NULL ELSE split_part(x.unit, '/', 1) END AS currency
            FROM src.financials x JOIN metrics m USING (metric)
            LEFT JOIN (SELECT filing_id, any_value(filed) AS filed FROM src.filings GROUP BY 1) l
                   ON l.filing_id = x.filing_id_latest""")
        src_cols = {r[0] for r in con.execute("SELECT column_name FROM duckdb_columns() WHERE database_name = 'src' "
                                              "AND table_name = 'filings'").fetchall()}
        if "published" in src_cols:
            # an ESEF report's 'filed' is the day filings.xbrl.org added it; the company's publication date, where the
            # site has it, is the report's real date and so its share basis (D83: Aena's FY2020 report published
            # 2021-02-24, added 2026-10-20)
            con.execute("""UPDATE f SET filed = p.published FROM (
                               SELECT filing_id, any_value(published) AS published FROM src.filings
                               WHERE published IS NOT NULL GROUP BY 1) p
                           WHERE f.filing_id = p.filing_id AND p.published < f.filed AND p.published > f.fy_end""")
        # one period per company and fiscal year: a company that moved its year end has two periods in one year -
        # keep the later if it reports income (a full year), else the earlier (the later is a short transition period)
        con.execute("""CREATE TEMP TABLE drop_ends AS
            WITH p AS (SELECT company_id, fiscal_year, fy_end,
                              bool_or(metric IN ('revenue', 'net_income', 'net_interest_income')) AS has_income
                       FROM f GROUP BY 1, 2, 3)
            SELECT company_id, fy_end FROM p
            QUALIFY row_number() OVER (PARTITION BY company_id, fiscal_year ORDER BY has_income DESC, fy_end DESC) > 1""")
        con.execute("DELETE FROM f WHERE EXISTS (SELECT 1 FROM drop_ends d WHERE d.company_id = f.company_id AND d.fy_end = f.fy_end)")
        yahoo_events = con.execute("""SELECT DISTINCT company_id, date::DATE AS date, split_ratio AS ratio
                                      FROM src.prices_daily WHERE split_ratio > 0 AND split_ratio <> 1""").df()
        sp = classify(yahoo_events, pd.read_csv(split_kinds, dtype=str) if split_kinds.exists() else None,
                      _missing_by_company(con, missing_splits))
        log.info("splits: %s", sp.groupby(["kind", "basis"]).size().to_dict())
        con.register("sp", sp)
        con.execute("""CREATE TABLE splits AS SELECT company_id, date::DATE AS date, ratio, share_ratio, kind, basis
                       FROM sp ORDER BY company_id, date""")
        con.unregister("sp")
        g = RATE_GAP_DAYS
        # flows and per-share figures: the average over the fiscal year, only when rates cover the whole year
        con.execute(f"""CREATE TEMP TABLE avg_rate AS
            WITH p AS (SELECT DISTINCT currency, fy_start, fy_end FROM f
                       WHERE kind = 'flow' AND unit_kind <> 'shares' AND currency <> 'EUR')
            SELECT p.currency, p.fy_start, p.fy_end, avg(r.per_eur) AS per_eur
            FROM p JOIN r ON r.currency = p.currency AND r.date BETWEEN p.fy_start AND p.fy_end
            GROUP BY 1, 2, 3
            HAVING min(r.date) <= p.fy_start + {g} AND max(r.date) >= p.fy_end - {g}""")
        # stocks: the rate on the year end, or the last ECB day up to RATE_GAP_DAYS before
        con.execute(f"""CREATE TEMP TABLE end_rate AS
            WITH p AS (SELECT DISTINCT currency, fy_end FROM f WHERE kind = 'stock' AND currency <> 'EUR')
            SELECT p.currency, p.fy_end, r.per_eur
            FROM p ASOF JOIN r ON r.currency = p.currency AND r.date <= p.fy_end
            WHERE r.date >= p.fy_end - {g}""")
        con.execute("""CREATE TABLE figures AS
            SELECT f.company_id, f.source, f.fiscal_year, f.fy_start AS fiscal_year_start, f.fy_end AS fiscal_year_end,
                   f.metric, f.value, f.currency,
                   CASE WHEN f.unit_kind = 'shares' THEN NULL
                        WHEN f.currency = 'EUR' THEN f.value
                        ELSE f.value / coalesce(a.per_eur, e.per_eur) END AS value_eur,
                   CASE WHEN f.unit_kind = 'shares' THEN NULL WHEN f.currency = 'EUR' THEN 1.0
                        ELSE coalesce(a.per_eur, e.per_eur) END AS eur_rate,
                   CASE WHEN f.unit_kind = 'shares' THEN 'not_converted'
                        WHEN f.currency = 'EUR' THEN 'eur'
                        WHEN a.per_eur IS NOT NULL THEN 'fy_average'
                        WHEN e.per_eur IS NOT NULL THEN 'year_end'
                        ELSE 'no_rate' END AS eur_rate_basis,
                   f.restated, f.derived, f.filing_id, f.filed, f.concept, f.correction,
                   CASE WHEN f.unit_kind IN ('shares', 'currency_per_share')
                        THEN coalesce((SELECT product(s.share_ratio) FROM splits s WHERE s.company_id = f.company_id
                                       AND s.date > f.filed), 1.0)
                        ELSE 1.0 END AS split_factor
            FROM f
            LEFT JOIN avg_rate a ON f.kind = 'flow' AND a.currency = f.currency AND a.fy_start = f.fy_start AND a.fy_end = f.fy_end
            LEFT JOIN end_rate e ON f.kind = 'stock' AND e.currency = f.currency AND e.fy_end = f.fy_end""")
        resolve_share_basis(con)
        reviewed_share_basis(con)
        withhold_per_share(con)
        con.execute("""CREATE TABLE companies AS
            WITH cov AS (SELECT b.company_id, y.first_year, y.last_year, b.is_bank
                         FROM (SELECT company_id, bool_or(is_bank) AS is_bank FROM src.financials GROUP BY 1) b
                         LEFT JOIN (SELECT company_id, min(fiscal_year) AS first_year, max(fiscal_year) AS last_year
                                    FROM figures GROUP BY 1) y USING (company_id)),
                 cur AS (SELECT company_id, arg_max(split_part(unit, '/', 1), fiscal_year_end) AS reporting_currency
                         FROM src.financials WHERE metric = 'total_assets' GROUP BY 1)
            SELECT c.company_id, c.name, c.country,
                   CASE c.sector WHEN 'Information Technology' THEN 'Technology' WHEN 'Financials' THEN 'Financial Services'
                        WHEN 'Health Care' THEN 'Healthcare' WHEN 'Consumer Discretionary' THEN 'Consumer Cyclical'
                        WHEN 'Consumer Staples' THEN 'Consumer Defensive' WHEN 'Materials' THEN 'Basic Materials'
                        WHEN '' THEN NULL ELSE c.sector END AS sector,
                   nullif(c.sector, '') AS sector_as_classified, c.industry, c.yf_ticker AS ticker,
                   c.financials_source AS source, coalesce(cov.is_bank, false) AS is_bank,
                   cur.reporting_currency, c.trading_currency, cov.first_year, cov.last_year
            FROM src.companies c LEFT JOIN cov USING (company_id) LEFT JOIN cur USING (company_id)""")
        # one company, one canonical ID (cross-listings found by the pipeline; reviewed links)
        comp = con.execute("SELECT company_id, name, yf_ticker, financials_source FROM src.companies").df()
        years = con.execute("SELECT company_id, count(DISTINCT fiscal_year) AS n FROM src.financials GROUP BY 1").df()
        pairs = []
        if cross_listings.exists():
            x = pd.read_csv(cross_listings, dtype=str)
            pairs += [(r.sec_company_id, r.esef_company_id) for r in x.itertuples() if str(r.ambiguous) != "True"]
        if links.exists():
            pairs += [(r.company_id, r.same_as) for r in pd.read_csv(links, dtype=str).itertuples()]
        canon = canonical_ids(comp, years.set_index("company_id").n, pairs)
        cmap = pd.DataFrame(list(canon.items()), columns=["company_id", "canonical_id"])
        con.register("cmap", cmap)
        con.execute("ALTER TABLE companies ADD COLUMN canonical_id VARCHAR")
        con.execute("UPDATE companies SET canonical_id = cmap.canonical_id FROM cmap WHERE companies.company_id = cmap.company_id")
        ls = listed_shares(comp, yahoo)
        con.register("ls", ls)
        con.execute("ALTER TABLE companies ADD COLUMN listed_shares DOUBLE")
        con.execute("UPDATE companies SET listed_shares = ls.listed_shares FROM ls WHERE companies.company_id = ls.company_id")
        con.execute("ALTER TABLE companies ADD COLUMN per_share_withheld BOOLEAN")
        con.execute("UPDATE companies SET per_share_withheld = company_id IN (SELECT company_id FROM per_share_withheld)")
        con.unregister("ls")
        filed = con.execute("SELECT company_id, name_as_filed FROM src.company_identifiers").df()
        al = alias_rows(comp, filed, canon, pd.read_csv(aliases, dtype=str) if aliases.exists() else None, yahoo)
        con.register("al", al)
        con.execute("CREATE TABLE aliases AS SELECT company_id, alias, kind FROM al")
        con.unregister("al")
        con.unregister("cmap")
        unadjusted_splits(con)
        con.execute("""CREATE TABLE prices_monthly AS
            WITH u AS (SELECT p.company_id, p.yf_ticker, p.date::DATE AS date,
                              -- a split Yahoo did not adjust its history for: the closes before it on the basis after (D103)
                              p.close * coalesce((SELECT product(1.0 / x.ratio) FROM prices_unadjusted x
                                                  WHERE x.company_id = p.company_id AND x.date > p.date::DATE), 1.0) AS close,
                              p.currency
                       FROM src.prices_daily p JOIN src.companies c USING (company_id)
                       WHERE p.quality_flag = '' AND c.link_basis <> 'unconfirmed' AND p.close IS NOT NULL),
                 last AS (SELECT * FROM u
                          QUALIFY row_number() OVER (PARTITION BY company_id, date_trunc('month', date) ORDER BY date DESC) = 1)
            SELECT l.company_id, l.yf_ticker AS ticker, date_trunc('month', l.date)::DATE AS month, l.date AS price_date,
                   l.close, l.currency,
                   CASE WHEN l.currency = 'EUR' THEN l.close
                        WHEN r.date >= l.date - 10 THEN l.close / r.per_eur END AS close_eur,
                   coalesce((SELECT product(s.ratio) FROM splits s
                             WHERE s.company_id = l.company_id AND s.date > l.date), 1.0) AS split_factor,
                   coalesce((SELECT product(CASE WHEN s.kind = 'unit' THEN 1.0 ELSE s.ratio / s.share_ratio END)
                             FROM splits s WHERE s.company_id = l.company_id AND s.date > l.date), 1.0)
                     AS share_basis_factor
            FROM last l ASOF LEFT JOIN r ON r.currency = l.currency AND r.date <= l.date""")
        # D104: the daily closes near each fiscal year end, made as prices_monthly is: a year ending mid-month (ABF's
        # Saturday in September, a 52-53-week year) is 15 days from any month end, so a month-end price alone left it
        # without a valuation (66 companies on 2026-11-29)
        con.execute(f"""CREATE TEMP TABLE prices_yearend AS
            WITH e AS (SELECT DISTINCT company_id, fiscal_year_end FROM figures),
                 u AS (SELECT DISTINCT p.company_id, p.date::DATE AS date,
                              p.close * coalesce((SELECT product(1.0 / x.ratio) FROM prices_unadjusted x
                                                  WHERE x.company_id = p.company_id AND x.date > p.date::DATE), 1.0) AS close,
                              p.currency
                       FROM src.prices_daily p JOIN src.companies c USING (company_id)
                       JOIN e ON e.company_id = p.company_id
                            AND p.date::DATE BETWEEN e.fiscal_year_end - {PRICE_DAYS} AND e.fiscal_year_end + {PRICE_DAYS}
                       WHERE p.quality_flag = '' AND c.link_basis <> 'unconfirmed' AND p.close IS NOT NULL)
            SELECT u.company_id, u.date AS price_date,
                   CASE WHEN u.currency = 'EUR' THEN u.close WHEN r.date >= u.date - 10 THEN u.close / r.per_eur END AS close_eur,
                   coalesce((SELECT product(CASE WHEN s.kind = 'unit' THEN 1.0 ELSE s.ratio / s.share_ratio END)
                             FROM splits s WHERE s.company_id = u.company_id AND s.date > u.date), 1.0) AS share_basis_factor
            FROM u ASOF LEFT JOIN r ON r.currency = u.currency AND r.date <= u.date""")
        fx_cols = {c for c, in con.execute("SELECT column_name FROM duckdb_columns() WHERE database_name = 'src' "
                                           "AND table_name = 'fx_rates'").fetchall()}
        src_label = "source" if "source" in fx_cols else "'ECB' AS source"     # a database built before D88: all ECB
        con.execute(f"CREATE TABLE fx_rates AS SELECT date::DATE AS date, currency, per_eur, {src_label} FROM src.fx_rates")
        # ESEF: the report itself in filings.xbrl.org's viewer where the filing list gave its link, else its data
        link = ("coalesce(viewer_url, url)" if "viewer_url" in src_cols else "url")
        published = ("CASE WHEN published < filed THEN published END" if "published" in src_cols else "NULL")
        con.execute(f"""CREATE TABLE filings AS SELECT company_id, source, filing_id, form, period_end::DATE AS period_end,
                       filed::DATE AS filed, ({published})::DATE AS published,
                       CASE WHEN source = 'sec' AND TRY_CAST(split_part(company_id, ':', 2) AS BIGINT) IS NOT NULL
                            THEN 'https://www.sec.gov/Archives/edgar/data/'
                                 || CAST(TRY_CAST(split_part(company_id, ':', 2) AS BIGINT) AS VARCHAR) || '/'
                                 || replace(filing_id, '-', '') || '/' || filing_id || '-index.htm'
                            WHEN {link} LIKE '/%' THEN 'https://filings.xbrl.org' || {link} ELSE {link} END AS url
                       FROM src.filings""")
        shares_history(con)
        ads_ratios(con)
        valuation_withheld(con)
        build_company_years(con)
        macro_tables.copy_to_serving(con)
        for table, (text, cols) in DOCS.items():
            con.execute(f"COMMENT ON TABLE {table} IS {_q(text)}")
            for col, c_text in cols.items():
                con.execute(f"COMMENT ON COLUMN {table}.{col} IS {_q(c_text)}")
        counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in DOCS}
        con.execute("DETACH src")
        con.close()
    except BaseException:
        con.close()
        tmp.unlink(missing_ok=True)
        raise
    try:
        tmp.replace(out)                     # only a complete build replaces the serving database
    except OSError:                          # the database is open elsewhere (a running app on Windows): no leftovers
        tmp.unlink(missing_ok=True)
        raise
    return counts


def main() -> int:
    logs.setup()
    counts = build()
    log.info("done: %s -> %s (%.0f MB)", counts, OUT, OUT.stat().st_size / 2**20)
    return 0


if __name__ == "__main__":
    sys.exit(main())
