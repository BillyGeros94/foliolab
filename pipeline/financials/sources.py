"""Reading a company's facts: ESEF reports and SEC companyfacts, with their dates (D31, D49, D50).

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import pandas as pd

from pipeline import paths
from pipeline.esef_dims import own_statements
from pipeline.financials.common import (BALANCE, IFRS_NAMES, NCI_INCOME, RECONCILE_CONCEPTS,
                                        REVENUE_PARTS, SEC_FACTS)
from pipeline.financials.tagmap import _SECTOR_REVENUE
from pipeline.hints import DateLike
from pipeline.sec_forms import ANNUAL_FORMS


def shift_dates(s: pd.Series, years: int) -> pd.Series:
    d = pd.to_datetime(s)
    return (d + pd.DateOffset(years=years)).dt.date.where(d.notna(), None)


ZERO_LENGTH = paths.ZERO_LENGTH_FLOWS
_ZERO_LENGTH = set(pd.read_csv(ZERO_LENGTH).fxo_id) if ZERO_LENGTH.exists() else set()


def align_report_dates(f: pd.DataFrame, period_end: DateLike, zero_length: bool = False) -> tuple[pd.DataFrame, object]:
    """One date per report for its own year (D50). Three filer and index slips, each found in the
    missing-figure review of 2026-11-16:
    - the index's period end is off by days from the report's own 12-month figures (Greencore FY2024:
      index 30 Sept, every figure dated 27 Sept; Greggs, Smiths News): the report's date is used;
    - the balance sheet carries a stray date just before the year end (Recordati 2023: 13 Dec,
      income to 31 Dec; Grand Vision Media 2024: 24 Dec): it is moved to the year end;
    - every flow tagged with start = end (Recordati 2022-2024, reviewed list only): a 12-month
      period ending there.
    Only within 31 days, so a report for another year is never relabelled."""
    pe = pd.Timestamp(period_end)
    f = f.copy()
    start, end = pd.to_datetime(f.start), pd.to_datetime(f.end)
    if zero_length:
        z = start.notna() & (start == end)
        f.loc[z, "start"] = (end[z] - pd.DateOffset(years=1) + pd.Timedelta(days=1)).dt.date
        start = pd.to_datetime(f.start)
    year_ends = end[start.notna() & (end - start).dt.days.between(350, 380)]
    if len(year_ends):                   # the date most 12-month figures end on: one stray fact must not decide
        n = year_ends[(year_ends - pe).abs().dt.days <= 31].value_counts()
        d = max(n[n == n.max()].index) if len(n) else pe
        if 0 < abs((d - pe).days) <= 31:
            pe = d
    assets = end[f.concept.str.endswith(":Assets") & start.isna()]
    if len(assets) and not (assets == pe).any():
        near = assets[(assets < pe) & ((pe - assets).dt.days <= 31)]
        if len(near):
            f.loc[start.isna() & (end == near.max()), "end"] = pe.date()
    return f, pe.date()


def ifrs_named_extensions(f: pd.DataFrame) -> pd.DataFrame:
    """Filers often create their own element under exactly an IFRS name (the Athens exchange's
    'athexgroup' EPS from 2022; BBVA's and UniCredit's net income; PPC's and Gjensidige's EPS).
    Such a fact is read as the IFRS element, as a fallback only: when the same report has an
    ifrs-full fact with that name and period, the filer's own extension is ignored (D44)."""
    names = IFRS_NAMES | set(REVENUE_PARTS) | RECONCILE_CONCEPTS | BALANCE | {"CurrentAssets", "NoncurrentAssets"} \
        | set(NCI_INCOME.concept) | (set(_SECTOR_REVENUE.concept) if not _SECTOR_REVENUE.empty else set())
    ext = f[(f.taxonomy != "ifrs-full") & f.concept.isin(names)]
    if ext.empty:
        return f
    key = lambda x: list(zip(x.concept, x.start.astype(str), x.end.astype(str), x.unit))
    have = set(key(f[f.taxonomy == "ifrs-full"]))
    add = ext[[k not in have for k in key(ext)]].assign(taxonomy="ifrs-full")
    return pd.concat([f, add], ignore_index=True) if len(add) else f


def esef_taxonomy(prefix: pd.Series) -> pd.Series:
    """The IFRS taxonomy's prefix as the metric map names it. One early ESEF report (CEZ 2020,
    its only report on filings.xbrl.org) used the draft prefix 'ifrs' instead of 'ifrs-full',
    so none of its facts reached the map and the company had no figures at all."""
    return prefix.replace({"ifrs": "ifrs-full", "ifrs_full": "ifrs-full"})


def esef_company(g: pd.DataFrame) -> tuple[pd.DataFrame, list]:
    parts = []
    for r in g.itertuples():
        f = own_statements(pd.read_parquet(r.file), r.lei)        # D44: separate-only reports, reviewed filer slips
        f = f[f.dimensions.fillna("") == ""]
        k = int(float(getattr(r, "facts_shift_years", 0) or 0)) if str(getattr(r, "facts_shift_years", "")) not in ("", "nan") else 0
        if k:                                     # a reviewed report with every fact dated k years early (D31)
            f = f.assign(start=shift_dates(f.start, k), end=shift_dates(f.end, k))
        f, cur = align_report_dates(f, r.period_end, r.fxo_id in _ZERO_LENGTH)      # D50
        f = f.assign(taxonomy=esef_taxonomy(f.concept.str.split(":").str[0]), concept=f.concept.str.split(":").str[1],
                     filing_id=r.fxo_id, filed=pd.Timestamp(r.date_added).date(), current_end=cur)
        parts.append(ifrs_named_extensions(f))
    facts = pd.concat(parts, ignore_index=True)
    return facts, sorted(set(facts.current_end))


def sec_company(ciks: list[str], concepts: set) -> tuple[pd.DataFrame, list]:
    wanted = sorted(concepts | BALANCE | RECONCILE_CONCEPTS)
    f = pd.concat([pd.read_parquet(SEC_FACTS / f"{c}.parquet", filters=[("concept", "in", wanted)])
                   for c in ciks if (SEC_FACTS / f"{c}.parquet").exists()], ignore_index=True)
    f = f[f.form.isin(ANNUAL_FORMS) & f.taxonomy.isin(["us-gaap", "ifrs-full"])]
    f = f.assign(period_type=f.start.isna().map({True: "instant", False: "duration"}), filing_id=f.accn)
    cur = sec_year_ends(f, f[f.concept.isin(BALANCE) & (f.period_type == "instant")].groupby("accn").end.max())
    f["current_end"] = f.accn.map(cur)
    return sec_one_standard_per_year(f), sorted(set(cur.dropna()))


def sec_one_standard_per_year(f: pd.DataFrame) -> pd.DataFrame:
    """A year is shown under the accounting standard of its own report (D98, as D93 for Japan): a filer that moves between
    IFRS and US GAAP restates the years before in its first report under the new standard, but not every line, and one
    year would mix the two (CRH 2021: US GAAP profit 2,630m beside the IFRS report's revenue). A comparative is left out
    when its year has a report of its own under the other standard; a year without one, or with reports under both,
    keeps every figure. A report's standard is the taxonomy most of its facts use."""
    if f.taxonomy.nunique() < 2:
        return f
    n = f.groupby(["accn", "taxonomy"]).size().unstack(fill_value=0).reindex(columns=["us-gaap", "ifrs-full"], fill_value=0)
    std = (n["ifrs-full"] > n["us-gaap"]).map({True: "IFRS", False: "US GAAP"})
    own = f[f.current_end.notna()].drop_duplicates("accn")
    own = own.assign(std=own.accn.map(std)).groupby("current_end")["std"].agg(lambda s: s.iloc[0] if s.nunique() == 1 else None)
    mine = f.end.map(own)
    other = (f.end != f.current_end) & mine.notna() & (mine != f.accn.map(std))
    return f[~other].reset_index(drop=True)


def sec_year_ends(f: pd.DataFrame, cur: pd.Series) -> pd.Series:
    """A filing's year end is its latest balance-sheet date, unless that date is an opening balance
    just after the year (D50): Air Products' FY2018 10-K adds a 1 Oct 2018 balance sheet for the new
    revenue standard, and the year (to 30 Sept) lost its income statement. When no 12-month figure
    ends on the latest date but most of them end up to 31 days before it, that earlier date is used."""
    if cur.empty:
        return cur
    d = f[f.start.notna()]
    d = d.assign(e=pd.to_datetime(d.end), days=(pd.to_datetime(d.end) - pd.to_datetime(d.start)).dt.days)
    d = d[d.days.between(350, 380)]
    out = cur.copy()
    for accn, c in cur.items():
        c0 = pd.Timestamp(c)
        ends = d.e[(d.accn == accn) & (d.e <= c0) & ((c0 - d.e).dt.days <= 31)]
        if len(ends) and not (ends == c0).any():
            n = ends.value_counts()
            out[accn] = max(n[n == n.max()].index).date()      # facts carry datetime.date ends
    return out
