import pandas as pd

from pipeline.companies import load_companies, split_ids
from pipeline.fetch_esef_universe import choose_annual
from pipeline.fetch_prices import merge_new


def filing(period_end, name, country="GR", added="2025-01-01", json=True):
    return {"period_end": period_end, "country": country, "date_added": added,
            "json_url": f"/x/{name}.json" if json else None}


def test_choose_annual_prefers_english_version():
    chosen = choose_annual([filing("2024-12-31", "A-2024-12-31-el", added="2026-10-23"),
                            filing("2024-12-31", "A-2024-12-31-en", added="2025-05-08")], 12, "GR")
    assert [f["json_url"] for f in chosen] == ["/x/A-2024-12-31-en.json"]


def test_choose_annual_prefers_home_country():
    chosen = choose_annual([filing("2024-12-31", "AZ-se", country="SE", added="2025-03-02"),
                            filing("2024-12-31", "AZ-gb", country="GB", added="2025-03-01")], 12, "GB")
    assert chosen[0]["country"] == "GB"


def test_choose_annual_drops_interim_reports_and_missing_json():
    chosen = choose_annual([filing("2024-06-30", "half-year"), filing("2024-12-31", "annual"),
                            filing("2023-12-31", "no-json", json=False)], 12, "DK")
    assert [f["period_end"] for f in chosen] == ["2024-12-31"]


def test_choose_annual_february_year_end():
    chosen = choose_annual([filing("2025-02-22", "t25"), filing("2024-02-24", "t24")], 2, "GB")
    assert [f["period_end"] for f in chosen] == ["2024-02-24", "2025-02-22"]


def test_merge_new_fresh_rows_win_and_stay_sorted():
    idx = pd.to_datetime(["2026-11-10", "2026-11-11", "2026-11-12"])
    old = pd.DataFrame({"Close": [1.0, 2.0, 3.0]}, index=idx)
    new = pd.DataFrame({"Close": [3.5, 4.0]}, index=pd.to_datetime(["2026-11-12", "2026-11-13"]))
    merged = merge_new(old, new)
    assert merged["Close"].tolist() == [1.0, 2.0, 3.5, 4.0]
    assert merged.index.is_monotonic_increasing


def test_companies_csv_is_consistent():
    c = load_companies()
    assert c.company_id.is_unique and c.yf_ticker.is_unique
    assert set(c.financials_source) <= {"sec", "esef"}
    assert (c[c.financials_source == "sec"].cik != "").all()
    leis = [x for v in c[c.financials_source == "esef"].lei for x in split_ids(v)]
    assert leis and all(len(x) == 20 for x in leis)                         # LEIs are 20 characters
    ciks = [x for v in c[c.financials_source == "sec"].cik for x in split_ids(v)]
    assert ciks and all(x.isdigit() for x in ciks)
    assert c.fy_end_month.between(1, 12).all()


def test_split_ids():
    assert split_ids("A|B") == ["A", "B"] and split_ids("A") == ["A"] and split_ids("") == []


def test_windows_reserved_ticker_names():
    from pipeline.companies import file_stem, ticker_from_stem
    assert file_stem("PRN.L") == "_PRN.L" and ticker_from_stem("_PRN.L") == "PRN.L"
    assert file_stem("AAPL") == "AAPL" and ticker_from_stem("AAPL") == "AAPL"
    assert file_stem("CON.DE") == "_CON.DE"


def test_current_tolerates_a_few_tickers_without_data(tmp_path, monkeypatch):
    from pipeline import build_db, fetch_prices as fp
    tickers = [f"T{i}" for i in range(40)]
    monkeypatch.setattr(build_db, "companies_frames", lambda: (pd.DataFrame({"yf_ticker": tickers}), None))
    monkeypatch.setattr(fp, "RAW_DIR", tmp_path)
    monkeypatch.setattr(fp, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(fp, "CURRENT_PAUSE_SECONDS", 0)
    monkeypatch.setattr(fp.logs, "setup", lambda: None)

    class NoShares:
        def __init__(self, t): pass
        def get_shares_full(self, start): return None
    monkeypatch.setattr(fp.yf, "Ticker", NoShares)
    day = pd.DataFrame({"Close": [1.0]}, index=pd.DatetimeIndex(["2026-11-16"], name="date"))

    def history(no_data):
        def f(t, start=None, sleep=None):
            if t in no_data:
                raise ValueError("empty response")
            return day
        return f
    monkeypatch.setattr(fp, "fetch_history", history({"T1", "T2"}))           # 2 of 40: normal
    assert fp.main(["--current"]) == 0
    assert len(list(tmp_path.glob("*.parquet"))) == 38
    monkeypatch.setattr(fp, "fetch_history", history({"T1", "T2", "T3"}))     # 3 of 40 (over 5%): Yahoo trouble
    assert fp.main(["--current"]) == 1


def test_shares_due_after_four_weeks(tmp_path):
    import os
    from pipeline import fetch_prices as fp
    f = tmp_path / "X_shares.parquet"
    assert fp.shares_due(f)                                    # no file yet
    f.write_bytes(b"x")
    now = f.stat().st_mtime
    assert not fp.shares_due(f, now + 27 * 86400)
    assert fp.shares_due(f, now + 29 * 86400)
    os.utime(f, (now - 29 * 86400, now - 29 * 86400))
    assert fp.shares_due(f)
