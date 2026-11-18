"""Step 1 of building the universe: every company filings.xbrl.org holds for our countries.

Writes data/reference/esef_entities.csv with one row per LEI: name (as filed, often in the
local language), country, number of filings, number of distinct year-ends, first and last
year-end. This is the candidate list; later steps decide which companies have listed shares.

Run from the repo root:  python -m pipeline.list_esef_entities
"""

import logging
import sys
import time

import pandas as pd

from pipeline import logs, paths
from pipeline.hints import Session
from pipeline.http import get_json, make_session
from pipeline.safe_write import write_csv

BASE = "https://filings.xbrl.org"
TOP_ECONOMIES = ["GB", "FR", "IT", "ES", "NL", "BE", "SE", "FI", "DK", "NO", "GR"]
SMALLER = ["PL", "PT", "AT", "LU", "CZ", "HU", "RO", "HR", "SI", "SK", "EE", "LV", "LT", "CY", "MT", "IS"]
OUT = paths.ESEF_ENTITIES
PAUSE_SECONDS = 2.0

log = logging.getLogger("list_esef_entities")


def fetch_country(session: Session, country: str) -> list[dict]:
    rows, page = [], 1
    while True:
        d = get_json(session, f"{BASE}/api/filings?filter%5Bcountry%5D={country}&include=entity"
                              f"&page%5Bsize%5D=200&page%5Bnumber%5D={page}")
        ents = {e["id"]: e["attributes"] for e in d.get("included", [])}
        for f in d["data"]:
            e = ents.get(f["relationships"]["entity"]["data"]["id"], {})
            rows.append({"lei": e.get("identifier"), "name": e.get("name"), "country": country,
                         "period_end": f["attributes"]["period_end"], "has_json": bool(f["attributes"]["json_url"])})
        time.sleep(PAUSE_SECONDS)
        if len(d["data"]) < 200:
            return rows
        page += 1


def summarise(filings: pd.DataFrame) -> pd.DataFrame:
    f = filings[filings.has_json & filings.period_end.str.match(r"^20[12]\d-", na=False)]   # drops bad dates like 4172
    g = f.groupby(["lei", "country"])
    out = g.agg(name=("name", "last"), filings=("period_end", "size"), year_ends=("period_end", "nunique"),
                first_period=("period_end", "min"), last_period=("period_end", "max")).reset_index()
    out["group"] = out.country.map(lambda c: "top" if c in TOP_ECONOMIES else "smaller")
    return out.sort_values(["country", "name"])


def main() -> int:
    logs.setup()
    session, rows = make_session(), []
    for c in TOP_ECONOMIES + SMALLER:
        got = fetch_country(session, c)
        rows += got
        log.info("%s: %d filings", c, len(got))
    out = summarise(pd.DataFrame(rows))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    write_csv(out, OUT, index=False)
    log.info("done: %d companies -> %s", len(out), OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
