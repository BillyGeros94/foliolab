"""Yahoo company data for every ticker in the universe: profile (names, currencies,
fiscal year end, market cap, shares) and ~4 years of annual income statement and balance
sheet. Used ONLY to cross-check the filings (D19), never as a source of financials.

Writes data/raw/yahoo/<ticker>.json (one file per ticker; re-runs skip existing files).

Update (--changed, D55): fetched again only for companies whose inputs changed since the last
build (new reports, new companies), after the reports are downloaded. Refreshing every company
would change every fingerprint (a full rebuild) with no new report behind it. A file is replaced
only by a complete answer: an empty one from Yahoo keeps the file as it was.

Run from the repo root:  python -m pipeline.fetch_yahoo_info [--tickers-from data/reference/universe.csv | --changed]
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
from pipeline.http import SourceDown, Streak
from pipeline.safe_write import write_text
from pipeline.yahoo_files import yahoo_file

OUT_DIR = paths.YAHOO_INFO
INFO_KEYS = ["longName", "shortName", "currency", "financialCurrency", "exchange", "quoteType", "marketCap",
             "sharesOutstanding", "impliedSharesOutstanding", "lastFiscalYearEnd", "sector", "industry", "country",
             "isin", "firstTradeDateMilliseconds"]
PAUSE_SECONDS = 0.6
DOWN_AFTER = 10               # tickers failing in a row before Yahoo counts as down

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


def changed_tickers() -> list[str]:
    """D55: the tickers of companies whose inputs changed since the last build, or that are new."""
    from pipeline import build_cache
    from pipeline.build_db import companies_frames
    if not build_cache.STORE.exists() or not paths.FINANCIALS.exists():
        return []
    companies, ids = companies_frames()
    changed, _ = build_cache.changed_inputs(companies, ids, pd.read_parquet(paths.FINANCIALS))
    return companies[companies.company_id.isin(changed)].yf_ticker.dropna().drop_duplicates().tolist()


def complete(data: dict, old: dict | None) -> bool:
    """A refreshed file must not lose what the old one had: Yahoo sometimes answers with nothing."""
    if old is None:
        return True
    statements = all(data.get(k) or not old.get(k) for k in ("income", "balance"))
    profile = any(data.get("info", {}).values()) or not any(old.get("info", {}).values())
    return bool(statements and profile)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--tickers-from", default=paths.UNIVERSE.as_posix())
    p.add_argument("--changed", action="store_true", help="update (D55): fetch again for companies whose inputs changed")
    args = p.parse_args(argv)
    logs.setup()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if args.changed:
        tickers = changed_tickers()
        todo = tickers
    else:
        tickers = pd.read_csv(args.tickers_from).yf_ticker.dropna().drop_duplicates().tolist()
        todo = [t for t in tickers if not yahoo_file(OUT_DIR, t).exists()]
    log.info("%d tickers, %d to fetch", len(tickers), len(todo))
    kept = []
    failed = []
    streak = Streak(DOWN_AFTER, "Yahoo company data")
    try:
        _fetch_all(todo, kept, failed, streak)
    except SourceDown as e:
        log.error("stopped: %s", e)
        return 1
    log.info("done: %d fetched, %d failed %s, %d kept as stored %s", len(todo) - len(failed) - len(kept), len(failed),
             failed[:20], len(kept), kept[:20])
    return 0


def _fetch_all(todo: list[str], kept: list, failed: list, streak: Streak) -> None:
    for i, t in enumerate(todo, 1):
        for wait in (5, 20, 60, None):
            try:
                data = fetch_one(t)
                path = yahoo_file(OUT_DIR, t)
                old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
                if complete(data, old):
                    write_text(path, json.dumps(data), encoding="utf-8")
                else:
                    kept.append(t)
                    log.warning("%s: Yahoo answered with less than the stored file; kept the stored file", t)
                streak.ok()
                break
            except Exception as e:
                if wait is None:
                    log.warning("%s failed: %s", t, e)
                    failed.append(t)
                    streak.failed(e)
                else:
                    time.sleep(wait)
        if i % 100 == 0:
            log.info("%d/%d", i, len(todo))
        time.sleep(PAUSE_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
