"""The Japanese universe (D93): joined on the securities code, SEC overlap marked, an ambiguous code stops it."""
import pandas as pd
import pytest

from pipeline import jp_universe as ju

IDX = pd.DataFrame({"code": ["7203", "285A", "9999"], "name": ["TOYOTA MOTOR CORP.", "KIOXIA HOLDINGS CORP.", "GONE"],
                    "nikkei225": ["True", "True", "False"], "topix100": ["True", "False", "True"]})
CODES = pd.DataFrame({"edinet_code": ["E02144", "E39321", "E00001"], "listed": ["上場", "上場", "非上場"],
                      "sec_code": ["7203", "285A", "9999"], "name": ["トヨタ自動車株式会社", "キオクシアホールディングス株式会社", "x"],
                      "name_en": ["TOYOTA MOTOR CORPORATION", "KIOXIA Holdings Corporation", "x"], "year_end": ["3月31日"] * 3})
OVERLAP = pd.DataFrame({"cik": ["1094517"], "sec_code": ["7203"]})


def test_joined_on_the_securities_code():
    u = ju.build(IDX, CODES, OVERLAP)
    assert list(u.company_id) == ["EDINET:E02144", "EDINET:E39321"]        # 9999: not listed, left out
    assert list(u.yf_ticker) == ["7203.T", "285A.T"]
    c = u.set_index("sec_code").sec_cik
    assert c["7203"] == "1094517" and pd.isna(c["285A"])
    no_en = CODES.assign(name_en=[None, "KIOXIA Holdings Corporation", "x"])        # no English name in EDINET's list
    assert ju.build(IDX, no_en, OVERLAP).set_index("sec_code").name["7203"] == "TOYOTA MOTOR CORP."


def test_two_listed_filers_on_one_code_stop():
    two = pd.concat([CODES, CODES.iloc[[0]].assign(edinet_code="E99999")], ignore_index=True)
    with pytest.raises(ValueError):
        ju.build(IDX, two, OVERLAP)
