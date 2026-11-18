import json

from pipeline import fetch_yahoo_info as fy

FULL = {"ticker": "X", "info": {"currency": "EUR"}, "income": {"2025-12-31": {"Net Income": 1.0}},
        "balance": {"2025-12-31": {"Total Assets": 9.0}}}
EMPTY = {"ticker": "X", "info": {"currency": None}, "income": {}, "balance": {}}


def test_complete():
    assert fy.complete(EMPTY, None)                       # a new file: whatever Yahoo has
    assert fy.complete(FULL, FULL)
    assert not fy.complete(EMPTY, FULL)                   # Yahoo answered with nothing
    assert not fy.complete({**FULL, "balance": {}}, FULL)  # lost a statement
    assert fy.complete({**FULL, "balance": {}}, {**FULL, "balance": {}})


def _run(tmp_path, monkeypatch, answers, changed):
    monkeypatch.setattr(fy, "OUT_DIR", tmp_path)
    monkeypatch.setattr(fy, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(fy, "changed_tickers", lambda: changed)
    monkeypatch.setattr(fy, "fetch_one", lambda t: answers[t])
    assert fy.main(["--changed"]) == 0


def test_changed_refreshes_only_changed_and_keeps_good_files(tmp_path, monkeypatch):
    old = {**FULL, "income": {"2024-12-31": {"Net Income": 0.5}}}
    for t in ("A", "B", "C"):
        (tmp_path / f"{t}.json").write_text(json.dumps(old), encoding="utf-8")
    _run(tmp_path, monkeypatch, {"A": FULL, "B": EMPTY, "D": FULL}, ["A", "B", "D"])
    read = lambda t: json.loads((tmp_path / f"{t}.json").read_text(encoding="utf-8"))
    assert read("A") == FULL           # changed: refreshed
    assert read("B") == old            # changed, but Yahoo answered empty: kept
    assert read("C") == old            # not changed: untouched
    assert read("D") == FULL           # new company: fetched
    assert not list(tmp_path.glob("*.tmp"))
