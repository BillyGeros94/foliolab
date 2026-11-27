"""Korean and Japanese reports in filings and facts: the figures' own filing IDs, a link to each report, its facts."""
from datetime import date

import duckdb
import pandas as pd
import pytest

from pipeline.asia_reports import add_reports, report_rows

IDS = pd.DataFrame([{"company_id": "DART:00126380", "id_type": "DART", "id_value": "00126380"},
                    {"company_id": "EDINET:E02163", "id_type": "EDINET", "id_value": "E02163"},
                    {"company_id": "CIK:1", "id_type": "CIK", "id_value": "00126380"}])


def fact_file(path, concept):
    pd.DataFrame([{"concept": concept, "period_type": "instant", "start": None, "end": date(2024, 12, 31), "unit": "iso4217:KRW",
                   "value": 5.0, "decimals": "0", "dimensions": ""},
                  {"concept": concept, "period_type": "duration", "start": date(2024, 1, 1), "end": date(2024, 12, 31),
                   "unit": "iso4217:KRW/xbrli:shares", "value": 2.0, "decimals": "0", "dimensions": '{"a": "b"}'}]).to_parquet(path, index=False)
    return str(path)


def database():
    con = duckdb.connect()
    con.execute("""CREATE TABLE filings (company_id VARCHAR, source VARCHAR, filing_id VARCHAR, filer_id VARCHAR, form VARCHAR,
        period_end DATE, filed TIMESTAMP, url VARCHAR, annual_check VARCHAR, filing_country VARCHAR, viewer_url VARCHAR, published DATE)""")
    con.execute("""CREATE TABLE facts (company_id VARCHAR, source VARCHAR, filing_id VARCHAR, taxonomy VARCHAR, concept VARCHAR,
        period_type VARCHAR, start_date DATE, end_date DATE, unit VARCHAR, value DOUBLE, dimensions VARCHAR, fy INTEGER, fp VARCHAR,
        form VARCHAR, filed DATE)""")
    return con


def test_reports_carry_the_figures_filing_id_a_link_and_their_facts(tmp_path):
    con = database()
    dart = pd.DataFrame([{"corp_code": "00126380", "period_end": "2024-12-31", "rcept_no": "20250311001085", "received": "2025-03-11",
                          "file": fact_file(tmp_path / "a.parquet", "ifrs-full:Assets")},
                         {"corp_code": "09999999", "period_end": "2024-12-31", "rcept_no": "1", "received": "2025-03-11", "file": "x"}])
    edinet = pd.DataFrame([{"edinet_code": "E02163", "period_end": "2026-03-31", "doc_id": "S100YDZ1", "submitted": "2026-06-20 15:00",
                            "file": fact_file(tmp_path / "b.parquet", "jppfs:Assets")}])
    assert add_reports(con, "dart", dart, IDS) == 1 and add_reports(con, "edinet", edinet, IDS) == 1      # not ours: left out
    got = con.execute("SELECT company_id, source, filing_id, filed::DATE, url FROM filings ORDER BY 1").fetchall()
    assert got == [("DART:00126380", "dart", "DART-20250311001085", date(2025, 3, 11), "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20250311001085"),
                   ("EDINET:E02163", "edinet", "EDINET-S100YDZ1", date(2026, 6, 20), "https://disclosure2.edinet-fsa.go.jp/WZEK0040.aspx?S100YDZ1,,")]
    facts = con.execute("SELECT taxonomy, concept, start_date, unit, dimensions FROM facts WHERE source = 'dart' ORDER BY value DESC").fetchall()
    assert facts == [("ifrs-full", "Assets", None, "KRW", None), ("ifrs-full", "Assets", date(2024, 1, 1), "KRW/xbrli:shares", '{"a": "b"}')]
    assert con.execute("SELECT count(*) FROM facts").fetchone()[0] == 4


def test_two_reports_for_one_year_stop_the_build():
    m = pd.DataFrame([{"edinet_code": "E02163", "period_end": "2026-03-31", "doc_id": d, "submitted": "2026-06-20", "file": d} for d in ("A", "B")])
    with pytest.raises(AssertionError):
        report_rows("edinet", m, IDS)


def test_a_figure_without_its_report_is_found():
    from pipeline.build_db import figures_without_report
    con = duckdb.connect()
    assert figures_without_report(con) == {}
    con.execute("CREATE TABLE filings AS SELECT 'A' AS company_id, 'r1' AS filing_id UNION ALL SELECT 'B', 'r9'")
    con.execute("""CREATE TABLE financials AS SELECT * FROM (VALUES ('A', 'sec', 'r1', 'r1'), ('A', 'sec', 'r1', NULL), ('A', 'sec', 'r1', 'r2'),
        ('B', 'dart', 'r1', 'r9'), ('C', 'dart', NULL, NULL)) t(company_id, source, filing_id, filing_id_latest)""")
    assert figures_without_report(con) == {"sec": 1, "dart": 2}


def test_a_report_published_figures_rest_on_stays_in_filings():
    """2026-11-24: a held company's report reviewed as not annual, and a Japanese report replaced by its amendment."""
    from pipeline.build_db import add_reports_still_used, figures_without_report
    con = database()
    con.execute("""CREATE TABLE financials AS SELECT * FROM (VALUES
        ('LEI:A', 'esef', 'A-2025', 'A-2025', DATE '2025-12-31', DATE '2026-03-01'), ('EDINET:E1', 'edinet', 'EDINET-OLD', 'EDINET-NEW', DATE '2025-03-31', DATE '2025-06-20'),
        ('EDINET:E1', 'edinet', 'EDINET-NEW', 'EDINET-NEW', DATE '2026-03-31', DATE '2026-06-20'), ('CIK:9', 'sec', 'zzz', 'zzz', DATE '2025-12-31', DATE '2026-02-01'))
        t(company_id, source, filing_id, filing_id_latest, fiscal_year_end, filed)""")
    con.execute("INSERT INTO filings (company_id, source, filing_id) VALUES ('EDINET:E1', 'edinet', 'EDINET-NEW')")
    m = pd.DataFrame([{"fxo_id": "A-2025", "lei": "A", "period_end": "2025-12-31", "date_added": "2026-03-02", "json_url": "/a.json", "annual_check": "NOT_ANNUAL"}])
    assert add_reports_still_used(con, m) == 2
    got = dict(con.execute("SELECT filing_id, url FROM filings WHERE annual_check IS NOT NULL").fetchall())
    assert got == {"A-2025": "/a.json", "EDINET-OLD": "https://disclosure2.edinet-fsa.go.jp/WZEK0040.aspx?OLD,,"}
    assert figures_without_report(con) == {"sec": 1}                  # a report nobody knows still stops the build
    assert add_reports_still_used(con, m) == 0
