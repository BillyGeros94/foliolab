"""Build the DuckDB database from the processed, checked data (raw layer + reference + market).

Tables
  companies            one row per company: English name, country, group, ticker, link_status (D19), link_basis (D43)
  company_identifiers  every LEI / CIK of a company, with the years it filed under each (D17)
  filings              every report used (ESEF annual reports; SEC filings with their form)
  facts                every numeric fact as reported: taxonomy, concept, period, unit, value
                       (+ dimensions for European segment breakdowns)
  financials           standard metrics per company and fiscal year (D23, D28, D29): value,
                       value_reported, value_latest, tag used, filing, every correction
  financials_issues    every finding of pipeline/check_financials.py
  financials_withheld  figures left out of `financials` because they fail an error check (D34),
                       with the finding
  fx_rates             ECB reference rates, units per EUR
  prices_daily         daily prices in major currency units with a quality_flag ('' = usable, D21)
  shares_outstanding   share counts from Yahoo (2015+)
  data_issues          every finding of pipeline/checks.py
  link_verification    the D19 result per company
  build_info           when and from what the database was built
Views
  coverage             first/last fiscal year per company and source, number of years
  prices_usable        prices with quality_flag = '' for companies whose link is confirmed (link_basis, D43)

Run from the repo root:  python -m pipeline.build_db  ->  data/finance.duckdb
DuckDB reads the Parquet files directly, with a memory limit for the 4 GB laptop.
"""

import json
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd

from pipeline import logs, paths
from pipeline.companies import ticker_from_stem
from pipeline.yahoo_files import read_yahoo

DB = paths.DB
EU_UNIVERSE = paths.UNIVERSE
SEC_UNIVERSE = paths.SEC_UNIVERSE
ESEF_MANIFEST = paths.ESEF_MANIFEST
SEC_FACTS = f"{paths.SEC_FACTS.as_posix()}/*.parquet"
PRICES = f"{paths.PRICES.as_posix()}/*.parquet"
SHARES = paths.RAW_PRICES
YAHOO = paths.YAHOO_INFO
EXCLUDED = paths.EXCLUDED_COMPANIES
GLEIF = paths.GLEIF_INFO
LINKS = paths.LINK_VERIFICATION
FINANCIALS = paths.FINANCIALS
FIN_ISSUES = paths.FINANCIALS_ISSUES
ISSUES = paths.ISSUES
FX_ZIP = paths.FX_ZIP
GREEK_CYRILLIC = re.compile(r"[Ͱ-ϿЀ-ӿ]")

log = logging.getLogger("build_db")


def english_name(*candidates) -> str | None:
    """First candidate written in Latin script (D15)."""
    for c in candidates:
        if isinstance(c, str) and c.strip() and not GREEK_CYRILLIC.search(c):
            return c.strip()
    return None


def yahoo_info(ticker: str) -> dict:
    y = read_yahoo(YAHOO, ticker)
    return y["info"] if y is not None else {}


REVIEWED_LINKS = paths.REVIEWED_LINKS


def link_basis(status: str | None, matched_by: str | None, reviewed: bool) -> str:
    """How a ticker is known to be the company (D43). Prices are used only when the link is
    confirmed: by the figures (Yahoo's statements agree with the filings), by identifiers (the
    ticker is a listing of the company's own ISIN, a reviewed override, or SEC's CIK-to-ticker
    list), or by a recorded review. A mismatch is never confirmed by identifiers alone."""
    if status in ("verified", "close"):
        return "figures"
    if reviewed:
        return "reviewed"
    if status != "mismatch" and matched_by in ("isin", "override", "sec"):
        return "identifiers"
    return "unconfirmed"


def companies_frames() -> tuple[pd.DataFrame, pd.DataFrame]:
    gleif = pd.read_csv(GLEIF, dtype=str).groupby("lei").alt_name.apply(list).to_dict() if GLEIF.exists() else {}
    links = pd.read_csv(LINKS, dtype=str).set_index("yf_ticker") if LINKS.exists() else pd.DataFrame()
    reviewed = set(pd.read_csv(REVIEWED_LINKS, dtype=str).yf_ticker) if REVIEWED_LINKS.exists() else set()
    comp, ids = [], []

    eu = pd.read_csv(EU_UNIVERSE, dtype=str)
    for ticker, g in eu.groupby("yf_ticker"):
        g = g.sort_values("first_period")
        info = yahoo_info(ticker)
        cid = "LEI:" + g.lei.iloc[0]
        name = english_name(g.listing_name.iloc[0], info.get("longName"), *[n for lei in g.lei for n in gleif.get(lei, [])])
        comp.append({"company_id": cid, "name": name, "country": g.country.iloc[0], "universe_group": g.group.iloc[0],
                     "financials_source": "esef", "yf_ticker": ticker, "trading_currency": info.get("currency") or g.currency.iloc[0],
                     "financial_currency_yahoo": info.get("financialCurrency"), "sector": info.get("sector"), "industry": info.get("industry"),
                     "market_cap_eur_at_universe_build": pd.to_numeric(g.market_cap_eur, errors="coerce").max(),
                     "link_status": links.status.get(ticker) if len(links) else None,
                     "link_basis": link_basis(links.status.get(ticker) if len(links) else None, g.status.iloc[0], ticker in reviewed)})
        for r in g.itertuples():
            ids.append({"company_id": cid, "id_type": "LEI", "id_value": r.lei, "first_period": r.first_period, "last_period": r.last_period,
                        "name_as_filed": r.filing_name})

    sec = pd.read_csv(SEC_UNIVERSE, dtype=str)
    sec = sec[sec.excluded.isna()]
    for ticker, g in sec.groupby("yf_ticker"):
        cur = g[g.predecessor_of.isna()].iloc[0]
        info = yahoo_info(ticker)
        cid = "CIK:" + cur.cik
        comp.append({"company_id": cid, "name": english_name(cur["name"], info.get("longName")), "country": cur.country,
                     "universe_group": cur.group, "financials_source": "sec", "yf_ticker": ticker,
                     "trading_currency": info.get("currency"), "financial_currency_yahoo": info.get("financialCurrency"),
                     "sector": cur.sector if isinstance(cur.sector, str) else info.get("sector"), "industry": info.get("industry"),
                     "market_cap_eur_at_universe_build": None,
                     "link_status": links.status.get(ticker) if len(links) else None,
                     "link_basis": link_basis(links.status.get(ticker) if len(links) else None, "sec", ticker in reviewed)})
        for r in g.itertuples():
            ids.append({"company_id": cid, "id_type": "CIK", "id_value": r.cik, "first_period": None, "last_period": None,
                        "name_as_filed": r.name})
    comp, ids = pd.DataFrame(comp), pd.DataFrame(ids)
    # reviewed exclusions (D32): obscure small companies whose figures cannot be made right
    if EXCLUDED.exists():
        out = set(pd.read_csv(EXCLUDED, dtype=str).company_id)
        comp, ids = comp[~comp.company_id.isin(out)], ids[~ids.company_id.isin(out)]
    return comp.reset_index(drop=True), ids.reset_index(drop=True)


def split_failing(fin: pd.DataFrame, issues: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Figures with an error-level finding are left out of the database; the company and its other
    figures stay (D34). An EPS error withholds basic and diluted EPS of that year: both come from
    the same tags of the same filing."""
    err = issues[issues.severity == "error"][["company_id", "fiscal_year_end", "metric", "check", "detail"]].astype(str)
    eps = err[err.metric == "eps_basic"].assign(metric="eps_diluted")
    err = pd.concat([err, eps]).drop_duplicates(["company_id", "fiscal_year_end", "metric"])
    key = fin.assign(fiscal_year_end=fin.fiscal_year_end.astype(str).str[:10])
    m = key.merge(err, on=["company_id", "fiscal_year_end", "metric"], how="left", indicator=True)
    hit = (m["_merge"] == "both").to_numpy()
    # a figure shown from a wrong set of accounts keeps the original from its own year's report (D37)
    fallback = hit & (m["check"] == "wrong_accounts").to_numpy()
    if {"value_reported", "filing_id"} <= set(fin.columns):
        fallback &= fin.value_reported.notna().to_numpy()             & (fin.filing_id.astype(str).to_numpy() != m["detail"].str.extract(r"report (\S+):")[0].to_numpy())
    else:
        fallback &= False
    kept = fin[~hit | fallback].copy()
    fb = fallback[~hit | fallback]
    if fb.any():
        kept.loc[fb, "value"] = kept.loc[fb, "value_reported"]
        kept.loc[fb, "correction"] = kept.loc[fb, "correction"].fillna("").map(
            lambda c: (c + "; " if c else "") + "later report holds parent-only accounts: original shown")
    hit = hit & ~fallback
    withheld = fin[hit].assign(check=m.loc[hit, "check"].to_numpy(), detail=m.loc[hit, "detail"].to_numpy())
    return kept, withheld


def fx_long() -> pd.DataFrame:
    import zipfile
    z = zipfile.ZipFile(FX_ZIP)
    fx = pd.read_csv(z.open(z.namelist()[0]))
    fx.columns = [c.strip() for c in fx.columns]
    long = fx.melt(id_vars="Date", var_name="currency", value_name="per_eur")
    long["per_eur"] = pd.to_numeric(long.per_eur, errors="coerce")
    long = long.dropna(subset=["per_eur"])
    long["date"] = pd.to_datetime(long.Date).dt.date
    return long[["date", "currency", "per_eur"]]


def esef_index_links(index_dir: Path | None = None) -> pd.DataFrame:
    """fxo_id -> the human-readable viewer link and the publication date, from the cached filing lists
    (fetch_esef_universe). Lists cached before 2026-11-21 lack both: empty until the next refresh."""
    index_dir = index_dir or paths.ESEF_INDEX
    rows = []
    for p in sorted(Path(index_dir).glob("*.json")):
        for f in json.loads(p.read_text(encoding="utf-8")):
            rows.append((f["fxo_id"], f.get("viewer_url"), f.get("published")))
    d = pd.DataFrame(rows, columns=["fxo_id", "viewer_url", "published"], dtype=object)
    return d.drop_duplicates("fxo_id", keep="first")


def main() -> int:
    logs.setup()
    tmp = DB.with_suffix(".building.duckdb")
    tmp.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp))
    con.execute("SET memory_limit='1GB'; SET threads=2; SET preserve_insertion_order=false;")
    con.execute(f"SET temp_directory='{paths.DUCKDB_TMP.as_posix()}'")

    companies, identifiers = companies_frames()
    assert companies.company_id.is_unique, "duplicate company_id"
    bad_names = companies[companies.name.isna() | companies.name.fillna("").str.contains(GREEK_CYRILLIC)]
    assert bad_names.empty, f"non-English names: {bad_names.yf_ticker.tolist()[:10]}"
    con.register("c", companies); con.execute("CREATE TABLE companies AS SELECT * FROM c")
    con.register("i", identifiers); con.execute("CREATE TABLE company_identifiers AS SELECT * FROM i")
    lei_map = identifiers[identifiers.id_type == "LEI"][["company_id", "id_value"]].rename(columns={"id_value": "lei"})
    con.register("lei_map", lei_map)
    log.info("companies: %d (%s)", len(companies), companies.financials_source.value_counts().to_dict())

    # European filings and facts
    m = pd.read_csv(ESEF_MANIFEST, dtype=str)
    # annual reports only, ONE per company-year: review_esef_reports marks the older of two
    # reports for the same year 'duplicate' (de-duplicating by file order could keep the wrong one)
    m = m[(m.status == "ok") & (m.annual_check == "annual")].copy()
    dup = m[m.duplicated(["lei", "period_end"], keep=False)]
    assert dup.empty, f"two annual reports for one year (run review_esef_reports): {dup[['yf_ticker', 'period_end']].values[:5].tolist()}"
    m["file"] = m.file.str.replace("\\", "/", regex=False)
    # reviewed reports with every fact dated a year early (reference/esef_date_shifts.csv, D31)
    m["date_shift"] = pd.to_numeric(m.get("facts_shift_years"), errors="coerce").fillna(0).astype(int) if "facts_shift_years" in m else 0
    con.register("m", m)
    con.register("ix", esef_index_links())
    con.execute("""CREATE TABLE filings AS
        SELECT l.company_id, 'esef' AS source, m.fxo_id AS filing_id, m.lei AS filer_id, 'annual report (ESEF)' AS form,
               CAST(m.period_end AS DATE) AS period_end, CAST(m.date_added AS TIMESTAMP) AS filed, m.json_url AS url,
               m.annual_check, m.filing_country, ix.viewer_url, TRY_CAST(ix.published AS DATE) AS published
        FROM m JOIN lei_map l ON l.lei = m.lei LEFT JOIN ix ON ix.fxo_id = m.fxo_id""")
    con.execute(f"""CREATE TABLE facts AS
        SELECT l.company_id, 'esef' AS source, m.fxo_id AS filing_id,
               split_part(f.concept, ':', 1) AS taxonomy, split_part(f.concept, ':', 2) AS concept,
               f.period_type, CAST(CAST(f.start AS DATE) + to_years(m.date_shift) AS DATE) AS start_date,
               CAST(CAST(f."end" AS DATE) + to_years(m.date_shift) AS DATE) AS end_date,
               regexp_replace(f.unit, '^iso4217:', '') AS unit, f.value, NULLIF(f.dimensions, '') AS dimensions,
               NULL::INTEGER AS fy, NULL::VARCHAR AS fp, 'annual report (ESEF)' AS form, CAST(m.date_added AS DATE) AS filed
        FROM read_parquet([{",".join(repr(p) for p in m.file)}], filename = true) f
        JOIN m ON replace(f.filename, '\\', '/') = m.file
        JOIN lei_map l ON l.lei = m.lei
        WHERE m.annual_check = 'annual'""")
    log.info("ESEF facts loaded")

    # SEC facts and filings
    cik_map = identifiers[identifiers.id_type == "CIK"][["company_id", "id_value"]].rename(columns={"id_value": "cik"})
    con.register("cik_map", cik_map)
    con.execute(f"""INSERT INTO facts
        SELECT k.company_id, 'sec', f.accn, f.taxonomy, f.concept,
               CASE WHEN f.start IS NULL THEN 'instant' ELSE 'duration' END, f.start, f."end",
               regexp_replace(f.unit, '^iso4217:', ''), f.value, NULL, f.fy, f.fp, f.form, f.filed
        FROM read_parquet('{SEC_FACTS}', union_by_name = true) f JOIN cik_map k ON k.cik = f.cik""")
    con.execute("""INSERT INTO filings
        SELECT company_id, 'sec', filing_id, split_part(company_id, ':', 2), any_value(form), max(end_date), any_value(filed),
               NULL, NULL, NULL, NULL, NULL
        FROM facts WHERE source = 'sec' GROUP BY company_id, filing_id""")
    log.info("SEC facts loaded")

    # Reference and market data
    con.register("fx", fx_long()); con.execute("CREATE TABLE fx_rates AS SELECT * FROM fx")
    con.execute(f"""CREATE TABLE prices_daily AS
        SELECT c.company_id, p.yf_ticker, CAST(p.date AS DATE) AS date, p.open, p.high, p.low, p.close, p.adj_close,
               p.volume, p.dividend, p.split_ratio, p.currency, p.quality_flag
        FROM read_parquet('{PRICES}', union_by_name = true) p JOIN companies c ON c.yf_ticker = p.yf_ticker""")
    shares = []
    for f in SHARES.glob("*_shares.parquet"):
        s = pd.read_parquet(f).reset_index()
        s["yf_ticker"] = ticker_from_stem(f.stem[:-7])
        shares.append(s)
    if shares:
        sh = pd.concat(shares)
        sh["date"] = pd.to_datetime(sh["date"]).dt.date
        con.register("sh", sh)
        con.execute("""CREATE TABLE shares_outstanding AS
            SELECT c.company_id, sh.yf_ticker, sh.date, sh.shares, 'yahoo' AS source FROM sh JOIN companies c USING (yf_ticker)""")
    if FINANCIALS.exists():
        fin = pd.read_parquet(FINANCIALS)
        issues = pd.read_csv(FIN_ISSUES, dtype=str) if FIN_ISSUES.exists() else pd.DataFrame(
            columns=["company_id", "fiscal_year_end", "metric", "check", "severity", "detail"])
        kept, withheld = split_failing(fin, issues)
        con.register("fin_kept", kept); con.register("fin_withheld", withheld)
        con.execute("""CREATE TABLE financials AS
            SELECT f.*, c.name, c.country, c.yf_ticker FROM fin_kept f JOIN companies c USING (company_id)""")
        con.execute("""CREATE TABLE financials_withheld AS
            SELECT f.*, c.name, c.country, c.yf_ticker FROM fin_withheld f JOIN companies c USING (company_id)""")
        log.info("financials: %d figures kept, %d withheld by error checks (D34)", len(kept), len(withheld))
        # D45: a company enters the database with its first year of figures (new listings without an
        # annual report yet, filers with only half-year reports on filings.xbrl.org): no empty rows
        empty = [c for c, in con.execute("SELECT company_id FROM companies WHERE company_id NOT IN (SELECT DISTINCT company_id FROM financials)").fetchall()]
        if empty:
            for t in ("companies", "company_identifiers", "prices_daily", "filings", "facts"):
                if con.execute(f"SELECT count(*) FROM information_schema.tables WHERE table_name = '{t}'").fetchone()[0]:
                    con.execute(f"DELETE FROM {t} WHERE company_id IN (SELECT unnest(?))", [empty])
            log.info("D45: %d companies without any year of figures left out until their first annual report: %s", len(empty), empty)
    for path, table in [(ISSUES, "data_issues"), (LINKS, "link_verification"), (FIN_ISSUES, "financials_issues")]:
        if path.exists():
            con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv_auto('{path.as_posix()}', all_varchar=true)")

    con.execute("""CREATE VIEW coverage AS
        SELECT company_id, source, min(year(period_end)) AS first_year, max(year(period_end)) AS last_year,
               count(DISTINCT year(period_end)) AS years
        FROM filings WHERE form IN ('annual report (ESEF)', '10-K', '10-K/A', '20-F', '20-F/A', '40-F')
        GROUP BY company_id, source""")
    con.execute("""CREATE VIEW prices_usable AS
        SELECT p.* FROM prices_daily p JOIN companies c USING (company_id)
        WHERE p.quality_flag = '' AND c.link_basis <> 'unconfirmed'""")
    counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ["companies", "company_identifiers", "filings", "facts", "financials", "fx_rates", "prices_daily"]
              if con.execute(f"SELECT count(*) FROM information_schema.tables WHERE table_name = '{t}'").fetchone()[0]}
    con.execute("CREATE TABLE build_info AS SELECT ? AS built_at_utc, ? AS row_counts",
                [datetime.now(timezone.utc).isoformat(timespec="seconds"), json.dumps(counts)])
    con.close()
    tmp.replace(DB)                      # only a complete build replaces the database
    log.info("done: %s -> %s", counts, DB)
    return 0


if __name__ == "__main__":
    sys.exit(main())
