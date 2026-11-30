"""Model-written SQL, checked and run under locks (agent step 8, D79; design: docs/level2_sql.md).

Three independent locks, so that a query the model writes can read our four curated tables and nothing else:
  1. check(): DuckDB's own parser serialises the query into a syntax tree, and only a SELECT can be serialised.
     We then walk the tree: one statement; every table is one of the four or a CTE the query defines; no catalog
     or schema prefixes; no table functions; no functions that reach files, settings or the system.
  2. Sandbox: the query runs on a separate in-memory database holding copies of the four tables only (no other
     table exists there to reach), with external access disabled and the configuration locked.
  3. Limits: at most MAX_ROWS rows (more is refused as too broad) and SECONDS seconds (then interrupted).
"""

import json
import threading

import duckdb
import pandas as pd

TABLES = ("company_years", "companies", "countries", "metrics")
MAX_ROWS = 500
SECONDS = 10.0
MAX_CHARS = 4000
# functions that reach files, URLs, settings, the system or other SQL; the sandbox blocks these too
DENY = {"getenv", "glob", "query", "query_table", "sniff_csv", "current_setting", "load", "install", "checkpoint",
        "force_checkpoint", "which_secret", "read_text", "read_blob"}
DENY_PREFIX = ("read_", "duckdb_", "pragma_", "parquet_", "iceberg_", "delta_", "sqlite_", "postgres_", "mysql_",
               "json_execute", "http", "s3")


class SqlError(ValueError):
    """The query was refused or failed; the message says why, to send back to the model once."""


def _walk(x, found: dict):
    if isinstance(x, dict):
        t = x.get("type")
        if t == "BASE_TABLE":
            found["tables"].append((x.get("catalog_name") or "", x.get("schema_name") or "", x.get("table_name") or ""))
        elif t == "TABLE_FUNCTION":
            found["table_functions"].append((x.get("function") or {}).get("function_name") or "?")
        if x.get("class") == "FUNCTION":
            found["functions"].append(((x.get("schema") or ""), (x.get("function_name") or "").lower()))
        for m in (x.get("cte_map") or {}).get("map") or []:
            found["ctes"].add(str(m.get("key", "")).lower())
        for v in x.values():
            _walk(v, found)
    elif isinstance(x, list):
        for v in x:
            _walk(v, found)


def check(sql: str) -> str:
    """The query, cleaned, if it may run; raises SqlError naming every problem."""
    if not isinstance(sql, str) or not sql.strip():
        raise SqlError("no query")
    sql = sql.strip().rstrip(";").strip()
    if len(sql) > MAX_CHARS:
        raise SqlError(f"the query is longer than {MAX_CHARS} characters")
    tree = json.loads(duckdb.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
    if tree.get("error"):
        msg = tree.get("error_message") or "not valid SQL"
        raise SqlError("only one SELECT query is allowed" if "Only SELECT" in msg else f"not valid SQL: {msg}"[:300])
    if len(tree.get("statements") or []) != 1:
        raise SqlError("exactly one SELECT statement, nothing after it")
    found = {"tables": [], "table_functions": [], "functions": [], "ctes": set()}
    _walk(tree["statements"], found)
    problems = []
    for cat, schema, name in found["tables"]:
        if cat or schema:
            problems.append(f"no catalog or schema prefixes ({'.'.join(p for p in (cat, schema, name) if p)})")
        elif name.lower() not in TABLES and name.lower() not in found["ctes"]:
            problems.append(f"table {name!r} is not available; use only {', '.join(TABLES)}")
    for f in found["table_functions"]:
        problems.append(f"table function {f!r} is not allowed")
    for schema, f in found["functions"]:
        if schema or f in DENY or f.startswith(DENY_PREFIX):
            problems.append(f"function {f!r} is not allowed")
    if problems:
        raise SqlError("; ".join(dict.fromkeys(problems)))
    return sql


class Sandbox:
    """A separate in-memory database with copies of the four tables only, locked before any query runs."""

    def __init__(self, source: duckdb.DuckDBPyConnection):
        self.con = duckdb.connect(":memory:")
        # every company once (2026-11-29, S10: a join on canonical_id counted a company with two IDs twice): the
        # copies hold only canonical companies, so no join the model writes can double one
        only = {"companies": " WHERE company_id = canonical_id",
                "company_years": " WHERE company_id IN (SELECT company_id FROM companies WHERE company_id = canonical_id)"}
        for t in TABLES:
            self.con.register("copy_source", source.execute(f"SELECT * FROM {t}{only.get(t, '')}").df())
            self.con.execute(f"CREATE TABLE {t} AS SELECT * FROM copy_source")
            self.con.unregister("copy_source")
        for setting in ("SET python_enable_replacements = false", "SET enable_external_access = false",
                        "SET lock_configuration = true"):
            try:
                self.con.execute(setting)
            except duckdb.Error:                                   # a setting this DuckDB does not have
                if "lock_configuration" in setting or "external_access" in setting:
                    raise
        self._lock = threading.Lock()

    def run(self, sql: str, max_rows: int = MAX_ROWS, seconds: float = SECONDS) -> pd.DataFrame:
        sql = check(sql)
        with self._lock:                                           # one query at a time on this connection
            timer = threading.Timer(seconds, self.con.interrupt)
            timer.start()
            try:
                res = self.con.execute(sql)
                rows = res.fetchmany(max_rows + 1)
                cols = [d[0] for d in res.description]
            except duckdb.InterruptException:
                raise SqlError(f"the query took longer than {seconds:g} seconds; make it simpler") from None
            except duckdb.Error as e:
                raise SqlError(f"the database refused the query: {str(e).splitlines()[0]}"[:300]) from None
            finally:
                timer.cancel()
        if len(rows) > max_rows:
            raise SqlError(f"more than {max_rows} rows: aggregate or limit the result")
        return pd.DataFrame(rows, columns=cols)
