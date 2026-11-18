"""Add annual reports that companyfacts.zip is missing, from the quarterly Financial
Statement Data Sets (checked 2026-11-15: 6 of 3,174 annual filings were missing, e.g.
S&P Global's and A.O. Smith's FY2024 10-K and Clorox's FY2026 10-K).

For each missing filing, its non-dimensional facts (no segments, no co-registrant) are read
from num.txt and appended to data/processed/sec_facts/<CIK>.parquet with
origin = 'fsds_supplement'. The quarterly files round dates to the month end and give only
the number of quarters, so start dates are derived (end minus qtrs*3 months, plus a day) and
date_approx = True marks them.

Run from the repo root:  python -m pipeline.supplement_sec
"""

import glob
import logging
import sys
import zipfile

import pandas as pd

from pipeline import logs, paths
from pipeline.safe_write import write_csv, write_parquet

FACTS = paths.SEC_FACTS
UNIVERSE = paths.SEC_UNIVERSE
ANNUAL = ["10-K", "10-K/A", "20-F", "20-F/A", "40-F", "10-KT"]

log = logging.getLogger("supplement_sec")


def taxonomy(version: str) -> str:
    v = str(version).split("/")[0]
    return {"ifrs": "ifrs-full"}.get(v, v)


def to_companyfacts_rows(num: pd.DataFrame, sub_row: pd.Series) -> pd.DataFrame:
    end = pd.to_datetime(num.ddate, format="%Y%m%d")
    q = pd.to_numeric(num.qtrs, errors="coerce").fillna(0).astype(int)
    start = [None if n == 0 else (e - pd.DateOffset(months=3 * n) + pd.Timedelta(days=1)).date() for e, n in zip(end, q)]
    return pd.DataFrame({"cik": str(int(sub_row.cik)), "taxonomy": num.version.map(taxonomy), "concept": num.tag, "unit": num.uom,
                         "start": start, "end": end.dt.date, "value": pd.to_numeric(num.value, errors="coerce"),
                         "accn": num.adsh, "fy": pd.to_numeric(sub_row.fy, errors="coerce"), "fp": sub_row.fp, "form": sub_row.form,
                         "filed": pd.to_datetime(sub_row.filed, format="%Y%m%d").date(), "frame": None,
                         "origin": "fsds_supplement", "date_approx": True})


def main() -> int:
    logs.setup()
    u = pd.read_csv(UNIVERSE, dtype=str)
    ciks = set(u[u.excluded.isna()].cik.astype(int))
    known = {int(p.stem): set(pd.read_parquet(p, columns=["accn"]).accn) for p in FACTS.glob("*.parquet") if int(p.stem) in ciks}
    added = []
    for path in sorted(glob.glob(f"{paths.SEC_QUARTERLY.as_posix()}/*.zip")):
        z = zipfile.ZipFile(path)
        sub = pd.read_csv(z.open("sub.txt"), sep="\t", dtype=str)
        sub = sub[sub.cik.astype(int).isin(ciks) & sub.form.isin(ANNUAL)]
        missing = sub[[a not in known.get(int(c), set()) for a, c in zip(sub.adsh, sub.cik)]]
        if missing.empty:
            continue
        want = set(missing.adsh)
        parts = []
        for chunk in pd.read_csv(z.open("num.txt"), sep="\t", dtype=str, chunksize=400_000):
            hit = chunk[chunk.adsh.isin(want) & chunk.segments.isna() & chunk.coreg.isna()]
            if len(hit):
                parts.append(hit)
        num = pd.concat(parts) if parts else pd.DataFrame()
        for s in missing.itertuples():
            rows = to_companyfacts_rows(num[num.adsh == s.adsh], pd.Series(s._asdict()))
            p = FACTS / f"{int(s.cik)}.parquet"
            old = pd.read_parquet(p) if p.exists() else pd.DataFrame()
            if "origin" not in old:
                old = old.assign(origin="companyfacts", date_approx=False)
            write_parquet(pd.concat([old, rows], ignore_index=True), p, index=False)
            added.append({"cik": s.cik, "name": s.name, "form": s.form, "period": s.period, "filed": s.filed, "facts_added": len(rows)})
            log.info("%s %s %s: %d facts added", s.name, s.form, s.period, len(rows))
    write_csv(pd.DataFrame(added), paths.SEC_SUPPLEMENTED, index=False)
    log.info("done: %d filings supplemented", len(added))
    return 0


if __name__ == "__main__":
    sys.exit(main())
