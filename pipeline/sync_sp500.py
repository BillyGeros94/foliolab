"""Keep the S&P 500 part of the SEC universe equal to the real index (D35, D56). Run by
`python -m pipeline.update --universe`, after fetch_sec (it needs the SEC's ticker file).

Source: Wikipedia's "List of S&P 500 companies" (the constituents table, with each company's CIK),
read through the Wikipedia API. Every CIK must be in the SEC's ticker file. Matched on CIK only,
never on names.

Changes to data/reference/sec_universe_candidates.csv (group sp500):
- joined: a row is added (name, ticker and sector from the table; Yahoo ticker = the symbol with
  '.' as '-', BRK.B -> BRK-B). A CIK already in the universe in another group (a European SEC
  filer) moves to sp500.
- left: excluded = "left the S&P 500 (seen <date>)", with its predecessor rows (the database groups
  them under the company: a predecessor left alone would break build_db). The next build drops it.
  A European NYSE/Nasdaq filer that leaves is picked up again by find_sec_europeans (D35).
- re-registered: a new CIK with the ticker of a CIK that left (ExxonMobil, BlackRock): the old
  rows become its predecessors (they hold the history), not leavers.
- ticker change: sec_ticker and yf_ticker follow the table, on the predecessor rows too.
- back in the index: the 'left' mark is removed.
- sector: never changed here (it decides build rules, D44 and the sector revenue table); a
  different GICS sector is logged for review.
Guards (nothing is written): a table of fewer than 495 or more than 510 rows, a CIK the SEC does
not know, or more than 40 changes at once (a broken page or vandalism) without --accept-many.
The table as read is kept in data/reference/sp500_wikipedia.csv.

Run from the repo root:  python -m pipeline.sync_sp500 [--dry-run] [--accept-many]
"""

import argparse
import json
import logging
import sys
from datetime import date
from io import StringIO

from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.http import get_json, make_session
from pipeline.safe_write import write_csv

API = ("https://en.wikipedia.org/w/api.php?action=parse&page=List_of_S%26P_500_companies"
       "&prop=text&format=json&formatversion=2&redirects=1")
UNIVERSE = paths.SEC_UNIVERSE
TABLE = Path("data/reference/sp500_wikipedia.csv")     # not in paths.py: that file is a build rule (D51)
TICKERS = paths.SEC_TICKERS
MIN_ROWS, MAX_ROWS = 495, 510       # 500 companies, 503 share lines in 2026
MAX_CHANGES = 40                    # the index changes about 20-25 members a year
LEFT = "left the S&P 500"

log = logging.getLogger("sync_sp500")


class SyncRefused(Exception):
    """The table does not look right: nothing is written."""


def read_table(html: str) -> pd.DataFrame:
    """The constituents table: one row per share line (GOOGL and GOOG), with CIK."""
    t = pd.read_html(StringIO(html), attrs={"id": "constituents"})[0]
    need = {"Symbol", "Security", "GICS Sector", "CIK"}
    if not need <= set(t.columns):
        raise SyncRefused(f"the constituents table has no {sorted(need - set(t.columns))} column")
    t = t.astype({"CIK": str})
    t["cik"] = t.CIK.str.strip().str.lstrip("0")
    return t


def members(table: pd.DataFrame, sec_ciks: set) -> pd.DataFrame:
    """One row per company (CIK): its first share line, as the stored list has it."""
    if not MIN_ROWS <= len(table) <= MAX_ROWS:
        raise SyncRefused(f"the table has {len(table)} rows; expected {MIN_ROWS}-{MAX_ROWS}")
    bad = table[~table.cik.str.fullmatch(r"\d+") | ~table.cik.isin(sec_ciks)]
    if len(bad):
        raise SyncRefused(f"CIKs not in the SEC's ticker file: {bad[['Symbol', 'cik']].values.tolist()[:10]}")
    return table.drop_duplicates("cik").set_index("cik")


def sync(u: pd.DataFrame, m: pd.DataFrame, today: date, accept_many: bool = False) -> tuple[pd.DataFrame, list[str]]:
    """The universe with the S&P 500 rows aligned to the members table, and what changed."""
    u = u.copy()
    notes, n, added = [], 0, []
    left_mark = f"{LEFT} (seen {today})"
    is_left = u.excluded.fillna("").str.startswith(LEFT)
    main = u.predecessor_of.isna()
    cur = u[(u.group == "sp500") & main & ~is_left]
    gone = [c for c in cur.cik if c not in m.index]
    gone_by_ticker = {u.loc[cur.index[cur.cik == c][0], "sec_ticker"]: c for c in gone}

    for c, r in m.iterrows():
        sym, yf = r.Symbol, r.Symbol.replace(".", "-")
        rows = u.index[(u.cik == c) & main]
        if len(rows) == 0:
            old = gone_by_ticker.get(sym)
            if old is not None:                 # re-registered: same ticker, new CIK; the old rows hold the history
                u.loc[(u.cik == old) & main, "predecessor_of"] = c
                u.loc[u.predecessor_of == old, "predecessor_of"] = c
                gone.remove(old)
                notes.append(f"re-registered: {sym} CIK {old} -> {c} (old CIK kept as its predecessor)")
            else:
                notes.append(f"joined: {sym} {r.Security} (CIK {c})")
            n += 1
            added.append({"cik": c, "name": r.Security, "sec_ticker": sym, "country": "US", "group": "sp500",
                          "sector": r["GICS Sector"], "yf_ticker": yf, "excluded": None, "predecessor_of": None})
            continue
        i = rows[0]
        if u.at[i, "group"] != "sp500" or is_left[i]:
            notes.append(f"{'back in' if is_left[i] else 'moved to'} the S&P 500: {sym} (CIK {c}, was {u.at[i, 'group']})")
            n += 1
            if is_left[i]:
                u.loc[(u.cik == c) | (u.predecessor_of == c), "excluded"] = None
            u.at[i, "group"] = "sp500"
            if isinstance(u.at[i, "excluded"], str):
                notes.append(f"note: {sym} (CIK {c}) stays excluded: {u.at[i, 'excluded']}")
            if not isinstance(u.at[i, "sector"], str):
                u.at[i, "sector"] = r["GICS Sector"]
        if u.at[i, "sec_ticker"] != sym:
            notes.append(f"ticker: CIK {c} {u.at[i, 'sec_ticker']} -> {sym}")
            n += 1
            u.loc[(u.cik == c) & main, ["sec_ticker", "yf_ticker"]] = [sym, yf]
            u.loc[u.predecessor_of == c, "yf_ticker"] = yf
        if isinstance(u.at[i, "sector"], str) and u.at[i, "sector"] != r["GICS Sector"]:
            notes.append(f"sector differs (not changed; for review): {sym} stored {u.at[i, 'sector']}, index {r['GICS Sector']}")

    for c in gone:
        sym = u.loc[(u.cik == c) & main, "sec_ticker"].iloc[0]
        u.loc[((u.cik == c) & main) | (u.predecessor_of == c), "excluded"] = left_mark
        notes.append(f"left: {sym} (CIK {c})")
        n += 1
    if added:
        u = pd.concat([u, pd.DataFrame(added)], ignore_index=True)
    if n > MAX_CHANGES and not accept_many:
        raise SyncRefused(f"{n} changes at once (a year brings about 20-25): check the page, then run with --accept-many")
    return u, notes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Align the S&P 500 rows of the SEC universe with the real index")
    ap.add_argument("--dry-run", action="store_true", help="show the changes, write nothing")
    ap.add_argument("--accept-many", action="store_true", help=f"allow more than {MAX_CHANGES} changes (after checking the page)")
    args = ap.parse_args(argv)
    logs.setup()
    try:
        t = json.loads(TICKERS.read_text(encoding="utf-8"))
        sec_ciks = {str(r[0]) for r in t["data"]}
        d = get_json(make_session(), API)
        if d is None or "parse" not in d:
            raise SyncRefused("Wikipedia did not return the page")
        table = read_table(d["parse"]["text"])
        u, notes = sync(pd.read_csv(UNIVERSE, dtype=str), members(table, sec_ciks), date.today(), args.accept_many)
    except SyncRefused as e:
        log.error("refused, nothing written: %s", e)
        return 1
    for line in notes:
        log.info("%s", line)
    log.info("%d companies in the index; %d notes", table.cik.nunique(), len(notes))
    if not args.dry_run:
        write_csv(table.drop(columns=["cik"]), TABLE, index=False)
        write_csv(u, UNIVERSE, index=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
