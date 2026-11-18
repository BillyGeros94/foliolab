"""What one update did, kept in a folder of its own (owner, 2026-11-18: "I like these checks and reports a lot").

data/checks/updates/<date_time>/
    summary.txt    the update's summary (as printed)
    changes.txt    new European reports; new, changed and removed figures (against the figures before the build)
    held.csv       held companies and why (D53), when any
    extremes.txt   the extremes list, when written
About 1-2 MB per update; private like the rest of data/. Never stops an update: written after it.
"""

import shutil
from pathlib import Path

import pandas as pd

ROOT = Path("data/checks/updates")
KEY = ["company_id", "fiscal_year_end", "metric"]


def changes(fin_before: Path | None, fin_after: Path, manifest_before: Path | None, manifest_after: Path) -> list[str]:
    out = []
    if manifest_before is not None and manifest_before.exists() and manifest_after.exists():
        ma, mb = pd.read_csv(manifest_before, dtype=str), pd.read_csv(manifest_after, dtype=str)
        nm = mb[~mb.fxo_id.isin(ma.fxo_id)]
        out.append(f"European reports: {len(nm)} new ({nm.annual_check.value_counts(dropna=False).to_dict()})")
        out += [f"  {r.yf_ticker} {r.period_end} {r.annual_check} {r.status}" for r in nm.itertuples()]
    if fin_before is None or not fin_before.exists() or not fin_after.exists():
        out.append("figures: no build in this update")
        return out
    a = pd.read_parquet(fin_before).assign(fiscal_year_end=lambda d: d.fiscal_year_end.astype(str).str[:10])
    b = pd.read_parquet(fin_after).assign(fiscal_year_end=lambda d: d.fiscal_year_end.astype(str).str[:10])
    m = a.merge(b, on=KEY, how="outer", suffixes=("_before", "_after"), indicator=True)
    new, gone, both = m[m._merge == "right_only"], m[m._merge == "left_only"], m[m._merge == "both"]
    chg = both[~((both.value_before.isna() & both.value_after.isna()) | (both.value_before == both.value_after))]
    out.append(f"figures: {len(a):,} -> {len(b):,}; new {len(new):,}, removed {len(gone):,}, changed {len(chg):,}")
    years = new.drop_duplicates(["company_id", "fiscal_year_end"])
    out.append(f"new company-years: {len(years)} in {years.company_id.nunique()} companies")
    out += [f"  {r.company_id} {r.fiscal_year_end}" for r in years.itertuples()]
    if len(chg):
        out.append("changed figures (restatements in new reports):")
        out += [f"  {r.company_id} {r.fiscal_year_end} {r.metric}: {r.value_before:,.6g} -> {r.value_after:,.6g}"
                for r in chg.itertuples()]
    if len(gone):
        out.append("removed figures:")
        out += [f"  {r.company_id} {r.fiscal_year_end} {r.metric}: {r.value_before:,.6g}" for r in gone.itertuples()]
    return out


def write_folder(stamp: str, summary: Path, held: Path, extremes: Path, fin_before: Path | None, fin_after: Path,
                 manifest_before: Path | None, manifest_after: Path, extremes_written: bool) -> Path:
    d = ROOT / stamp
    d.mkdir(parents=True, exist_ok=True)
    if summary.exists():
        shutil.copy2(summary, d / "summary.txt")
    if held.exists():
        shutil.copy2(held, d / "held.csv")
    if extremes_written and extremes.exists():
        shutil.copy2(extremes, d / "extremes.txt")
    text = changes(fin_before, fin_after, manifest_before, manifest_after)
    with open(d / "changes.txt", "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(text) + "\n")
    return d
