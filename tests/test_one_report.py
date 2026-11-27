"""A year's pair of figures must stand in one report (D99)."""

import pandas as pd

from pipeline.financial_checks import one_report as o

IDS = pd.DataFrame([("C", "CIK", "1")], columns=["company_id", "id_type", "id_value"])


def rows(*xs):
    return pd.DataFrame([("C", "2021-12-31", m, v, r) for m, v, r in xs], columns=["company_id", "fiscal_year_end", "metric", "value", "value_reported"])


def facts(*xs):
    return lambda ids: pd.DataFrame(xs, columns=["report", "concept", "end", "value"])


def found(w, f):
    return [(i["metric"], i["severity"]) for i in o.check_one_report(w, IDS, f)]


# Ameriprise 2021: the later report restates owners' profit and gives no total
MIXED = rows(("net_income", 3417.0, 2760.0), ("net_income_incl_minorities", 2760.0, 2760.0))
OLD = [("r1", "NetIncomeLoss", "2021-12-31", 2760.0), ("r1", "ProfitLoss", "2021-12-31", 2760.0)]


def test_two_reports_mixed_is_a_warning():
    assert found(MIXED, facts(*OLD, ("r2", "NetIncomeLoss", "2021-12-31", 3417.0))) == [("net_income", "warning")]


def test_one_report_with_both_restated_figures_is_fine():
    assert found(MIXED, facts(*OLD, ("r2", "NetIncomeLoss", "2021-12-31", 3417.0), ("r2", "ProfitLoss", "2021-12-31", 2760.0))) == []
    # the figure of another year does not count
    assert found(MIXED, facts(*OLD, ("r2", "NetIncomeLoss", "2021-12-31", 3417.0), ("r2", "ProfitLoss", "2020-12-31", 2760.0))) != []


def test_minorities_of_the_same_report_prove_the_pair():
    # Technical Olympic 2023: total 2.066m and the minorities 0.874m in one report, the owners' 1.192m only derived
    w = rows(("net_income", 1192136.0, 2065941.0), ("net_income_incl_minorities", 2065941.0, 2065941.0))
    f = [("r1", "ProfitLoss", "2021-12-31", 2065941.0), ("r2", "ProfitLoss", "2021-12-31", 2065941.0)]
    nci = ("r2", "ProfitLossFromContinuingOperationsAttributableToNoncontrollingInterests", "2021-12-31", 873805.0)
    assert found(w, facts(*f)) != [] and found(w, facts(*f, nci)) == []
    # a line that is no minorities' line and happens to equal the gap proves nothing
    assert found(w, facts(*f, ("r2", "IncomeTaxExpense", "2021-12-31", 873805.0))) != []


def test_figure_only_in_a_later_report():
    # Dexcom 2020: owners' equity only in a later report, as restated there
    w = rows(("equity_parent", 1551.9, None), ("total_equity", 1826.5, 1826.5))
    f = [("r1", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "2021-12-31", 1826.5), ("r4", "StockholdersEquity", "2021-12-31", 1551.9)]
    w[["value", "value_reported"]] *= 1e6
    assert found(w, facts(*[(a, b, e, v * 1e6) for a, b, e, v in f])) == [("equity_parent", "warning")]


def test_only_pairs_moved_apart_are_looked_up():
    def never(ids):
        raise AssertionError("the reports are read only for pairs a restatement moved apart")
    same = rows(("net_income", 100.0, 100.0), ("net_income_incl_minorities", 130.0, 130.0))
    both = rows(("net_income", 110.0, 100.0), ("net_income_incl_minorities", 140.0, 130.0))
    assert found(same, never) == [] and found(both, never) == []
    assert o.check_one_report(same.drop(columns="value_reported"), IDS, never) == []


def test_losses_tagged_with_either_sign():
    w = rows(("net_income", -300.0, -200.0), ("net_income_incl_minorities", -310.0, -310.0))
    assert found(w, facts(("r2", "NetIncomeLoss", "2021-12-31", 300.0), ("r2", "ProfitLoss", "2021-12-31", -310.0))) == []


def test_report_facts_reads_every_identifier_and_leaves_dimensions_out(tmp_path, monkeypatch):
    monkeypatch.setattr(o, "SEC_FACTS", tmp_path)
    for cik, v in (("1", 5.0), ("2", 7.0)):              # Apollo: the older reports are under the first CIK
        pd.DataFrame({"accn": [f"a{cik}"], "concept": ["ProfitLoss"], "end": [pd.Timestamp("2021-12-31").date()], "value": [v]}).to_parquet(tmp_path / f"{cik}.parquet")
    pd.DataFrame({"concept": ["x:ProfitLoss", "x:ProfitLoss"], "end": ["2020-12-31"] * 2, "value": [1.0, 2.0], "dimensions": [None, "axis=member"]}).to_parquet(tmp_path / "e.parquet")
    pd.DataFrame([{"lei": "L", "fxo_id": "L-2020", "file": str(tmp_path / "e.parquet"), "facts_shift_years": "1"}]).to_csv(tmp_path / "m.csv", index=False)
    monkeypatch.setitem(o.MANIFESTS, "LEI", (tmp_path / "m.csv", "lei", "fxo_id"))
    f = o.report_facts([("CIK", "1"), ("CIK", "2"), ("CIK", "3"), ("LEI", "L"), ("ISIN", "x")])
    assert sorted(f.value) == [1.0, 5.0, 7.0]
    assert f[f.report == "L-2020"].end.tolist() == ["2021-12-31"]      # dated one year early (D31)
    assert o.report_facts([]).empty


def gaps(w, f):
    return [(i["check"], i["severity"]) for i in o.check_profit_gap(w, IDS, f)]


def test_total_profit_that_is_another_line():
    # Xylem 2012: ProfitLoss 2m is a note's figure, no minorities in equity
    xylem = rows(("net_income", 297e6, 297e6), ("net_income_incl_minorities", 2e6, 2e6), ("equity_parent", 2.07e9, 2.07e9), ("total_equity", 2.07e9, 2.07e9))
    assert gaps(xylem, facts(("r1", "ProfitLoss", "2021-12-31", 2e6), ("r1", "NetIncomeLoss", "2021-12-31", 297e6))) == [("profit_gap", "warning")]
    # Lenzing 2022: the owners' loss tagged as a profit; opposite signs, whatever equity shows
    lenzing = rows(("net_income", 73.1e6, 73.1e6), ("net_income_incl_minorities", -37.2e6, -37.2e6), ("equity_parent", 800e6, 800e6), ("total_equity", 930e6, 930e6))
    assert gaps(lenzing, facts(("r1", "ProfitLossAttributableToNoncontrollingInterests", "2021-12-31", 7.1e6))) == [("profit_gap", "warning")]


def test_gap_a_report_explains_is_fine():
    # Norwegian savings banks: hybrid capital owners; a normal company with minorities is not even looked up
    bank = rows(("net_income", 379.0, 379.0), ("net_income_incl_minorities", 504.0, 504.0), ("equity_parent", 5000.0, 5000.0), ("total_equity", 5000.0, 5000.0))
    assert gaps(bank, facts(("r1", "ProfitLossAttributableToHybridCapitalOwners", "2021-12-31", 125.0))) == []
    assert gaps(bank, facts(("r1", "ProfitLossAttributableToHybridCapitalOwners", "2020-12-31", 125.0))) != []

    # Japan writes NonControlling; Orsted: hybrid capital and minorities together, in one report
    assert gaps(bank, facts(("r1", "ProfitLossAttributableToNonControllingInterests", "2021-12-31", 125.0))) == []
    two = [("r1", "ProfitLossAttributableToHybridCapitalOwners", "2021-12-31", 100.0), ("r1", "MinorityInterest", "2021-12-31", 25.0)]
    assert gaps(bank, facts(*two)) == [] and gaps(bank, facts(two[0], ("r2",) + two[1][1:])) != []

    def never(ids):
        raise AssertionError("not an odd gap")
    usual = rows(("net_income", 70.0, 70.0), ("net_income_incl_minorities", 100.0, 100.0), ("equity_parent", 700.0, 700.0), ("total_equity", 1000.0, 1000.0))
    # Ciena 2015: equity including minorities and income before minorities are totals, not others' share
    ciena = rows(("net_income", 11.7e6, 11.7e6), ("net_income_incl_minorities", 661.4e6, 661.4e6), ("equity_parent", 620.9e6, 620.9e6), ("total_equity", 620.9e6, 620.9e6))
    totals = [("r1", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterest", "2021-12-31", 23.8e6),
              ("r1", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "2021-12-31", 620.9e6)]
    assert gaps(ciena, facts(*totals)) == [("profit_gap", "warning")]
    near = rows(("net_income", 98.0, 98.0), ("net_income_incl_minorities", 100.0, 100.0), ("equity_parent", 1000.0, 1000.0), ("total_equity", 1000.0, 1000.0))
    assert gaps(usual, never) == [] and gaps(near, never) == [] and gaps(near[near.metric == "net_income"], never) == []


def test_figures_put_back_are_not_checked_against_newer_reports():
    # battery 2026-11-24: a held company's old figures met the planted report on disk and stopped the whole update
    f = facts(*OLD)
    assert found(MIXED, f) != [] and o.check_one_report(MIXED, IDS, f, put_back={"C"}) == []
    odd = rows(("net_income", 297e6, 297e6), ("net_income_incl_minorities", 2e6, 2e6), ("equity_parent", 2e9, 2e9), ("total_equity", 2e9, 2e9))
    assert gaps(odd, f) != [] and o.check_profit_gap(odd, IDS, f, put_back={"C"}) == []


def test_a_report_in_the_wrong_scale_still_proves_the_pair():
    # Toto: every figure of the report x1000, corrected by the build; the raw facts keep the wrong scale
    toto = rows(("net_income", 40257e6, 40257e6), ("net_income_incl_minorities", 38226e6, 38226e6), ("equity_parent", 500e9, 500e9), ("total_equity", 501e9, 501e9))
    f = [("r1", "jppfs:ProfitLoss", "2021-12-31", 38226e9), ("r1", "jppfs:ProfitLossAttributableToOwnersOfParent", "2021-12-31", 40257e9),
         ("r1", "jppfs:ProfitLossAttributableToNonControllingInterests", "2021-12-31", -2031e9)]
    assert gaps(toto, facts(*f)) == []
    assert gaps(toto, facts(f[2])) != []                     # the scaled gap alone, without a profit in that scale, proves nothing
    moved = rows(("net_income", 578e6, -0.6e6), ("net_income_incl_minorities", 578e6, 884e6))
    assert found(moved, facts(("r2", "ProfitLoss", "2021-12-31", 578e3))) == []      # AKKO 2021, tagged in thousands
    tiny = rows(("net_income", 578.0, 1.0), ("net_income_incl_minorities", 600.0, 600.0))
    assert found(tiny, facts(("r2", "ProfitLoss", "2021-12-31", 0.6))) != []          # scaled figures too small to prove anything
