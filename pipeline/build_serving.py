"""The serving database the agent and the app query (D65, D66): data/serving.duckdb, built from the full
database (read-only) after every build_db. Small enough to download at the app's start (~100-200 MB) and
query locally; the raw facts and daily prices stay in the full database (read per question later).

Tables (each table and column carries a description inside the database, read by the model as its schema):
  countries       ISO codes, name and region of every country with companies (for joins with macro data)
  companies       one row per company: names, country, sector, ticker, reporting currency, years covered
  metrics         the 23 standard metrics: label, flow or stock, unit kind, definition
  figures         every figure with its value in the reported currency AND in EUR, the rate and its basis
  prices_monthly  month-end closing price (usable prices only, D43) and its EUR value
  fx_rates        the ECB's daily rates (units of a currency per EUR), for conversion to other currencies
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

from pipeline import logs, paths
from pipeline.yahoo_files import read_yahoo

SOURCE = paths.DB
OUT = Path("data/serving.duckdb")          # not in paths.py: that file is a build rule (D51)
METRICS = paths.METRIC_DEFINITIONS
CROSS_LISTINGS = paths.CROSS_LISTINGS
ALIASES = Path("reference/company_aliases.csv")      # reviewed brand and former names, by ticker
LINKS = Path("reference/company_links.csv")          # reviewed same-company links the pipeline does not detect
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
}

DOCS = {
    "countries": ("Countries with companies in the database, with codes for joining macro data.", {
        "country": "Two-letter ISO 3166-1 code, as in companies.country.",
        "iso3": "Three-letter ISO 3166-1 code (World Bank, IMF).",
        "name": "Country name in English.",
        "region": "Europe, North America or Asia."}),
    "companies": ("One row per company in the database.", {
        "company_id": "The company's ID: 'LEI:<LEI>' (European filings) or 'CIK:<CIK>' (SEC filings).",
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
        "source": "Where the figures come from: 'sec' (SEC filings) or 'esef' (European ESEF reports).",
        "is_bank": "True for banks: they report bank metrics (net interest income, loans, deposits), not revenue.",
        "reporting_currency": "Currency of the company's latest reported figures.",
        "trading_currency": "Currency of the share price.",
        "first_year": "First fiscal year with figures.",
        "last_year": "Latest fiscal year with figures."}),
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
        "source": "'sec' or 'esef'.",
        "fiscal_year": "The calendar year in which the fiscal year ends.",
        "fiscal_year_start": "First day of the fiscal year (a year before the end plus a day).",
        "fiscal_year_end": "Last day of the fiscal year.",
        "metric": "Metric code (see metrics).",
        "value": "The figure in the reported currency (or shares).",
        "currency": "Reported currency (ISO code); empty for share counts.",
        "value_eur": "The figure in EUR; empty for share counts and where no ECB rate exists.",
        "eur_rate": "Units of the reported currency per EUR used for value_eur.",
        "eur_rate_basis": "'fy_average' (flows, EPS), 'year_end' (stocks), 'eur' (already EUR), 'not_converted' (shares), 'no_rate'.",
        "restated": "True when a later report changed the figure; value is the latest report's figure.",
        "derived": "True when computed from other reported lines (e.g. liabilities = assets - equity).",
        "filing_id": "The report the figure comes from (see filings).",
        "filed": "Date the report was filed."}),
    "prices_monthly": ("Month-end closing share price, from usable daily prices only (D43).", {
        "company_id": "The company (see companies).",
        "ticker": "Yahoo Finance ticker.",
        "month": "First day of the month.",
        "price_date": "The last trading day of the month with a usable price.",
        "close": "Closing price in the trading currency (major units, e.g. GBP not pence).",
        "currency": "Trading currency.",
        "close_eur": "Closing price in EUR at that day's ECB rate (or the last one up to 10 days before)."}),
    "fx_rates": ("The ECB's daily reference rates since 1999.", {
        "date": "Rate date (ECB working days).",
        "currency": "ISO currency code.",
        "per_eur": "Units of the currency per 1 EUR (EUR/USD 1.08 means 1 EUR = 1.08 USD)."}),
    "filings": ("Every report figures come from.", {
        "company_id": "The company (see companies).",
        "source": "'sec' or 'esef'.",
        "filing_id": "Report ID: SEC accession number or filings.xbrl.org ID.",
        "form": "Report type (10-K, 20-F, ESEF annual report...).",
        "period_end": "End of the period the report covers.",
        "filed": "Date filed.",
        "url": "Link to the report."}),
}

log = logging.getLogger("build_serving")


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


def build(source: Path = SOURCE, out: Path = OUT, metrics: Path = METRICS, cross_listings: Path = CROSS_LISTINGS,
          aliases: Path = ALIASES, links: Path = LINKS, yahoo: Path = YAHOO) -> dict:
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
        con.execute("""CREATE TEMP TABLE f AS
            SELECT x.company_id, x.source, x.fiscal_year, x.fiscal_year_end::DATE AS fy_end,
                   (x.fiscal_year_end::DATE - INTERVAL 1 YEAR + INTERVAL 1 DAY)::DATE AS fy_start,
                   x.metric, x.value, x.restated, x.derived, x.filing_id, x.filed::DATE AS filed,
                   m.kind, m.unit_kind,
                   CASE WHEN m.unit_kind = 'shares' THEN NULL ELSE split_part(x.unit, '/', 1) END AS currency
            FROM src.financials x JOIN metrics m USING (metric)""")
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
                   f.restated, f.derived, f.filing_id, f.filed
            FROM f
            LEFT JOIN avg_rate a ON f.kind = 'flow' AND a.currency = f.currency AND a.fy_start = f.fy_start AND a.fy_end = f.fy_end
            LEFT JOIN end_rate e ON f.kind = 'stock' AND e.currency = f.currency AND e.fy_end = f.fy_end""")
        con.execute("""CREATE TABLE companies AS
            WITH cov AS (SELECT company_id, min(fiscal_year) AS first_year, max(fiscal_year) AS last_year,
                                bool_or(is_bank) AS is_bank FROM src.financials GROUP BY 1),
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
        filed = con.execute("SELECT company_id, name_as_filed FROM src.company_identifiers").df()
        al = alias_rows(comp, filed, canon, pd.read_csv(aliases, dtype=str) if aliases.exists() else None, yahoo)
        con.register("al", al)
        con.execute("CREATE TABLE aliases AS SELECT company_id, alias, kind FROM al")
        con.unregister("al")
        con.unregister("cmap")
        con.execute("""CREATE TABLE prices_monthly AS
            WITH u AS (SELECT p.company_id, p.yf_ticker, p.date::DATE AS date, p.close, p.currency
                       FROM src.prices_daily p JOIN src.companies c USING (company_id)
                       WHERE p.quality_flag = '' AND c.link_basis <> 'unconfirmed' AND p.close IS NOT NULL),
                 last AS (SELECT * FROM u
                          QUALIFY row_number() OVER (PARTITION BY company_id, date_trunc('month', date) ORDER BY date DESC) = 1)
            SELECT l.company_id, l.yf_ticker AS ticker, date_trunc('month', l.date)::DATE AS month, l.date AS price_date,
                   l.close, l.currency,
                   CASE WHEN l.currency = 'EUR' THEN l.close
                        WHEN r.date >= l.date - 10 THEN l.close / r.per_eur END AS close_eur
            FROM last l ASOF LEFT JOIN r ON r.currency = l.currency AND r.date <= l.date""")
        con.execute("CREATE TABLE fx_rates AS SELECT date::DATE AS date, currency, per_eur FROM src.fx_rates")
        con.execute("""CREATE TABLE filings AS SELECT company_id, source, filing_id, form, period_end::DATE AS period_end,
                       filed::DATE AS filed, url FROM src.filings""")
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
    tmp.replace(out)                         # only a complete build replaces the serving database
    return counts


def main() -> int:
    logs.setup()
    counts = build()
    log.info("done: %s -> %s (%.0f MB)", counts, OUT, OUT.stat().st_size / 2**20)
    return 0


if __name__ == "__main__":
    sys.exit(main())
