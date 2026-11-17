from datetime import date

import pytest

from pipeline import fetch_sec as fs


def test_quarters_cross_year():
    assert fs.quarters("2025q3", "2026q2") == ["2025q3", "2025q4", "2026q1", "2026q2"]


def test_quarters_rejects_bad_label():
    with pytest.raises(ValueError):
        fs.quarters("2025q5", "2026q1")


@pytest.mark.parametrize("today, expected", [
    (date(2026, 11, 15), "2026q3"),
    (date(2026, 2, 1), "2025q4"),
    (date(2026, 4, 1), "2026q1"),
])
def test_last_finished_quarter(today, expected):
    assert fs.last_finished_quarter(today) == expected


def test_sec_session_needs_email():
    with pytest.raises(fs.SecAccessError):
        fs.sec_session(None)
    with pytest.raises(fs.SecAccessError):
        fs.sec_session("just a name")
    assert fs.sec_session("Name me@example.com").headers["User-Agent"] == "Name me@example.com"


def test_main_without_user_agent_exits_cleanly(monkeypatch, tmp_path):
    monkeypatch.setattr(fs, "user_agent_from_env", lambda: None)   # independent of the machine's settings
    monkeypatch.chdir(tmp_path)
    assert fs.main(["--start", "2026q2", "--end", "2026q2"]) == 2
    assert not (tmp_path / "data").exists()
