"""Step 2b of building the universe: Yahoo SEARCH for companies the screener missed.

The screener is incomplete (checked 2026-11-15: KBC.BR and AGS.BR, two large Belgian
companies, are absent). For every filing company still without a listing, search Yahoo by
its English name and keep equity results on our exchanges. The results are added to the
listings the matcher uses, so the same name rules decide.

Cached in data/reference/yahoo_search.csv: re-runs only search new companies.

Run from the repo root, after match_universe:  python -m pipeline.search_listings
then run match_universe again.
"""

import logging
import re
import sys
import time

import pandas as pd
import yfinance as yf

from pipeline import logs, paths
from pipeline.list_yahoo_equities import HOME_SUFFIX
from pipeline.match_universe import normalise

CANDIDATES = paths.UNIVERSE_CANDIDATES
GLEIF = paths.GLEIF_INFO
OUT = paths.YAHOO_SEARCH
PAUSE_SECONDS = 0.7
SUFFIX_TO_REGION = {v: k for k, v in HOME_SUFFIX.items()}

log = logging.getLogger("search_listings")


def latin_name(names: list[str]) -> str:
    """The first name written in Latin script (GLEIF often has an English or
    transliterated one for Greek filers)."""
    for n in names:
        if n and not re.search(r"[Ͱ-ϿЀ-ӿ]", n):
            return n
    return names[0] if names else ""


def region_of(symbol: str) -> str | None:
    m = re.search(r"(\.[A-Z]+)$", symbol or "")
    return SUFFIX_TO_REGION.get(m.group(1)) if m else None


def search(query: str) -> list[dict]:
    for wait in (5, 20, None):
        try:
            quotes = yf.Search(query, max_results=20, news_count=0).quotes
            return [{"symbol": q.get("symbol"), "name": q.get("longname") or q.get("shortname"),
                     "quote_type": q.get("quoteType"), "exchange": q.get("exchange")} for q in quotes]
        except Exception as e:
            if wait is None:
                log.warning("search failed for %r: %s", query, e)
                return []
            time.sleep(wait)


def main() -> int:
    logs.setup()
    cand = pd.read_csv(CANDIDATES)
    todo = cand[(cand.status == "no_listing") & cand.group.isin(["top", "smaller"])]
    names = pd.read_csv(GLEIF, dtype=str).groupby("lei").alt_name.apply(list).to_dict()
    done = pd.read_csv(OUT, dtype=str) if OUT.exists() else pd.DataFrame(columns=["lei"])
    todo = todo[~todo.lei.isin(done.lei)]
    log.info("%d companies to search", len(todo))

    rows = []
    for i, c in enumerate(todo.itertuples(), 1):
        query = latin_name([c.filing_name] + names.get(c.lei, []))
        hits = {}
        for q in dict.fromkeys([query, normalise(query)]):      # 'KBC Groep' misses KBC.BR; 'kbc' finds it
            for h in search(q):
                if h["quote_type"] == "EQUITY" and region_of(h["symbol"]):
                    hits[h["symbol"]] = h
            if any(region_of(s) == c.country.lower() for s in hits):
                break
        hits = list(hits.values())
        rows += [{"lei": c.lei, "query": query, **h, "region": region_of(h["symbol"])} for h in hits] \
            or [{"lei": c.lei, "query": query}]                 # remember "searched, nothing found"
        if i % 100 == 0:
            log.info("%d/%d searched", i, len(todo))
            pd.concat([done, pd.DataFrame(rows)]).to_csv(OUT, index=False)
        time.sleep(PAUSE_SECONDS)

    out = pd.concat([done, pd.DataFrame(rows)], ignore_index=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(OUT, index=False)
    log.info("done: %d companies searched, %d listings found", out.lei.nunique(), out.symbol.notna().sum())
    return 0


if __name__ == "__main__":
    sys.exit(main())
