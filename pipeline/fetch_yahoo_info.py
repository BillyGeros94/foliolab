"""Yahoo company data for every ticker in the universe: profile (names, currencies,
fiscal year end, market cap, shares) and ~4 years of annual income statement and balance
sheet. Used ONLY to cross-check the filings (D19), never as a source of financials.

Writes data/raw/yahoo/<ticker>.json (one file per ticker; re-runs skip existing files).

Run from the repo root:  python -m pipeline.fetch_yahoo_info [--tickers-from data/reference/universe.csv]
"""

import argparse
import json
import logging
import math
import sys
import time

import pandas as pd
import yfinance as yf

from pipeline import logs, paths
from pipeline.yahoo_files import yahoo_file

OUT_DIR = paths.YAHOO_INFO
INFO_KEYS = ["longName", "shortName", "currency", "financialCurrency", "exchange", "quoteType", "marketCap",
             "sharesOutstanding", "impliedSharesOutstanding", "lastFiscalYearEnd", "sector", "industry", "country",
             "isin", "firstTradeDateMilliseconds"]
PAUSE_SECONDS = 0.6

log = logging.getLogger("fetch_yahoo_info")


def statement(df: pd.DataFrame) -> dict:
    """{date: {line: value}} without NaN (JSON-safe)."""
    if df is None or df.empty:
        return {}
    out = {}
    for col in df.columns:
        vals = {str(k): float(v) for k, v in df[col].items() if v is not None and not (isinstance(v, float) and math.isnan(v))}
        out[str(pd.Timestamp(col).date())] = vals
    return out


def fetch_one(ticker: str) -> dict:
    t = yf.Ticker(ticker)
    info = t.info or {}
    return {"ticker": ticker, "info": {k: info.get(k) for k in INFO_KEYS},
            "income": statement(t.income_stmt), "balance": statement(t.balance_sheet)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--tickers-from", default=paths.UNIVERSE.as_posix())
    args = p.parse_args(argv)
    logs.setup()
    tickers = pd.read_csv(args.tickers_from).yf_ticker.dropna().drop_duplicates().tolist()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    todo = [t for t in tickers if not yahoo_file(OUT_DIR, t).exists()]
    log.info("%d tickers, %d to fetch", len(tickers), len(todo))
    failed = []
    for i, t in enumerate(todo, 1):
        for wait in (5, 20, 60, None):
            try:
                data = fetch_one(t)
                yahoo_file(OUT_DIR, t).write_text(json.dumps(data), encoding="utf-8")
                break
            except Exception as e:
                if wait is None:
                    log.warning("%s failed: %s", t, e)
                    failed.append(t)
                else:
                    time.sleep(wait)
        if i % 100 == 0:
            log.info("%d/%d", i, len(todo))
        time.sleep(PAUSE_SECONDS)
    log.info("done: %d fetched, %d failed %s", len(todo) - len(failed), len(failed), failed[:20])
    return 0


if __name__ == "__main__":
    sys.exit(main())
