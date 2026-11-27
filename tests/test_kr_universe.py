"""The Korean universe (D90): joined on the stock code, SEC overlap marked, a mismatched DART record stops it."""
import pandas as pd
import pytest

from pipeline import kr_universe as ku

KOSPI = pd.DataFrame({"stock_code": ["005930", "105560", "999999"], "name": ["삼성전자", "KB금융", "없는회사"]})
CORPS = {"005930": "00126380", "105560": "00688996"}
OVERLAP = pd.DataFrame({"cik": ["1445930"], "stock_code": ["105560"]})
PROFILES = {"00126380": {"stock_code": "005930", "corp_name_eng": "SAMSUNG ELECTRONICS CO,.LTD", "acc_mt": "12"},
            "00688996": {"stock_code": "105560", "corp_name_eng": "KB Financial Group Inc.", "acc_mt": "12"}}


def test_joined_on_the_stock_code_with_the_sec_overlap():
    u = ku.build(KOSPI, CORPS, OVERLAP, PROFILES.get)
    assert list(u.company_id) == ["DART:00126380", "DART:00688996"]           # 999999: not in DART, left out
    assert list(u.yf_ticker) == ["005930.KS", "105560.KS"]
    cik = u.set_index("stock_code").sec_cik
    assert pd.isna(cik["005930"]) and cik["105560"] == "1445930"


def test_a_dart_record_with_another_stock_code_stops():
    bad = {**PROFILES, "00126380": {**PROFILES["00126380"], "stock_code": "000660"}}
    with pytest.raises(ValueError):
        ku.build(KOSPI, CORPS, OVERLAP, bad.get)
