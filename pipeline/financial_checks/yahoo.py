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


def check_currency_vs_yahoo(w: pd.DataFrame, tickers: dict) -> list[dict]:
    """Our currency (of total assets) against Yahoo's financial currency, for the years Yahoo's
    balance sheets cover. compare_yahoo skips a figure in another currency, so a mislabelled unit
    would switch off the one outside check (found 2026-11-17: Wise plc total assets tagged GIP,
    Josef Manner tagged FJD). When the numbers equal Yahoo's anyway, the unit is mislabelled."""
    from pipeline.financial_checks.statements import currency_history, currency_note
    out = []
    hist = currency_history(w)
    ta = w[w.metric == "total_assets"]
    for cid, g in ta.groupby("company_id"):
        y = read_yahoo(YAHOO, str(tickers.get(cid)))
        ycur = (y or {}).get("info", {}).get("financialCurrency")
        if not ycur:
            continue
        ya = {pd.Timestamp(d): v.get("Total Assets") for d, v in y.get("balance", {}).items() if v.get("Total Assets")}
        for r in g.itertuples():
            ours = str(r.unit).split("/")[0]
            if ours == ycur:
                continue
            yv = next((v for d, v in ya.items() if abs((d - pd.Timestamp(r.fiscal_year_end)).days) <= 7), None)
            if yv is None:
                continue
            same = bool(r.value) and abs(r.value / yv - 1) <= 0.02
            out.append(issue("currency_vs_yahoo", "warning", cid, r.fiscal_year_end, "total_assets",
                             f"reported in {ours}; Yahoo's statements are in {ycur}"
                             + (": the figures are the same, so one label is wrong" if same else "")
                             + currency_note(hist.get(cid, []), ours, ycur)))
    return out


def check_scale_vs_other_currency(w: pd.DataFrame, tickers: dict) -> list[dict]:
    """A scale the build took from Yahoo while Yahoo's statements are in another currency (D103: Pexip's kroner reports
    were divided by 10 against Yahoo's US dollars, about 10 kroner each: every amount of five years a tenth of the
    report's). The rule lives in a build file; this check catches its next such slip. A figure a reviewed value fix
    has settled is left out. A warning, never explained by a rule."""
    out = []
    note = w.correction.fillna("")
    x = w[note.str.contains(r"(?:scale|div100|div1000|x0\.|x10)", regex=True) & note.str.contains("Yahoo")
          & ~note.str.contains("value_fix")]
    for cid, g in x.groupby("company_id"):
        y = read_yahoo(YAHOO, str(tickers.get(cid)))
        ycur = (y or {}).get("info", {}).get("financialCurrency")
        if not ycur:
            continue
        for r in g.itertuples():
            ours = str(r.unit).split("/")[0]
            if ours and ours != ycur:
                out.append(issue("scale_vs_other_currency", "warning", cid, r.fiscal_year_end, r.metric,
                                 f"its scale was set against Yahoo ({r.correction}), but Yahoo's statements are in {ycur} "
                                 f"and this figure in {ours}: a currency gap can pass for a power of ten"))
    return out


PB_RANGE = (0.02, 200)       # market value / book equity: a real company sits far inside this (median 1.75)


def check_market_value(w: pd.DataFrame, tickers: dict, rates: dict | None = None) -> list[dict]:
    """The stock market as an outside reference for every listed company (2026-11-17): a report that
    is consistent with itself (all figures x1000, or under the wrong currency) passes every internal
    check, and Yahoo's statements cover only recent years of some companies. Market value (Yahoo's
    market cap) against the newest year's book equity, both in EUR at the latest ECB rates: outside
    0.02-200x is a warning to review (found: Immo Moury's report in thousands tagged as units, Reitir's
    ISK figures tagged EUR). Real cases exist (equity cut by buybacks or a special dividend; a share
    price that collapsed): those get a review with evidence."""
    if rates is None:
        from pipeline.match_universe import eur_rates
        rates = eur_rates()
    out = []
    x = w[w.metric == "total_equity"].assign(e=lambda d: d.fiscal_year_end.astype(str).str[:10])
    last = w.assign(e=w.fiscal_year_end.astype(str).str[:10]).groupby("company_id").e.max()
    x = x[x.e == x.company_id.map(last)].drop_duplicates("company_id")
    for r in x.itertuples():
        if not r.value or r.value <= 0:
            continue
        y = read_yahoo(YAHOO, str(tickers.get(r.company_id)))
        info = (y or {}).get("info", {})
        mc, mcur = info.get("marketCap"), info.get("currency")
        fcur = str(r.unit).split("/")[0]
        if not mc or mcur not in rates or fcur not in rates:
            continue                                   # no market value, or a currency the ECB does not publish
        pb = (mc / rates[mcur]) / (r.value / rates[fcur])
        if not PB_RANGE[0] <= pb <= PB_RANGE[1]:
            out.append(issue("market_value", "warning", r.company_id, r.fiscal_year_end, "total_equity",
                             f"market value {mc / rates[mcur]:,.0f} EUR is {pb:.3g}x the book equity "
                             f"{r.value / rates[fcur]:,.0f} EUR ({r.value:,.0f} {fcur}, newest year)"))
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
                ours = r.value                    # the figure the database shows (D23)
                # Yahoo's lines for a metric are alternatives (net income: to common stockholders, or the parent's
                # total): agreeing with either is agreement. Brazilian banks with two share classes: Yahoo's
                # "common stockholders" line is the ordinary class alone, about half (Bradesco 2022: 10.1bn of
                # the parent's 21.2bn, which is our figure and Yahoo's "Net Income")
                cands = [lines[n] for n in YAHOO_LINES[r.metric] if lines.get(n)]
                yv = min(cands, key=lambda v: abs(ours / v - 1)) if cands and ours else (cands[0] if cands else None)
                if yv and r.unit == ycur:
                    rows.append({"company_id": cid, "fiscal_year_end": r.fiscal_year_end, "metric": r.metric, "ours": ours,
                                 "yahoo": yv, "unit": r.unit, "diff": ours / yv - 1})
    return pd.DataFrame(rows)
