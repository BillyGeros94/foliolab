"""D114: the Taiwan dollar from FRED, then the Fed's H.10 page, then a recent last copy; never a stale one."""

import datetime as dt
import os

import requests

from pipeline import fetch_fx_extra as fx

TODAY = dt.date(2026, 12, 1)
H10 = """<table><thead><th scope=col>Date</th><th scope=col>Rate</th></thead>
<tr><th id="r1" headers="a1"> 3-JAN-00 </th>
<td headers="a2 a1 r1">             31.3800                </td></tr>
<tr><th id="r1" headers="a1"> 27-NOV-26 </th>
<td headers="a2 a1 r1">                  ND                </td></tr>
<tr><th id="r1" headers="a1"> 30-NOV-26 </th>
<td headers="a2 a1 r1">             32.9400                </td></tr></table>"""
FRED_RECENT = b"observation_date,DEXTAUS\n2026-11-27,\n2026-11-30,32.9400\n"
OLD_COPY = "observation_date,DEXTAUS\n2026-10-01,31.0000\n"


class Resp:
    def __init__(self, status, body=b""):
        self.status_code, self.body = status, body
        self.text = body.decode() if isinstance(body, bytes) else body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_content(self, n):
        yield self.body


class Session:
    """Answers by URL: a Resp, or an exception to raise."""

    def __init__(self, fred, h10):
        self.by_url = {fx.FRED_URL: fred, fx.H10_URL: h10}
        self.asked = []

    def get(self, url, **kw):
        self.asked.append(url)
        r = self.by_url[url]
        if isinstance(r, Exception):
            raise r
        return r


def no_sleep(s):
    pass


def test_h10_page_in_fred_layout():
    text = fx.h10_to_fred_csv(H10)
    assert text == "observation_date,DEXTAUS\n2000-01-03,31.3800\n2026-11-27,\n2026-11-30,32.9400\n"
    assert fx.newest_rate(text) == dt.date(2026, 11, 30)          # the ND day has no rate


def test_fred_first(tmp_path):
    dest = tmp_path / "fred.csv"
    s = Session(Resp(200, FRED_RECENT), Resp(500))
    assert fx.fetch_twd(s, dest, TODAY, sleep=no_sleep)
    assert dest.read_bytes() == FRED_RECENT
    assert fx.H10_URL not in s.asked


def test_h10_when_fred_times_out(tmp_path):
    dest = tmp_path / "fred.csv"
    s = Session(requests.Timeout("read timed out"), Resp(200, H10))
    assert fx.fetch_twd(s, dest, TODAY, sleep=no_sleep)
    assert s.asked.count(fx.FRED_URL) == len(fx.SHORT_WAITS) + 1     # short retries only
    assert fx.newest_rate(dest.read_text()) == dt.date(2026, 11, 30)


def test_recent_copy_kept_when_both_fail(tmp_path):
    dest = tmp_path / "fred.csv"
    dest.write_bytes(FRED_RECENT)
    s = Session(requests.ConnectionError("dropped"), requests.ConnectionError("dropped"))
    assert fx.fetch_twd(s, dest, TODAY, sleep=no_sleep)
    assert dest.read_bytes() == FRED_RECENT


def test_stale_copy_stops_the_update(tmp_path):
    dest = tmp_path / "fred.csv"
    dest.write_text(OLD_COPY)
    s = Session(requests.ConnectionError("dropped"), requests.ConnectionError("dropped"))
    assert not fx.fetch_twd(s, dest, TODAY, sleep=no_sleep)


def test_stale_h10_is_not_used(tmp_path):
    dest = tmp_path / "fred.csv"
    old_page = H10.replace("27-NOV-26", "27-SEP-26").replace("30-NOV-26", "30-SEP-26")
    s = Session(requests.Timeout("t"), Resp(200, old_page))
    assert not fx.fetch_twd(s, dest, TODAY, sleep=no_sleep)
    assert not dest.exists()


def test_imf_copy_kept_only_while_recent(tmp_path):
    dest = tmp_path / "imf.xml"
    dest.write_text("<xml/>")
    now = dest.stat().st_mtime
    s = Session(None, None)
    s.by_url[fx.IMF_URL] = requests.ConnectionError("dropped")
    assert fx.fetch_imf(s, dest, now + 10 * 86400, sleep=no_sleep)
    assert not fx.fetch_imf(s, dest, now + 40 * 86400, sleep=no_sleep)
    os.utime(dest, (now, now))
