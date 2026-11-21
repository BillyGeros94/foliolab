"""Share splits apart from Yahoo's other price adjustments (D82).

Yahoo's split history serves its price series: besides splits and consolidations it records spin-offs (Abbott 2.084
in 2013, AbbVie), ADS ratio changes (Oatly, Amarin) and bundles a consolidation with a spin-off (Hilton 0.487 for a
1-for-3). Its closes are adjusted by all of them, which is right for prices; EPS and share counts are restated only
for real splits. So each event carries two ratios and a kind:
  ratio        Yahoo's adjustment of the close (1 for a split Yahoo does not record)
  share_ratio  the change in the number of shares (1 for a spin-off or an ADS ratio change)
  kind         'split' (the shares changed), 'adjustment' (a spin-off: the price before it included the business
               spun off) or 'unit' (an ADS ratio change: the listing's unit changed, the shares did not)
Rule: a ratio of whole numbers (n, 1/n, or a/b with a, b up to 20) is a split, anything else an adjustment; reviewed
exceptions with their evidence in reference/split_kinds.csv; splits Yahoo misses in reference/missing_splits.csv.

Market value = Yahoo's close x share_basis(date) x shares on today's basis, share_basis = the product over later
events of ratio / share_ratio (1 for a split, the ratio for a spin-off, 1/r for a split Yahoo misses) and 1 for a unit
change (Yahoo's close is already per today's unit).
"""

KINDS = {"split", "adjustment", "unit"}

from fractions import Fraction

import pandas as pd

COLUMNS = ["company_id", "date", "ratio", "share_ratio", "kind", "basis"]


def is_whole_ratio(r: float) -> bool:
    """A ratio a split can have: Yahoo stores real splits exactly (2, 0.05, 1.5, 0.857142... for 6-for-7)."""
    if not r or r <= 0:
        return False
    for x in (r, 1 / r):
        if x >= 1 and abs(x - round(x)) < 1e-3 * x:
            return True
    f = Fraction(r).limit_denominator(20)
    return abs(float(f) / r - 1) < 1e-4 and f.numerator <= 20


def classify(yahoo: pd.DataFrame, reviewed: pd.DataFrame | None = None, missing: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per event: yahoo (company_id, date, ratio) by the rule, a reviewed (company_id, date, kind,
    share_ratio) row overriding it, and missing splits (company_id, date, ratio) added with no price adjustment."""
    y = yahoo[["company_id", "date", "ratio"]].copy()
    y["date"] = pd.to_datetime(y.date).dt.normalize()
    y["ratio"] = y.ratio.astype(float)
    whole = y.ratio.map(is_whole_ratio)
    y["kind"] = whole.map({True: "split", False: "adjustment"})
    y["share_ratio"] = y.ratio.where(whole, 1.0)
    y["basis"] = "rule"
    if reviewed is not None and len(reviewed):
        r = reviewed.copy()
        r["date"] = pd.to_datetime(r.date).dt.normalize()
        bad = set(r.kind) - KINDS
        assert not bad, f"split_kinds: unknown kind {bad}"
        keyed = r.set_index(["company_id", "date"])
        assert keyed.index.is_unique, "split_kinds: one row per event"
        # a reviewed row whose event is not in the data (a fixture, a company the update dropped) changes nothing
        hit = y.set_index(["company_id", "date"]).index.isin(keyed.index)
        k = keyed.loc[y[hit].set_index(["company_id", "date"]).index]
        y.loc[hit, "kind"] = k.kind.to_numpy()
        y.loc[hit, "share_ratio"] = k.share_ratio.astype(float).to_numpy()
        y.loc[hit, "basis"] = "reviewed"
        adj = y.kind.isin(["adjustment", "unit"])
        assert (y.loc[adj, "share_ratio"] == 1.0).all(), "split_kinds: an adjustment or unit change has share_ratio 1"
    out = [y]
    if missing is not None and len(missing):
        m = missing[["company_id", "date", "ratio"]].copy()
        m["date"] = pd.to_datetime(m.date).dt.normalize()
        m["share_ratio"] = m.ratio.astype(float)
        m["ratio"] = 1.0
        m["kind"] = "split"
        m["basis"] = "reviewed, not in Yahoo"
        out.append(m)
    s = pd.concat(out, ignore_index=True)
    return s[COLUMNS].drop_duplicates(["company_id", "date"]).sort_values(["company_id", "date"]).reset_index(drop=True)
