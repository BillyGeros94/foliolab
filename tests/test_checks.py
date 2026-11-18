from datetime import date

import numpy as np
import pandas as pd

from pipeline.checks import check_esef_report, check_fx, check_price_series, check_restatements, first_regular_trading
from pipeline.parse_esef import facts_frame, parse_period

END = date(2024, 12, 31)


def test_parse_period_midnight_convention():
    assert parse_period("2025-01-01T00:00:00") == ("instant", None, date(2024, 12, 31))
    assert parse_period("2024-01-01T00:00:00/2025-01-01T00:00:00") == ("duration", date(2024, 1, 1), date(2024, 12, 31))
    assert parse_period("2024-12-31") == ("instant", None, date(2024, 12, 31))       # plain dates stay


def doc(*facts):
    return {"facts": {str(i): {"value": v, "dimensions": {"concept": c, "entity": "e", "period": p, "unit": "iso4217:EUR", **extra}}
                      for i, (c, p, v, extra) in enumerate(facts)}}


INST, DUR = "2025-01-01T00:00:00", "2024-01-01T00:00:00/2025-01-01T00:00:00"


def good_report(assets=100.0, equity=40.0, liab=60.0, eql=100.0, profit=5.0):
    return facts_frame(doc(("ifrs-full:Assets", INST, assets, {}), ("ifrs-full:Equity", INST, equity, {}),
                           ("ifrs-full:Liabilities", INST, liab, {}), ("ifrs-full:EquityAndLiabilities", INST, eql, {}),
                           ("ifrs-full:ProfitLoss", DUR, profit, {}),
                           ("ifrs-full:Revenue", DUR, 999.0, {"ifrs-full:SegmentsAxis": "x"})))


def test_clean_report_has_no_issues():
    assert check_esef_report("X", good_report(), END) == []


def test_unbalanced_report_is_an_error():
    checks = {i["check"] for i in check_esef_report("X", good_report(eql=120.0), END)}
    assert "assets_ne_equity_and_liabilities" in checks


def test_dimensional_facts_are_ignored_for_headlines():
    f = good_report()
    assert f[f.concept == "ifrs-full:Revenue"].dimensional.all()


def test_missing_balance_sheet_at_year_end_is_an_error():
    f = facts_frame(doc(("ifrs-full:Assets", "2024-01-01T00:00:00", 100.0, {})))     # only last year's value
    assert "no_balance_sheet_at_year_end" in {i["check"] for i in check_esef_report("X", f, END)}


def test_restatement_is_flagged():
    r2023 = facts_frame(doc(("ifrs-full:Assets", "2024-01-01T00:00:00", 100.0, {})))
    r2024 = facts_frame(doc(("ifrs-full:Assets", INST, 110.0, {}), ("ifrs-full:Assets", "2024-01-01T00:00:00", 103.0, {})))
    issues = check_restatements("X", {date(2023, 12, 31): r2023, END: r2024})
    assert len(issues) == 1 and "+3.0%" in issues[0]["detail"]


def prices(closes, volumes=None, splits=None):
    idx = pd.bdate_range("2020-01-01", periods=len(closes))
    return pd.DataFrame({"Close": closes, "Volume": volumes if volumes is not None else [1000] * len(closes),
                         "Stock Splits": splits if splits is not None else [0] * len(closes)}, index=idx)


def test_split_explains_a_jump_but_an_unexplained_jump_is_flagged():
    base = list(np.linspace(100, 101, 100))
    with_split = base[:50] + [x / 4 for x in base[50:]]
    s = [0] * 100
    s[50] = 4
    assert not [i for i in check_price_series("T", prices(with_split, splits=s)) if i["check"] == "unexplained_jump"]
    assert [i for i in check_price_series("T", prices(with_split)) if i["check"] == "unexplained_jump"]


def test_filler_history_and_stale_runs():
    vols = [0] * 100 + [1000] * 200
    closes = [10.0] * 100 + list(np.linspace(10, 20, 200))
    df = prices(closes, volumes=vols)
    assert first_regular_trading(df) == df.index[100]
    checks = {i["check"] for i in check_price_series("T", df)}
    assert "filler_history" in checks and "stale_run" not in checks           # the flat filler period is excluded


def test_pence_suspect():
    assert "pence_suspect" in {i["check"] for i in check_price_series("X.L", prices([1.2] * 100), "GBp")}


def test_fx_checks():
    fx = pd.DataFrame({"Date": ["2024-01-02", "2024-01-03", "2024-01-04"], "USD": [1.1, 1.1, 2.0]})
    checks = {i["check"] for i in check_fx(fx, currencies=("USD", "XYZ"))}
    assert {"big_move", "missing_currency"} <= checks


def test_glitch_vs_lasting_jump():
    from pipeline.checks import spike_glitches
    glitch = pd.Series([15.8, 15.8, 3.2, 15.75, 16.1])
    assert spike_glitches(glitch).tolist() == [False, False, True, False, False]
    lasting = pd.Series([10.0, 10.0, 4.0, 4.1, 4.0])
    assert not spike_glitches(lasting).any()
    checks = {i["check"] for i in check_price_series("T", prices([15.8] * 50 + [3.2] + [15.8 + i * 0.01 for i in range(50)]))}
    assert "spike_glitch" in checks and "unexplained_jump" not in checks
    holiday = pd.Series([16.0] * 10 + [32.0, 32.0] + [16.0] * 10)            # two-day glitch
    assert spike_glitches(holiday).sum() == 2
    real = pd.Series([10.0] * 20 + [16.0] * 20)                               # real lasting +60%
    assert not spike_glitches(real).any()


def test_uk_layout_without_total_assets_is_not_an_error_if_it_balances():
    f = facts_frame(doc(("ifrs-full:CurrentAssets", INST, 30.0, {}), ("ifrs-full:NoncurrentAssets", INST, 70.0, {}),
                        ("ifrs-full:Equity", INST, 40.0, {}), ("ifrs-full:Liabilities", INST, 60.0, {}),
                        ("ifrs-full:ProfitLoss", DUR, 5.0, {})))
    issues = {i["check"]: i["severity"] for i in check_esef_report("TSCO", f, END)}
    assert issues == {"missing_assets_tag": "warning"}
    f2 = facts_frame(doc(("ifrs-full:CurrentAssets", INST, 30.0, {}), ("ifrs-full:NoncurrentAssets", INST, 90.0, {}),
                         ("ifrs-full:Equity", INST, 40.0, {}), ("ifrs-full:Liabilities", INST, 60.0, {})))
    assert "derived_assets_unbalanced" in {i["check"] for i in check_esef_report("TSCO", f2, END)}


def test_zero_volume_day_cannot_move_the_price():
    from pipeline.checks import zero_volume_moves
    df = pd.DataFrame({"Close": [100.0, 153.0, 101.0, 101.0], "Volume": [10, 0, 10, 0]})
    assert zero_volume_moves(df).tolist() == [False, True, False, False]


def test_a_real_crash_on_the_last_day_is_not_a_glitch():
    from pipeline.checks import spike_glitches
    assert not spike_glitches(pd.Series([100.0] * 30 + [40.0])).any()


def test_frozen_price_with_zero_volume_is_missing_data():
    closes = list(np.linspace(10, 11, 300)) + [11.0] * 15 + list(np.linspace(11, 12, 100))
    vols = [1000] * 300 + [0] * 15 + [1000] * 100
    checks = {i["check"]: i["severity"] for i in check_price_series("T", prices(closes, volumes=vols))}
    assert checks.get("missing_data_run") == "error"


def test_history_before_2000_is_not_checked():
    idx = pd.bdate_range("1998-01-01", periods=1000)
    closes = [1.0] * 400 + list(np.linspace(30, 40, 600))          # pre-2000 nonsense level
    df = pd.DataFrame({"Close": closes, "Volume": [1000] * 1000, "Stock Splits": [0] * 1000}, index=idx)
    checks = {i["check"] for i in check_price_series("T", df)}
    assert "history_before_use_start" in checks and "unexplained_jump" not in checks


def test_process_prices_pence_and_flags():
    from pipeline.process_prices import process
    idx = pd.bdate_range("2019-12-02", periods=300)
    closes = [1000.0] * 300
    closes[150] = 3000.0                                   # glitch
    df = pd.DataFrame({"Open": closes, "High": closes, "Low": closes, "Close": closes, "Adj Close": closes,
                       "Volume": [100] * 300, "Dividends": 0.0, "Stock Splits": 0.0}, index=idx)
    df.index.name = "date"
    out = process("X.L", df, "GBp")
    assert out.currency.iloc[0] == "GBP" and out.close.iloc[200] == 10.0              # pence -> pounds
    assert (out.loc[out.date < "2000-01-03", "quality_flag"] == "pre_use_start").all()
    assert out.loc[150, "quality_flag"] == "glitch"
    assert (out.loc[out.date >= "2000-01-03"].drop(index=150).quality_flag == "").all()


def test_unknown_currency_makes_prices_unusable():
    from pipeline.process_prices import process
    idx = pd.bdate_range("2020-01-01", periods=100)
    df = pd.DataFrame({"Close": [10.0] * 100, "Volume": [5] * 100}, index=idx)
    df.index.name = "date"
    out = process("X.L", df, None)
    assert (out.quality_flag == "currency_unknown").all() and out.currency.dtype == "string"


def sec_rows(rows):
    return pd.DataFrame(rows, columns=["concept", "unit", "start", "end", "value", "accn", "form", "filed"])


def test_sec_company_checks():
    from pipeline.checks import check_sec_company
    d = lambda s: pd.Timestamp(s).date()
    good = sec_rows([("Assets", "USD", None, d("2024-12-31"), 100.0, "a1", "10-K", d("2025-02-01")),
                     ("LiabilitiesAndStockholdersEquity", "USD", None, d("2024-12-31"), 100.0, "a1", "10-K", d("2025-02-01")),
                     ("Assets", "USD", None, d("2025-12-31"), 110.0, "a2", "10-K", d("2026-02-01")),
                     ("LiabilitiesAndStockholdersEquity", "USD", None, d("2025-12-31"), 110.0, "a2", "10-K", d("2026-02-01"))])
    assert check_sec_company("X", good, today="2026-11-15") == []
    bad = pd.concat([good, sec_rows([("Assets", "USD", None, d("2024-12-31"), 104.0, "a2", "10-K", d("2026-02-01")),
                                     ("LiabilitiesAndStockholdersEquity", "USD", None, d("2023-12-31"), 90.0, "a0", "10-K", d("2022-02-01")),
                                     ("Assets", "USD", None, d("2023-12-31"), 95.0, "a0", "10-K", d("2022-02-01"))])])
    checks = {i["check"] for i in check_sec_company("X", bad, today="2026-11-15")}
    assert {"restated", "assets_ne_liabilities_and_equity", "missing_years"} <= checks
    old = good.assign(filed=d("2024-01-01"))
    assert "stopped_filing" in {i["check"] for i in check_sec_company("X", old, today="2026-11-15")}


def test_raw_source_checks_report_without_failing_in_the_update(tmp_path, monkeypatch):
    # first live update (2026-11-18): checks.py exits 1 whenever any source error exists (always ~4,700),
    # which stopped the update; inside the update it reports
    from pipeline import checks
    err = [{"source": "esef", "check": "download_failed", "severity": "error", "company": "X", "detail": "x"}]
    for f in ("run_esef", "run_sec", "run_prices", "run_fx"):
        monkeypatch.setattr(checks, f, (lambda e: (lambda: e))(err if f == "run_esef" else []))
    monkeypatch.setattr(checks, "OUT", tmp_path / "issues.csv")
    monkeypatch.setattr(checks.logs, "setup", lambda: None)
    assert checks.main([]) == 1                      # on its own: strict, as before
    assert checks.main(["--report"]) == 0            # in the update
    from pipeline import update
    assert ["pipeline.checks", "--report"] in update.FETCH_STEPS
