from datetime import date

import pandas as pd

from pipeline.cross_listings import match


def ta(cid, source, end, value, unit="EUR"):
    return {"company_id": cid, "source": source, "fiscal_year_end": end, "metric": "total_assets", "value": value, "unit": unit}


def test_same_company_in_both_sources():
    fin = pd.DataFrame([ta("CIK:1", "sec", date(2024, 12, 31), 100.0), ta("CIK:1", "sec", date(2023, 12, 31), 90.0),
                        ta("CIK:1", "sec", date(2022, 12, 31), 80.0),
                        ta("LEI:A", "esef", date(2024, 12, 31), 100.0), ta("LEI:A", "esef", date(2023, 12, 31), 90.2),
                        ta("LEI:A", "esef", date(2022, 12, 31), 80.1),
                        ta("LEI:B", "esef", date(2024, 12, 31), 100.0), ta("LEI:B", "esef", date(2023, 12, 31), 90.0),  # 2 years: coincidence
                        ta("LEI:C", "esef", date(2024, 12, 31), 100.0, "USD"), ta("LEI:C", "esef", date(2023, 12, 31), 90.0, "USD")])
    r = match(fin)
    assert r[["sec_company_id", "esef_company_id"]].values.tolist() == [["CIK:1", "LEI:A"]]
