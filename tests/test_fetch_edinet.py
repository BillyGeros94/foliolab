"""EDINET fetcher (phase 4): key never in a message, key errors stop, code list, annual reports picked, main table kept."""
import io
import json
import zipfile
from datetime import date

import pytest
import requests

from pipeline import fetch_edinet as fe

KEY = "EDINETSECRET42"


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


def test_the_key_never_appears_in_an_error_and_a_key_error_stops():
    s = FakeSession([requests.ConnectionError(f"https://api.edinet-fsa.go.jp/x?Subscription-Key={KEY}")] * 4)
    with pytest.raises(RuntimeError) as e:
        fe.get(s, "documents.json", {"date": "2025-06-18"}, KEY, sleep=lambda _: None)
    assert KEY not in str(e.value) and "***" in str(e.value)
    with pytest.raises(fe.EdinetStopped):
        fe.get(FakeSession([FakeResponse(status_code=401)]), "documents.json", {}, KEY, sleep=lambda _: None)


def test_code_list_gives_four_character_securities_codes():
    text = ("ダウンロード実行日,2026年11月23日現在,件数,2件\n"
            "ＥＤＩＮＥＴコード,提出者種別,上場区分,連結の有無,資本金,決算日,提出者名,提出者名（英字）,提出者名（ヨミ）,所在地,提出者業種,証券コード,提出者法人番号\n"
            "E02144,内国法人・組合,上場,有,635401,3月31日,トヨタ自動車株式会社,TOYOTA MOTOR CORPORATION,ﾄﾖﾀ,愛知県,輸送用機器,72030,1180301018771\n"
            "E99999,内国法人・組合,非上場,無,10,3月31日,非上場会社,X,X,東京都,サービス業,,1\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("EdinetcodeDlInfo.csv", text.encode("cp932"))
    d = fe.code_list(buf.getvalue())
    assert d.set_index("edinet_code").sec_code["E02144"] == "7203"
    assert fe.listed_codes(d) == {"7203"}


def test_annual_reports_of_our_companies_only(tmp_path):
    day = {"results": [
        {"docID": "S1", "edinetCode": "E02144", "docTypeCode": "120", "csvFlag": "1", "withdrawalStatus": "0"},
        {"docID": "S2", "edinetCode": "E02144", "docTypeCode": "140", "csvFlag": "1", "withdrawalStatus": "0"},  # quarterly
        {"docID": "S3", "edinetCode": "E00001", "docTypeCode": "120", "csvFlag": "1", "withdrawalStatus": "0"},  # not ours
        {"docID": "S4", "edinetCode": "E02144", "docTypeCode": "130", "csvFlag": "1", "withdrawalStatus": "0"},  # amendment
        {"docID": "S5", "edinetCode": "E02144", "docTypeCode": "120", "csvFlag": "1", "withdrawalStatus": "1"},  # withdrawn
    ]}
    (tmp_path / "2025-06-18.json").write_text(json.dumps(day), encoding="utf-8")
    assert list(fe.annual_reports(tmp_path, {"E02144"}).docID) == ["S1", "S4"]


def test_recent_lists_are_asked_again(tmp_path):
    p = tmp_path / "x.json"
    assert fe.list_wanted(p, date(2020, 1, 1), date(2026, 11, 23))
    p.write_text("{}", encoding="utf-8")
    assert not fe.list_wanted(p, date(2020, 1, 1), date(2026, 11, 23))
    assert fe.list_wanted(p, date(2026, 11, 20), date(2026, 11, 23))


def test_only_the_main_table_is_kept():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("XBRL_TO_CSV/jpaud-aai-cc-001_E1.csv", b"auditor")
        z.writestr("XBRL_TO_CSV/jpcrp030000-asr-001_E1.csv", b"report")
    name, data = fe.main_table(buf.getvalue())
    assert "jpcrp" in name and data == b"report"


def test_a_report_without_its_main_table_is_logged_and_the_rest_go_on(tmp_path, monkeypatch):
    import pandas as pd
    monkeypatch.setattr(fe, "RAW", tmp_path)
    auditor_only, full = io.BytesIO(), io.BytesIO()
    with zipfile.ZipFile(auditor_only, "w") as z:
        z.writestr("XBRL_TO_CSV/jpaud-aai-cc-001_E1.csv", b"auditor")
    with zipfile.ZipFile(full, "w") as z:
        z.writestr("XBRL_TO_CSV/jpcrp030000-asr-001_E1.csv", b"report")
    reps = pd.DataFrame([{"docID": "S1", "edinetCode": "E1", "docTypeCode": "130"},
                         {"docID": "S2", "edinetCode": "E1", "docTypeCode": "120"}])
    s = FakeSession([FakeResponse(content=auditor_only.getvalue()), FakeResponse(content=full.getvalue())])
    counts = fe.fetch_reports(s, KEY, reps, sleep=lambda _: None)
    assert counts["saved"] == 1 and counts["no_main_table"] == ["S1"]
    assert (tmp_path / "reports" / "E1" / "S2.csv").read_bytes() == b"report"
