"""Reading a Japanese company's facts: EDINET annual reports, extracted in the ESEF layout (D93).

The same shape esef_company returns, so the build's metric choice, corrections, fixes and checks run unchanged.
Each report is a filing ('EDINET-<docID>', dated by its submission); its own year is its period end."""

from pathlib import Path

import pandas as pd

EDINET_MAP = Path("reference/metric_map_edinet.csv")   # Japanese-only map rows: in Japanese companies' fingerprints only


def one_standard_per_year(facts: pd.DataFrame, g: pd.DataFrame) -> pd.DataFrame:
    """The year before a change of accounting standard is shown as first reported (D93, owner 2026-11-23): the first
    report under the new standard restates it, but not every line, and one year would mix two standards (MS&AD
    FY2025: IFRS profit 300bn beside Japan GAAP revenue; first reported 692bn). A comparative is left out when its
    year has a report of its own under another standard; a year without one keeps the comparative."""
    if "standard" not in g:
        return facts
    own = dict(zip(g.period_end.astype(str).str[:10], g.standard))
    of_report = dict(zip("EDINET-" + g.doc_id, g.standard))
    end, report = facts.end.astype(str).str[:10], facts.filing_id.map(of_report)
    other = (end != facts.current_end.astype(str).str[:10]) & end.map(own).notna() & (end.map(own) != report)
    return facts[~other].reset_index(drop=True)


def edinet_company(g: pd.DataFrame) -> tuple[pd.DataFrame, list]:
    """g: the company's rows of data/processed/edinet_manifest.csv (one per year end, the latest report)."""
    parts = []
    for r in g.itertuples():
        f = pd.read_parquet(r.file)
        f = f[f.dimensions.fillna("") == ""]
        end = pd.Timestamp(r.period_end).date()
        f = f.assign(taxonomy=f.concept.str.split(":").str[0], concept=f.concept.str.split(":").str[1],
                     filing_id=f"EDINET-{r.doc_id}", filed=pd.Timestamp(str(r.submitted)[:10]).date(), current_end=end)
        parts.append(f)
    if not parts:
        return pd.DataFrame(), []
    facts = pd.concat(parts, ignore_index=True)
    return one_standard_per_year(facts, g), sorted(set(facts.current_end))
