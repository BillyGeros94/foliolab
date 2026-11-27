"""A year's pair of figures must stand in one report (D99): owners' and total profit, owners' and total equity.

A later report may restate only some lines of an earlier year. Each figure then passes every other check, but the two
come from reports that disagree (JPMorgan 2009 equity, Ameriprise 2021 profit, Credit Agricole 2022: found by reading
on 2026-11-24). Only the pairs a restatement moved apart are looked up in the reports, so the check stays cheap.

And a total profit that is another line (D99): Xylem 2012 showed 2m beside an owners' profit of 297m, a note's figure
tagged as ProfitLoss; Lenzing 2022 an owners' loss tagged as a profit. Where the balance sheet shows no minorities, or the
two have opposite signs, or the owners' figure is the larger, a line of some report must explain the gap.

Part of the financials checks: pipeline/check_financials.py runs them in order."""

from collections.abc import Callable
from pathlib import Path

import pandas as pd

from pipeline import paths
from pipeline.financial_checks.common import issue
from pipeline.financials.common import SEC_FACTS
from pipeline.financials.sources import shift_dates

PAIRS = (("net_income", "net_income_incl_minorities"), ("equity_parent", "total_equity"))
MOVED = 0.02          # of the larger figure: smaller gaps are rounding and corrections of the last digits
SAME = 1e-4           # a fact equals a figure
MINORITIES = "noncontrolling|minorit"        # every taxonomy's names for the minorities' lines (any case: Japan NonControlling)
SHARE_OF_OTHERS = MINORITIES + "|preferred|preference|participat|hybrid|perpetual|otherequity|redeemable|accretion|partner|unithold|dividend|tier1|primarycapital"
# named after others but the whole (equity including minorities, income before them) or no money at all (shares)
NOT_A_SHARE = "includingportion|beforeincometax|beforetax|sharesauthorized|sharesissued|sharesoutstanding|pershare|parorstated"
GAP = 0.05            # of the larger profit
# a report tagged in the wrong scale is corrected by the build, its raw facts are not (Toto, Afarak, AKKO)
SCALES = (1, 1e3, 1e6, 1e-3, 1e-6)
SMALL = 1000          # a scaled figure below this matches too many facts to prove anything
MANIFESTS = {"LEI": (paths.ESEF_MANIFEST, "lei", "fxo_id"), "DART": (paths.DART_MANIFEST, "corp_code", "rcept_no"),
             "EDINET": (paths.EDINET_MANIFEST, "edinet_code", "doc_id")}


def moved_apart(w: pd.DataFrame) -> pd.DataFrame:
    """The company-years where a restatement changed the gap between the two figures of a pair, or where one of them
    is given only by a later report: company_id, fiscal_year_end, m1, m2, v1, v2, metric (the one that moved)."""
    out = []
    if not {"value_reported", "value"} <= set(w.columns):
        return pd.DataFrame(columns=["company_id", "fiscal_year_end", "m1", "m2", "v1", "v2", "metric"])
    cols = ["company_id", "fiscal_year_end", "value", "value_reported"]
    for m1, m2 in PAIRS:
        p = w[w.metric == m1][cols].merge(w[w.metric == m2][cols], on=["company_id", "fiscal_year_end"], suffixes=("1", "2"))
        if p.empty:
            continue
        size = p[["value1", "value2", "value_reported1", "value_reported2"]].abs().max(axis=1)
        apart = ((p.value2 - p.value1) - (p.value_reported2 - p.value_reported1)).abs() > MOVED * size
        late1 = p.value_reported1.isna() & p.value_reported2.notna() & ((p.value2 - p.value1).abs() > MOVED * size)
        late2 = p.value_reported2.isna() & p.value_reported1.notna() & ((p.value2 - p.value1).abs() > MOVED * size)
        p = p[apart | late1 | late2]
        second = p.value_reported2.isna() | ((p.value2 - p.value_reported2).abs() > 0.005 * p.value2.abs())
        p = p.assign(m1=m1, m2=m2, metric=second.map({True: m2, False: m1})).rename(columns={"value1": "v1", "value2": "v2"})
        out.append(p[["company_id", "fiscal_year_end", "m1", "m2", "v1", "v2", "metric"]])
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["company_id", "fiscal_year_end", "m1", "m2", "v1", "v2", "metric"])


def report_facts(ids: list[tuple[str, str]]) -> pd.DataFrame:
    """Every undimensioned fact of a company's reports: report, concept, end (date as text), value. ids: its (id_type,
    id_value) pairs, all of them: a company that changed its CIK has its older reports under the first (Apollo)."""
    parts = []
    for kind, i in ids:
        if kind == "CIK":
            f = SEC_FACTS / f"{i}.parquet"
            if f.exists():
                d = pd.read_parquet(f, columns=["accn", "concept", "end", "value"])
                parts.append(d.rename(columns={"accn": "report"}))
        elif kind in MANIFESTS:
            manifest, col, name = MANIFESTS[kind]
            m = pd.read_csv(manifest, dtype=str) if manifest.exists() else pd.DataFrame(columns=[col])
            for r in m[m[col] == i].itertuples():
                if not Path(str(r.file)).exists():
                    continue
                d = pd.read_parquet(r.file, columns=["concept", "end", "value", "dimensions"])
                d = d[d.dimensions.fillna("") == ""]
                k = str(getattr(r, "facts_shift_years", "") or "")
                if k not in ("", "nan") and float(k):            # a report with every fact dated some years early (D31)
                    d = d.assign(end=shift_dates(d.end, int(float(k))))
                parts.append(d.assign(report=str(getattr(r, name))))
    if not parts:
        return pd.DataFrame(columns=["report", "concept", "end", "value"])
    f = pd.concat(parts, ignore_index=True)
    return f.assign(end=f.end.astype(str).str[:10])[["report", "concept", "end", "value"]].dropna()


def reports(f: pd.DataFrame, v: float) -> set:
    """The reports that hold a figure, whatever its sign."""
    return set(f[(f.value.abs() - abs(v)).abs() <= max(abs(v) * SAME, 0.6)].report)


def lines_for(f: pd.DataFrame, names: str) -> pd.DataFrame:
    """The facts whose concept names others' share, without the totals and share counts of the same names."""
    c = f.concept.str
    return f[c.contains(names, case=False, regex=True) & ~c.contains(NOT_A_SHARE, case=False, regex=True)]


def in_one_report(f: pd.DataFrame, v1: float, v2: float) -> bool:
    """Does one report hold both figures, or one of them and the minorities that make the other (Bloom Energy: owners'
    equity and minorities tagged, their sum not)? Either sign: losses are tagged both ways. f: the facts of that year end."""
    others = lines_for(f, MINORITIES)
    for k in SCALES:
        if k != 1 and min(abs(v1 * k), abs(v2 * k)) < SMALL:
            continue
        a, b, gap = reports(f, v1 * k), reports(f, v2 * k), reports(others, (v2 - v1) * k)
        if a & b or (a | b) & gap:
            return True
    return False


def check_one_report(w: pd.DataFrame, ids: pd.DataFrame, facts: Callable[[list], pd.DataFrame] = report_facts,
                     put_back: frozenset | set = frozenset()) -> list[dict]:
    """A pair moved apart by a restatement and found in no single report: a warning, never explained by a rule.
    ids: company_id, id_type, id_value (build_db.companies_frames). put_back: companies held back by this update; their
    figures are the ones before it, accepted then, and the reports on disk are newer than they are (a battery,
    2026-11-24: one bad report stopped the whole update)."""
    w = w[~w.company_id.isin(put_back)]
    out = []
    own = {c: list(zip(g.id_type, g.id_value)) for c, g in ids.groupby("company_id")}
    for cid, g in moved_apart(w).groupby("company_id"):
        f = facts(own.get(cid, []))
        for r in g.itertuples():
            if not in_one_report(f[f.end == str(r.fiscal_year_end)[:10]], r.v1, r.v2):
                out.append(issue("one_report", "warning", cid, r.fiscal_year_end, r.metric,
                                 f"{r.m1} {r.v1:,.0f} and {r.m2} {r.v2:,.0f} stand in no single report: a later report restates only some lines"))
    return out


def odd_gaps(w: pd.DataFrame) -> pd.DataFrame:
    """Company-years whose owners' and total profit differ by over 5% where little or nothing belongs to others: no
    minorities in equity (under 1%), opposite signs, or an owners' profit above the total."""
    q = w[w.metric.isin(["net_income", "net_income_incl_minorities", "equity_parent", "total_equity"])]
    p = q.pivot_table(index=["company_id", "fiscal_year_end"], columns="metric", values="value", aggfunc="first")
    p = p.reindex(columns=["net_income", "net_income_incl_minorities", "equity_parent", "total_equity"])
    ni, tot, others = p.net_income, p.net_income_incl_minorities, (p.total_equity - p.equity_parent) / p.total_equity.abs()
    gap = (tot - ni).abs() > GAP * pd.concat([ni.abs(), tot.abs()], axis=1).max(axis=1)
    odd = (others.abs() <= 0.01) | (ni * tot < 0) | ((ni > tot) & (tot > 0) & (others > 0))
    x = p[gap & odd]
    return x.reset_index()[["company_id", "fiscal_year_end", "net_income", "net_income_incl_minorities"]]


def explained(f: pd.DataFrame, ni: float, total: float) -> bool:
    """Is the gap one line for others' share, or the sum of two in one report (Orsted: hybrid capital and minorities)?
    In another scale only where the report holds the owners' or the total profit in that scale too."""
    lines = lines_for(f, SHARE_OF_OTHERS)
    for k in SCALES:
        if k != 1 and min(abs(ni * k), abs(total * k)) < SMALL:
            continue
        gap = abs(total - ni) * k
        of = None if k == 1 else reports(f, ni * k) | reports(f, total * k)
        near = lambda x: abs(abs(x) - gap) <= max(0.03 * gap, 1.5)
        for report, g in lines.groupby("report"):
            v = sorted(set(g.value))
            if (of is None or report in of) and (any(near(x) for x in v)
                    or k == 1 and any(near(x + y) for i, x in enumerate(v) for y in v[i + 1:])):
                return True
    return False


def check_profit_gap(w: pd.DataFrame, ids: pd.DataFrame, facts: Callable[[list], pd.DataFrame] = report_facts,
                     put_back: frozenset | set = frozenset()) -> list[dict]:
    """An odd gap that no report's line for others' share (minorities, preferred, hybrid capital) explains: a warning.
    put_back: as in check_one_report."""
    w = w[~w.company_id.isin(put_back)]
    out = []
    own = {c: list(zip(g.id_type, g.id_value)) for c, g in ids.groupby("company_id")}
    for cid, g in odd_gaps(w).groupby("company_id"):
        f = facts(own.get(cid, []))
        for r in g.itertuples():
            if explained(f[f.end == str(r.fiscal_year_end)[:10]], r.net_income, r.net_income_incl_minorities):
                continue
            out.append(issue("profit_gap", "warning", cid, r.fiscal_year_end, "net_income_incl_minorities",
                             f"net income {r.net_income:,.0f}, including minorities {r.net_income_incl_minorities:,.0f}: no report's line explains the gap"))
    return out
