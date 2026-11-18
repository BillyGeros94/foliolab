"""Turn raw Yahoo prices into database-ready prices with a quality flag on every row (D21).

Per ticker (data/raw/prices/<ticker>.parquet -> data/processed/prices/<ticker>.parquet):
  - currency from Yahoo's quote currency; London pence (GBp/GBX) converted to pounds (/100),
    so every price is in a major currency unit (GBP, EUR, USD...);
  - quality_flag per row, '' when usable:
      pre_use_start   before 3 Jan 2000 or before regular trading starts
      glitch          far from the surrounding 11-day median, normal prices on both sides
      zero_volume_move  price moved on a day with no trading
      missing_data    part of a 10+ day frozen run with (almost) no volume
      market_closure  inside a known exchange closure (reference/market_closures.csv)
      currency_unknown  Yahoo's quote currency is not known yet (pence vs pounds undecidable)
Rows are never deleted; queries use quality_flag = ''.

Run from the repo root:  python -m pipeline.process_prices
"""

import logging
import sys

import pandas as pd

from pipeline import logs, paths
from pipeline.companies import ticker_from_stem
from pipeline.checks import (PRICE_HISTORY_START, STALE_DAYS, closure_mask, first_regular_trading,
                             spike_glitches, zero_volume_moves)
from pipeline.safe_write import write_csv, write_parquet
from pipeline.yahoo_files import read_yahoo

RAW = paths.RAW_PRICES
YAHOO = paths.YAHOO_INFO
OUT = paths.PRICES
PENCE = {"GBp", "GBX", "ZAc", "ILA"}       # minor units Yahoo uses for London, Johannesburg, Tel Aviv

log = logging.getLogger("process_prices")


def quote_currency(ticker: str) -> str | None:
    y = read_yahoo(YAHOO, ticker)
    if y is not None:
        return y["info"].get("currency")
    return None


def flag_rows(ticker: str, df: pd.DataFrame) -> pd.Series:
    flag = pd.Series("", index=df.index, dtype=object)
    start = max(PRICE_HISTORY_START, first_regular_trading(df))
    flag[df.index < start] = "pre_use_start"
    use = flag == ""
    d = df[use]
    if len(d):
        closed = closure_mask(ticker, d.index)
        g = spike_glitches(d["Close"])
        z = zero_volume_moves(d)
        same = (d["Close"].diff() == 0) & ~closed
        run_id = (~same).cumsum()
        missing = pd.Series(False, index=d.index)
        for rid, n in same.groupby(run_id).sum().items():
            if n >= STALE_DAYS:
                days = d.index[(run_id == rid) & same]
                if (d.loc[days, "Volume"] > 0).sum() <= 0.1 * len(days):
                    missing[days] = True
        for mask, name in [(closed, "market_closure"), (missing, "missing_data"), (z, "zero_volume_move"), (g, "glitch")]:
            idx = mask[mask].index
            flag[idx] = name
    return flag


def process(ticker: str, df: pd.DataFrame, currency: str | None) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    scale = 0.01 if currency in PENCE else 1.0
    for col, name in [("Open", "open"), ("High", "high"), ("Low", "low"), ("Close", "close"), ("Adj Close", "adj_close")]:
        out[name] = df[col] * scale if col in df else None
    out["volume"] = df.get("Volume")
    out["dividend"] = df.get("Dividends", 0) * scale
    out["split_ratio"] = df.get("Stock Splits", 0)
    out["currency"] = pd.Series({"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}.get(currency, currency) or "",
                                index=out.index, dtype="string")
    out["quality_flag"] = flag_rows(ticker, df)
    if not currency:                       # unknown quote currency: pence vs pounds cannot be decided, so no row is usable
        out["quality_flag"] = "currency_unknown"
    out.insert(0, "yf_ticker", ticker)
    return out.reset_index()


def main() -> int:
    logs.setup()
    OUT.mkdir(parents=True, exist_ok=True)
    stats = []
    for p in sorted(RAW.glob("*.parquet")):
        if p.stem.endswith("_shares"):
            continue
        ticker = ticker_from_stem(p.stem)
        cur = quote_currency(ticker)
        df = process(ticker, pd.read_parquet(p), cur)
        write_parquet(df, OUT / p.name, index=False)
        stats.append({"ticker": ticker, "currency": df.currency.iloc[0], "rows": len(df),
                      **df.quality_flag.replace("", "ok").value_counts().to_dict()})
    s = pd.DataFrame(stats).fillna(0)
    write_csv(s, paths.PRICE_FLAGS, index=False)
    log.info("done: %d tickers; rows by flag: %s", len(s), s.drop(columns=["ticker", "currency"]).sum().to_dict())
    return 0


if __name__ == "__main__":
    sys.exit(main())
