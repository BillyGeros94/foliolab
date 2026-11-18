"""Listings found by identifiers, not names (D35): LEI -> ISINs -> exchange tickers -> Yahoo symbol.

Name matching (match_universe) missed listed companies whose names differ from Yahoo's
(Juventus, Cofinimmo, A1 Telekom). This step uses identifiers only:
1. GLEIF: the ISINs registered to each LEI (api.gleif.org, cached in data/reference/lei_isins.csv).
2. OpenFIGI: the exchange listings of each ISIN (api.openfigi.com, no key: 25 requests a minute,
   10 ISINs each; cached in data/reference/isin_figi.csv). Kept: securityType "Common Stock"
   on the HOME exchange of one of our markets (EXCH_SUFFIX).
3. Yahoo symbol = the exchange ticker in Yahoo's format (exchange suffix; "/" dropped; a space
   becomes "-"; Nordic share classes VOLVB -> VOLV-B). It must exist in Yahoo's equity list
   (data/reference/yahoo_equities.csv or yahoo_search.csv).
The link is then checked with numbers like every other one (verify_links, D19).

Writes data/reference/listings_by_isin.csv (lei, isin, figi_ticker, exch_code, yf_ticker), which
match_universe applies after reviewed overrides and before name matching.
Run from the repo root:  python -m pipeline.find_listings_by_isin
"""

import logging
import sys
import time

import pandas as pd

from pipeline import logs, paths
from pipeline.hints import Session
from pipeline.http import get_json, make_session
from pipeline.safe_write import write_csv

CANDIDATES = paths.UNIVERSE_CANDIDATES
LEI_ISINS = paths.LEI_ISINS
ISIN_FIGI = paths.ISIN_FIGI
LISTINGS = [paths.YAHOO_EQUITIES, paths.YAHOO_SEARCH]
OUT = paths.LISTINGS_BY_ISIN
GLEIF_URL = "https://api.gleif.org/api/v1/lei-records/{lei}/isins?page[size]=200&page[number]={page}"
FIGI_URL = "https://api.openfigi.com/v3/mapping"
GLEIF_PAUSE, FIGI_PAUSE, FIGI_BATCH = 1.1, 2.5, 10
MAX_ISINS = 60               # a bank with hundreds of ISINs is a bond issuer; its shares are among the first registered
# Bloomberg exchange code of each home market -> Yahoo suffix
EXCH_SUFFIX = {"LN": ".L", "FP": ".PA", "IM": ".MI", "SM": ".MC", "NA": ".AS", "BB": ".BR", "SS": ".ST", "FH": ".HE",
               "DC": ".CO", "NO": ".OL", "GA": ".AT", "PW": ".WA", "PL": ".LS", "AV": ".VI", "CP": ".PR", "HB": ".BD",
               "RE": ".RO", "IR": ".IC", "ET": ".TL", "LR": ".RG", "LH": ".VS", "GY": ".DE", "SE": ".SW", "ID": ".IR"}
NORDIC = {"SS", "DC", "FH", "NO"}

log = logging.getLogger("find_listings_by_isin")


def yahoo_symbols(ticker: str, exch: str) -> list[str]:
    """Yahoo's spelling of an exchange ticker, most likely first."""
    suffix = EXCH_SUFFIX[exch]
    t = ticker.replace("/", "").strip().replace(" ", "-")
    out = [t + suffix]
    if exch in NORDIC and len(t) > 2 and t[-1] in "ABCDR" and "-" not in t:
        out.insert(0, f"{t[:-1]}-{t[-1]}{suffix}")
    return out


def pick_listing(figi: pd.DataFrame, known: set[str]) -> dict | None:
    """The company's ordinary shares on a home exchange that Yahoo lists; one answer or none."""
    f = figi[(figi.security_type == "Common Stock") & figi.exch_code.isin(EXCH_SUFFIX)]
    hits = {}
    for r in f.itertuples():
        sym = next((s for s in yahoo_symbols(r.ticker, r.exch_code) if s in known), None)
        if sym:
            hits.setdefault(sym, r)
    if len(hits) != 1:          # none, or several share lines: name matching / review decides
        return None
    sym, r = next(iter(hits.items()))
    return {"isin": r.isin, "figi_ticker": r.ticker, "exch_code": r.exch_code, "yf_ticker": sym}


def gleif_isins(leis: list[str], session: Session) -> pd.DataFrame:
    done = pd.read_csv(LEI_ISINS, dtype=str) if LEI_ISINS.exists() else pd.DataFrame(columns=["lei", "isin"])
    seen = set(done.lei)
    todo = [l for l in leis if l not in seen]
    rows = []
    for n, lei in enumerate(todo, 1):
        got, page = [], 1
        while True:
            d = get_json(session, GLEIF_URL.format(lei=lei, page=page))
            data = (d or {}).get("data", [])
            got += [x["attributes"]["isin"] for x in data]
            if len(data) < 200 or len(got) >= MAX_ISINS:
                break
            page += 1
            time.sleep(GLEIF_PAUSE)
        rows += [{"lei": lei, "isin": i} for i in got[:MAX_ISINS]] or [{"lei": lei, "isin": ""}]
        time.sleep(GLEIF_PAUSE)
        if n % 100 == 0 or n == len(todo):
            done = pd.concat([done, pd.DataFrame(rows)], ignore_index=True)
            write_csv(done, LEI_ISINS, index=False)
            rows = []
            log.info("GLEIF %d/%d", n, len(todo))
    return done


def figi_listings(isins: list[str], session: Session) -> pd.DataFrame:
    cols = ["isin", "ticker", "exch_code", "security_type", "name"]
    done = pd.read_csv(ISIN_FIGI, dtype=str) if ISIN_FIGI.exists() else pd.DataFrame(columns=cols)
    seen = set(done["isin"])
    todo = [i for i in isins if i and i not in seen]
    for k in range(0, len(todo), FIGI_BATCH):
        batch = todo[k:k + FIGI_BATCH]
        for attempt in range(5):
            r = session.post(FIGI_URL, json=[{"idType": "ID_ISIN", "idValue": i} for i in batch], timeout=60)
            if r.status_code != 429 and r.status_code < 500:
                break
            log.warning("OpenFIGI HTTP %d, retry %d in %d s", r.status_code, attempt + 1, 60 * (attempt + 1))
            time.sleep(60 * (attempt + 1))     # rate limit or server down: back off and retry
        r.raise_for_status()
        rows = []
        for isin, res in zip(batch, r.json()):
            rows += [{"isin": isin, "ticker": x.get("ticker"), "exch_code": x.get("exchCode"),
                      "security_type": x.get("securityType"), "name": x.get("name")} for x in res.get("data", [])] \
                or [{"isin": isin, "ticker": "", "exch_code": "", "security_type": "", "name": ""}]
        done = pd.concat([done, pd.DataFrame(rows, columns=cols)], ignore_index=True)
        if (k // FIGI_BATCH) % 20 == 0 or k + FIGI_BATCH >= len(todo):
            write_csv(done, ISIN_FIGI, index=False)
            log.info("OpenFIGI %d/%d ISINs", min(k + FIGI_BATCH, len(todo)), len(todo))
        time.sleep(FIGI_PAUSE)
    write_csv(done, ISIN_FIGI, index=False)
    return done


def main() -> int:
    logs.setup()
    cand = pd.read_csv(CANDIDATES, dtype=str)
    cand = cand[cand.group.isin(["top", "smaller"])]
    session = make_session()
    isins = gleif_isins(sorted(cand.lei), session)
    figi = figi_listings(sorted(set(isins["isin"].dropna())), session)
    known = set()
    for p in LISTINGS:
        if p.exists():
            known |= set(pd.read_csv(p, dtype=str).symbol.dropna())
    figi = figi.merge(isins, on="isin")
    out = []
    for lei, g in figi.groupby("lei"):
        hit = pick_listing(g, known)
        if hit:
            out.append({"lei": lei, **hit})
    write_csv(pd.DataFrame(out, columns=["lei", "isin", "figi_ticker", "exch_code", "yf_ticker"]), OUT, index=False)
    log.info("%d of %d companies have one listing found by ISIN -> %s", len(out), cand.lei.nunique(), OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
