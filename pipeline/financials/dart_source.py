"""Reading a Korean company's facts: OpenDART business reports, extracted in the ESEF layout (D90).

The same shape esef_company returns, so the build's metric choice, corrections, fixes and checks run unchanged.
Each report is a filing ('DART-<receipt number>', dated by its receipt); its own year is its period end."""

from pathlib import Path

import pandas as pd

DART_MAP = Path("reference/metric_map_dart.csv")     # Korean-only map rows: in Korean companies' fingerprints only


def dart_company(g: pd.DataFrame) -> tuple[pd.DataFrame, list]:
    """g: the company's rows of data/processed/dart_manifest.csv (one per business report)."""
    parts = []
    for r in g.itertuples():
        f = pd.read_parquet(r.file)
        f = f[f.dimensions.fillna("") == ""]
        end = pd.Timestamp(r.period_end).date()
        f = f.assign(taxonomy=f.concept.str.split(":").str[0], concept=f.concept.str.split(":").str[1],
                     filing_id=f"DART-{r.rcept_no}", filed=pd.Timestamp(r.received).date(), current_end=end)
        parts.append(f)
    if not parts:
        return pd.DataFrame(), []
    facts = pd.concat(parts, ignore_index=True)
    return facts, sorted(set(facts.current_end))
