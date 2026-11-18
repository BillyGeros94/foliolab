"""Step 2 of building the universe: every listed share on each country's home exchange,
with Yahoo's market cap, from the Yahoo stock screener.

Only the home exchange is kept (e.g. '.L' for the UK), which drops duplicate lines on
secondary venues ('.XC', '.IL'). Foreign companies listed locally (Apple in Warsaw) are
removed later, when listings are matched to filings.

Run from the repo root:  python -m pipeline.list_yahoo_equities
Writes data/reference/yahoo_equities.csv
"""

import logging
import sys
import time

import pandas as pd
import yfinance as yf
from yfinance import EquityQuery as Q

from pipeline import logs, paths
from pipeline.safe_write import write_csv

HOME_SUFFIX = {"gb": ".L", "fr": ".PA", "it": ".MI", "es": ".MC", "nl": ".AS", "be": ".BR", "se": ".ST",
               "fi": ".HE", "dk": ".CO", "no": ".OL", "gr": ".AT", "pl": ".WA", "pt": ".LS", "at": ".VI",
               "cz": ".PR", "hu": ".BD", "ro": ".RO", "is": ".IC", "ee": ".TL", "lv": ".RG", "lt": ".VS",
               "de": ".DE", "ch": ".SW", "ie": ".IR"}
OUT = paths.YAHOO_EQUITIES
PAGE = 250

log = logging.getLogger("list_yahoo_equities")


def fetch_region(region: str) -> list[dict]:
    q = Q("and", [Q("eq", ["region", region]), Q("gt", ["intradaymarketcap", 0])])
    rows, offset = [], 0
    while True:
        r = yf.screen(q, offset=offset, size=PAGE, sortField="intradaymarketcap", sortAsc=False)
        quotes = r.get("quotes", [])
        rows += [{"region": region, "symbol": x.get("symbol"), "name": x.get("longName") or x.get("shortName"),
                  "market_cap": x.get("marketCap"), "currency": x.get("currency"),
                  "financial_currency": x.get("financialCurrency"), "exchange": x.get("exchange"),
                  "quote_type": x.get("quoteType"),
                  "avg_volume": x.get("averageDailyVolume3Month")} for x in quotes]
        offset += PAGE
        if not quotes or offset >= r.get("total", 0):
            return rows
        time.sleep(1)


def main() -> int:
    logs.setup()
    frames = []
    for region, suffix in HOME_SUFFIX.items():
        df = pd.DataFrame(fetch_region(region))
        home = df[df.symbol.str.endswith(suffix) & (df.quote_type == "EQUITY")] if len(df) else df
        if suffix == ".L":      # London's order-book lines for foreign shares are coded 0XXX (0R24.L)
            home = home[~home.symbol.str.match(r"^0[A-Z0-9]{3}\.L$")]
        log.info("%s: %d listed, %d on the home exchange", region, len(df), len(home))
        frames.append(home)
    out = pd.concat(frames).drop_duplicates("symbol")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    write_csv(out, OUT, index=False)
    log.info("done: %d listings -> %s", len(out), OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
