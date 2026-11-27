from datetime import date

import pandas as pd

from pipeline.verify_links import compare, esef_assets, japan_assets, record_korea, sec_assets, status

FX = pd.DataFrame({"USD": [1.10], "GBP": [0.85]}, index=pd.to_datetime(["2024-12-31"]))


def facts(*rows):
    return pd.DataFrame(rows, columns=["concept", "period_type", "end", "unit", "value", "dimensions"])


END = date(2024, 12, 31)


def test_esef_assets_priority_and_uk_derivation():
    f = facts(("ifrs-full:Assets", "instant", END, "iso4217:EUR", 100.0, ""),
              ("ifrs-full:Assets", "instant", END, "iso4217:EUR", 999.0, '{"seg": "x"}'))
    assert esef_assets(f, END) == (100.0, "EUR", "Assets")
    uk = facts(("ifrs-full:CurrentAssets", "instant", END, "iso4217:GBP", 30.0, ""),
               ("ifrs-full:NoncurrentAssets", "instant", END, "iso4217:GBP", 70.0, ""))
    assert esef_assets(uk, END) == (100.0, "GBP", "CurrentAssets+NoncurrentAssets")


def test_sec_assets_latest_filing_wins():
    f = pd.DataFrame([("Assets", "USD", None, END, 100.0, "10-K", date(2025, 2, 1)),
                      ("Assets", "USD", None, END, 103.0, "10-K", date(2026, 2, 1)),      # restated next year
                      ("Assets", "USD", None, END, 999.0, "10-Q", date(2025, 5, 1))],
                     columns=["concept", "unit", "start", "end", "value", "form", "filed"])
    a = sec_assets(f)
    assert a.value.tolist() == [103.0]


def test_compare_matches_dates_within_a_week_and_converts_currency():
    filing = pd.DataFrame([{"end": date(2024, 12, 28), "value": 100.0, "currency": "EUR"}])   # 52/53-week year
    yrs = compare(filing, {"2024-12-31": {"Total Assets": 110.0}}, "USD", FX)
    assert len(yrs) == 1 and abs(yrs["diff"].iloc[0]) < 1e-9                                  # 100 EUR = 110 USD


def test_status_thresholds():
    assert status(pd.DataFrame({"diff": [0.001, -0.015]}))[0] == "verified"
    assert status(pd.DataFrame({"diff": [0.05]}))[0] == "close"
    assert status(pd.DataFrame({"diff": [0.9]}))[0] == "mismatch"
    assert status(pd.DataFrame({"diff": []}))[0] == "unverifiable"


def test_status_ignores_scale_error_years():
    assert status(pd.DataFrame({"diff": [0.0, -0.999, 0.001]}))[0] == "verified"     # Netcompany: one report in thousands
    assert status(pd.DataFrame({"diff": [9.0]}))[0] == "unverifiable"               # only a x10 year: cannot judge


def test_assets_tag_holding_equity_uses_subtotals():
    f = facts(("ifrs-full:Assets", "instant", END, "iso4217:GBP", 275.1, ""), ("ifrs-full:Equity", "instant", END, "iso4217:GBP", 275.1, ""),
              ("ifrs-full:CurrentAssets", "instant", END, "iso4217:GBP", 103.7, ""),
              ("ifrs-full:NoncurrentAssets", "instant", END, "iso4217:GBP", 475.8, ""))
    v, cur, how = esef_assets(f, END)
    assert abs(v - 579.5) < 1e-9 and "equity" in how


def test_same_number_in_two_currencies_is_a_label_not_a_conversion():
    filing = pd.DataFrame([{"end": END, "value": 151096254.0, "currency": "EUR"}])
    yrs = compare(filing, {"2024-12-31": {"Total Assets": 151096254.0}}, "GBP", FX)
    assert yrs["diff"].iloc[0] == 0 and yrs["currency_label_only"].iloc[0]


def test_esef_assets_reads_the_draft_ifrs_prefix():
    from datetime import date
    facts = pd.DataFrame([("ifrs:Assets", "instant", date(2020, 12, 31), "iso4217:CZK", 702.0, "")],
                         columns=["concept", "period_type", "end", "unit", "value", "dimensions"])
    v, cur, _ = esef_assets(facts, date(2020, 12, 31))
    assert v == 702.0 and cur == "CZK"


def test_korea_links_by_stock_code_and_companies_without_a_report(tmp_path):
    p = tmp_path / "2024-12-31.parquet"
    facts(("ifrs-full:Assets", "instant", END, "iso4217:KRW", 514.5e12, None)).to_parquet(p, index=False)
    manifest = pd.DataFrame([{"corp_code": "00126380", "period_end": "2024-12-31", "file": str(p)}])
    universe = pd.DataFrame([{"company_id": "DART:00126380", "corp_code": "00126380", "yf_ticker": "005930.KS"},
                             {"company_id": "DART:01234567", "corp_code": "01234567", "yf_ticker": "0220W0.KS"}])
    seen = []
    record_korea(lambda src, t, key, f: seen.append((src, t, key, f)), manifest, universe)
    assert [(s, t, k) for s, t, k, _ in seen] == [("dart", "005930.KS", "DART:00126380"), ("dart", "0220W0.KS", "DART:01234567")]
    assert seen[0][3].to_dict("records") == [{"end": END, "value": 514.5e12, "currency": "KRW", "how": "Assets"}]
    assert seen[1][3].empty


def test_japan_assets_take_the_statements_first_then_the_summary(tmp_path):
    rows = []
    for name, facts in (("jgaap", [("jppfs:Assets", 431.7e12), ("jpsum:TotalAssets", 431.7e12)]),
                        ("usgaap", [("jpsum:TotalAssets", 16.9e12)]),
                        ("other_year", [("jppfs:Assets", 1.0)])):
        p = tmp_path / f"{name}.parquet"
        end = date(2023, 3, 31) if name == "other_year" else date(2025, 3, 31)
        pd.DataFrame([{"concept": c, "end": end, "unit": "iso4217:JPY", "value": v, "dimensions": ""} for c, v in facts]).to_parquet(p)
        rows.append({"period_end": "2025-03-31", "file": str(p)})
    got = japan_assets(pd.DataFrame(rows))
    assert list(got.how) == ["jppfs:Assets", "jpsum:TotalAssets"] and list(got.value) == [431.7e12, 16.9e12]
    assert set(got.currency) == {"JPY"}
