"""Extract every reported fact of the SEC-universe companies from companyfacts.zip into
data/processed/sec_facts/<CIK>.parquet (read straight from the ZIP, one company at a time).

Columns: cik, taxonomy (us-gaap, ifrs-full, dei...), concept, unit, start, end, value,
accn (filing id), fy, fp, form, filed, frame.

Also writes data/processed/sec_extract_log.csv: per CIK, the entity name in the file, the
name in our list, the number of facts and the first/last fiscal year, so the identity and
coverage of every company can be checked.

Run from the repo root:  python -m pipeline.extract_sec
"""

import json
import logging
import sys
import zipfile

import pandas as pd

from pipeline import logs, paths
from pipeline.safe_write import write_csv, write_parquet

ZIP = paths.SEC_COMPANYFACTS
UNIVERSE = paths.SEC_UNIVERSE
OUT_DIR = paths.SEC_FACTS
LOG = paths.SEC_EXTRACT_LOG

log = logging.getLogger("extract_sec")


def company_frame(doc: dict, cik: str) -> pd.DataFrame:
    rows = []
    for taxonomy, concepts in doc.get("facts", {}).items():
        for concept, body in concepts.items():
            for unit, items in body.get("units", {}).items():
                for x in items:
                    rows.append((cik, taxonomy, concept, unit, x.get("start"), x.get("end"), x.get("val"),
                                 x.get("accn"), x.get("fy"), x.get("fp"), x.get("form"), x.get("filed"), x.get("frame")))
    df = pd.DataFrame(rows, columns=["cik", "taxonomy", "concept", "unit", "start", "end", "value", "accn",
                                     "fy", "fp", "form", "filed", "frame"])
    df["value"] = pd.to_numeric(df.value, errors="coerce")
    for c in ("start", "end", "filed"):
        df[c] = pd.to_datetime(df[c], errors="coerce").dt.date
    return df


def main() -> int:
    logs.setup()
    u = pd.read_csv(UNIVERSE, dtype=str)
    u = u[u.excluded.isna()]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    with zipfile.ZipFile(ZIP) as z:
        names = set(z.namelist())
        for r in u.itertuples():
            fn = f"CIK{int(r.cik):010d}.json"
            if fn not in names:
                out.append({"cik": r.cik, "our_name": r.name, "status": "missing_in_companyfacts"})
                continue
            doc = json.loads(z.read(fn))
            df = company_frame(doc, r.cik).assign(origin="companyfacts", date_approx=False)
            write_parquet(df, OUT_DIR / f"{r.cik}.parquet", index=False)
            annual = df[df.form.isin(["10-K", "20-F", "40-F", "10-K/A", "20-F/A"])]
            out.append({"cik": r.cik, "our_name": r.name, "sec_entity_name": doc.get("entityName"), "status": "ok",
                        "facts": len(df), "taxonomies": ",".join(sorted(df.taxonomy.unique())),
                        "first_end": str(annual.end.min()) if len(annual) else None, "last_end": str(annual.end.max()) if len(annual) else None})
    write_csv(pd.DataFrame(out), LOG, index=False)
    s = pd.DataFrame(out)
    log.info("done: %s", s.status.value_counts().to_dict())
    return 0


if __name__ == "__main__":
    sys.exit(main())
