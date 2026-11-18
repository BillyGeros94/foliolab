"""A source or the network down: download loops stop after a few failures in a row (not after hours
of retries per item), and an outage leaves nothing behind that would stop a later retry."""
import pandas as pd
import pytest
import requests

from pipeline import fetch_esef_universe as fu
from pipeline import fetch_prices as fp
from pipeline import fetch_yahoo_info as fy
from pipeline import search_listings as sl
from pipeline.http import SourceDown, Streak


def test_streak_needs_failures_in_a_row():
    s = Streak(3, "x")
    for _ in range(10):                  # scattered failures: never down
        s.failed()
        s.failed()
        s.ok()
    s.failed()
    s.failed()
    with pytest.raises(SourceDown, match="3 failures in a row"):
        s.failed()


def _esef(tmp_path, monkeypatch, n=20):
    u = pd.DataFrame({"yf_ticker": [f"T{i}" for i in range(n)], "lei": [f"L{i}" for i in range(n)], "country": "FR",
                      "market_cap_eur": range(n)})
    u.to_csv(tmp_path / "u.csv", index=False)
    monkeypatch.setattr(fu, "UNIVERSE", tmp_path / "u.csv")
    monkeypatch.setattr(fu, "MANIFEST", tmp_path / "m.csv")
    monkeypatch.setattr(fu, "INDEX_DIR", tmp_path / "index")
    monkeypatch.setattr(fu.logs, "setup", lambda: None)


def test_esef_listing_outage_stops_after_five(tmp_path, monkeypatch):
    _esef(tmp_path, monkeypatch)
    calls = []

    def down(session, lei, refresh=False):
        calls.append(lei)
        raise requests.ConnectionError("no network")
    monkeypatch.setattr(fu, "list_filings_cached", down)
    assert fu.main([]) == 1
    assert len(calls) == fu.DOWN_AFTER
    assert not (tmp_path / "m.csv").exists()                     # nothing recorded


def test_esef_download_outage_writes_no_failed_row(tmp_path, monkeypatch):
    _esef(tmp_path, monkeypatch, n=1)
    monkeypatch.setattr(fu, "RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(fu, "PROCESSED", tmp_path / "processed")

    def down(*a, **k):
        raise requests.ConnectionError("no network")
    monkeypatch.setattr(fu, "download", down)
    c = pd.DataFrame({"yf_ticker": ["T0"], "lei": ["L0"], "country": ["FR"]}).itertuples().__next__()
    f = {"fxo_id": "x1", "period_end": "2025-12-31", "country": "FR", "date_added": "2026-04-01", "json_url": "/a-en.json"}
    with pytest.raises(requests.ConnectionError):
        fu.process(None, c, [f], 12, "known_month", set())
    assert not (tmp_path / "m.csv").exists()                     # tried again next time; gap fill never skips it


def test_esef_content_error_is_still_recorded(tmp_path, monkeypatch):
    _esef(tmp_path, monkeypatch, n=1)
    monkeypatch.setattr(fu, "RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(fu, "PROCESSED", tmp_path / "processed")
    monkeypatch.setattr(fu, "download", lambda *a, **k: "downloaded")
    monkeypatch.setattr(fu.time, "sleep", lambda s: None)

    def bad(raw, out):
        raise ValueError("not JSON")
    monkeypatch.setattr(fu, "extract", bad)
    c = pd.DataFrame({"yf_ticker": ["T0"], "lei": ["L0"], "country": ["FR"]}).itertuples().__next__()
    f = {"fxo_id": "x1", "period_end": "2025-12-31", "country": "FR", "date_added": "2026-04-01", "json_url": "/a-en.json"}
    fu.process(None, c, [f], 12, "known_month", set())
    m = pd.read_csv(tmp_path / "m.csv", dtype=str)
    assert m.status.tolist() == ["failed"] and "not JSON" in m.error.iloc[0]


def test_prices_outage_stops_after_ten(tmp_path, monkeypatch):
    from pipeline import build_db
    tickers = [f"T{i}" for i in range(500)]
    monkeypatch.setattr(build_db, "companies_frames", lambda: (pd.DataFrame({"yf_ticker": tickers}), None))
    monkeypatch.setattr(fp, "RAW_DIR", tmp_path)
    monkeypatch.setattr(fp, "CURRENT_PAUSE_SECONDS", 0)
    monkeypatch.setattr(fp.logs, "setup", lambda: None)
    calls = []

    def down(t, start=None, sleep=None):
        calls.append(t)
        raise ValueError("empty response")
    monkeypatch.setattr(fp, "fetch_history", down)
    assert fp.main(["--current"]) == 1
    assert len(calls) == fp.DOWN_AFTER                           # not 500 tickers x 85 s of retries


def test_yahoo_info_outage_stops_after_ten(tmp_path, monkeypatch):
    monkeypatch.setattr(fy, "OUT_DIR", tmp_path)
    monkeypatch.setattr(fy, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(fy.time, "sleep", lambda s: None)
    monkeypatch.setattr(fy, "changed_tickers", lambda: [f"T{i}" for i in range(100)])
    monkeypatch.setattr(fy.logs, "setup", lambda: None)
    seen = set()

    def down(t):
        seen.add(t)
        raise ConnectionError("no network")
    monkeypatch.setattr(fy, "fetch_one", down)
    assert fy.main(["--changed"]) == 1
    assert len(seen) == fy.DOWN_AFTER
    assert not list(tmp_path.glob("*.json"))


def test_failed_search_is_not_recorded_as_nothing_found(tmp_path, monkeypatch):
    cand = pd.DataFrame({"lei": ["A", "B", "C"], "status": "no_listing", "group": "top", "country": "FR",
                         "filing_name": ["Alpha SA", "Beta SA", "Gamma SA"]})
    cand.to_csv(tmp_path / "cand.csv", index=False)
    pd.DataFrame({"lei": ["A"], "alt_name": ["Alpha SA"]}).to_csv(tmp_path / "gleif.csv", index=False)
    monkeypatch.setattr(sl, "CANDIDATES", tmp_path / "cand.csv")
    monkeypatch.setattr(sl, "GLEIF", tmp_path / "gleif.csv")
    monkeypatch.setattr(sl, "OUT", tmp_path / "out.csv")
    monkeypatch.setattr(sl, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(sl.logs, "setup", lambda: None)

    def search(q):
        if q.lower().startswith("beta"):
            raise sl.SearchFailed("timeout")
        if q.lower().startswith("alpha"):
            return [{"symbol": "ALP.PA", "name": "Alpha SA", "quote_type": "EQUITY", "exchange": "PAR"}]
        return []
    monkeypatch.setattr(sl, "search", search)
    sl.main()
    out = pd.read_csv(tmp_path / "out.csv", dtype=str)
    assert sorted(out.lei) == ["A", "C"]                         # B was not searched: it is searched again next time
