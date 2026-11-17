"""Yahoo data used to cross-check the filings (D19): statements, shares and splits.

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import pandas as pd

from pipeline import paths
from pipeline.build_db import YAHOO
from pipeline.hints import DateLike
from pipeline.yahoo_files import read_yahoo


SHARES_DIR = paths.RAW_PRICES


def yahoo_shares(ticker: str | None) -> pd.Series:
    """Yahoo's share count history (date -> shares), NOT adjusted for later splits: DIA shows 58bn
    shares before its 2024 consolidation and 57.6m after. Empty when there is none (2015+ only)."""
    from pipeline.companies import file_stem
    p = SHARES_DIR / f"{file_stem(str(ticker))}_shares.parquet"
    if not ticker or not p.exists():
        return pd.Series(dtype=float)
    s = pd.read_parquet(p).reset_index()
    s = s[s.shares > 0]
    return pd.Series(s.shares.to_numpy(dtype=float), index=pd.to_datetime(s.date).dt.tz_localize(None))


def yahoo_splits(ticker: str | None) -> pd.Series:
    """Splits and consolidations from the price history (date -> ratio; 20 = 1:20 split, 0.05 = 20:1
    consolidation). Empty when there is no price file."""
    from pipeline.companies import file_stem
    p = SHARES_DIR / f"{file_stem(str(ticker))}.parquet"
    if not ticker or not p.exists():
        return pd.Series(dtype=float)
    d = pd.read_parquet(p, columns=["Stock Splits"])
    s = d["Stock Splits"].fillna(0)
    s = s[s != 0]
    s = pd.Series(s.to_numpy(dtype=float), index=pd.to_datetime(s.index).tz_localize(None) if getattr(s.index, "tz", None) else pd.to_datetime(s.index))
    extra = _MISSING_SPLITS[_MISSING_SPLITS.yf_ticker == str(ticker)]
    if len(extra):
        s = pd.concat([s, pd.Series(extra.ratio.astype(float).to_numpy(), index=pd.to_datetime(extra.date))]).sort_index()
    return s


# splits Yahoo's price history does not record, each confirmed by the price jump and the company's
# own restated per-share figures (Wallbox 1-for-20 on 2025-07-03)
MISSING_SPLITS = paths.MISSING_SPLITS
_MISSING_SPLITS = pd.read_csv(MISSING_SPLITS, dtype=str) if MISSING_SPLITS.exists() else pd.DataFrame(columns=["yf_ticker", "date", "ratio"])


def split_factors(splits: pd.Series, end: DateLike) -> list[float]:
    """The share-count multipliers a later report can have applied to a year's EPS: 1, then the
    cumulative ratio of each split from that fiscal year on (ALK-Abelló FY2021 EPS restated for
    its 1:20 split of March 2022)."""
    out, k = [1.0], 1.0
    if splits is None or splits.empty:
        return out
    for d, r in splits[splits.index > pd.Timestamp(end) - pd.Timedelta(days=365)].sort_index().items():
        k *= r
        out.append(k)
    return out


def shares_in_year(shares: pd.Series, end: DateLike) -> float | None:
    """Median share count over the fiscal year ending `end` (a proxy for the weighted average)."""
    if shares is None or shares.empty:
        return None
    t = pd.Timestamp(end)
    y = shares[(shares.index > t - pd.Timedelta(days=365)) & (shares.index <= t + pd.Timedelta(days=15))]
    return float(y.median()) if len(y) else None


def yahoo_revenue(ticker: str) -> dict:
    y = read_yahoo(YAHOO, str(ticker))
    if y is None:
        return {}
    return {d: v["Total Revenue"] for d, v in y.get("income", {}).items() if v.get("Total Revenue")}


def yahoo_total_assets(ticker: str) -> dict:
    y = read_yahoo(YAHOO, str(ticker))
    if y is None:
        return {}
    return {d: v["Total Assets"] for d, v in y.get("balance", {}).items() if "Total Assets" in v}


def yahoo_eps(ticker: str) -> dict:
    """Yahoo's EPS (with its currency) and basic average share count per year: the reference for
    correct_eps_vs_yahoo."""
    y = read_yahoo(YAHOO, str(ticker))
    if y is None:
        return {}
    cur = y.get("info", {}).get("financialCurrency")
    keep = ("Basic EPS", "Diluted EPS", "Basic Average Shares")
    out = {}
    for d, v in y.get("income", {}).items():
        x = {k: v[k] for k in keep if v.get(k)}
        ni, e, sh = v.get("Net Income Common Stockholders"), x.get("Basic EPS"), x.get("Basic Average Shares")
        if sh and not (ni and e and abs(abs(ni / e) / sh - 1) <= 0.25):
            x.pop("Basic Average Shares")   # Yahoo's own figures disagree (share counts in thousands: Law Debenture)
        if x:
            out[d] = {**x, "currency": cur}
    return out
