"""Every NYSE/Nasdaq SEC filer incorporated or headquartered in Europe, added to the SEC universe (D34).

The first SEC universe (D24) was put together once by hand and missed Arm, Spotify, Manchester
United, Birkenstock, Amer Sports and others. The source here is the SEC's own filing data: the
`countryinc` (incorporation) and `countryba` (business address) of each company's latest annual
report (10-K, 20-F, 40-F) in the quarterly Financial Statement Data Sets, joined on CIK with the
SEC's ticker list (NYSE and Nasdaq only). No size limit: coverage first.

A company already in the universe through its European filings (ESEF) is not added twice: those
are listed by hand in reference/sec_covered_by_esef.csv (CIK and the company that covers it).
Note-only issuers (exchange-traded notes, no shares) are listed there too.

New rows are appended to data/reference/sec_universe_candidates.csv; existing rows (and their
reviewed exclusions) are never changed. Run from the repo root:  python -m pipeline.find_sec_europeans
"""

import glob
import json
import logging
import sys
import zipfile

import pandas as pd

from pipeline import logs, paths
from pipeline.safe_write import write_csv

QUARTERLY = f"{paths.SEC_QUARTERLY.as_posix()}/*.zip"
TICKERS = paths.SEC_TICKERS
UNIVERSE = paths.SEC_UNIVERSE
COVERED = paths.SEC_COVERED_BY_ESEF
ANNUAL = ("10-K", "20-F", "40-F", "10-K/A", "20-F/A", "40-F/A")
TOP = {"GB", "FR", "IT", "ES", "NL", "BE", "SE", "FI", "DK", "NO", "GR"}
EUROPE = TOP | {"DE", "CH", "IE", "LU", "PL", "PT", "AT", "CZ", "HU", "RO", "JE", "GG", "IM", "CY", "MT", "IS",
                "LI", "MC", "EE", "LV", "LT", "SK", "SI", "HR", "BG"}

log = logging.getLogger("find_sec_europeans")


def latest_annual(sub: pd.DataFrame) -> pd.DataFrame:
    """Each CIK's latest annual report: its name and countries as filed."""
    s = sub[sub.form.isin(ANNUAL)].sort_values("filed")
    return s.groupby("cik").last().reset_index()


def europeans(latest: pd.DataFrame, tickers: pd.DataFrame) -> pd.DataFrame:
    """Listed (NYSE/Nasdaq) filers incorporated OR headquartered in Europe. The country is the
    head office when it is European (Ferrari: Dutch N.V., Italian business; Greek shipping
    companies incorporated in the Marshall Islands), else the country of incorporation."""
    e = latest[latest.countryba.isin(EUROPE) | latest.countryinc.isin(EUROPE)].copy()
    t = tickers[tickers.exchange.isin(["NYSE", "Nasdaq"])].groupby("cik").ticker.first()
    e["ticker"] = e.cik.map(t)
    e = e[e.ticker.notna()]
    e["country"] = e.countryba.where(e.countryba.isin(EUROPE), e.countryinc)
    e["group"] = e.country.map(lambda c: "top" if c in TOP else "smaller")
    return e


def main() -> int:
    logs.setup()
    parts = []
    for f in sorted(glob.glob(QUARTERLY)):
        z = zipfile.ZipFile(f)
        parts.append(pd.read_csv(z.open("sub.txt"), sep="\t", dtype=str,
                                 usecols=["cik", "name", "countryba", "countryinc", "form", "filed"]))
    latest = latest_annual(pd.concat(parts))
    t = json.loads(TICKERS.read_text(encoding="utf-8"))
    tickers = pd.DataFrame(t["data"], columns=t["fields"]).astype({"cik": str})
    e = europeans(latest, tickers)
    uni = pd.read_csv(UNIVERSE, dtype=str)
    covered = pd.read_csv(COVERED, dtype=str)
    # a company that left the S&P 500 (sync_sp500) is known no more: as a European filer it comes back here
    left = uni.excluded.fillna("").str.startswith("left the S&P 500")
    known = set(uni.cik[~left].str.lstrip("0"))
    new = e[~e.cik.isin(known)]
    rows = pd.DataFrame({"cik": new.cik, "name": new.name, "sec_ticker": new.ticker, "country": new.country,
                         "group": new.group, "sector": None, "yf_ticker": new.ticker,
                         "excluded": new.cik.map(dict(zip(covered.cik, covered.reason))), "predecessor_of": None})
    write_csv(pd.concat([uni, rows], ignore_index=True), UNIVERSE, index=False)
    log.info("%d European NYSE/Nasdaq filers; %d already listed; added %d (%d of them covered by ESEF or note-only)",
             len(e), len(e) - len(new), len(rows), rows.excluded.notna().sum())
    return 0


if __name__ == "__main__":
    sys.exit(main())
