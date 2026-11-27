"""Korean facts as the build reads them (D90): taxonomy split, one filing per report, no dimensional lines."""
from datetime import date

import pandas as pd

from pipeline import extract_dart as ed
from pipeline.financials.dart_source import DART_MAP, dart_company


def test_reports_read_as_filings(tmp_path):
    rows = [{"sj_div": "CIS", "account_id": "dart_OperatingIncomeLoss", "account_detail": "-", "thstrm_amount": "5",
             "frmtrm_amount": "4", "currency": "KRW"},
            {"sj_div": "BS", "account_id": "ifrs-full_Equity", "account_detail": "자본금 [member]", "thstrm_amount": "9",
             "frmtrm_amount": "8", "currency": "KRW"}]
    p = tmp_path / "2024-12-31.parquet"
    ed.report_facts(rows, date(2024, 12, 31)).to_parquet(p, index=False)
    g = pd.DataFrame([{"corp_code": "00126380", "period_end": "2024-12-31", "rcept_no": "20250311001085",
                       "received": "2025-03-11", "file": str(p)}])
    facts, ends = dart_company(g)
    assert ends == [date(2024, 12, 31)]
    assert set(facts.taxonomy) == {"dart"} and set(facts.concept) == {"OperatingIncomeLoss"}   # the member line: out
    assert set(facts.filing_id) == {"DART-20250311001085"} and set(facts.filed) == {date(2025, 3, 11)}
    empty, no_ends = dart_company(g.iloc[0:0])
    assert empty.empty and no_ends == []


def test_the_korean_map_rows_use_the_dart_taxonomy_only():
    m = pd.read_csv(DART_MAP)
    assert set(m.taxonomy) == {"dart"} and {"metric", "concept", "priority"} <= set(m.columns)
