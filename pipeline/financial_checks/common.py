"""Shared by the financials checks: the finding row and the Yahoo reader.

Part of the financials checks: pipeline/check_financials.py runs them in order."""

import logging

import pandas as pd

from pipeline import paths
from pipeline.hints import DateLike
from pipeline.yahoo_files import read_yahoo


YAHOO = paths.YAHOO_INFO
YAHOO_LINES = {"revenue": ["Total Revenue", "Operating Revenue"],
               "net_income": ["Net Income Common Stockholders", "Net Income"],
               "equity_parent": ["Stockholders Equity", "Common Stock Equity"],
               "total_equity": ["Total Equity Gross Minority Interest"],
               "cash": ["Cash And Cash Equivalents"],
               "total_liabilities": ["Total Liabilities Net Minority Interest"]}
BALANCE_METRICS = {"equity_parent", "total_equity", "cash", "total_liabilities"}

log = logging.getLogger("check_financials")


def issue(check: str, severity: str, company: str, year: DateLike, metric: str, detail: str) -> dict:
    return {"check": check, "severity": severity, "company_id": company, "fiscal_year_end": year, "metric": metric, "detail": detail}


def yahoo_line(tickers: dict | None, cid: str, end: DateLike, line: str, cache: dict) -> float | None:
    """Yahoo's figure of one income-statement line for a company-year (7 days), or None."""
    if cid not in cache:
        y = read_yahoo(YAHOO, str((tickers or {}).get(cid)))
        cache[cid] = y.get("income", {}) if y is not None else {}
    return next((v.get(line) for x, v in cache[cid].items() if abs((pd.Timestamp(x) - pd.Timestamp(end)).days) <= 7 and v.get(line)), None)
