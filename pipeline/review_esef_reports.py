"""Second look at every downloaded European report, from its own facts (no re-download).

1. True period end: the end of the report's own 12-month figures - the latest date that ends
   many non-dimensional 350-380 day facts (at least a quarter as many as the busiest date).
   Fallback, for a report without 12-month figures: the latest date with total assets.
   Some filings carry the wrong year in filings.xbrl.org's metadata (Hermes, Carrefour,
   Rubis: "2026-12-31" with FY2025 facts). Not the balance-sheet date: some filers mis-date it
   (Tesmec, Technoprobe "2024-01-31" for 31 December; B&M uses last year's date), and the
   equity statement repeats last year's equity, so a count of balance dates picks the prior
   year (an earlier version labelled ASSA ABLOY FY2025 as FY2024; found 2026-11-15).
   The metadata date is kept whenever the report itself supports it (many facts end within
   7 days of it): a report with a changed or long fiscal year (Northern Venture Trust, NCC) has no 12-month
   figure on its own date, and only then would the rule wrongly pick a comparative year.
   The manifest keeps the original as period_end_meta and uses the true date.
2. Annual check, broader: ANY non-dimensional 12-month (350-380 day) figure ending on the true
   period end. (The first check only looked at profit/revenue tags.)
0. Tickers refreshed from data/reference/universe.csv by LEI: a link corrected after download
   (Luotea / Lassila & Tikanoja, 2026-11-15) must not keep the old ticker; an LEI no longer in
   the universe gets none (its reports stay on disk but are not used).
4. Reviewed date shifts (reference/esef_date_shifts.csv, D31): a few filers date EVERY fact a
   year early (Acciona's FY2024 report, Borgosesia's FY2022 report). Report and facts agree, so
   no rule can see it from one report; found by matching figures across a company's reports.
   The period end moves by `shift_years` and the build moves the facts (`facts_shift_years`).
5. Reviewed parent-only reports (reference/esef_parent_only_reports.csv): a report whose statements
   are the parent company's own, not the group's (Bevest 2024, Fast Ejendom 2025), is marked
   PARENT_ONLY and not used; the company's other reports supply those years.
3. Duplicates after correction: if a corrected report lands on a year that already has an
   annual report, the one added later wins (it is the more recent filing).

Run from the repo root:  python -m pipeline.review_esef_reports
"""

import logging
import sys
from datetime import date

import pandas as pd

from pipeline import logs, paths
from pipeline.esef_dims import own_statements
from pipeline.safe_write import write_csv

MANIFEST = paths.ESEF_MANIFEST
UNIVERSE = paths.UNIVERSE
SHIFTS = paths.ESEF_DATE_SHIFTS
PARENT_ONLY = paths.ESEF_PARENT_ONLY
BALANCE = ["ifrs-full:Assets", "ifrs-full:EquityAndLiabilities", "ifrs-full:Equity"]       # in order of trust

log = logging.getLogger("review_esef_reports")


def true_end(facts: pd.DataFrame) -> date | None:
    flat = facts[facts.dimensions.fillna("") == ""]
    d = flat[(flat.period_type == "duration") & flat.start.notna() & flat.end.notna()]
    days = (pd.to_datetime(d.end) - pd.to_datetime(d.start)).dt.days
    counts = d.end[days.between(350, 380)].value_counts()
    if not counts.empty:
        return max(counts[counts >= counts.max() / 4].index)
    inst = flat[flat.period_type == "instant"]
    for concept in BALANCE:
        ends = inst.end[inst.concept == concept].dropna()
        if not ends.empty:
            return max(ends)
    return None


def supports(facts: pd.DataFrame, meta: date) -> bool:
    """Do many of the report's own facts end within 7 days of the metadata date?"""
    ends = pd.to_datetime(facts.end[facts.dimensions.fillna("") == ""].dropna())
    if ends.empty:
        return False
    counts = ends.value_counts()
    near = counts[(counts.index - pd.Timestamp(meta)).days.map(abs) <= 7].sum()
    return bool(near >= counts.max() / 4)


def has_twelve_months(facts: pd.DataFrame, end: date) -> bool:
    d = facts[(facts.period_type == "duration") & (facts.dimensions.fillna("") == "") & (facts.end == end)]
    days = (pd.to_datetime(d.end) - pd.to_datetime(d.start)).dt.days
    return bool(days.between(350, 380).any())


def main() -> int:
    logs.setup()
    m = pd.read_csv(MANIFEST, dtype=str)
    if "period_end_meta" not in m:
        m["period_end_meta"] = m.period_end
    m["period_end_meta"] = m.period_end_meta.fillna(m.period_end)       # rows added after an earlier review
    if UNIVERSE.exists():
        ticker = pd.read_csv(UNIVERSE, dtype=str).set_index("lei").yf_ticker
        new = m.lei.map(ticker)
        moved = m[new.fillna("") != m.yf_ticker.fillna("")].drop_duplicates("lei")
        for r in moved.itertuples():
            log.info("ticker of %s: %s -> %s", r.lei, r.yf_ticker, ticker.get(r.lei, "none (not in the universe)"))
        m["yf_ticker"] = new
    shifts = pd.read_csv(SHIFTS, dtype=str).set_index("fxo_id").shift_years.astype(int).to_dict() if SHIFTS.exists() else {}
    parent_only = set(pd.read_csv(PARENT_ONLY, dtype=str).fxo_id) if PARENT_ONLY.exists() else set()
    m["facts_shift_years"] = 0
    before = m[["period_end", "annual_check"]].copy()
    for i, r in m[m.status == "ok"].iterrows():
        f = own_statements(pd.read_parquet(r.file, columns=["concept", "period_type", "start", "end", "dimensions"]), r.lei)
        meta = date.fromisoformat(r.period_end_meta)
        te = None if supports(f, meta) else true_end(f)
        end = te if te is not None and abs((te - meta).days) > 7 else meta
        annual = "annual" if has_twelve_months(f, end) else "NOT_ANNUAL"
        if r.fxo_id in parent_only:                  # reviewed: the report holds only the parent company's accounts
            annual = "PARENT_ONLY"
        k = shifts.get(r.fxo_id, 0)                  # a reviewed report whose facts are all dated k years early
        if k:
            end = end.replace(year=end.year + k)
            log.info("%-10s %s: facts dated %d year(s) early (reference/esef_date_shifts.csv) -> %s", r.yf_ticker, r.fxo_id, k, end)
        m.at[i, "facts_shift_years"] = k
        m.at[i, "period_end"] = str(end)
        m.at[i, "annual_check"] = annual
    m["duplicate_of_later"] = False
    ok = m[(m.status == "ok") & (m.annual_check == "annual")].sort_values("date_added")
    dup = ok.duplicated(["lei", "period_end"], keep="last")
    m.loc[ok.index[dup], "duplicate_of_later"] = True
    m.loc[ok.index[dup], "annual_check"] = "duplicate"
    # counted after the duplicates are marked: a duplicate is first re-checked as annual, and
    # counting before this step reported every duplicate as changed on every run
    now = m[["period_end", "annual_check"]].fillna("").astype(str)
    moved = m[(now != before.fillna("").astype(str)).any(axis=1)]
    for r in moved.itertuples():
        log.info("%-10s %s -> period %s, %s (was %s, %s)", r.yf_ticker, r.period_end_meta, r.period_end, r.annual_check,
                 before.period_end[r.Index], before.annual_check[r.Index])
    changed = len(moved)
    write_csv(m, MANIFEST, index=False)
    log.info("done: %d reports changed; now %s", changed, m.annual_check.value_counts().to_dict())
    return 0


if __name__ == "__main__":
    sys.exit(main())
