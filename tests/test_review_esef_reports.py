from datetime import date

import pandas as pd

from pipeline.extract_esef import numeric_facts
from pipeline.review_esef_reports import has_twelve_months, supports, true_end


def facts(*rows):
    return pd.DataFrame(rows, columns=["concept", "period_type", "start", "end", "dimensions"])


def year(concept, start, end, n=1):
    return [(concept, "duration", start, end, "")] * n


def test_true_end_from_the_facts_not_the_metadata():
    # a filing labelled 2026-12-31 by the site, with FY2025 and FY2024 figures
    f = facts(*year("ifrs-full:Revenue", date(2025, 1, 1), date(2025, 12, 31), 10),
              *year("ifrs-full:Revenue", date(2024, 1, 1), date(2024, 12, 31), 10))
    assert true_end(f) == date(2025, 12, 31)


def test_true_end_ignores_a_misdated_balance_sheet_and_stray_facts():
    # Tesmec: balance sheet dated 2024-01-31, income statement to 2024-12-31;
    # ABF: two stray facts end on 30 Sept, the real year ends 17 Sept
    f = facts(("ifrs-full:Assets", "instant", None, date(2024, 1, 31), ""),
              *year("ifrs-full:Revenue", date(2024, 1, 1), date(2024, 12, 31), 8),
              *year("ifrs-full:Revenue", date(2023, 1, 1), date(2023, 12, 31), 8))
    assert true_end(f) == date(2024, 12, 31)
    abf = facts(*year("ifrs-full:Revenue", date(2021, 9, 19), date(2022, 9, 17), 12),
                *year("ifrs-full:Revenue", date(2021, 10, 1), date(2022, 9, 30), 2))
    assert true_end(abf) == date(2022, 9, 17)


def test_true_end_without_flows_uses_the_latest_assets_date():
    # the equity statement repeats last year's equity: a count of dates would pick 2024
    f = facts(("ifrs-full:Assets", "instant", None, date(2025, 12, 31), ""), ("ifrs-full:Assets", "instant", None, date(2024, 12, 31), ""),
              *[("ifrs-full:Equity", "instant", None, date(2024, 12, 31), "")] * 3)
    assert true_end(f) == date(2025, 12, 31)


def test_metadata_kept_when_the_report_supports_it():
    # an 18-month transition report to 2023-03-31: no 12-month figure ends on its date, but its
    # balance sheet and 18-month figures do - keep the date (it is NOT the 2021 comparative)
    f = facts(*[("ifrs-full:Assets", "instant", None, date(2023, 3, 31), "")] * 5,
              *year("ifrs-full:Revenue", date(2021, 10, 1), date(2023, 3, 31), 10),
              *year("ifrs-full:Revenue", date(2020, 10, 1), date(2021, 9, 30), 10))
    assert supports(f, date(2023, 3, 31))
    hermes = facts(*year("ifrs-full:Revenue", date(2025, 1, 1), date(2025, 12, 31), 10))
    assert not supports(hermes, date(2026, 12, 31))


def test_any_twelve_month_figure_makes_it_annual():
    f = facts(("ifrs-full:CashFlowsFromUsedInOperatingActivities", "duration", date(2024, 1, 1), date(2024, 12, 31), ""))
    assert has_twelve_months(f, date(2024, 12, 31))
    half = facts(("ifrs-full:ProfitLoss", "duration", date(2024, 7, 1), date(2024, 12, 31), ""))
    assert not has_twelve_months(half, date(2024, 12, 31))


def test_fact_without_value_is_skipped():
    doc = {"facts": {"1": {"dimensions": {"concept": "x:Y", "entity": "e", "period": "2025-01-01T00:00:00", "unit": "iso4217:EUR"}}}}
    assert numeric_facts(doc).empty


def test_rerun_changes_nothing_and_says_so(tmp_path, monkeypatch, caplog):
    import logging
    from pipeline import review_esef_reports as rv
    f = facts(*year("ifrs-full:Revenue", date(2024, 1, 1), date(2024, 12, 31), 5))
    f.to_parquet(tmp_path / "a.parquet")
    cols = ["yf_ticker", "lei", "period_end", "fxo_id", "date_added", "file", "status", "annual_check"]
    pd.DataFrame([["X", "L1", "2024-12-31", "f1", "2025-03-01", (tmp_path / "a.parquet").as_posix(), "ok", "annual"],
                  ["X", "L1", "2024-12-31", "f2", "2025-04-01", (tmp_path / "a.parquet").as_posix(), "ok", "annual"],
                  ["X", "L1", "2023-12-31", "f3", "2024-03-01", None, "failed", None]],
                 columns=cols).to_csv(tmp_path / "m.csv", index=False)
    for k, v in {"MANIFEST": tmp_path / "m.csv", "UNIVERSE": tmp_path / "none.csv", "SHIFTS": tmp_path / "none.csv",
                 "PARENT_ONLY": tmp_path / "none.csv"}.items():
        monkeypatch.setattr(rv, k, v)
    monkeypatch.setattr(rv.logs, "setup", lambda: None)
    caplog.set_level(logging.INFO, logger="review_esef_reports")
    rv.main()                                                   # first run: f1 becomes the duplicate of the later f2
    assert "1 reports changed" in caplog.text
    first = (tmp_path / "m.csv").read_bytes()
    caplog.clear()
    rv.main()
    assert "0 reports changed" in caplog.text
    assert (tmp_path / "m.csv").read_bytes() == first
