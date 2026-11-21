"""Splits apart from Yahoo's other price adjustments (pipeline/splits.py, D82), on the cases found 2026-11-21."""

import pandas as pd
import pytest

from pipeline.splits import classify, is_whole_ratio


@pytest.mark.parametrize("r", [2.0, 10.0, 0.05, 0.005, 1 / 216, 1.5, 6 / 7, 1.1, 1 / 3, 0.0001])
def test_ratios_a_split_can_have(r):
    assert is_whole_ratio(r)


@pytest.mark.parametrize("r", [2.084202, 1.068833, 1.196, 1.253, 0.4873294, 0.405, 2.1796, 1.0057, 0.0, -2.0])
def test_spin_off_ratios_are_not_splits(r):
    # Abbott (AbbVie, Hospira), 3M (Solventum), GE (Vernova), Hilton, Leidos, Prosus, Orsero; no ratio at all
    assert not is_whole_ratio(r)


def _yahoo(*rows):
    return pd.DataFrame(rows, columns=["company_id", "date", "ratio"])


def test_the_rule_and_the_two_ratios():
    s = classify(_yahoo(("CIK:1800", "2013-01-02", 2.084202), ("CIK:1045810", "2024-06-10", 10.0)))
    abbott = s[s.company_id == "CIK:1800"].iloc[0]
    assert (abbott.kind, abbott.ratio, abbott.share_ratio, abbott.basis) == ("adjustment", 2.084202, 1.0, "rule")
    nvda = s[s.company_id == "CIK:1045810"].iloc[0]
    assert (nvda.kind, nvda.ratio, nvda.share_ratio) == ("split", 10.0, 10.0)


def test_reviewed_rows_override_the_rule():
    reviewed = pd.DataFrame([
        ("CIK:1843586", "2025-02-18", "adjustment", "1", "Oatly: ADS ratio change"),
        ("CIK:1585689", "2017-01-04", "split", "0.3333333333333333", "Hilton: 1-for-3 within Yahoo's 0.487"),
        ("CIK:9", "2020-01-01", "split", "2", "no such event in the data: ignored")],
        columns=["company_id", "date", "kind", "share_ratio", "evidence"])
    s = classify(_yahoo(("CIK:1843586", "2025-02-18", 0.05), ("CIK:1585689", "2017-01-04", 0.4873294)), reviewed)
    assert len(s) == 2
    oatly = s[s.company_id == "CIK:1843586"].iloc[0]
    assert (oatly.kind, oatly.ratio, oatly.share_ratio, oatly.basis) == ("adjustment", 0.05, 1.0, "reviewed")
    hilton = s[s.company_id == "CIK:1585689"].iloc[0]
    assert (hilton.kind, hilton.ratio, hilton.share_ratio) == ("split", 0.4873294, pytest.approx(1 / 3))


def test_a_reviewed_adjustment_cannot_change_the_shares():
    reviewed = pd.DataFrame([("A", "2020-01-01", "adjustment", "2", "")],
                            columns=["company_id", "date", "kind", "share_ratio", "evidence"])
    with pytest.raises(AssertionError):
        classify(_yahoo(("A", "2020-01-01", 2.0)), reviewed)


def test_a_split_yahoo_misses_moves_the_shares_not_the_price():
    missing = pd.DataFrame([("CIK:4281", "2016-10-06", "0.3333333333333333")], columns=["company_id", "date", "ratio"])
    s = classify(_yahoo(("CIK:1", "2020-01-01", 2.0)), None, missing)
    hwm = s[s.company_id == "CIK:4281"].iloc[0]
    assert (hwm.kind, hwm.ratio, hwm.share_ratio, hwm.basis) == ("split", 1.0, pytest.approx(1 / 3), "reviewed, not in Yahoo")


def test_the_real_reviewed_file_is_well_formed():
    from pipeline.build_serving import SPLIT_KINDS
    if not SPLIT_KINDS.exists():
        pytest.skip("reference/split_kinds.csv is not in this checkout")
    r = pd.read_csv(SPLIT_KINDS, dtype=str)
    assert set(r.kind) <= {"split", "adjustment", "unit"}
    assert not r.duplicated(["company_id", "date"]).any()
    assert r.evidence.str.contains("Checked 20").all()                      # every row says when it was checked
    assert (r[r.kind != "split"].share_ratio.astype(float) == 1.0).all()


def test_an_ads_ratio_change_is_a_unit_change():
    reviewed = pd.DataFrame([("CIK:1159152", "2015-09-22", "unit", "1", "James Hardie: ADS ratio change")],
                            columns=["company_id", "date", "kind", "share_ratio", "evidence"])
    s = classify(_yahoo(("CIK:1159152", "2015-09-22", 5.0)), reviewed).iloc[0]
    assert (s.kind, s.ratio, s.share_ratio) == ("unit", 5.0, 1.0)
