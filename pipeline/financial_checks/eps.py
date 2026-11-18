"""Checks of earnings per share: scale, diluted vs basic, implied share counts (D33, D36, D48).

Part of the financials checks: pipeline/check_financials.py runs them in order."""

import pandas as pd

from pipeline.financial_checks.common import YAHOO, issue, yahoo_line
from pipeline.yahoo_files import read_yahoo


def check_eps_scale(w: pd.DataFrame, tickers: dict | None = None) -> list[dict]:
    out, cache = [], {}
    p = w.pivot_table(index=["company_id", "fiscal_year_end"], columns="metric", values="value", aggfunc="first")
    if not {"eps_basic", "shares_weighted_basic", "net_income"} <= set(p.columns):
        return out
    p = p.dropna(subset=["eps_basic", "shares_weighted_basic", "net_income"])
    p = p[p.net_income.abs() > 0]
    ratio = p.eps_basic * p.shares_weighted_basic / p.net_income
    # EPS is printed rounded (to the cent): half a cent per share is within the fit (D41)
    rounding = (p.eps_basic * p.shares_weighted_basic - p.net_income).abs() <= 0.005 * p.shares_weighted_basic.abs()
    first = first_report_fits(w)
    for (cid, end), r in ratio[((ratio - 1).abs() > 0.05) & ~rounding].items():
        sev = "error" if (r > 50 or 0 < r < 0.02) else "warning"     # x1000 scale errors; negative or small gaps: preferred dividends etc.
        ye = yahoo_line(tickers, cid, end, "Basic EPS", cache) if tickers else None
        same = bool(ye) and abs(p.eps_basic[(cid, end)] / ye - 1) <= 0.02
        out.append(issue("eps_scale", sev, cid, end, "eps_basic", f"EPS x shares / net income = {r:.3f}"
                         + (" (Yahoo shows the same EPS)" if same else "")
                         + (" (opposite signs: a sign slip, never explained by a rule)" if r < 0 else "")
                         + (f" ({FIRST_FITS})" if first.get((cid, end), False) else "")))
    return out


FIRST_FITS = "the first report fits: a later report's figure breaks it"
RESTATED_LIMIT = 0.20     # restatements up to 20% with EPS as first reported are common (discontinued operations)


def first_report_fits(w: pd.DataFrame) -> dict:
    """(company_id, fiscal_year_end) -> True when EPS x shares = net income holds on the figures as
    first reported but a later report changed one of them by more than 20% (stress test 2026-11-17: a
    10-K/A with net income 1.25x and the same EPS was explained away as the company's own EPS basis).
    Such a warning is never explained by the EPS-basis rules: the later report needs a look. Smaller
    restatements with EPS as first reported are common (9 in the data, 5-17%: discontinued operations)."""
    if "value_reported" not in w.columns:
        return {}
    need = ["eps_basic", "shares_weighted_basic", "net_income"]
    v = w.pivot_table(index=["company_id", "fiscal_year_end"], columns="metric", values="value", aggfunc="first")
    f = w.pivot_table(index=["company_id", "fiscal_year_end"], columns="metric", values="value_reported", aggfunc="first")
    if not set(need) <= set(v.columns) or not set(need) <= set(f.columns):
        return {}
    f = f[need].dropna()
    f = f[f.net_income != 0]
    fits = ((f.eps_basic * f.shares_weighted_basic / f.net_income - 1).abs() <= 0.05) | \
        ((f.eps_basic * f.shares_weighted_basic - f.net_income).abs() <= 0.005 * f.shares_weighted_basic.abs())
    v = v.reindex(f.index)[need]
    moved = ((v - f).abs() > RESTATED_LIMIT * f.abs()).any(axis=1)
    return (fits & moved).to_dict()


def check_eps_diluted(w: pd.DataFrame, tickers: dict | None = None) -> list[dict]:
    """Diluted EPS against basic EPS of the same year (D48). Basic over slightly more shares puts
    it at 0.4-1.05x of basic. An error: zero, the opposite sign, or 10x or more away (a slip the
    build could not undo). A warning: outside 0.4-1.05x otherwise (US two-class shares; a loss made
    larger by removing warrant gains from diluted earnings), noting when Yahoo shows the same figure."""
    out = []
    p = w.pivot_table(index=["company_id", "fiscal_year_end"], columns="metric", values="value", aggfunc="first")
    if not {"eps_basic", "eps_diluted"} <= set(p.columns):
        return out
    p = p.dropna(subset=["eps_basic", "eps_diluted"])
    p = p[p.eps_basic != 0]
    yahoo = {}
    for (cid, end), r in p.iterrows():
        b, d = r.eps_basic, r.eps_diluted
        k = d / b
        if 0.4 <= k <= 1.05 or abs(d - b) <= 0.01:      # one cent: rounding
            continue
        if cid not in yahoo:
            y = read_yahoo(YAHOO, str((tickers or {}).get(cid)))
            yahoo[cid] = {pd.Timestamp(x): v.get("Diluted EPS") for x, v in y.get("income", {}).items()} \
                if y is not None else {}
        yd = next((v for x, v in yahoo[cid].items() if abs((x - pd.Timestamp(end)).days) <= 7 and v), None)
        same = yd is not None and abs(d / yd - 1) <= 0.02
        # the opposite sign is real when removing a warrant gain turns a profit into a diluted loss
        # (Vertical Aerospace 2025: basic 2.63, diluted -0.57); the build keeps it only when Yahoo agrees (D48)
        if d == 0 or (k < 0 and not same) or abs(k) >= 10 or abs(k) <= 0.1:
            out.append(issue("eps_diluted", "error", cid, end, "eps_diluted", f"diluted {d:g} vs basic {b:g}"))
            continue
        out.append(issue("eps_diluted", "warning", cid, end, "eps_diluted",
                         f"diluted {d:g} vs basic {b:g}" + (" (Yahoo shows the same diluted EPS)" if same else "")))
    return out


def consensus_shares(values: list[float], band: float = 1.5) -> float | None:
    """Median of the largest group of share counts within `band`x of one another; None unless
    at least two years agree (with two years that disagree, neither can be trusted)."""
    best = []
    for v in values:
        group = [x for x in values if v / band <= x <= v * band]
        if len(group) > len(best):
            best = group
    return float(pd.Series(best).median()) if len(best) >= 2 else None


def check_eps_implied(w: pd.DataFrame, tickers: dict) -> list[dict]:
    """EPS of a year WITHOUT a share count (check_eps_scale cannot test it). Net income / EPS is
    the share count the filing implies. An error when it is 20x or more away from the shares the
    company had that year (Yahoo's unadjusted history, 2015+: a split moves it too, so Tesla before
    2020 and DIA before 2024 are not errors); without that, from its nearest years that agree with
    each other (consensus_shares: one wrong year must not make its correct neighbours look wrong,
    as Aegon 2022 did to 2021 and 2023). A warning when only Yahoo's
    EPS of the year (same currency) is 20x away: Yahoo adjusts past EPS for later reverse splits
    and sometimes holds share counts in thousands, so Yahoo alone does not prove an error (D33)."""
    out = []
    p = w.pivot_table(index=["company_id", "fiscal_year_end"], columns="metric", values="value", aggfunc="first")
    if not {"eps_basic", "net_income"} <= set(p.columns):
        return out
    if "shares_weighted_basic" not in p:
        p["shares_weighted_basic"] = float("nan")
    unit = w[w.metric == "eps_basic"].drop_duplicates(["company_id", "fiscal_year_end"]).set_index(["company_id", "fiscal_year_end"]).unit
    p = p[p.eps_basic.notna() & p.net_income.notna() & (p.eps_basic != 0) & (p.net_income != 0)]
    p = p.assign(implied=(p.net_income / p.eps_basic).abs())
    from pipeline.build_financials import load_printed_eps, shares_in_year, split_factors, yahoo_shares, yahoo_splits
    printed = load_printed_eps()
    eps_rows = w[w.metric == "eps_basic"].drop_duplicates(["company_id", "fiscal_year_end"]).set_index(["company_id", "fiscal_year_end"])
    for cid, g in p.groupby(level=0):
        shares = yahoo_shares(tickers.get(cid))
        splits = yahoo_splits(tickers.get(cid))
        y = read_yahoo(YAHOO, str(tickers.get(cid)))
        yeps, ycur = {}, None
        if y is not None:
            ycur = y.get("info", {}).get("financialCurrency")
            yeps = {pd.Timestamp(d): v["Basic EPS"] for d, v in y.get("income", {}).items() if v.get("Basic EPS")}
        for (_, end), r in g[g.shares_weighted_basic.isna()].iterrows():
            if (r.eps_basic > 0) != (r.net_income > 0):
                continue    # coupons or preferred dividends turn the sign (Sabadell 2020): not a scale question
            ye = next((v for d, v in yeps.items() if abs((d - pd.Timestamp(end)).days) <= 7), None)
            if ye and str(unit.get((cid, end), "")).split("/")[0] != ycur:
                ye = None
            near = g.implied.drop(index=(cid, end))
            near = near.iloc[sorted(range(len(near)), key=lambda i: abs((pd.Timestamp(near.index[i][1]) - pd.Timestamp(end)).days))[:4]]
            near_own = consensus_shares(near.tolist())
            er = eps_rows.loc[(cid, end)] if (cid, end) in eps_rows.index else None
            if er is not None:              # the figure the company printed in that report is its published EPS
                lat = er.get("value_latest")
                fid = er.get("filing_id_latest") if lat is not None and pd.notna(lat) and er.value == lat else er.get("filing_id")
                pv = printed.get((str(fid), str(end)[:10], str(er.get("concept", "")).split(":")[-1]))
                if pv and abs(abs(r.eps_basic) / pv - 1) <= 0.005:
                    continue
            sh = shares_in_year(shares, end)
            if sh:                          # the shares the company had that year (Yahoo, unadjusted)
                own, basis = sh, "shares outstanding that year (Yahoo)"
                if near_own and 1 / 1.6 <= r.implied / near_own <= 1.6:
                    continue                # its nearest years agree: Yahoo's count is the odd one (Claranova)
            else:                           # else its nearest years, so a split years away does not count
                own, basis = near_own, "the company's nearest years"
            ye = next((v for d, v in yeps.items() if abs((d - pd.Timestamp(end)).days) <= 7), None)
            if ye and str(unit.get((cid, end), "")).split("/")[0] != ycur:
                ye = None
            own_k = r.implied / own if own else None
            if own_k and not (1 / 20 < own_k < 20):
                # a split or consolidation in or after the year: a later report restates the EPS per new share
                fits = [k for k in split_factors(splits, end) if 1 / 1.6 <= r.implied / (own * k) <= 1.6]
                if fits and fits != [1.0]:
                    continue
            y_k = r.eps_basic / ye if ye else None
            if own_k and (own_k >= 20 or own_k <= 1 / 20):
                out.append(issue("eps_implied", "error", cid, end, "eps_basic",
                                 f"net income / EPS = {r.implied:,.0f} shares vs {own:,.0f}: {basis}"))
            elif own is None and r.implied < 10_000:
                # very few shares and nothing to compare with: a holding before its listing (iFOREX 2025:
                # 100 shares until its 2026 London listing; EPS -19,966 as printed) or a tiny company
                # (East Asiatic Company: 10,055 shares). Not proof of an error: flagged for the reader
                out.append(issue("eps_implied", "warning", cid, end, "eps_basic",
                                 f"net income / EPS = {r.implied:,.0f} shares: very few (before a listing, or a scale error)"))
            elif own is None and len(near) == 0 and y_k and (abs(y_k) >= 20 or abs(y_k) <= 1 / 20):
                out.append(issue("eps_implied", "error", cid, end, "eps_basic",
                                 f"EPS {r.eps_basic:g} vs Yahoo {ye:g}, with no share count and no other year to judge by"))
            elif y_k and (abs(y_k) >= 20 or abs(y_k) <= 1 / 20):
                out.append(issue("eps_implied", "warning", cid, end, "eps_basic",
                                 f"EPS {r.eps_basic:g} vs Yahoo {ye:g} (Yahoo adjusts for later splits)"))
    return out
