import json
from datetime import date

import pandas as pd

from pipeline import fetch_esef_universe as fu


def f(period_end, url="/x.json"):
    return {"period_end": period_end, "json_url": url}


def test_fiscal_month_single_month(tmp_path, monkeypatch):
    monkeypatch.setattr(fu, "YAHOO_DIR", tmp_path)
    assert fu.fiscal_month([f("2023-02-25"), f("2024-02-24")], "TSCO.L") == (2, "only_month_filed")


def test_fiscal_month_quarterly_filer_waits_for_yahoo_then_uses_it(tmp_path, monkeypatch):
    monkeypatch.setattr(fu, "YAHOO_DIR", tmp_path)
    filings = [f("2024-03-31"), f("2024-06-30"), f("2024-09-30"), f("2024-12-31")]
    assert fu.fiscal_month(filings, "NOVO-B.CO") == (0, "deferred_no_yahoo_yet")
    ts = int(pd.Timestamp("2024-12-31").timestamp())
    (tmp_path / "NOVO-B.CO.json").write_text(json.dumps({"info": {"lastFiscalYearEnd": ts}}))
    assert fu.fiscal_month(filings, "NOVO-B.CO") == (12, "yahoo_lastFiscalYearEnd")


def test_is_annual(tmp_path):
    rows = [("ifrs-full:ProfitLoss", "duration", date(2024, 1, 1), date(2024, 12, 31), ""),
            ("ifrs-full:ProfitLoss", "duration", date(2024, 10, 1), date(2024, 12, 31), "")]
    df = pd.DataFrame(rows, columns=["concept", "period_type", "start", "end", "dimensions"])
    df.to_parquet(tmp_path / "a.parquet")
    df.iloc[[1]].to_parquet(tmp_path / "q.parquet")
    assert fu.is_annual(tmp_path / "a.parquet", "2024-12-31")
    assert not fu.is_annual(tmp_path / "q.parquet", "2024-12-31")


def test_append_keeps_columns_aligned_after_review_added_columns(tmp_path, monkeypatch):
    path = tmp_path / "manifest.csv"
    monkeypatch.setattr(fu, "MANIFEST", path)
    fu.append({"yf_ticker": "A", "lei": "L1", "period_end": "2024-12-31", "status": "ok"})
    m = pd.read_csv(path, dtype=str)
    m.insert(3, "period_end_meta", m.period_end)                # what review_esef_reports does
    m["duplicate_of_later"] = "False"
    m.to_csv(path, index=False)
    fu.append({"yf_ticker": "B", "lei": "L2", "period_end": "2025-03-31", "period_end_meta": "2025-03-31", "status": "ok"})
    back = pd.read_csv(path, dtype=str)
    assert back.loc[1, "lei"] == "L2" and back.loc[1, "status"] == "ok" and back.loc[1, "period_end_meta"] == "2025-03-31"


def test_months_by_frequency():
    filings = [f("2023-03-31"), f("2024-03-31"), f("2024-09-30"), f("2025-03-31"), f("2024-12-31", url=None)]
    assert fu.months_by_frequency(filings) == [3, 9]


def _f(fxo, end):
    return {"fxo_id": fxo, "period_end": end, "json_url": f"/{fxo}.json", "country": "NL", "date_added": "2024-01-01"}


def test_gap_candidates_53_week_year_and_publication_dates():
    # Ahold: FY2021 ends 2 Jan 2022; Unilever-style: FY2023 labelled with its publication date
    annual = [date(2023, 12, 31), date(2024, 12, 29)]
    filings = [_f("a21", "2022-01-02"), _f("u23pub", "2023-02-09"), _f("a23", "2023-12-31"), _f("a24", "2024-12-29"),
               _f("q1", "2024-03-31")]
    got = fu.gap_candidates(annual, filings, done={"a23", "a24"}, first_year=2021)
    assert {(str(e), f["fxo_id"]) for e, f in got} == {("2021-12-31", "a21"), ("2022-12-31", "u23pub")}
    # nothing to do when every year is there
    assert fu.gap_candidates(annual, filings, done=set(), first_year=2023) == []


def test_empty_report_is_failed_not_ok(tmp_path, monkeypatch):
    # Bluenord 2025: the site's JSON has facts with no concept and no value
    monkeypatch.setattr(fu, "MANIFEST", tmp_path / "m.csv")
    monkeypatch.setattr(fu, "RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(fu, "PROCESSED", tmp_path / "facts")
    monkeypatch.setattr(fu, "download", lambda s, url, path: None)
    def fake_extract(raw, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"concept": []}).to_parquet(out)
        return {"facts": 0, "facts_nondimensional": 0}
    monkeypatch.setattr(fu, "extract", fake_extract)
    c = pd.DataFrame([{"yf_ticker": "X.OL", "lei": "L1", "country": "NO"}]).itertuples().__next__()
    f = _f("f1", "2025-12-31")
    f["country"] = "NO"
    assert fu.process(None, c, [f], 12, "test", set()) == 0
    row = pd.read_csv(tmp_path / "m.csv").iloc[0]
    assert row.status == "failed" and "no numeric facts" in row.error
    assert not (tmp_path / "facts" / "L1" / "2025-12-31.parquet").exists()      # a retry downloads again
