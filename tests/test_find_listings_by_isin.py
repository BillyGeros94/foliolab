import pandas as pd

from pipeline.find_listings_by_isin import pick_listing, yahoo_symbols


def test_yahoo_spelling_of_exchange_tickers():
    assert yahoo_symbols("JUVE", "IM") == ["JUVE.MI"]
    assert yahoo_symbols("BP/", "LN") == ["BP.L"]
    assert yahoo_symbols("VOLVB", "SS") == ["VOLV-B.ST", "VOLVB.ST"]


def test_one_home_listing_of_ordinary_shares_or_nothing():
    figi = pd.DataFrame([
        {"isin": "IT0005572778", "ticker": "JUVE", "exch_code": "IM", "security_type": "Common Stock"},
        {"isin": "IT0005572778", "ticker": "JUV", "exch_code": "GR", "security_type": "Common Stock"},   # Frankfurt: not home
        {"isin": "IT0005572778", "ticker": "JVTSF", "exch_code": "US", "security_type": "Common Stock"},
        {"isin": "XS0000000001", "ticker": "JUVE 3 26", "exch_code": "IM", "security_type": "EURO-ZONE"},  # a bond
    ])
    assert pick_listing(figi, {"JUVE.MI"})["yf_ticker"] == "JUVE.MI"
    assert pick_listing(figi, set()) is None                       # Yahoo does not list it: no link
    two = pd.concat([figi, pd.DataFrame([{"isin": "IT1", "ticker": "JUVR", "exch_code": "IM", "security_type": "Common Stock"}])])
    assert pick_listing(two, {"JUVE.MI", "JUVR.MI"}) is None       # two share lines: not decided here
