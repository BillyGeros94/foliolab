from datetime import date

import pandas as pd
import pytest

from pipeline import sync_sp500 as sp

COLS = ["cik", "name", "sec_ticker", "country", "group", "sector", "yf_ticker", "excluded", "predecessor_of"]
TODAY = date(2026, 11, 17)


def universe(*rows):
    return pd.DataFrame([dict(zip(COLS, r)) for r in rows], columns=COLS).astype(object)


def table(*rows):
    """(Symbol, Security, GICS Sector, cik) per share line."""
    return pd.DataFrame(rows, columns=["Symbol", "Security", "GICS Sector", "cik"])


def members(*rows):
    return table(*rows).drop_duplicates("cik").set_index("cik")


BASE = universe(("1", "Apple", "AAPL", "US", "sp500", "Information Technology", "AAPL", None, None),
                ("2", "Berkshire", "BRK.B", "US", "sp500", "Financials", "BRK-B", None, None),
                ("3", "Old Exxon", "XOM", "US", "sp500", "Energy", "XOM", None, None),
                ("4", "Gone Co", "GONE", "US", "sp500", "Industrials", "GONE", None, None),
                ("40", "Gone Co predecessor", "GONE", "US", "sp500", "Industrials", "GONE", None, "4"),
                ("5", "Ferrari", "RACE", "IT", "top", None, "RACE", None, None))


def row(u, cik, main=True):
    r = u[(u.cik == cik) & (u.predecessor_of.isna() if main else u.predecessor_of.notna())]
    assert len(r) == 1
    return r.iloc[0]


def test_no_change_when_the_index_matches():
    m = members(("AAPL", "Apple", "Information Technology", "1"), ("BRK.B", "Berkshire", "Financials", "2"),
                ("XOM", "Exxon", "Energy", "3"), ("GONE", "Gone Co", "Industrials", "4"))
    u, notes = sp.sync(BASE, m, TODAY)
    assert notes == []
    assert u.fillna("").equals(BASE.fillna(""))


def test_joined_left_reregistered_ticker_and_moved():
    m = members(("AAPL", "Apple", "Information Technology", "1"),
                ("BRK.A", "Berkshire", "Financials", "2"),                 # ticker change
                ("XOM", "ExxonMobil Holdings", "Energy", "30"),             # re-registered under a new CIK
                ("NEW.B", "New Co", "Health Care", "6"),                   # joined
                ("RACE", "Ferrari", "Consumer Discretionary", "5"))        # European filer joins the index
    u, notes = sp.sync(BASE, m, TODAY)
    # joined: Yahoo ticker with '-' for '.'
    assert row(u, "6")[["group", "sec_ticker", "yf_ticker", "sector"]].tolist() == ["sp500", "NEW.B", "NEW-B", "Health Care"]
    # ticker change on the main row
    assert row(u, "2")[["sec_ticker", "yf_ticker"]].tolist() == ["BRK.A", "BRK-A"]
    # re-registered: old CIK becomes the predecessor of the new one, not a leaver
    old = u[u.cik == "3"].iloc[0]
    assert old.predecessor_of == "30" and pd.isna(old.excluded)
    assert row(u, "30").yf_ticker == "XOM"
    # left: the company and its predecessor rows, so build_db never sees a predecessor alone
    assert u[u.cik.isin(["4", "40"])].excluded.str.startswith("left the S&P 500 (seen 2026-11-17)").all()
    # moved: the European filer's row joins the index, keeps its country, gets a sector
    assert row(u, "5")[["group", "country", "sector"]].tolist() == ["sp500", "IT", "Consumer Discretionary"]
    assert len(u) == len(BASE) + 2                                         # NEW and the new XOM CIK
    assert any(n.startswith("re-registered: XOM") for n in notes)


def test_back_in_the_index_clears_the_mark():
    u0, _ = sp.sync(BASE, members(("AAPL", "Apple", "Information Technology", "1"), ("BRK.B", "Berkshire", "Financials", "2"),
                                  ("XOM", "Exxon", "Energy", "3")), TODAY)
    assert u0[u0.cik.isin(["4", "40"])].excluded.notna().all()
    m = members(("AAPL", "Apple", "Information Technology", "1"), ("BRK.B", "Berkshire", "Financials", "2"),
                ("XOM", "Exxon", "Energy", "3"), ("GONE", "Gone Co", "Industrials", "4"))
    u, notes = sp.sync(u0, m, TODAY)
    assert u[u.cik.isin(["4", "40"])].excluded.isna().all()
    assert any(n.startswith("back in the S&P 500: GONE") for n in notes)


def test_ticker_change_follows_on_predecessor_rows():
    m = members(("AAPL", "Apple", "Information Technology", "1"), ("BRK.B", "Berkshire", "Financials", "2"),
                ("XOM", "Exxon", "Energy", "3"), ("GN", "Gone Co", "Industrials", "4"))
    u, _ = sp.sync(BASE, m, TODAY)
    assert set(u[u.cik.isin(["4", "40"])].yf_ticker) == {"GN"}               # build_db groups by yf_ticker


def test_sector_is_never_changed_only_noted():
    m = members(("AAPL", "Apple", "Financials", "1"), ("BRK.B", "Berkshire", "Financials", "2"),
                ("XOM", "Exxon", "Energy", "3"), ("GONE", "Gone Co", "Industrials", "4"))
    u, notes = sp.sync(BASE, m, TODAY)
    assert row(u, "1").sector == "Information Technology"
    assert notes == ["sector differs (not changed; for review): AAPL stored Information Technology, index Financials"]


def test_two_share_classes_are_one_company():
    t = table(*[(f"T{i}", f"Co {i}", "Energy", str(100 + i)) for i in range(498)],
              ("GOOGL", "Alphabet A", "Communication Services", "1652044"), ("GOOG", "Alphabet C", "Communication Services", "1652044"))
    m = sp.members(t, set(t.cik))
    assert len(m) == 499 and m.loc["1652044"].Symbol == "GOOGL"


def test_guards_refuse_a_wrong_table():
    good = table(*[(f"T{i}", f"Co {i}", "Energy", str(100 + i)) for i in range(500)])
    with pytest.raises(sp.SyncRefused, match="rows"):
        sp.members(good.head(300), set(good.cik))                           # half a table
    with pytest.raises(sp.SyncRefused, match="not in the SEC"):
        sp.members(good, set(good.cik) - {"105"})                            # a CIK the SEC does not know
    bad = good.copy()
    bad.loc[3, "cik"] = "nan"
    with pytest.raises(sp.SyncRefused, match="not in the SEC"):
        sp.members(bad, set(good.cik))                                       # an empty CIK cell
    u = universe(*[(str(100 + i), f"Co {i}", f"T{i}", "US", "sp500", "Energy", f"T{i}", None, None) for i in range(500)])
    m = sp.members(good, set(good.cik))
    with pytest.raises(sp.SyncRefused, match="changes at once"):
        sp.sync(u, m.iloc[:455], TODAY)                                      # 45 leave at once
    sp.sync(u, m.iloc[:455], TODAY, accept_many=True)


def test_read_table_needs_the_cik_column():
    html = "<table id='constituents'><tr><th>Symbol</th><th>Security</th><th>GICS Sector</th></tr><tr><td>A</td><td>B</td><td>C</td></tr></table>"
    with pytest.raises(sp.SyncRefused, match="CIK"):
        sp.read_table(html)
    html = html.replace("<th>GICS Sector</th>", "<th>GICS Sector</th><th>CIK</th>").replace("<td>C</td>", "<td>C</td><td>0000320193</td>")
    assert sp.read_table(html).cik.tolist() == ["320193"]
