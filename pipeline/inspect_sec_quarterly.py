"""Check the SEC quarterly Financial Statement Data Sets.

1. Per quarter: number of filings, numeric rows and forms (completeness over time).
2. For the companies in reference/companies.csv with a CIK: every non-dimensional fact
   from their 10-K / 20-F / 10-Q filings, saved to data/checks/sec_starter_facts.parquet
   for the checks in pipeline/checks.py.

num.txt is ~1 GB per quarter, so it is read in chunks straight from the ZIP (never
unzipped, never fully in memory: the laptop has 4 GB RAM).

Run from the repo root:  python -m pipeline.inspect_sec_quarterly
"""

import logging
import sys
import zipfile

import pandas as pd

from pipeline import logs, paths
from pipeline.companies import load_companies, split_ids

QUARTERLY = paths.SEC_QUARTERLY
OUT_STATS = paths.SEC_QUARTER_STATS
OUT_FACTS = paths.SEC_STARTER_FACTS
FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "10-Q", "10-Q/A"}

log = logging.getLogger("inspect_sec_quarterly")


def main() -> int:
    logs.setup()
    ciks = {int(x) for v in load_companies().cik for x in split_ids(v)}
    stats, facts = [], []
    for path in sorted(QUARTERLY.glob("*.zip")):
        q = path.stem
        with zipfile.ZipFile(path) as z:
            sub = pd.read_csv(z.open("sub.txt"), sep="\t", dtype=str)
            sub["cik_i"] = sub.cik.astype(int)
            ours = sub[sub.cik_i.isin(ciks) & sub.form.isin(FORMS)]
            wanted = set(ours.adsh)
            n_rows = 0
            for chunk in pd.read_csv(z.open("num.txt"), sep="\t", dtype=str, chunksize=400_000):
                n_rows += len(chunk)
                hit = chunk[chunk.adsh.isin(wanted) & chunk.segments.isna() & chunk.coreg.isna()]
                if len(hit):
                    facts.append(hit.merge(ours[["adsh", "cik", "name", "form", "fy", "fp", "period", "filed"]], on="adsh"))
        forms = sub.form.value_counts()
        stats.append({"quarter": q, "filings": len(sub), "companies": sub.cik.nunique(), "num_rows": n_rows,
                      "10-K": int(forms.get("10-K", 0)), "10-Q": int(forms.get("10-Q", 0)), "20-F": int(forms.get("20-F", 0)),
                      "zip_mb": round(path.stat().st_size / 1e6, 1), "starter_filings": len(wanted)})
        log.info("%s: %d filings, %d numeric rows, %d starter filings", q, len(sub), n_rows, len(wanted))
    OUT_STATS.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(stats).to_csv(OUT_STATS, index=False)
    f = pd.concat(facts, ignore_index=True)
    f["value"] = pd.to_numeric(f.value, errors="coerce")
    f.to_parquet(OUT_FACTS)
    log.info("done: %d quarters, %d starter facts -> %s", len(stats), len(f), OUT_FACTS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
