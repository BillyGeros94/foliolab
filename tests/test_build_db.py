from datetime import date

import pandas as pd

from pipeline.build_db import split_failing


def test_error_figures_are_withheld_and_the_rest_kept():
    fin = pd.DataFrame([
        {"company_id": "LEI:A", "fiscal_year_end": date(2021, 12, 31), "metric": m, "value": v}
        for m, v in [("eps_basic", 7820.0), ("eps_diluted", 7760.0), ("net_income", 646.6e6), ("revenue", 2.9e9)]
    ] + [{"company_id": "LEI:A", "fiscal_year_end": date(2022, 12, 31), "metric": "eps_basic", "value": 7.87}])
    issues = pd.DataFrame([
        {"check": "eps_implied", "severity": "error", "company_id": "LEI:A", "fiscal_year_end": "2021-12-31",
         "metric": "eps_basic", "detail": "x"},
        {"check": "jump", "severity": "warning", "company_id": "LEI:A", "fiscal_year_end": "2021-12-31",
         "metric": "revenue", "detail": "y"}])
    kept, withheld = split_failing(fin, issues)
    assert sorted(withheld.metric) == ["eps_basic", "eps_diluted"]          # diluted goes with basic
    assert set(withheld.check) == {"eps_implied"}
    assert len(kept) == 3 and "revenue" in set(kept.metric)                 # a warning does not withhold


def test_wrong_accounts_fall_back_to_the_original_report():
    fin = pd.DataFrame([
        {"company_id": "LEI:F", "fiscal_year_end": date(2024, 12, 31), "metric": "total_equity", "value": 95.6e6,
         "value_reported": 702.0e6, "value_latest": 95.6e6, "filing_id": "R2024", "filing_id_latest": "R2025", "correction": None},
        {"company_id": "LEI:F", "fiscal_year_end": date(2025, 12, 31), "metric": "total_equity", "value": 126.1e6,
         "value_reported": 126.1e6, "value_latest": 126.1e6, "filing_id": "R2025", "filing_id_latest": "R2025", "correction": None}])
    detail = "report R2025: total assets 128,396,000 vs Yahoo 1,718,993,000 (parent-only or wrong statements)"
    issues = pd.DataFrame([{"check": "wrong_accounts", "severity": "error", "company_id": "LEI:F", "fiscal_year_end": y,
                            "metric": "total_equity", "detail": detail} for y in ("2024-12-31", "2025-12-31")])
    kept, withheld = split_failing(fin, issues)
    assert kept.value.tolist() == [702.0e6] and "parent-only" in kept.correction.iloc[0]   # 2024: its own report
    assert withheld.fiscal_year_end.tolist() == [date(2025, 12, 31)]                      # 2025: no other source


def test_link_basis():
    from pipeline.build_db import link_basis
    assert link_basis("verified", "auto", False) == "figures"
    assert link_basis("unverifiable", "isin", False) == "identifiers"
    assert link_basis("mismatch", "isin", False) == "unconfirmed"      # identifiers never outweigh contradicting figures
    assert link_basis("mismatch", "isin", True) == "reviewed"
    assert link_basis("unverifiable", "auto", False) == "unconfirmed"


def test_viewer_links_and_publication_dates_from_the_cached_filing_lists(tmp_path):
    import json

    from pipeline.build_db import esef_index_links
    (tmp_path / "L1.json").write_text(json.dumps([
        {"fxo_id": "L1-2024", "viewer_url": "/L1/2024/reports/ixbrlviewer.html", "published": "2025-02-24 00:00:00"},
        {"fxo_id": "L1-2023"}]), encoding="utf-8")                  # cached before the fields were kept
    d = esef_index_links(tmp_path).set_index("fxo_id")
    assert d.loc["L1-2024"].tolist() == ["/L1/2024/reports/ixbrlviewer.html", "2025-02-24 00:00:00"]
    assert d.loc["L1-2023"].isna().all()
