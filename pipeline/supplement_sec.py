"""Add annual reports that companyfacts.zip is missing, from the quarterly Financial
Statement Data Sets (checked 2026-11-15: 6 of 3,174 annual filings were missing, e.g.
S&P Global's and A.O. Smith's FY2024 10-K and Clorox's FY2026 10-K).

For each missing filing, its non-dimensional facts (no segments, no co-registrant) are read
from num.txt and appended to data/processed/sec_facts/<CIK>.parquet with
origin = 'fsds_supplement'. The quarterly files round dates to the month end and give only
the number of quarters, so start dates are derived (end minus qtrs*3 months, plus a day) and
date_approx = True marks them.

D106 (the update in the cloud keeps no quarterly ZIPs): every fact taken from a quarterly file is also kept in
data/processed/sec_supplement.parquet, and each quarterly file read is listed in sec_supplement_quarters.csv. A filing
still missing from companyfacts gets its facts from the ZIPs present or, without them, from that cache: the same
result either way. fetch_sec asks an update only for the quarters not listed yet.

Run from the repo root:  python -m pipeline.supplement_sec
"""

import glob
import logging
import sys
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.safe_write import write_csv, write_parquet

FACTS = paths.SEC_FACTS
UNIVERSE = paths.SEC_UNIVERSE
ANNUAL = ["10-K", "10-K/A", "20-F", "20-F/A", "40-F", "10-KT"]
# D106: here, not in paths.py (a build-rule file whose change forces a full rebuild)
CACHE = Path("data/processed/sec_supplement.parquet")          # every fact taken from a quarterly file
SCANNED = Path("data/processed/sec_supplement_quarters.csv")    # the quarterly files read (name, read on)
QUARTERLY = paths.SEC_QUARTERLY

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


def scanned() -> set[str]:
    """The quarterly files already read (their names, '2025q3.zip')."""
    return set(pd.read_csv(SCANNED, dtype=str).file) if SCANNED.exists() else set()


def from_cache(rows: pd.DataFrame) -> pd.DataFrame:
    """Cached rows exactly as to_companyfacts_rows makes them (dates as datetime.date, a missing start None), so a
    company's facts file is the same whether its supplement came from a quarterly file or from the cache."""
    out = rows.drop(columns=["name", "period"], errors="ignore").reset_index(drop=True)
    for c in ("start", "end", "filed"):
        d = pd.to_datetime(out[c], errors="coerce")
        out[c] = [None if pd.isna(x) else x.date() for x in d]
    out["frame"] = None
    return out


def _add(cik: int, rows: pd.DataFrame) -> None:
    p = FACTS / f"{cik}.parquet"
    old = pd.read_parquet(p) if p.exists() else pd.DataFrame()
    if "origin" not in old:
        old = old.assign(origin="companyfacts", date_approx=False)
    write_parquet(pd.concat([old, rows], ignore_index=True), p, index=False)


def main() -> int:
    logs.setup()
    u = pd.read_csv(UNIVERSE, dtype=str)
    ciks = set(u[u.excluded.isna()].cik.astype(int))
    known = {int(p.stem): set(pd.read_parquet(p, columns=["accn"]).accn) for p in FACTS.glob("*.parquet") if int(p.stem) in ciks}
    zips = sorted(glob.glob(f"{QUARTERLY.as_posix()}/*.zip"))
    if not CACHE.exists() and not SCANNED.exists() and not zips and paths.SEC_SUPPLEMENTED.exists():
        # filings were supplemented before, but neither their cache nor the quarterly files are here (a cloud copy
        # pushed before the cache existed): going on would silently drop them. Stop.
        log.error("no %s and no quarterly files, but filings were supplemented before: run this step once where "
                  "the quarterly files are kept", CACHE)
        return 1
    cache = pd.read_parquet(CACHE) if CACHE.exists() else pd.DataFrame()
    cached = set(cache.accn) if len(cache) else set()
    added, new_cache, read = [], [], []
    for path in zips:
        z = zipfile.ZipFile(path)
        read.append(Path(path).name)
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
            if s.adsh in cached:
                continue
            rows = to_companyfacts_rows(num[num.adsh == s.adsh], pd.Series(s._asdict()))
            if rows.empty:              # listed, but no plain facts: nothing to add (the file is left as it is)
                log.info("%s %s %s: no facts outside segments in the quarterly file", s.name, s.form, s.period)
                continue
            new_cache.append(rows.assign(name=s.name, period=s.period))
            cached.add(s.adsh)
    if new_cache:
        cache = pd.concat([cache] + new_cache, ignore_index=True)
        write_parquet(cache, CACHE, index=False)
    # every missing filing from the cache, in the order its facts were first found (quarter by quarter), so a
    # company's facts file is the same with the quarterly files or without them (D106; the row order is hashed)
    for accn, rows in (cache.groupby("accn", sort=False) if len(cache) else []):
        cik = int(rows.cik.iloc[0])
        if cik not in ciks or accn in known.get(cik, set()):
            continue
        r = rows.iloc[0]
        added.append({"cik": str(cik), "name": r["name"], "form": r.form, "period": r.period, "filed": r.filed,
                      "facts_added": len(rows)})
        _add(cik, from_cache(rows))
        known.setdefault(cik, set()).add(accn)
        log.info("%s %s %s: %d facts added", r["name"], r.form, r.period, len(rows))
    new_read = sorted(set(read) - scanned())
    if new_read:                                 # each file keeps the day it was first read
        old = pd.read_csv(SCANNED, dtype=str) if SCANNED.exists() else pd.DataFrame(columns=["file", "read_on"])
        write_csv(pd.concat([old, pd.DataFrame({"file": new_read, "read_on": date.today().isoformat()})]),
                  SCANNED, index=False)
    write_csv(pd.DataFrame(added), paths.SEC_SUPPLEMENTED, index=False)
    log.info("done: %d filings supplemented (%d new in the cache)", len(added), len(new_cache))
    return 0


if __name__ == "__main__":
    sys.exit(main())
