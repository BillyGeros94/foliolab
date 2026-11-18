"""Each update keeps a folder of its own: summary, what changed, held companies, extremes."""
import pandas as pd

from pipeline import update_report as ur


def fig(cid, end, metric, value):
    return {"company_id": cid, "fiscal_year_end": end, "metric": metric, "value": value}


def test_folder_with_what_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(ur, "ROOT", tmp_path / "updates")
    before, after = tmp_path / "before.parquet", tmp_path / "after.parquet"
    pd.DataFrame([fig("A", "2024-12-31", "revenue", 100.0), fig("A", "2024-12-31", "net_income", 10.0),
                  fig("B", "2024-12-31", "revenue", 5.0)]).to_parquet(before)
    pd.DataFrame([fig("A", "2024-12-31", "revenue", 98.0),                      # restated
                  fig("A", "2024-12-31", "net_income", 10.0),
                  fig("A", "2025-12-31", "revenue", 120.0)]).to_parquet(after)  # new year; B's figure removed
    mb, ma = tmp_path / "m_before.csv", tmp_path / "m_after.csv"
    pd.DataFrame({"fxo_id": ["f1"], "yf_ticker": ["A.PA"], "period_end": ["2024-12-31"], "annual_check": ["annual"],
                  "status": ["ok"]}).to_csv(mb, index=False)
    pd.DataFrame({"fxo_id": ["f1", "f2"], "yf_ticker": ["A.PA", "A.PA"], "period_end": ["2024-12-31", "2025-12-31"],
                  "annual_check": ["annual", "annual"], "status": ["ok", "ok"]}).to_csv(ma, index=False)
    summary = tmp_path / "summary.txt"
    summary.write_text("companies rebuilt: 2\n")
    d = ur.write_folder("2026-11-18_0317", summary, tmp_path / "held.csv", tmp_path / "x.txt", before, after, mb, ma, False)
    text = (d / "changes.txt").read_text(encoding="utf-8")
    assert "European reports: 1 new" in text and "A.PA 2025-12-31 annual ok" in text
    assert "figures: 3 -> 3; new 1, removed 1, changed 1" in text
    assert "A 2024-12-31 revenue: 100 -> 98" in text and "B 2024-12-31 revenue: 5" in text
    assert (d / "summary.txt").read_text() == "companies rebuilt: 2\n"
    assert not (d / "held.csv").exists() and not (d / "extremes.txt").exists()


def test_no_build_is_said_so(tmp_path, monkeypatch):
    monkeypatch.setattr(ur, "ROOT", tmp_path / "updates")
    d = ur.write_folder("x", tmp_path / "none.txt", tmp_path / "h.csv", tmp_path / "e.txt", None,
                        tmp_path / "f.parquet", None, tmp_path / "m.csv", False)
    assert "no build in this update" in (d / "changes.txt").read_text(encoding="utf-8")
