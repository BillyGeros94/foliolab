import pandas as pd

from pipeline.find_sec_foreign import foreign, latest_annual


def row(cik, name, ba, inc, sic="3674", form="20-F", filed="20250601"):
    return {"cik": cik, "name": name, "countryba": ba, "countryinc": inc, "form": form, "filed": filed, "sic": sic}


def test_rest_of_the_world_by_head_office_listed_only():
    sub = pd.DataFrame([
        row("1046179", "TAIWAN SEMICONDUCTOR", "TW", "TW"),
        row("1046179", "TAIWAN SEMICONDUCTOR", "TW", "TW", form="6-K", filed="20250901"),
        row("1577552", "ALIBABA GROUP", "HK", "KY"),                      # Cayman company, Hong Kong office
        row("1000184", "ROYAL BANK OF CANADA", "CA", "CA", form="40-F"),
        row("1973239", "ARM HOLDINGS PLC", "GB", "GB"),                    # Europe: find_sec_europeans'
        row("1386716", "STAR BULK CARRIERS", "GR", "MH"),                   # European office: Europe's
        row("2000001", "EUROPEAN-INCORPORATED", "IL", "NL"),                # European incorporation: Europe's
        row("66740", "3M CO", "US", "US", form="10-K"),
        row("1129137", "POPULAR INC", "PR", "PR", form="10-K"),            # US territory: the US rule
        row("1499505", "MERCADOLIBRE", "UY", "US", form="10-K"),           # head office decides
        row("1091587", "YPF", "AR", "AR"),                                   # hyperinflation: out
        row("1964333", "SOME ACQUISITION CORP", "SG", "KY", sic="6770"),     # blank-cheque: out
        row("999", "UNLISTED LTD", "JP", "JP"),
    ])
    tickers = pd.DataFrame([{"cik": c, "ticker": t, "exchange": x} for c, t, x in [
        ("1046179", "TSM", "NYSE"), ("1577552", "BABA", "NYSE"), ("1000184", "RY", "NYSE"), ("1973239", "ARM", "Nasdaq"),
        ("1386716", "SBLK", "Nasdaq"), ("2000001", "EUIN", "Nasdaq"), ("66740", "MMM", "NYSE"), ("1129137", "BPOP", "Nasdaq"),
        ("1499505", "MELI", "Nasdaq"), ("1091587", "YPF", "NYSE"), ("1964333", "SACQ", "Nasdaq"), ("999", "UNLX", "OTC")]])
    f = foreign(latest_annual(pd.DataFrame(sub)), tickers).set_index("cik")
    assert sorted(f.index) == ["1000184", "1046179", "1499505", "1577552"]
    assert f.loc["1577552", "country"] == "HK" and f.loc["1499505", "country"] == "UY"
    assert set(f.group) == {"world"} and f.loc["1046179", "ticker"] == "TSM"


def test_reviewed_countries_update_or_add_and_lift_a_european_exclusion():
    from pipeline.find_sec_foreign import apply_reviewed_countries
    uni = pd.DataFrame([
        {"cik": "1737806", "name": "PDD", "sec_ticker": "PDD", "country": "IE", "group": "smaller", "sector": None,
         "yf_ticker": "PDD", "excluded": "PDD Holdings: Dublin is only its registered head office", "predecessor_of": None},
        {"cik": "1269238", "name": "TRIP.COM", "sec_ticker": "TCOM", "country": "SG", "group": "world", "sector": None,
         "yf_ticker": "TCOM", "excluded": None, "predecessor_of": None},
        {"cik": "999", "name": "SP MEMBER", "sec_ticker": "SPM", "country": "US", "group": "sp500", "sector": None,
         "yf_ticker": "SPM", "excluded": None, "predecessor_of": None}])
    reviewed = pd.DataFrame({"cik": ["1737806", "1269238", "1673358", "999", "5"], "country": ["CN", "CN", "CN", "CN", "CN"]})
    tickers = pd.DataFrame([{"cik": "1673358", "ticker": "YUMC", "exchange": "NYSE"}])
    latest = pd.DataFrame([{"cik": "1673358", "name": "YUM CHINA HOLDINGS, INC."}])
    out = apply_reviewed_countries(uni, reviewed, latest, tickers).set_index("cik")
    assert out.loc["1737806", ["country", "group"]].tolist() == ["CN", "world"] and pd.isna(out.loc["1737806", "excluded"])
    assert out.loc["1269238", "country"] == "CN"
    assert out.loc["1673358", ["name", "yf_ticker", "group"]].tolist() == ["YUM CHINA HOLDINGS, INC.", "YUMC", "world"]
    assert out.loc["999", ["country", "group"]].tolist() == ["CN", "sp500"]          # an S&P 500 member keeps its group
    assert "5" not in out.index                                                      # no listing: not added
