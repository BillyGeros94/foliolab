"""Data access for the agent (D66): the static core (the serving database, queried locally) and the dynamic
reads (daily prices), behind fixed view names so a table can move without touching a template.

Locally the dynamic layer is the full database, attached read-only; at release it is the private Hugging Face
dataset (the same view names over its files). Without it, templates on the core still work and daily prices
fall back to monthly ones.
"""

from pathlib import Path

import duckdb

SERVING = Path("data/serving.duckdb")
DYNAMIC = Path("data/finance.duckdb")


def connect(serving: Path = SERVING, dynamic: Path | None = DYNAMIC) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(serving), read_only=True)
    if dynamic is not None and Path(dynamic).exists():
        con.execute(f"ATTACH '{Path(dynamic).as_posix()}' AS dyn (READ_ONLY)")
        # the same usable prices the monthly table is built from: no flagged day, a confirmed link
        con.execute("""CREATE TEMP VIEW prices_daily AS
            SELECT p.company_id, p.date::DATE AS date, p.close, p.currency FROM dyn.prices_daily p
            WHERE p.quality_flag = '' AND p.close IS NOT NULL
              AND p.company_id IN (SELECT DISTINCT company_id FROM prices_monthly)""")
    return con


def has_daily(con: duckdb.DuckDBPyConnection) -> bool:
    return con.execute("SELECT count(*) FROM duckdb_views() WHERE view_name = 'prices_daily'").fetchone()[0] > 0
