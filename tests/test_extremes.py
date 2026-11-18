"""The extremes list: the largest and smallest figures, where a surviving error shows first."""
import pandas as pd

from pipeline import extremes as ex


def fig(cid, end, metric, value, unit="EUR"):
    return {"company_id": cid, "fiscal_year_end": end, "metric": metric, "value": value, "unit": unit}


def test_newest_year_ranked_in_eur_with_the_reported_figure():
    fin = pd.DataFrame([fig("A", "2024-12-31", "total_assets", 1e12),             # an older year: not used
                        fig("A", "2025-12-31", "total_assets", 5e9),
                        fig("B", "2025-12-31", "total_assets", 256e9, unit="ISK"),  # ranked in EUR, shown as reported
                        fig("C", "2025-12-31", "total_assets", 74100.0),
                        fig("A", "2025-12-31", "revenue", 1e9), fig("A", "2025-12-31", "net_income", 2e9),
                        fig("C", "2025-12-31", "total_equity", 74100.0)])
    p = ex.newest_figures(fin, {"EUR": 1.0, "ISK": 145.0})
    assert p.total_assets["A"] == 5e9 and abs(p.total_assets["B"] - 256e9 / 145) < 1
    out = "\n".join(ex.lines(p, {"C": "TechnipFMC"}))
    largest = out.split("total_assets, largest")[1].split("\n\n")[0]
    assert largest.index("  A ") < largest.index("  B ")                         # 5bn EUR above 1.77bn EUR
    assert "256,000,000,000 ISK" in out
    assert "TechnipFMC" in out.split("total_assets, smallest")[1]                 # the shell's 74,100 at the bottom
    assert "net margin (net income / revenue), highest" in out and "2" in out     # 200% margin stands out
