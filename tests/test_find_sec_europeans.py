import pandas as pd

from pipeline.find_sec_europeans import europeans, latest_annual


def test_europeans_by_incorporation_or_head_office_listed_only():
    sub = pd.DataFrame([
        {"cik": "1973239", "name": "ARM HOLDINGS PLC /UK", "countryba": "GB", "countryinc": "GB", "form": "20-F", "filed": "20250601"},
        {"cik": "1973239", "name": "ARM HOLDINGS PLC /UK", "countryba": "GB", "countryinc": "GB", "form": "6-K", "filed": "20250901"},
        {"cik": "1386716", "name": "STAR BULK CARRIERS CORP.", "countryba": "GR", "countryinc": "MH", "form": "20-F", "filed": "20250401"},
        {"cik": "66740", "name": "3M CO", "countryba": "US", "countryinc": "US", "form": "10-K", "filed": "20250201"},
        {"cik": "999", "name": "UNLISTED PLC", "countryba": "GB", "countryinc": "GB", "form": "20-F", "filed": "20250201"},
    ])
    tickers = pd.DataFrame([{"cik": "1973239", "ticker": "ARM", "exchange": "Nasdaq"},
                            {"cik": "1386716", "ticker": "SBLK", "exchange": "Nasdaq"},
                            {"cik": "66740", "ticker": "MMM", "exchange": "NYSE"},
                            {"cik": "999", "ticker": "UNLX", "exchange": "OTC"}])
    e = europeans(latest_annual(sub), tickers).set_index("cik")
    assert list(e.index) == ["1386716", "1973239"]
    assert e.loc["1386716", "country"] == "GR" and e.loc["1386716", "group"] == "top"   # head office decides
    assert e.loc["1973239", "ticker"] == "ARM"
