"""The macro tables (D57, D97): country and region statistics in the full database and, copied, in the serving database.

  macro             one row per area, indicator and year: value, source, the source's code, its release date
  macro_indicators  what each indicator is and its unit
  macro_areas       the countries and the World Bank's own aggregates, with their codes

Gates, checked on the tables themselves after every build: each row has its source, code and release; no area-indicator-year
twice; no series mixes two sources; no year after its release; every area and indicator is in its list; no figure is
impossible. The build stops on any of them."""

import duckdb
import pandas as pd

from pipeline import paths

TABLES = ("macro", "macro_indicators", "macro_areas")
DOCS = {
    "macro": ("Country and region statistics, yearly, from 2000: World Bank WDI, and the IMF WEO where the Bank has no series. No forecasts.", {
        "area": "Two-letter code of the country (as countries.country) or of the World Bank's aggregate (see macro_areas).",
        "indicator": "What is measured (see macro_indicators).",
        "year": "Calendar year.",
        "value": "The figure as the source publishes it, in macro_indicators.unit; never converted, never summed by us.",
        "source": "'World Bank WDI' or 'IMF WEO': one source for a whole series of an area and indicator.",
        "code": "The source's own indicator code.",
        "release": "The source's release date of the figure. An IMF figure of the year before its release can be an estimate."}),
    "macro_indicators": ("The indicators of the macro table.", {
        "indicator": "Indicator id.",
        "name": "What it measures, in words.",
        "unit": "'%' (a percentage, not a fraction), 'USD', 'intl $' (purchasing power), 'people' or 'LCU per USD'."}),
    "macro_areas": ("Countries and the World Bank's own aggregates.", {
        "area": "Two-letter code.", "iso3": "Three-letter code.", "name": "Name in English.",
        "is_aggregate": "True for the Bank's aggregates (EU, euro area, World, income groups): its own figures, never our sums."}),
}


def create_empty(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE TABLE macro (area VARCHAR, indicator VARCHAR, year INTEGER, value DOUBLE, source VARCHAR, code VARCHAR, release DATE)")
    con.execute("CREATE TABLE macro_indicators (indicator VARCHAR, name VARCHAR, unit VARCHAR)")
    con.execute("CREATE TABLE macro_areas (area VARCHAR, iso3 VARCHAR, name VARCHAR, is_aggregate BOOLEAN)")


def add_macro(con: duckdb.DuckDBPyConnection, figures: pd.DataFrame, areas: pd.DataFrame, indicators: pd.DataFrame) -> int:
    """The tables from the downloaded files; returns the number of figures."""
    create_empty(con)
    con.register("mf", figures); con.register("ma", areas); con.register("mi", indicators.drop_duplicates("indicator"))
    con.execute("INSERT INTO macro SELECT iso2, indicator, year, value, source, code, CAST(release AS DATE) FROM mf")
    con.execute("INSERT INTO macro_areas SELECT iso2, iso3, name, is_aggregate FROM ma")
    con.execute("INSERT INTO macro_indicators SELECT indicator, name, unit FROM mi")
    for v in ("mf", "ma", "mi"):
        con.unregister(v)
    return len(figures)


def load(con: duckdb.DuckDBPyConnection) -> int:
    """add_macro from the files on disk; empty tables when they were never downloaded."""
    if not paths.MACRO.exists():
        create_empty(con)
        return 0
    return add_macro(con, pd.read_parquet(paths.MACRO), pd.read_csv(paths.MACRO_COUNTRIES, keep_default_na=False),      # 'NA' is Namibia
                     pd.read_csv(paths.MACRO_INDICATORS))


def problems(con: duckdb.DuckDBPyConnection) -> dict:
    """gate -> number of rows that break it (empty when all is well)."""
    low = pd.read_csv(paths.MACRO_INDICATORS)[["indicator", "low"]].drop_duplicates("indicator")
    con.execute("CREATE OR REPLACE TEMP TABLE mlow (indicator VARCHAR, low DOUBLE)")
    con.executemany("INSERT INTO mlow VALUES (?, ?)", [(i, None if x != x else float(x)) for i, x in low.values])
    q = {
        "without source, code or release": "SELECT count(*) FROM macro WHERE source IS NULL OR code IS NULL OR release IS NULL OR source NOT IN ('World Bank WDI', 'IMF WEO')",
        "twice": "SELECT count(*) FROM (SELECT 1 FROM macro GROUP BY area, indicator, year HAVING count(*) > 1)",
        "a series with two sources": "SELECT count(*) FROM (SELECT 1 FROM macro GROUP BY area, indicator HAVING count(DISTINCT source) > 1)",
        "after its release": "SELECT count(*) FROM macro WHERE year > year(release) OR (source = 'IMF WEO' AND year >= year(release))",
        "area not in its list": "SELECT count(*) FROM macro WHERE area NOT IN (SELECT area FROM macro_areas)",
        "indicator not in its list": "SELECT count(*) FROM macro WHERE indicator NOT IN (SELECT indicator FROM macro_indicators)",
        "not a number": "SELECT count(*) FROM macro WHERE value IS NULL OR NOT isfinite(value)",
        "impossible": "SELECT count(*) FROM macro m JOIN mlow USING (indicator) WHERE mlow.low = 0 AND m.value < 0",
        "area code twice": "SELECT count(*) FROM (SELECT 1 FROM macro_areas GROUP BY area HAVING count(*) > 1)",
    }
    out = {k: n for k, s in q.items() if (n := con.execute(s).fetchone()[0])}
    con.execute("DROP TABLE mlow")
    return out


def copy_to_serving(con: duckdb.DuckDBPyConnection) -> None:
    """The three tables from the attached full database (src); empty ones from a database built before them."""
    have = {r[0] for r in con.execute("SELECT table_name FROM duckdb_tables() WHERE database_name = 'src'").fetchall()}
    if not set(TABLES) <= have:
        create_empty(con)
        return
    for t in TABLES:
        con.execute(f"CREATE TABLE {t} AS SELECT * FROM src.{t}" + (" ORDER BY area, indicator, year" if t == "macro" else ""))
