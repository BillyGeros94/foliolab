import pytest
import requests

from pipeline import http


class FakeResponse:
    def __init__(self, status, body=b"zipdata"):
        self.status_code, self.body = status, body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_content(self, n):
        yield self.body

    def json(self):
        return {"ok": True}


class FakeSession:
    def __init__(self, statuses):
        self.statuses, self.calls = list(statuses), 0

    def get(self, url, **kw):
        self.calls += 1
        return FakeResponse(self.statuses.pop(0))


def test_download_writes_file_and_no_part_left(tmp_path):
    dest = tmp_path / "2026q3.zip"
    assert http.download(FakeSession([200]), "u", dest) == "downloaded"
    assert dest.read_bytes() == b"zipdata"
    assert not (tmp_path / "2026q3.zip.part").exists()


def test_download_skips_existing_unless_refresh(tmp_path):
    dest = tmp_path / "x.zip"
    dest.write_bytes(b"old")
    session = FakeSession([200])
    assert http.download(session, "u", dest) == "skipped"
    assert session.calls == 0
    assert http.download(session, "u", dest, refresh=True) == "downloaded"
    assert dest.read_bytes() == b"zipdata"


def test_download_404_is_missing(tmp_path):
    assert http.download(FakeSession([404]), "u", tmp_path / "x.zip") == "missing"


def test_download_retries_on_429_then_succeeds(tmp_path):
    waits = []
    assert http.download(FakeSession([429, 503, 200]), "u", tmp_path / "x.zip", sleep=waits.append) == "downloaded"
    assert waits == [5, 20]


def test_download_gives_up_after_all_retries(tmp_path):
    with pytest.raises(requests.HTTPError):
        http.download(FakeSession([503] * 5), "u", tmp_path / "x.zip", sleep=lambda s: None)
    assert not list(tmp_path.iterdir())          # nothing half-written left behind


def test_a_stream_cut_halfway_is_retried(tmp_path):
    """2026-11-29: companyfacts.zip broke at 576 of 1,430 MB (ChunkedEncodingError) and the update stopped."""
    class Broken(FakeResponse):
        def iter_content(self, n):
            yield b"half"
            raise requests.exceptions.ChunkedEncodingError("Connection broken: IncompleteRead")

    class Session(FakeSession):
        def get(self, url, **kw):
            self.calls += 1
            return Broken(200) if self.calls == 1 else FakeResponse(200)
    dest, waits = tmp_path / "companyfacts.zip", []
    assert http.download(Session([]), "u", dest, sleep=waits.append) == "downloaded"
    assert dest.read_bytes() == b"zipdata" and waits == [5]          # the whole file, never the half


def test_download_403_stops_without_retry(tmp_path):
    session = FakeSession([403, 200])
    with pytest.raises(http.AccessDenied):
        http.download(session, "u", tmp_path / "x.zip")
    assert session.calls == 1


def test_get_json_404_is_none_and_retries_429():
    assert http.get_json(FakeSession([404]), "u") is None
    assert http.get_json(FakeSession([429, 200]), "u", sleep=lambda s: None) == {"ok": True}
