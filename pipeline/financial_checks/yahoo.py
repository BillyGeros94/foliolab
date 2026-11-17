"""Checks against Yahoo: parent-only accounts and the yearly statement comparison (D19).

Part of the financials checks: pipeline/check_financials.py runs them in order."""

import pandas as pd

from pipeline.financial_checks.common import BALANCE_METRICS, YAHOO, YAHOO_LINES, issue
from pipeline.yahoo_files import read_yahoo


def _shown_filing(r) -> str:
    lat = getattr(r, "value_latest", None)
    use_latest = lat is not None and pd.notna(lat) and r.value == lat
    return str(getattr(r, "filing_id_latest" if use_latest else "filing_id", ""))


def check_wrong_accounts(w: pd.DataFrame, tickers: dict) -> list[dict]:
    """A year whose total assets are 5x or more away from Yahoo's (same currency) AND from the
    company's own previous year, in the same direction, is the wrong set of accounts: the parent company's own statements tagged instead of the group's (Prime Office
    2025: assets 910m and liabilities 8.6m, the group 4.4bn; Fast Ejendom 2025; KMC Properties 2024).
    Every figure shown from that report, of that year and of earlier years (its comparatives), is an
    error; build_db shows the original of an earlier year from its own report instead, and withholds
    the rest (D34)."""
    out = []
    ta = w[w.metric == "total_assets"]
    for cid, g in ta.groupby("company_id"):
        y = read_yahoo(YAHOO, str(tickers.get(cid)))
        if y is None:
            continue
        if g.unit.iloc[0] != y.get("info", {}).get("financialCurrency"):
            continue
        ya = {pd.Timestamp(d): v.get("Total Assets") for d, v in y.get("balance", {}).items() if v.get("Total Assets")}
        g = g.sort_values("fiscal_year_end")
        prev = g.value.shift(1)
        for r, before in zip(g.itertuples(), prev):
            yv = next((v for d, v in ya.items() if abs((d - pd.Timestamp(r.fiscal_year_end)).days) <= 7), None)
            if not yv or not r.value or 0.2 <= r.value / yv <= 5:
                continue
            # and a break with the company's own previous year in the same direction: Yahoo alone is
            # not proof (EchoStar 2022: Yahoo shows the merged DISH history; Coinbase 2023: Yahoo
            # leaves out customers' crypto, which the filing carries)
            if before is None or pd.isna(before) or not before:
                continue
            down, own = r.value / yv < 1, r.value / before
            if not ((down and own < 0.25) or (not down and own > 4)):
                continue
            fid = _shown_filing(r)
            for x in w[w.company_id == cid].itertuples():       # its comparatives of earlier years too
                if _shown_filing(x) == fid:
                    out.append(issue("wrong_accounts", "error", cid, x.fiscal_year_end, x.metric,
                                     f"report {fid}: total assets {r.value:,.0f} vs Yahoo {yv:,.0f} (parent-only or wrong statements)"))
    return out


def compare_yahoo(w: pd.DataFrame, tickers: dict) -> pd.DataFrame:
    rows = []
    for cid, g in w.groupby("company_id"):
        y = read_yahoo(YAHOO, str(tickers.get(cid)))
        if y is None:
            continue
        ycur = y["info"].get("financialCurrency")
        for r in g[g.metric.isin(YAHOO_LINES)].itertuples():
            stmt = y.get("balance" if r.metric in BALANCE_METRICS else "income", {})
            for d, lines in stmt.items():
                if abs((pd.Timestamp(d) - pd.Timestamp(r.fiscal_year_end)).days) > 7:
                    continue
                yv = next((lines[n] for n in YAHOO_LINES[r.metric] if n in lines), None)
                ours = r.value                    # the figure the database shows (D23)
                if yv and r.unit == ycur:
                    rows.append({"company_id": cid, "fiscal_year_end": r.fiscal_year_end, "metric": r.metric, "ours": ours,
                                 "yahoo": yv, "unit": r.unit, "diff": ours / yv - 1})
    return pd.DataFrame(rows)
