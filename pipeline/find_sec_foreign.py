"""Every NYSE/Nasdaq SEC filer with its head office outside the US and Europe, added to the SEC universe (D85).

The same rule as find_sec_europeans (D35), for the rest of the world: the `countryba` (business address) and
`countryinc` (incorporation) of each company's latest annual report (10-K, 20-F, 40-F) in the SEC's quarterly
Financial Statement Data Sets, joined on CIK with the SEC's ticker list (NYSE and Nasdaq only). No size limit:
the checks decide what is shown. Left out, by the owner's decisions:
  - blank-cheque companies (SIC 6770): no operations to report (2026-11-22, "leave out the SPACs");
  - Argentina and Turkey: their reports restate past years for hyperinflation (IAS 29), so years do not compare;
  - US territories (Puerto Rico and others): US companies, under the US rule (the S&P 500).
A company incorporated or headquartered in Europe is find_sec_europeans' (a European incorporation wins, as there).
Country = the head office (an Asian business incorporated in the Cayman Islands is Asian).

New rows are appended to data/reference/sec_universe_candidates.csv with group 'world'; existing rows (and their
reviewed exclusions) are never changed. Run from the repo root:  python -m pipeline.find_sec_foreign
"""

import glob
import json
import logging
import sys
import zipfile

import pandas as pd

from pipeline import logs, paths
from pipeline.find_sec_europeans import ANNUAL, EUROPE
from pipeline.safe_write import write_csv

QUARTERLY = f"{paths.SEC_QUARTERLY.as_posix()}/*.zip"
TICKERS = paths.SEC_TICKERS
UNIVERSE = paths.SEC_UNIVERSE
COVERED = paths.SEC_COVERED_BY_ESEF
REVIEWED = paths.SEC_REVIEWED_COUNTRIES
BLANK_CHEQUE = "6770"
HYPERINFLATION = {"AR", "TR"}
US_TERRITORIES = {"US", "PR", "VI", "GU", "AS", "MP"}

log = logging.getLogger("find_sec_foreign")


def latest_annual(sub: pd.DataFrame) -> pd.DataFrame:
    """Each CIK's latest annual report: its name, countries and industry code as filed."""
    s = sub[sub.form.isin(ANNUAL)].sort_values("filed")
    return s.groupby("cik").last().reset_index()


def foreign(latest: pd.DataFrame, tickers: pd.DataFrame) -> pd.DataFrame:
    """Listed (NYSE/Nasdaq) filers with a head office outside the US and Europe, not incorporated in Europe;
    no blank-cheque companies, nothing from Argentina or Turkey."""
    ba, inc = latest.countryba.fillna(""), latest.countryinc.fillna("")
    keep = ~ba.isin(EUROPE | US_TERRITORIES | HYPERINFLATION | {""}) & ~inc.isin(EUROPE)
    keep &= latest.sic.fillna("") != BLANK_CHEQUE
    f = latest[keep].copy()
    t = tickers[tickers.exchange.isin(["NYSE", "Nasdaq"])].groupby("cik").ticker.first()
    f["ticker"] = f.cik.map(t)
    f = f[f.ticker.notna()]
    f["country"] = f.countryba
    f["group"] = "world"
    return f


def main() -> int:
    logs.setup()
    parts = []
    for f in sorted(glob.glob(QUARTERLY)):
        z = zipfile.ZipFile(f)
        parts.append(pd.read_csv(z.open("sub.txt"), sep="\t", dtype=str,
                                 usecols=["cik", "name", "countryba", "countryinc", "form", "filed", "sic"]))
    latest = latest_annual(pd.concat(parts))
    t = json.loads(TICKERS.read_text(encoding="utf-8"))
    tickers = pd.DataFrame(t["data"], columns=t["fields"]).astype({"cik": str})
    f = foreign(latest, tickers)
    uni = pd.read_csv(UNIVERSE, dtype=str)
    covered = pd.read_csv(COVERED, dtype=str)
    left = uni.excluded.fillna("").str.startswith("left the S&P 500")     # known no more: it may come back here
    known = set(uni.cik[~left].str.lstrip("0"))
    new = f[~f.cik.isin(known)]
    rows = pd.DataFrame({"cik": new.cik, "name": new.name, "sec_ticker": new.ticker, "country": new.country,
                         "group": new.group, "sector": None, "yf_ticker": new.ticker,
                         "excluded": new.cik.map(dict(zip(covered.cik, covered.reason))), "predecessor_of": None})
    out = pd.concat([uni, rows], ignore_index=True)
    reviewed = pd.read_csv(REVIEWED, dtype=str) if REVIEWED.exists() else pd.DataFrame(columns=["cik", "country"])
    out = apply_reviewed_countries(out, reviewed, latest, tickers)
    write_csv(out, UNIVERSE, index=False)
    log.info("%d NYSE/Nasdaq filers outside the US and Europe; %d already listed; added %d; %d reviewed countries",
             len(f), len(f) - len(new), len(rows), len(reviewed))
    return 0


def apply_reviewed_countries(uni: pd.DataFrame, reviewed: pd.DataFrame, latest: pd.DataFrame,
                             tickers: pd.DataFrame) -> pd.DataFrame:
    """D58: large businesses whose filed address is not where they are run (PDD: a Dublin registered office; Trip.com:
    Singapore; Yum China: Dallas) take the reviewed country and come in as foreign filers. A row already in the list is
    updated (a European-pass exclusion of such a company is lifted); one missing is added if it has an NYSE/Nasdaq
    ticker. An S&P 500 member keeps its group: only its country changes."""
    uni = uni.copy()
    t = tickers[tickers.exchange.isin(["NYSE", "Nasdaq"])].groupby("cik").ticker.first()
    names = latest.set_index("cik").name if len(latest) else pd.Series(dtype=str)
    for r in reviewed.itertuples():
        cik = str(r.cik).lstrip("0")
        hit = uni.cik.str.lstrip("0") == cik
        if hit.any():
            uni.loc[hit, "country"] = r.country
            not_sp = hit & (uni.group != "sp500")
            uni.loc[not_sp, "group"] = "world"
            uni.loc[not_sp, "excluded"] = None
        elif cik in t.index:
            uni = pd.concat([uni, pd.DataFrame([{"cik": cik, "name": names.get(cik, t[cik]), "sec_ticker": t[cik],
                                                 "country": r.country, "group": "world", "sector": None,
                                                 "yf_ticker": t[cik], "excluded": None, "predecessor_of": None}])],
                            ignore_index=True)
    return uni


if __name__ == "__main__":
    sys.exit(main())
