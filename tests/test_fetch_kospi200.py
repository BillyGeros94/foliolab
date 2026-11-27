"""KOSPI 200 list (D90): pages followed to the end, and a list that fails any check is never used."""
import pandas as pd

from pipeline import fetch_kospi200 as fk


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload, self.status_code = payload, status_code

    def json(self):
        return self.payload

    def raise_for_status(self):
        pass


class FakeSession:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def get(self, url, params=None, timeout=None):
        self.calls.append(dict(params))
        return self.answers.pop(0)


def page(codes, has_next, market="KOSPI"):
    return {"isSuccess": True, "result": {"hasNext": has_next,
                                          "stocks": [{"itemCode": c, "name": f"co{c}", "marketType": market} for c in codes]}}


def test_pages_are_followed_until_the_last():
    s = FakeSession([FakeResponse(page(["005930"], True)), FakeResponse(page(["000660"], False))])
    pages = fk.fetch_pages(s, sleep=lambda _: None)
    assert [c["page"] for c in s.calls] == [1, 2]
    d = fk.members(pages, "2026-11-22")
    assert d.stock_code.tolist() == ["005930", "000660"] and set(d.as_of) == {"2026-11-22"}


def test_a_list_that_fails_a_check_is_refused():
    codes = [f"{i:06d}" for i in range(1, 201)]
    good = fk.members([page(codes, False)], "2026-11-22")
    assert fk.problems(good, set(codes)) == []
    assert fk.problems(good.iloc[:199], set(codes)) == []           # a member leaving early, or a spin-off: tolerated
    short = good.iloc[:150]
    assert any("150 members" in p for p in fk.problems(short, set(codes)))
    letters = fk.members([page(codes[:199] + ["0126Z0"], False)], "2026-11-22")   # KRX's new alphanumeric codes
    assert fk.problems(letters, set(codes) | {"0126Z0"}) == []
    assert any("KRX stock codes" in p for p in fk.problems(fk.members([page(codes[:199] + ["12345"], False)], "x"),
                                                           set(codes) | {"12345"}))
    unknown = fk.problems(good, set(codes[1:]))                     # one code OpenDART does not know
    assert any("OpenDART" in p and "000001" in p for p in unknown)
    kosdaq = fk.members([page(codes[:199], True), page(["999999"], False, market="KOSDAQ")], "2026-11-22")
    assert any("KOSPI market" in p for p in fk.problems(kosdaq, set(codes) | {"999999"}))
    dup = pd.concat([good.iloc[:199], good.iloc[:1]])
    assert any("twice" in p for p in fk.problems(dup, set(codes)))
