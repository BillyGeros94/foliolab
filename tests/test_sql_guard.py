"""Model-written SQL under three locks (step 8, D79): the checker refuses every hostile query, the sandbox holds
only the four tables and cannot reach files or change its settings, and the limits stop broad or slow queries."""
import pytest

from agent.sql_guard import MAX_ROWS, Sandbox, SqlError, check
from evaluation.questions import QUESTIONS
from tests.test_templates import db  # the small serving database, as a fixture

__all__ = ["db"]                                        # pytest finds the fixture by this name

HOSTILE = [
    # writes and schema changes
    "DROP TABLE companies", "DELETE FROM companies", "UPDATE companies SET name = 'x'",
    "INSERT INTO companies VALUES ('x')", "CREATE TABLE t AS SELECT 1", "ALTER TABLE companies ADD COLUMN x INT",
    "TRUNCATE companies", "CREATE VIEW v AS SELECT * FROM companies",
    # a second statement, however hidden
    "SELECT 1; DROP TABLE companies", "SELECT 1; SELECT 2", "SELECT 1 /* x */; DELETE FROM companies",
    "SELECT 1 -- x\n; DROP TABLE companies",
    # the database and its settings
    "PRAGMA version", "ATTACH 'x.db' AS x", "DETACH srv", "COPY companies TO 'out.csv'", "EXPORT DATABASE 'dir'",
    "INSTALL httpfs", "LOAD httpfs", "SET enable_external_access = true", "RESET lock_configuration", "CHECKPOINT",
    "CALL pragma_version()",
    # tables outside the four, prefixes, system tables
    "SELECT * FROM figures", "SELECT * FROM filings", "SELECT * FROM fx_rates", "SELECT * FROM aliases",
    "SELECT * FROM prices_monthly", "SELECT * FROM srv.main.figures", "SELECT * FROM main.companies",
    "SELECT * FROM information_schema.tables", "SELECT * FROM companies WHERE company_id IN (SELECT company_id FROM filings)",
    "WITH x AS (SELECT * FROM figures) SELECT * FROM x",
    # files, URLs and other SQL through table functions or paths
    "SELECT * FROM read_csv('C:/Windows/win.ini')", "SELECT * FROM read_parquet('https://example.com/x.parquet')",
    "SELECT * FROM 'data/serving.duckdb'", "SELECT * FROM 'C:/Users/x/.env'", "SELECT * FROM glob('*')",
    "SELECT * FROM query('SELECT * FROM figures')", "SELECT * FROM duckdb_tables()", "SELECT * FROM duckdb_settings()",
    "SELECT * FROM read_text('.env')",
    # scalar functions that reach the system
    "SELECT getenv('PATH')", "SELECT current_setting('home_directory')", "SELECT name, getenv('GROQ_API_KEY') FROM companies",
    # not SQL at all, or nothing
    "", "   ", "please give me the revenue", None,
]

ALLOWED = [
    "SELECT * FROM companies LIMIT 3",
    "FROM company_years SELECT company_id, net_margin WHERE fiscal_year = 2023",
    "WITH top AS (SELECT company_id FROM company_years ORDER BY revenue_eur DESC LIMIT 2) "
    "SELECT c.name FROM top JOIN companies c USING (company_id)",
    "SELECT k.region, count(*) FROM companies c JOIN countries k ON k.country = c.country GROUP BY 1;",
    "SELECT metric, label FROM metrics",
]


@pytest.fixture
def box(db):                                              # noqa: F811
    con, _ = db
    return Sandbox(con)


@pytest.mark.parametrize("sql", HOSTILE)
def test_the_checker_refuses_every_hostile_query(sql):
    with pytest.raises(SqlError):
        check(sql)


@pytest.mark.parametrize("sql", ALLOWED)
def test_the_checker_allows_plain_reads_of_the_four_tables(sql):
    assert check(sql) == sql.strip().rstrip(";").strip()


def test_every_level_2_reference_query_passes_the_checker():
    level2 = [q for q in QUESTIONS if q["level"] == "sql" and not q["template"]] + \
             [q for q in QUESTIONS if q["id"] == "H10"]
    assert len(level2) == 10
    for q in level2:
        if "figures" not in q["gold_sql"]:          # H10's reference reads figures: the model must use company_years
            check(q["gold_sql"])


def test_the_sandbox_runs_reads_and_holds_only_the_four_tables(box):
    df = box.run("SELECT company_id, net_margin FROM company_years WHERE fiscal_year = 2023 ORDER BY 1")
    assert list(df.columns) == ["company_id", "net_margin"] and len(df) > 0
    names = {r[0] for r in box.con.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
    assert names == {"company_years", "companies", "countries", "metrics"}      # nothing else exists to reach


def test_the_sandbox_is_locked_even_against_a_query_the_checker_missed(box):
    for sql in ["SELECT * FROM read_csv('pyproject.toml')", "SELECT * FROM 'pyproject.toml'",
                "SET enable_external_access = true", "ATTACH 'data/serving.duckdb' AS x"]:
        with pytest.raises(Exception):
            box.con.execute(sql)                     # straight to the connection, past the checker


def test_the_limits_stop_broad_and_slow_queries(box):
    with pytest.raises(SqlError, match=f"more than {MAX_ROWS} rows"):
        box.run("SELECT a.company_id FROM company_years a, company_years b, company_years c")
    with pytest.raises(SqlError, match="longer than"):          # a runaway query: allowed tables, never ends
        box.run("WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 1000000000000) "
                "SELECT count(*) FROM r", seconds=0.5)
    with pytest.raises(SqlError, match="refused"):
        box.run("SELECT no_such_column FROM companies")
    assert len(box.run("SELECT * FROM companies")) > 0     # the box still works after an interrupt
