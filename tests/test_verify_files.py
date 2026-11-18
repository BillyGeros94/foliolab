"""Damaged data files (a crash, a power cut) are found before the build reads them, and repaired by
removing them so the update downloads them again (stress test 2026-11-17)."""
import json

import pandas as pd

from pipeline import verify_files as vf


def _setup(tmp_path, monkeypatch):
    facts, sec = tmp_path / "facts", tmp_path / "sec"
    facts.mkdir()
    sec.mkdir()
    df = pd.DataFrame({"concept": ["a"] * 50, "value": range(50)})
    for p in (facts / "good.parquet", facts / "cut.parquet", sec / "1.parquet"):
        df.to_parquet(p)
    b = (facts / "cut.parquet").read_bytes()
    (facts / "cut.parquet").write_bytes(b[: len(b) // 2])                    # a power cut mid-write
    (sec / "y.json").write_text('{"info": {')                                 # a cut JSON file
    m = pd.DataFrame({"lei": ["L1", "L2"], "fxo_id": ["f1", "f2"], "status": ["ok", "ok"],
                      "file": [(facts / "good.parquet").as_posix(), (facts / "cut.parquet").as_posix()]})
    m.to_csv(tmp_path / "manifest.csv", index=False)
    monkeypatch.setattr(vf, "MANIFEST", tmp_path / "manifest.csv")
    monkeypatch.setattr(vf, "FOLDERS", [sec])
    monkeypatch.setattr(vf, "MEMO", tmp_path / "memo.json")
    monkeypatch.setattr(vf.logs, "setup", lambda: None)
    return facts, sec


def test_finds_damaged_files_and_fails_without_repair(tmp_path, monkeypatch):
    facts, sec = _setup(tmp_path, monkeypatch)
    assert vf.main([]) == 1
    assert (facts / "cut.parquet").exists() and (sec / "y.json").exists()     # nothing removed without --repair
    memo = json.loads((tmp_path / "memo.json").read_text())
    assert set(memo) == {(facts / "good.parquet").as_posix(), (sec / "1.parquet").as_posix()}


def test_repair_removes_them_and_their_manifest_rows(tmp_path, monkeypatch):
    facts, sec = _setup(tmp_path, monkeypatch)
    assert vf.main(["--repair"]) == 0
    assert not (facts / "cut.parquet").exists() and not (sec / "y.json").exists()
    assert (facts / "good.parquet").exists()
    m = pd.read_csv(tmp_path / "manifest.csv", dtype=str)
    assert m.fxo_id.tolist() == ["f1"]                                       # f2 is fetched again
    assert vf.main([]) == 0                                                  # clean now


def test_verified_files_are_not_read_again(tmp_path, monkeypatch):
    facts, sec = _setup(tmp_path, monkeypatch)
    vf.main(["--repair"])
    reads = []
    monkeypatch.setattr(vf, "readable", lambda p: reads.append(p) or True)
    vf.main([])
    assert reads == []                                                       # same size and time: memo
