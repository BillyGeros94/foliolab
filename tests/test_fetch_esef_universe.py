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


def test_a_retried_report_keeps_one_row(tmp_path, monkeypatch):
    """Manifest housekeeping: a report retried every update replaces its own 'failed' row; success drops it; every
    other row comes back value for value (the build's per-company inputs read these rows)."""
    path = tmp_path / "manifest.csv"
    monkeypatch.setattr(fu, "MANIFEST", path)
    fu.append({"lei": "L1", "period_end": "2024-12-31", "fxo_id": "1", "status": "ok", "facts": "120"})
    fu.append({"lei": "L2", "period_end": "2024-12-31", "fxo_id": "2", "status": "failed", "error": "no numeric facts"})
    fu.append({"lei": "L3", "period_end": "2024-12-31", "fxo_id": "3", "status": "ok", "facts": "7"})
    before = pd.read_csv(path, dtype=str)
    for _ in range(3):                                              # three more updates, the site still broken
        fu.append({"lei": "L2", "period_end": "2024-12-31", "fxo_id": "2", "status": "failed", "error": "still none"})
    m = pd.read_csv(path, dtype=str)
    assert len(m) == 3 and list(m.fxo_id) == ["1", "2", "3"] and m.error.iloc[1] == "still none"
    pd.testing.assert_frame_equal(m[m.fxo_id != "2"].reset_index(drop=True),
                                  before[before.fxo_id != "2"].reset_index(drop=True))
    fu.append({"lei": "L2", "period_end": "2024-12-31", "fxo_id": "2", "status": "ok", "facts": "90"})
    m = pd.read_csv(path, dtype=str)
    assert len(m) == 3 and set(m[m.fxo_id == "2"].status) == {"ok"}                  # the site fixed it
    fu.append({"lei": "L4", "period_end": "2024-12-31", "fxo_id": "4", "status": "failed", "error": "x"})
    assert len(pd.read_csv(path, dtype=str)) == 4                    # a first failure is still written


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


def _manifest(rows):
    return pd.DataFrame(rows, columns=["lei", "period_end", "fy_month", "status", "annual_check"])


def test_due_leis_window_d55():
    # last report Dec 2024 -> next year end Dec 2025: due from 30 Apr 2026 until 31 Dec 2027
    m = _manifest([("A", "2024-12-31", "12", "ok", "annual"),
                   ("A", "2023-12-31", "12", "ok", "annual"),
                   ("B", "2025-12-31", "12", "ok", "annual"),          # next report not due before Apr 2027
                   ("C", "2022-12-31", "12", "ok", "annual"),          # over 24 months late: stopped filing here
                   ("D", "2024-12-31", "12", "ok", "NOT_ANNUAL")])     # no annual report yet: always looked for
    leis = ["A", "B", "C", "D", "E"]
    assert fu.due_leis(m, leis, date(2026, 4, 29)) == {"D", "E"}
    assert fu.due_leis(m, leis, date(2026, 4, 30)) == {"A", "D", "E"}
    assert fu.due_leis(m, leis, date(2027, 12, 30)) == {"A", "B", "D", "E"}
    assert fu.due_leis(m, leis, date(2027, 12, 31)) == {"B", "D", "E"}


def test_known_months_ignores_gap_fill_rows():
    m = _manifest([("A", "2024-03-31", "3", "ok", "annual"),
                   ("A", "2023-04-02", "0", "ok", "annual"),           # gap fill: month 0
                   ("A", "2024-06-30", "6", "ok", "NOT_ANNUAL"),
                   ("B", "2024-06-30", "6", "failed", "annual")])
    assert fu.known_months(m) == {"A": 3}


def _listing(*ids):
    return {"data": [{"attributes": {"fxo_id": i, "period_end": "2025-12-31", "country": "FR", "date_added": "2026-04-01",
                                      "json_url": f"/{i}.json"}} for i in ids]}


def test_list_filings_cached_refresh_only_adds(tmp_path, monkeypatch):
    monkeypatch.setattr(fu, "INDEX_DIR", tmp_path)
    monkeypatch.setattr(fu.time, "sleep", lambda s: None)
    calls = []
    answers = iter([_listing("old1", "old2"), _listing("old2", "new1"), None])
    monkeypatch.setattr(fu, "get_json", lambda s, url: calls.append(url) or next(answers))
    assert [f["fxo_id"] for f in fu.list_filings_cached(None, "L1")] == ["old1", "old2"]
    assert [f["fxo_id"] for f in fu.list_filings_cached(None, "L1")] == ["old1", "old2"]     # cached: no call
    assert len(calls) == 1
    got = fu.list_filings_cached(None, "L1", refresh=True)                              # old1 gone from the site
    assert sorted(f["fxo_id"] for f in got) == ["new1", "old1", "old2"]
    got = fu.list_filings_cached(None, "L1", refresh=True)                              # site answers 404
    assert sorted(f["fxo_id"] for f in got) == ["new1", "old1", "old2"]
    assert sorted(f["fxo_id"] for f in json.loads((tmp_path / "L1.json").read_text())) == ["new1", "old1", "old2"]
