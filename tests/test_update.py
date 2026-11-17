"""D53: an update holds back a whole company with an error or an open warning."""
import pandas as pd

from pipeline import update


def test_rebuilt_companies_are_new_changed_or_removed():
    before = pd.Series({"A": "a", "B": "b", "C": "c"})
    after = pd.Series({"A": "a", "B": "b2", "D": "d"})
    assert update.rebuilt_companies(before, after) == {"B", "C", "D"}


def test_only_rebuilt_companies_are_held():
    issues = pd.DataFrame([("jump", "warning", "A", "2025-12-31", "revenue", "x", None),          # open
                           ("eps_scale", "error", "B", "2025-12-31", "eps_basic", "x", None),      # error
                           ("jump", "warning", "C", "2025-12-31", "revenue", "x", "a rule"),      # explained
                           ("jump", "warning", "E", "2025-12-31", "revenue", "x", None)],         # open, not rebuilt
                          columns=["check", "severity", "company_id", "fiscal_year_end", "metric", "detail", "explanation"])
    held, elsewhere = update.to_hold(issues, {"A", "B", "C"})
    assert held == {"A", "B"} and set(elsewhere.company_id) == {"E"}


def test_a_held_company_goes_back_whole():
    old = pd.DataFrame([("A", "2024-12-31", "revenue", 10.0), ("B", "2024-12-31", "revenue", 5.0)],
                       columns=["company_id", "fiscal_year_end", "metric", "value"])
    new = pd.DataFrame([("A", "2024-12-31", "revenue", 11.0), ("A", "2025-12-31", "revenue", 99.0),   # restated + new year
                        ("B", "2024-12-31", "revenue", 5.0), ("B", "2025-12-31", "revenue", 6.0),
                        ("N", "2025-12-31", "revenue", 1.0)],                                        # a new company
                       columns=["company_id", "fiscal_year_end", "metric", "value"])
    fp_old, fp_new = pd.Series({"A": "a", "B": "b"}), pd.Series({"A": "a2", "B": "b2", "N": "n"})
    dr_old = pd.DataFrame({"company_id": ["A"], "value": ["1"]})
    dr_new = pd.DataFrame({"company_id": ["A", "B"], "value": ["2", "3"]})
    fin, fp, dr = update.hold_back({"A", "N"}, new, old, fp_new, fp_old, dr_new, dr_old)
    a = fin[fin.company_id == "A"]
    assert a.value.tolist() == [10.0] and "N" not in set(fin.company_id)             # A as before; N left out
    assert fin[fin.company_id == "B"].value.tolist() == [5.0, 6.0]                    # B updated
    assert fp.to_dict() == {"A": "a", "B": "b2"}                                     # A and N rebuilt next time
    assert sorted(dr.value) == ["1", "3"]


def test_held_report_gives_the_new_figure():
    issues = pd.DataFrame([("jump", "warning", "A", "2025-12-31", "revenue", "x", None)],
                          columns=["check", "severity", "company_id", "fiscal_year_end", "metric", "detail", "explanation"])
    new = pd.DataFrame([("A", "2025-12-31", "revenue", 99.0)], columns=["company_id", "fiscal_year_end", "metric", "value"])
    r = update.held_report(issues, {"A"}, new)
    assert r.new_figure.tolist() == [99.0]
