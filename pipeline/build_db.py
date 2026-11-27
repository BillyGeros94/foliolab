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
  fx_rates             units per EUR: ECB reference rates; IMF and the Fed for currencies the ECB lacks (D88)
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
from pipeline import macro_tables
from pipeline.asia_reports import FORM as ASIA_FORM, LINK as ASIA_LINK, add_reports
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


def add_reports_still_used(con, manifest: pd.DataFrame) -> int:
    """A company held back keeps its published figures (D53), also when their report no longer counts: reviewed as not
    annual, or replaced by an amendment. Its row goes back into filings, so every published figure keeps its source
    (2026-11-24: without it one such report stopped the whole update). Returns the reports added."""
    used = con.execute("""WITH u AS (SELECT company_id, source, filing_id, max(fiscal_year_end) AS e, max(filed) AS filed FROM financials GROUP BY ALL
                                 UNION SELECT company_id, source, filing_id_latest, max(fiscal_year_end), NULL FROM financials WHERE filing_id_latest IS NOT NULL GROUP BY ALL)
        SELECT company_id, source, filing_id, max(e)::DATE AS e, max(filed) AS filed FROM u
        WHERE NOT EXISTS (SELECT 1 FROM filings g WHERE g.company_id = u.company_id AND g.filing_id = u.filing_id) GROUP BY 1, 2, 3""").df()
    esef = manifest.drop_duplicates("fxo_id", keep="last").set_index("fxo_id")
    n = 0
    for r in used.itertuples():
        if r.source == "esef" and r.filing_id in esef.index:
            x = esef.loc[r.filing_id]
            row = [r.company_id, "esef", r.filing_id, x.lei, "annual report (ESEF)", x.period_end, x.date_added, x.json_url, x.annual_check]
        elif r.source in ASIA_LINK and "-" in str(r.filing_id):
            report = r.filing_id.split("-", 1)[1]
            row = [r.company_id, r.source, r.filing_id, r.company_id.split(":")[1], ASIA_FORM[r.source], r.e, r.filed, ASIA_LINK[r.source].format(report), "replaced"]
        else:
            continue                          # not a report we know: figures_without_report stops the build
        con.execute("INSERT INTO filings (company_id, source, filing_id, filer_id, form, period_end, filed, url, annual_check) VALUES "
                    "(?, ?, ?, ?, ?, CAST(? AS DATE), CAST(? AS TIMESTAMP), ?, ?)", [None if v is pd.NaT or v != v else v for v in row])
        n += 1
    return n


def figures_without_report(con) -> dict:
    """source -> figures whose report (the year's own or the later one shown) has no row in filings."""
    if not con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = 'financials'").fetchone()[0]:
        return {}
    return dict(con.execute("""WITH g AS (SELECT DISTINCT company_id, filing_id FROM filings)
        SELECT f.source, count(*) FROM financials f
        WHERE NOT EXISTS (SELECT 1 FROM g WHERE g.company_id = f.company_id AND g.filing_id = f.filing_id)
           OR (f.filing_id_latest IS NOT NULL AND NOT EXISTS (SELECT 1 FROM g WHERE g.company_id = f.company_id
                                                              AND g.filing_id = f.filing_id_latest))
        GROUP BY 1""").fetchall())


def link_basis(status: str | None, matched_by: str | None, reviewed: bool) -> str:
    """How a ticker is known to be the company (D43). Prices are used only when the link is
    confirmed: by the figures (Yahoo's statements agree with the filings), by identifiers (the
    ticker is a listing of the company's own ISIN, a reviewed override, or SEC's CIK-to-ticker
    list), or by a recorded review. A mismatch is never confirmed by identifiers alone."""
    if status in ("verified", "close"):
        return "figures"
    if reviewed:
        return "reviewed"
    if status != "mismatch" and matched_by in ("isin", "override", "sec", "dart", "edinet"):     # dart, edinet: the ticker is the exchange code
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
    if paths.KR_SEC_OVERLAP.exists():               # D90: a Korean company has one source, OpenDART
        sec = sec[~sec.cik.isin(set(pd.read_csv(paths.KR_SEC_OVERLAP, dtype=str).cik))]
    if paths.JP_SEC_OVERLAP.exists():               # D93: a Japanese company has one source, EDINET
        sec = sec[~sec.cik.isin(set(pd.read_csv(paths.JP_SEC_OVERLAP, dtype=str).cik))]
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
    if paths.KR_UNIVERSE.exists():                  # D90: the KOSPI 200, figures from OpenDART
        for r in pd.read_csv(paths.KR_UNIVERSE, dtype=str).itertuples():
            info = yahoo_info(r.yf_ticker)
            status = links.status.get(r.yf_ticker) if len(links) else None
            comp.append({"company_id": r.company_id, "name": english_name(info.get("longName"), r.name),
                         "country": "KR", "universe_group": r.group, "financials_source": "dart", "yf_ticker": r.yf_ticker,
                         "trading_currency": info.get("currency") or "KRW", "financial_currency_yahoo": info.get("financialCurrency"),
                         "sector": info.get("sector"), "industry": info.get("industry"), "market_cap_eur_at_universe_build": None,
                         "link_status": status, "link_basis": link_basis(status, "dart", r.yf_ticker in reviewed)})
            ids.append({"company_id": r.company_id, "id_type": "DART", "id_value": r.corp_code, "first_period": None,
                        "last_period": None, "name_as_filed": r.name_local})
    if paths.JP_UNIVERSE.exists():                  # D93: Nikkei 225 + TOPIX 100, figures from EDINET
        for r in pd.read_csv(paths.JP_UNIVERSE, dtype=str).itertuples():
            info = yahoo_info(r.yf_ticker)
            status = links.status.get(r.yf_ticker) if len(links) else None
            comp.append({"company_id": r.company_id, "name": english_name(info.get("longName"), r.name),
                         "country": "JP", "universe_group": r.group, "financials_source": "edinet", "yf_ticker": r.yf_ticker,
                         "trading_currency": info.get("currency") or "JPY", "financial_currency_yahoo": info.get("financialCurrency"),
                         "sector": info.get("sector"), "industry": info.get("industry"), "market_cap_eur_at_universe_build": None,
                         "link_status": status, "link_basis": link_basis(status, "edinet", r.yf_ticker in reviewed)})
            ids.append({"company_id": r.company_id, "id_type": "EDINET", "id_value": r.edinet_code, "first_period": None,
                        "last_period": None, "name_as_filed": r.name_local})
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


def extra_fx_long(ecb: pd.DataFrame, imf_xml: Path | None = None, fred_csv: Path | None = None) -> pd.DataFrame:
    """Units per EUR for currencies the ECB does not publish (D88), through the ECB's own USD rate of the same day (the
    last ECB day up to it). IMF (monthly, US dollars per unit): every calendar day of a month carries the month's
    average, its last day the end-of-month rate, so a fiscal year's average is the average and a year-end figure gets
    the official month-end rate. The Fed's Taiwan dollar (daily, TWD per USD). A currency the ECB publishes is never
    taken from these: the ECB's rates stay the only ones for it."""
    import re
    from pipeline.fetch_fx_extra import IMF_COUNTRIES
    imf_xml, fred_csv = imf_xml or paths.FX_IMF, fred_csv or paths.FX_FRED_TWD
    usd = ecb[ecb.currency == "USD"][["date", "per_eur"]].rename(columns={"per_eur": "usd_per_eur"})
    usd["date"] = pd.to_datetime(usd.date).astype("datetime64[ns]")
    usd = usd.sort_values("date")
    parts = []
    if Path(imf_xml).exists():
        text = Path(imf_xml).read_text(encoding="utf-8")
        rows = []
        for attrs, body in re.findall(r"<Series ([^>]*)>(.*?)</Series>", text, flags=re.S):
            a = dict(re.findall(r'(\w+)="([^"]*)"', attrs))
            cur, kind = IMF_COUNTRIES.get(a.get("COUNTRY")), a.get("TYPE_OF_TRANSFORMATION")
            if not cur or kind not in ("EOP_RT", "PA_RT"):
                continue
            for per, val in re.findall(r'<Obs TIME_PERIOD="(\d{4}-M\d{2})" OBS_VALUE="([^"]+)"', body):
                if float(val) > 0:
                    rows.append((cur, kind, pd.Period(per.replace("-M", "-"), "M"), 1 / float(val)))   # units per USD
        m = pd.DataFrame(rows, columns=["currency", "kind", "month", "per_usd"])
        if len(m):
            m = m.pivot_table(index=["currency", "month"], columns="kind", values="per_usd").reset_index()
            for r in m.itertuples():
                days = pd.date_range(r.month.start_time, r.month.end_time.normalize(), freq="D")
                pa = getattr(r, "PA_RT", float("nan"))
                eop = getattr(r, "EOP_RT", float("nan"))
                vals = [pa] * (len(days) - 1) + [eop if pd.notna(eop) else pa]
                parts.append(pd.DataFrame({"date": days, "currency": r.currency, "per_usd": vals, "source": "IMF"}))
    if Path(fred_csv).exists():
        t = pd.read_csv(fred_csv)
        t.columns = ["date", "per_usd"]
        t["per_usd"] = pd.to_numeric(t.per_usd, errors="coerce")
        t = t.dropna()
        parts.append(t.assign(date=pd.to_datetime(t.date), currency="TWD", source="Fed H.10 (FRED)"))
    if not parts:
        return pd.DataFrame(columns=["date", "currency", "per_eur", "source"])
    x = pd.concat(parts, ignore_index=True).dropna(subset=["per_usd"])
    x["date"] = pd.to_datetime(x.date).astype("datetime64[ns]")      # one resolution for merge_asof
    x = x[~x.currency.isin(set(ecb.currency))].sort_values("date")
    x = pd.merge_asof(x, usd, on="date", direction="backward", tolerance=pd.Timedelta(days=10)).dropna(subset=["usd_per_eur"])
    x["per_eur"] = x.per_usd * x.usd_per_eur
    x["date"] = x.date.dt.date
    return x[["date", "currency", "per_eur", "source"]].reset_index(drop=True)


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
    for src, manifest in (("dart", paths.DART_MANIFEST), ("edinet", paths.EDINET_MANIFEST)):      # D90, D93
        if manifest.exists():
            n = add_reports(con, src, pd.read_csv(manifest, dtype=str), identifiers)
            log.info("%s: %d reports and their facts loaded", src, n)

    # Reference and market data
    ecb = fx_long().assign(source="ECB")
    extra = extra_fx_long(ecb)                    # D88: IMF and the Fed, only for currencies the ECB lacks
    log.info("fx: %d ECB rates; %d more for %s", len(ecb), len(extra), sorted(extra.currency.unique()))
    con.register("fx", pd.concat([ecb, extra], ignore_index=True)); con.execute("CREATE TABLE fx_rates AS SELECT * FROM fx")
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
    log.info("macro: %d figures", macro_tables.load(con))      # D57, D97
    broken = macro_tables.problems(con)
    if broken:
        con.close()
        raise SystemExit(f"macro tables: {broken}")
    kept_reports = add_reports_still_used(con, pd.read_csv(ESEF_MANIFEST, dtype=str))
    if kept_reports:
        log.info("reports kept in filings because published figures rest on them: %d", kept_reports)
    sourceless = figures_without_report(con)
    if sourceless:                       # every figure comes with its source (Korea had none, 2026-11-23)
        con.close()
        raise SystemExit(f"figures without their report in filings: {sourceless}")
    for path, table in [(ISSUES, "data_issues"), (LINKS, "link_verification"), (FIN_ISSUES, "financials_issues")]:
        if path.exists():
            con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv_auto('{path.as_posix()}', all_varchar=true)")

    con.execute("""CREATE VIEW coverage AS
        SELECT company_id, source, min(year(period_end)) AS first_year, max(year(period_end)) AS last_year,
               count(DISTINCT year(period_end)) AS years
        FROM filings WHERE form IN ('annual report (ESEF)', '10-K', '10-K/A', '20-F', '20-F/A', '40-F',
                       'annual report (OpenDART)', 'annual report (EDINET)')
        GROUP BY company_id, source""")
    con.execute("""CREATE VIEW prices_usable AS
        SELECT p.* FROM prices_daily p JOIN companies c USING (company_id)
        WHERE p.quality_flag = '' AND c.link_basis <> 'unconfirmed'""")
    counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ["companies", "company_identifiers", "filings", "facts", "financials", "fx_rates", "prices_daily", "macro"]
              if con.execute(f"SELECT count(*) FROM information_schema.tables WHERE table_name = '{t}'").fetchone()[0]}
    con.execute("CREATE TABLE build_info AS SELECT ? AS built_at_utc, ? AS row_counts",
                [datetime.now(timezone.utc).isoformat(timespec="seconds"), json.dumps(counts)])
    con.close()
    tmp.replace(DB)                      # only a complete build replaces the database
    log.info("done: %s -> %s", counts, DB)
    return 0


if __name__ == "__main__":
    sys.exit(main())
