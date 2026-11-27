"""Japanese facts as the build reads them (D93): taxonomy split, one filing per report, no dimensional lines."""
from datetime import date

import pandas as pd

from pipeline.financials.edinet_source import EDINET_MAP, edinet_company


def test_reports_read_as_filings(tmp_path):
    f = pd.DataFrame([{"concept": "jppfs:NetSales", "period_type": "duration", "start": date(2024, 4, 1), "end": date(2025, 3, 31),
                       "unit": "iso4217:JPY", "value": 886.1e9, "decimals": "0", "dimensions": ""},
                      {"concept": "jppfs:Assets", "period_type": "instant", "start": None, "end": date(2025, 3, 31),
                       "unit": "iso4217:JPY", "value": 1.0, "decimals": "0", "dimensions": '{"jp:Context": "NonConsolidatedMember"}'}])
    p = tmp_path / "2025-03-31.parquet"
    f.to_parquet(p, index=False)
    g = pd.DataFrame([{"edinet_code": "E00014", "doc_id": "S100W2X5", "period_end": "2025-03-31",
                       "submitted": "2025-06-25 15:00", "file": str(p)}])
    facts, ends = edinet_company(g)
    assert ends == [date(2025, 3, 31)] and list(facts.concept) == ["NetSales"] and set(facts.taxonomy) == {"jppfs"}
    assert set(facts.filing_id) == {"EDINET-S100W2X5"} and set(facts.filed) == {date(2025, 6, 25)}
    empty, no_ends = edinet_company(g.iloc[0:0])
    assert empty.empty and no_ends == []


def test_the_japan_map_uses_only_japanese_taxonomies():
    m = pd.read_csv(EDINET_MAP)
    assert set(m.taxonomy) <= {"jppfs", "jpigp", "jpsum", "jpderived"}


def test_the_year_before_a_change_of_standard_is_as_first_reported(tmp_path):
    def report(doc, end, standard, rows):
        p = tmp_path / f"{doc}.parquet"
        pd.DataFrame([{"concept": c, "period_type": "duration", "start": None, "end": e, "unit": "iso4217:JPY", "value": v,
                       "decimals": "0", "dimensions": ""} for c, e, v in rows]).to_parquet(p, index=False)
        return {"edinet_code": "E03854", "doc_id": doc, "period_end": end, "submitted": f"{end[:4]}-06-25 15:00",
                "standard": standard, "file": str(p)}
    d24, d25, d26 = date(2024, 3, 31), date(2025, 3, 31), date(2026, 3, 31)
    g = pd.DataFrame([
        report("A", "2025-03-31", "Japan GAAP", [("jppfs:Profit", d25, 691.7), ("jppfs:Profit", d24, 369.3)]),
        report("B", "2026-03-31", "IFRS", [("jpigp:Profit", d26, 510.6), ("jpigp:Profit", d25, 300.2)])])
    facts, ends = edinet_company(g)
    got = {(str(e), v) for e, v in zip(facts.end.astype(str), facts.value)}
    assert got == {("2025-03-31", 691.7), ("2024-03-31", 369.3), ("2026-03-31", 510.6)}   # 2024 has no report: kept
    assert ends == [d25, d26]
    same = g.assign(standard="IFRS")                                   # no change of standard: comparatives stay (D23)
    assert len(edinet_company(same)[0]) == 4
