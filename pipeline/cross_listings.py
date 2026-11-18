"""Check that no European company is in the database twice: once from its European (ESEF)
reports under its LEI, and once from its SEC filings (20-F / 10-K) under its CIK. If one is
found, both are kept (the reports can differ: IFRS vs US GAAP, euros vs dollars) but the pair
is listed so the two can be linked. Result on 2026-11-15: no pair.

Rule (like D19, numbers not names): an SEC company and an ESEF company are the same when their
total assets agree within 0.5% for at least 3 fiscal years (year ends within 7 days, same
currency). A looser rule is useless: with 10% and 2 years, 509 unrelated pairs matched
(SAP vs Alpha Bank), and even 0.5% over 2 years matched Idexx with Norden by coincidence.
In practice the overlap is tiny: the European SEC filers are mostly Irish, Swiss and German
(outside the ESEF scope) or Dutch companies listed only in the US. This step proves it.

Writes data/checks/cross_listings.csv.
Run from the repo root:  python -m pipeline.cross_listings
"""

import logging
import sys

import pandas as pd

from pipeline import logs, paths
from pipeline.safe_write import write_csv

FIN = paths.FINANCIALS
OUT = paths.CROSS_LISTINGS
EXACT, MIN_YEARS = 0.005, 3

log = logging.getLogger("cross_listings")


def match(fin: pd.DataFrame) -> pd.DataFrame:
    a = fin[(fin.metric == "total_assets") & fin.value.notna() & (fin.value > 0)]
    a = a.assign(end=pd.to_datetime(a.fiscal_year_end))[["company_id", "source", "end", "unit", "value"]]
    sec, esef = a[a.source == "sec"], a[a.source == "esef"]
    # candidate pairs: same currency and a year end within 7 days; joined on currency + year
    sec = sec.assign(y=sec.end.dt.year)
    esef = esef.assign(y=esef.end.dt.year)
    pairs = sec.merge(esef, on=["unit", "y"], suffixes=("_sec", "_esef"))
    pairs = pairs[(pairs.end_sec - pairs.end_esef).dt.days.abs() <= 7]
    pairs = pairs.assign(diff=(pairs.value_sec / pairs.value_esef - 1).abs())
    pairs = pairs[pairs["diff"] <= EXACT]
    out = []
    for (s, e), g in pairs.groupby(["company_id_sec", "company_id_esef"]):
        if len(g) < MIN_YEARS:
            continue
        med = float(g["diff"].median())
        out.append({"sec_company_id": s, "esef_company_id": e, "currency": g.unit.iloc[0], "years": len(g),
                    "median_diff": med})
    return pd.DataFrame(out, columns=["sec_company_id", "esef_company_id", "currency", "years", "median_diff"])


def main() -> int:
    logs.setup()
    from pipeline.build_db import companies_frames
    fin = pd.read_parquet(FIN)
    res = match(fin)
    companies, _ = companies_frames()
    names = companies.set_index("company_id")[["name", "yf_ticker", "country"]]
    res = res.join(names.add_prefix("sec_"), on="sec_company_id").join(names.add_prefix("esef_"), on="esef_company_id")
    # one SEC company should match one ESEF company: more than one means a coincidence to review
    res["ambiguous"] = res.duplicated("sec_company_id", keep=False) | res.duplicated("esef_company_id", keep=False)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    write_csv(res, OUT, index=False)
    log.info("%d pairs, %d ambiguous -> %s", len(res), int(res.ambiguous.sum()), OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
