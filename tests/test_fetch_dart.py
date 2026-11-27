"""OpenDART fetcher (D90): the key never appears in a message; what is asked again; key and quota errors stop the run."""
import json
import zipfile

import pytest
import requests

from pipeline import fetch_dart as fd

KEY = "SECRETKEY123"


class FakeResponse:
    def __init__(self, payload=None, status_code=200, content=b""):
        self.payload, self.status_code, self.content = payload, status_code, content

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def test_the_key_never_appears_in_an_error():
    s = FakeSession([requests.ConnectionError(f"https://opendart.fss.or.kr/api/x?crtfc_key={KEY}: refused")] * 4)
    with pytest.raises(RuntimeError) as e:
        fd.get(s, "x.json", {"corp_code": "1"}, KEY, sleep=lambda _: None)
    assert KEY not in str(e.value) and "***" in str(e.value)
    assert all(p["crtfc_key"] == KEY for _, p in s.calls)        # sent to OpenDART, only there


def test_what_is_asked_again(tmp_path):
    p = tmp_path / "2024.json"
    assert fd.wanted(p, 2024, 2025)                                 # not on disk
    p.write_text(json.dumps({"status": "000"}), encoding="utf-8")
    assert not fd.wanted(p, 2024, 2025)
    p.write_text(json.dumps({"status": "013"}), encoding="utf-8")
    assert fd.wanted(p, 2024, 2025)                                 # a newest year not filed yet: ask again
    assert not fd.wanted(p, 2020, 2025)                             # an old year without a report: never there


def test_a_quota_error_stops_and_keeps_what_was_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(fd, "RAW", tmp_path)
    s = FakeSession([FakeResponse({"status": "000", "list": [{"account_id": "ifrs-full_Revenue"}]}),
                     FakeResponse({"status": "020", "message": "limit"})])
    with pytest.raises(fd.DartStopped):
        fd.fetch_company(s, KEY, "00126380", range(2024, 2025), sleep=lambda _: None)
    assert (tmp_path / "statements" / "00126380" / "2024.json").exists()
    assert not (tmp_path / "shares" / "00126380" / "2024.json").exists()


def test_separate_statements_only_when_no_year_has_consolidated_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(fd, "RAW", tmp_path)
    d = tmp_path / "statements" / "01133217"
    d.mkdir(parents=True)
    for y in (2023, 2024):
        (d / f"{y}.json").write_text(json.dumps({"status": "013"}), encoding="utf-8")
    assert fd.only_separate("01133217")
    (d / "2022.json").write_text(json.dumps({"status": "000", "list": [{}]}), encoding="utf-8")
    assert not fd.only_separate("01133217")                          # one consolidated year: never mixed
    s = FakeSession([FakeResponse({"status": "000", "list": [{"account_id": "ifrs-full_Assets"}]})])
    assert fd.fetch_separate(s, KEY, "01133217", range(2024, 2025), sleep=lambda _: None)["saved"] == 1
    assert s.calls[0][1]["fs_div"] == "OFS"
    assert (tmp_path / "statements_ofs" / "01133217" / "2024.json").exists()


def test_the_company_record_is_asked_once(tmp_path, monkeypatch):
    monkeypatch.setattr(fd, "RAW", tmp_path)
    s = FakeSession([FakeResponse({"status": "000", "corp_code": "00126380", "acc_mt": "12"})])
    assert fd.fetch_profile(s, KEY, "00126380", sleep=lambda _: None)
    assert json.loads((tmp_path / "company" / "00126380.json").read_text(encoding="utf-8"))["acc_mt"] == "12"
    assert not fd.fetch_profile(s, KEY, "00126380", sleep=lambda _: None)      # on disk: no second call
    assert len(s.calls) == 1


def test_corp_codes_keep_listed_companies(tmp_path):
    xml = ("<result><list><corp_code>00126380</corp_code><corp_name>Samsung</corp_name><stock_code>005930</stock_code>"
           "<modify_date>20251201</modify_date></list><list><corp_code>00999999</corp_code><corp_name>Unlisted"
           "</corp_name><stock_code> </stock_code><modify_date>20251201</modify_date></list>"
           "<list><corp_code>01999999</corp_code><corp_name>Spin-off</corp_name><stock_code>0126Z0</stock_code>"
           "<modify_date>20251201</modify_date></list></result>")
    z = tmp_path / "corpCode.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("CORPCODE.xml", xml)
    d = fd.corp_codes(z)
    assert d.stock_code.tolist() == ["005930", "0126Z0"]                  # KRX's alphanumeric codes are listed too
    assert d.corp_code.tolist() == ["00126380", "01999999"]


def test_the_two_newest_years_are_asked_again_after_a_month_and_never_emptied(tmp_path, monkeypatch):
    import os
    import time as t
    p = tmp_path / "2025.json"
    p.write_text('{"status": "000", "list": [{}]}', encoding="utf-8")
    now = t.time()
    assert not fd.wanted(p, 2025, 2025, now)
    old = now - (fd.REFRESH_DAYS + 1) * 86400
    os.utime(p, (old, old))
    assert fd.wanted(p, 2025, 2025, now) and fd.wanted(p, 2024, 2025, now) and not fd.wanted(p, 2023, 2025, now)
