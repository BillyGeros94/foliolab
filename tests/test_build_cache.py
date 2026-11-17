"""D51: updates rebuild only companies whose inputs changed."""
import os

import pandas as pd

from pipeline import build_cache


def test_memo_reads_a_file_again_only_when_it_changes(tmp_path):
    f = tmp_path / "a.parquet"
    f.write_bytes(b"one")
    calls = []
    memo = build_cache.Memo(tmp_path / "memo.json")
    compute = lambda: calls.append(1) or build_cache._h(f.read_bytes())
    h1 = memo.get(f, "x", compute)
    memo.save()
    memo = build_cache.Memo(tmp_path / "memo.json")
    assert memo.get(f, "x", compute) == h1 and len(calls) == 1          # untouched: not read again
    f.write_bytes(b"two!")
    os.utime(f, ns=(f.stat().st_atime_ns, f.stat().st_mtime_ns + 10**9))
    assert memo.get(f, "x", compute) != h1 and len(calls) == 2          # touched: read and hashed anew
    assert memo.get(f, "other key", compute) and len(calls) == 3        # another use of the file: its own entry


def test_plan_full_rebuild_without_store_or_when_rules_change(tmp_path, monkeypatch):
    monkeypatch.setattr(build_cache, "STORE", tmp_path / "fp.csv")
    monkeypatch.setattr(build_cache, "RULES_STORE", tmp_path / "rules.txt")
    fin = pd.DataFrame({"company_id": ["A"], "fiscal_year_end": ["2024-12-31"]})
    assert build_cache.plan(None, None, fin)["full"]
    pd.DataFrame({"company_id": ["A"], "fingerprint": ["x"]}).to_csv(build_cache.STORE, index=False)
    build_cache.RULES_STORE.write_text("old rules")
    p = build_cache.plan(None, None, fin)
    assert p["full"] and "rules changed" in p["reason"]


def test_plan_lists_changed_new_and_removed_companies(tmp_path, monkeypatch):
    monkeypatch.setattr(build_cache, "STORE", tmp_path / "fp.csv")
    monkeypatch.setattr(build_cache, "RULES_STORE", tmp_path / "rules.txt")
    build_cache.RULES_STORE.write_text(build_cache.rules_fingerprint())
    pd.DataFrame({"company_id": ["A", "B", "C"], "fingerprint": ["a", "b", "c"]}).to_csv(build_cache.STORE, index=False)
    now = pd.DataFrame({"company_id": ["A", "B", "D"], "fingerprint": ["a", "b2", "d"]})
    monkeypatch.setattr(build_cache, "fingerprints", lambda *a, **k: now)
    p = build_cache.plan(None, None, pd.DataFrame({"company_id": ["A"], "fiscal_year_end": ["2024-12-31"]}))
    assert not p["full"] and p["changed"] == {"B", "D"} and p["removed"] == {"C"}


def test_reference_rows_are_grouped_per_company():
    df = pd.DataFrame({"company_id": ["A", "B", "A"], "value": [1, 2, 3]})
    g = build_cache._rows_by(df, "company_id")
    assert g["A"] == [["company_id", "value"], ["A", "1"], ["A", "3"]] and "C" not in g
