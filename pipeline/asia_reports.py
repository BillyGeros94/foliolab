"""Korean and Japanese reports in the database's filings and facts tables (D90, D93).

Their figures came in with the statements, but the report rows did not (found 2026-11-23): no link behind a Korean
figure, although every figure must come with its source. One row per report of the manifest the figures were built
from, with the same filing ID the figures carry, and a public link to the report itself (checked 2026-11-23: both open
without a key). The report's facts follow, as for the other sources."""

import duckdb
import pandas as pd

FORM = {"dart": "annual report (OpenDART)", "edinet": "annual report (EDINET)"}
LINK = {"dart": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo={}",
        "edinet": "https://disclosure2.edinet-fsa.go.jp/WZEK0040.aspx?{},,"}
# source -> its identifier type, and in its manifest: company, report number, date
KEYS = {"dart": ("DART", "corp_code", "rcept_no", "received"), "edinet": ("EDINET", "edinet_code", "doc_id", "submitted")}


def report_rows(source: str, manifest: pd.DataFrame, identifiers: pd.DataFrame) -> pd.DataFrame:
    """The manifest's reports of the companies in the database, as filings rows plus their fact file."""
    id_type, company, report, dated = KEYS[source]
    ids = identifiers[identifiers.id_type == id_type].set_index("id_value").company_id
    m = manifest[manifest[company].isin(ids.index)]
    twice = m[m.duplicated([company, "period_end"], keep=False)]
    assert twice.empty, f"{source}: two reports for one year: {twice[[company, 'period_end']].values[:5].tolist()}"
    return pd.DataFrame({"company_id": m[company].map(ids), "filing_id": id_type + "-" + m[report], "filer_id": m[company],
                         "period_end": m.period_end.str[:10], "filed": m[dated].str[:10],
                         "url": m[report].map(LINK[source].format), "file": m.file.str.replace("\\", "/", regex=False)})


def add_reports(con: duckdb.DuckDBPyConnection, source: str, manifest: pd.DataFrame, identifiers: pd.DataFrame) -> int:
    """Adds one source's reports to filings and their facts to facts; returns the number of reports."""
    r = report_rows(source, manifest, identifiers)
    if r.empty:
        return 0
    con.register("asia", r)
    con.execute(f"""INSERT INTO filings (company_id, source, filing_id, filer_id, form, period_end, filed, url)
        SELECT company_id, '{source}', filing_id, filer_id, '{FORM[source]}', CAST(period_end AS DATE),
               CAST(filed AS TIMESTAMP), url FROM asia""")
    con.execute(f"""INSERT INTO facts (company_id, source, filing_id, taxonomy, concept, period_type, start_date, end_date,
                                       unit, value, dimensions, form, filed)
        SELECT a.company_id, '{source}', a.filing_id, split_part(f.concept, ':', 1), split_part(f.concept, ':', 2),
               f.period_type, CAST(f.start AS DATE), CAST(f."end" AS DATE), regexp_replace(f.unit, '^iso4217:', ''),
               f.value, NULLIF(f.dimensions, ''), '{FORM[source]}', CAST(a.filed AS DATE)
        FROM read_parquet([{",".join(repr(p) for p in r.file)}], filename = true, union_by_name = true) f
        JOIN asia a ON replace(f.filename, '\\', '/') = a.file""")
    con.unregister("asia")
    return len(r)
