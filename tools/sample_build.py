"""Rebuild a fixed sample of companies with the current code and compare with the stored figures.
A check for code changes that must not change any figure (the full rebuild takes about 2 h).

Run from the repo root:  python tools/sample_build.py [--n 60]
Prints "RESULT: identical" or the differences; exit code 1 on any difference.
"""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

from pipeline import paths

SEED = 20261117


def sample(n: int) -> list[str]:
    """European and US companies, banks and insurers included: drawn with a fixed seed."""
    ids = pd.read_parquet(paths.FINANCIALS, columns=["company_id"]).company_id.drop_duplicates()
    eu, us = ids[ids.str.startswith("LEI:")], ids[ids.str.startswith("CIK:")]
    return sorted(eu.sample(n * 2 // 3, random_state=SEED).tolist() + us.sample(n - n * 2 // 3, random_state=SEED).tolist())


def compare(a: pd.DataFrame, b: pd.DataFrame) -> list[str]:
    cols = sorted(a.columns)
    if cols != sorted(b.columns):
        return [f"columns differ: {sorted(set(a.columns) ^ set(b.columns))}"]
    key = ["company_id", "fiscal_year_end", "metric"]
    a = a[cols].astype(str).sort_values(key).reset_index(drop=True)
    b = b[cols].astype(str).sort_values(key).reset_index(drop=True)
    if len(a) != len(b):
        return [f"rows: stored {len(a)}, rebuilt {len(b)}"]
    ne = (a != b) & ~(a.isna() & b.isna())          # two blanks are equal (pandas keeps NaN missing in str columns)
    by_col = ne.sum()
    diff = ne.any(axis=1)
    out = [f"column {c}: {n} rows differ, e.g. stored {a.loc[ne[c], c].iloc[0]!r} rebuilt {b.loc[ne[c], c].iloc[0]!r}"
           for c, n in by_col[by_col > 0].items()]
    return out + [f"{r.company_id} {r.fiscal_year_end} {r.metric}" for r in a[diff].head(5).itertuples()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--keep", help="also save the rebuilt figures here (for a closer look)")
    ap.add_argument("--from-file", help="compare this earlier rebuild instead of building again")
    a = ap.parse_args()
    ids = sample(a.n)
    if a.from_file:
        new = pd.read_parquet(a.from_file)
    else:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "sample.parquet"
            r = subprocess.run([sys.executable, "-m", "pipeline.build_financials", "--only", ",".join(ids), "--out", str(out)],
                               stdin=subprocess.DEVNULL)
            if r.returncode != 0:
                print(f"RESULT: build failed (exit code {r.returncode})")
                return 1
            new = pd.read_parquet(out)
            if a.keep:
                new.to_parquet(a.keep, index=False)
    old = pd.read_parquet(paths.FINANCIALS)
    old = old[old.company_id.isin(ids)]
    problems = compare(old, new)
    print(f"{len(ids)} companies, {len(old):,} stored figures, {len(new):,} rebuilt")
    print("RESULT: identical" if not problems else "RESULT: DIFFERENT\n  " + "\n  ".join(problems))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
