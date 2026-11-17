"""Download daily prices and share counts from Yahoo Finance (yfinance).

For every company in reference/companies.csv:
  data/raw/prices/<ticker>.parquet   daily open/high/low/close/adj close/volume, full history
  data/raw/prices/<ticker>_shares.parquet   shares outstanding over time (when Yahoo has it)
On re-runs only the gap since the last stored date is fetched (with a few days of overlap,
because Yahoo sometimes revises the latest rows).

Prices are stored exactly as Yahoo gives them, including London prices in pence (GBp);
conversion happens later in the database build.

Run from the repo root:  python -m pipeline.fetch_prices [--only AAPL,TSCO]
"""

import argparse
import logging
import sys
import time
from datetime import timedelta

import pandas as pd
import yfinance as yf

from pipeline import logs, paths
from pipeline.companies import file_stem, load_companies
from pipeline.hints import DateLike, Sleep

RAW_DIR = paths.RAW_PRICES
OVERLAP_DAYS = 5
PAUSE_SECONDS = 1.0
RETRY_WAITS = (5, 20, 60)

log = logging.getLogger("fetch_prices")


def merge_new(old: pd.DataFrame | None, new: pd.DataFrame) -> pd.DataFrame:
    """Combine stored and freshly fetched rows; fresh rows win on the same date."""
    if old is None or old.empty:
        return new.sort_index()
    combined = pd.concat([old[~old.index.isin(new.index)], new])
    return combined.sort_index()


def fetch_history(ticker: str, start: DateLike | None = None, sleep: Sleep = time.sleep) -> pd.DataFrame:
    for wait in (*RETRY_WAITS, None):
        try:
            kwargs = {"start": start} if start is not None else {"period": "max"}
            df = yf.Ticker(ticker).history(interval="1d", auto_adjust=False, actions=True, **kwargs)
            if df.empty:
                raise ValueError("empty response")
            df.index = df.index.tz_localize(None).normalize()   # dates, not exchange-local timestamps
            df.index.name = "date"
            return df
        except Exception as e:                                  # yfinance raises many kinds
            if wait is None:
                raise
            log.warning("%s: %s, retrying in %ss", ticker, e, wait)
            sleep(wait)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", help="comma-separated company_ids")
    p.add_argument("--tickers-from", help="CSV with a yf_ticker column (e.g. data/reference/universe.csv)")
    p.add_argument("--skip-existing", action="store_true", help="skip tickers that already have a price file")
    args = p.parse_args(argv)
    logs.setup()
    RAW_DIR.mkdir(parents=True, exist_ok=True)

    if args.tickers_from:
        companies = pd.read_csv(args.tickers_from, dtype=str)[["yf_ticker"]].dropna().drop_duplicates()
    else:
        companies = load_companies()
        if args.only:
            companies = companies[companies.company_id.isin(args.only.split(","))]
    if args.skip_existing:
        companies = companies[[not (RAW_DIR / f"{file_stem(t)}.parquet").exists() for t in companies.yf_ticker]]

    failed = []
    for c in companies.itertuples():
        path = RAW_DIR / f"{file_stem(c.yf_ticker)}.parquet"
        old = pd.read_parquet(path) if path.exists() else None
        start = (old.index.max() - timedelta(days=OVERLAP_DAYS)).date() if old is not None and len(old) else None
        try:
            new = fetch_history(c.yf_ticker, start)
        except Exception as e:
            log.error("%-10s failed: %s", c.yf_ticker, e)
            failed.append(c.yf_ticker)
            continue
        try:
            merged = merge_new(old, new)
            merged.to_parquet(path)
        except Exception as e:
            log.error("%-10s could not be saved: %s", c.yf_ticker, e)
            failed.append(c.yf_ticker)
            continue
        log.info("%-10s %s -> %s  (%d rows, %d new)", c.yf_ticker, merged.index.min().date(),
                 merged.index.max().date(), len(merged), len(merged) - (0 if old is None else len(old)))

        try:
            shares = yf.Ticker(c.yf_ticker).get_shares_full(start="2000-01-01")
            if shares is not None and len(shares):
                s = shares.rename("shares").to_frame()
                s.index = s.index.tz_localize(None)
                s.index.name = "date"
                s = s[~s.index.duplicated(keep="last")]
                s.to_parquet(RAW_DIR / f"{file_stem(c.yf_ticker)}_shares.parquet")
        except Exception as e:
            log.warning("%-10s no share counts: %s", c.yf_ticker, e)
        time.sleep(PAUSE_SECONDS)

    log.info("done: %d tickers, %d failed %s", len(companies), len(failed), failed or "")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
