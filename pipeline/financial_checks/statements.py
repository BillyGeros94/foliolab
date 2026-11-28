"""Checks within the filings: balance identity, signs, currency, jumps, scale, plausibility.

Part of the financials checks: pipeline/check_financials.py runs them in order."""

import numpy as np
import pandas as pd

from pipeline.financial_checks.common import YAHOO, issue
from pipeline.yahoo_files import read_yahoo


def check_identity(w: pd.DataFrame) -> list[dict]:
    out = []
    need = {"total_assets", "total_liabilities", "total_equity"}
    for (cid, end), g in w.groupby(["company_id", "fiscal_year_end"]):
        g = g.set_index("metric")
        if not need <= set(g.index) or g.loc[list(need), "derived"].any():
            continue
        a, l, e = (g.loc[m, "value"] for m in ("total_assets", "total_liabilities", "total_equity"))
        t = g.loc["temporary_equity", "value"] if "temporary_equity" in g.index else 0.0    # US mezzanine equity
        if a and abs(a - l - t - e) > 0.005 * abs(a):
            bt = g.loc["total_assets", "balance_total"] if "balance_total" in g.columns else None
            ar = g.loc["total_assets", "value_reported"] if "value_reported" in g.columns else None
            # the filing's own total equals assets as shown, or as originally reported when the shown
            # figure is a later restatement (Tesla 2014: the gap is convertible notes in mezzanine)
            balances = bt is not None and pd.notna(bt) and (abs(bt / a - 1) <= 0.001 or
                                                            (ar is not None and pd.notna(ar) and ar and abs(bt / ar - 1) <= 0.001))
            sev = "warning" if balances and abs(a - l - t - e) <= 0.10 * abs(a) else "error"
            out.append(issue("identity", sev, cid, end, "total_assets",
                             f"assets {a:,.0f} vs liabilities + temporary equity + equity {l + t + e:,.0f}"
                             + (" (the filing balances: gap is items under company-specific tags)" if balances else "")))
    return out


def check_sign(w: pd.DataFrame) -> list[dict]:
    """Net income and net income including minorities of similar size but opposite sign, in the
    same filing. An error when EPS does not back net income (one tag has the wrong sign and the
    build could not tell which); a warning when it does: minorities can earn more than the parent
    loses (AES 2023, MGM 2014, NKT's hybrid capital) or the including-minorities tag is the wrong
    one (Ciena 2011, Almirall) - net income itself is then right."""
    out = []
    need = {"net_income", "net_income_incl_minorities"}
    if not need <= set(w.metric):
        return out
    # figures of one filing only: `value` can mix the own report and a later one (D23)
    keys = [k for k in ("value_reported", "value_latest") if k in w.columns] or ["value"]
    sub = w[w.metric.isin(need | {"eps_basic"})]
    piv = {k: sub.pivot_table(index=["company_id", "fiscal_year_end"], columns="metric", values=k, aggfunc="first") for k in keys}
    idxs = piv[keys[0]].index
    for k in keys[1:]:
        idxs = idxs.union(piv[k].index)
    for idx in idxs:
        for k in keys:
            p = piv[k]
            if idx not in p.index:
                continue
            ni, nic = p.loc[idx].get("net_income"), p.loc[idx].get("net_income_incl_minorities")
            if pd.notna(ni) and pd.notna(nic):
                break
        else:
            continue
        eps = p.loc[idx].get("eps_basic")
        if not nic or not -1.5 <= ni / nic <= -0.5:
            continue
        backed = pd.notna(eps) and eps and (eps > 0) == (ni > 0)
        corr = w[(w.company_id == idx[0]) & (w.fiscal_year_end == idx[1]) & (w.metric == "net_income")]
        if "correction" in corr and corr.correction.fillna("").str.contains("sign confirmed").any():
            continue                             # the filing's own owners + minorities = total proves the signs
        # a reviewed value fix that sets this very figure (FEMSA 2020, no EPS tagged): still a warning, so it needs its review too
        fixed = "correction" in corr and corr.correction.fillna("").str.contains("value_fix: the filing's own fact").any()
        out.append(issue("sign", "warning" if backed or fixed else "error", idx[0], idx[1], "net_income",
                         f"net income {ni:,.0f} vs including minorities {nic:,.0f} ({k})"
                         + (": EPS agrees with net income (minorities larger than the parent's result, or a wrong "
                            "including-minorities tag)" if backed else ": a reviewed value fix confirms net income" if fixed
                            else ": one tag has the wrong sign")))
    return out


def check_currency(w: pd.DataFrame) -> list[dict]:
    """Every metric of a company-year in the currency of its total assets (D32): a figure in
    another currency is a convenience translation picked by mistake or a mislabelled unit."""
    out = []
    if "unit" not in w:
        return out
    cur = w.unit.astype(str).str.split("/").str[0]
    ta = w.assign(cur=cur)[w.metric == "total_assets"].set_index(["company_id", "fiscal_year_end"]).cur
    ta = ta[~ta.index.duplicated()]
    x = w.assign(cur=cur).join(ta.rename("ta_cur"), on=["company_id", "fiscal_year_end"])
    x = x[x.ta_cur.notna() & (x.metric != "shares_weighted_basic") & (x.cur != x.ta_cur)]
    for r in x.itertuples():
        out.append(issue("currency", "error", r.company_id, r.fiscal_year_end, r.metric, f"{r.unit} while total assets are in {r.ta_cur}"))
    return out


JUMP_METRICS = ("revenue", "operating_income", "operating_cash_flow", "capex", "dividends_paid", "cash",
                "total_assets", "total_equity", "total_liabilities")


def check_jumps(w: pd.DataFrame) -> list[dict]:
    """A year far out of line with BOTH neighbours (under 1/2.5 or over 2.5x of each, same sign):
    the signature of a tag holding one line instead of the total (D32: P&G revenue $28bn between
    $83bn years). A warning to review: a disposal or a one-off can do it too."""
    out = []
    x = w[w.metric.isin(JUMP_METRICS) & w.value.notna()].sort_values(["company_id", "metric", "fiscal_year_end"])
    for (cid, metric), g in x.groupby(["company_id", "metric"]):
        v, ends = g.value.tolist(), g.fiscal_year_end.tolist()
        for i in range(1, len(v) - 1):
            a, b, c = v[i - 1], v[i], v[i + 1]
            if not (a and c) or (a > 0) != (c > 0) or (b and (b > 0) != (a > 0)):
                continue
            lo = abs(b) < abs(a) / 2.5 and abs(b) < abs(c) / 2.5
            hi = abs(b) > 2.5 * abs(a) and abs(b) > 2.5 * abs(c)
            if lo or hi:
                out.append(issue("jump", "warning", cid, ends[i], metric, f"{a:,.0f} -> {b:,.0f} -> {c:,.0f}"))
    return out


def check_scale_breaks(w: pd.DataFrame) -> list[dict]:
    """Total assets jumping by ~10x (or 1000x...) from one year to the next and back: a report
    with the wrong scale that could not be corrected (no reference). A mis-scaled report scales
    equity too, so its equity/assets ratio stays close to the neighbours'; when the ratio moves as
    well (equity turning negative), it is a real collapse of a small company: a warning
    (Acceler8 2024, Cloudbreak 2025, Iconic Labs 2022, Nordic Financials before its reverse merger)."""
    out = []
    a = w[w.metric == "total_assets"].sort_values(["company_id", "fiscal_year_end"])
    eq = w[w.metric == "total_equity"].set_index(["company_id", "fiscal_year_end"]).value
    eq = eq[~eq.index.duplicated()]
    for cid, g in a.groupby("company_id"):
        v, ends = g.value.tolist(), g.fiscal_year_end.tolist()
        for i in range(1, len(v) - 1):
            if v[i - 1] and v[i] and v[i + 1]:
                up, down = v[i] / v[i - 1], v[i + 1] / v[i]
                if (up > 8 and down < 1 / 8) or (up < 1 / 8 and down > 8):
                    ratios = [eq.get((cid, ends[j])) for j in (i - 1, i, i + 1)]
                    ratios = [None if r is None or pd.isna(r) else r / v[j] for r, j in zip(ratios, (i - 1, i, i + 1))]
                    moved = all(r is not None for r in ratios) and any(
                        (ratios[1] > 0) != (r > 0) or not 0.5 <= abs(ratios[1] / r) <= 2 for r in (ratios[0], ratios[2]) if r)
                    out.append(issue("scale_break", "warning" if moved else "error", cid, ends[i], "total_assets",
                                     f"{v[i - 1]:,.0f} -> {v[i]:,.0f} -> {v[i + 1]:,.0f}: "
                                     + ("equity/assets changes too: a real collapse, not a scale error" if moved
                                        else "one report probably mis-scaled")))
    return out


NEWEST_METRICS = ("total_assets", "revenue", "total_equity")
NEWEST_RATIO = 8                      # as check_scale_breaks: a scale error is 10x, 100x or 1000x


def _ends(w: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(w.fiscal_year_end.astype(str).str[:10])


def check_newest_year(w: pd.DataFrame) -> list[dict]:
    """The newest year against the year before (stress test 2026-11-17). check_jumps and
    check_scale_breaks need a year on both sides, so they never see a company's newest year - and
    every update brings exactly that year. Revenue x1000, or a whole report x1000, passed whenever
    Yahoo had no figures for the year. Total assets, revenue or equity 8x or more either way from
    the year before: a warning, explained when Yahoo shows the same figure, when the balance sheet
    changed shape too (equity against assets; a scale error keeps the shape, as check_scale_breaks
    reasons), or when the currency changed that year (reviewed under currency_switch); else reviewed.
    A revenue jump alone is never explained by a rule: it is the very pattern of a revenue scale slip."""
    out = []
    x = w[w.metric.isin(NEWEST_METRICS) & w.value.notna()].assign(end=lambda d: _ends(d))
    last = w.assign(end=_ends(w)).groupby("company_id").end.max()
    bal = w[w.metric.isin(["total_assets", "total_equity"])].assign(end=lambda d: _ends(d))
    bal = bal.drop_duplicates(["company_id", "end", "metric"], keep="last").set_index(["company_id", "end", "metric"])
    for (cid, metric), g in x.sort_values("end").groupby(["company_id", "metric"]):
        g = g.drop_duplicates("end", keep="last")
        if len(g) < 2 or g.end.iloc[-1] != last[cid]:
            continue
        a, b = g.value.iloc[-2], g.value.iloc[-1]
        if not a or not b or (a > 0) != (b > 0):       # crossing zero (equity turning negative) is not a scale
            continue
        r = abs(b / a)
        if r >= NEWEST_RATIO or r <= 1 / NEWEST_RATIO:
            note = ""
            e0, e1 = g.end.iloc[-2], g.end.iloc[-1]
            get = lambda e, m: bal.value.get((cid, e, m))
            u0, u1 = bal.unit.get((cid, e0, "total_assets")), bal.unit.get((cid, e1, "total_assets"))
            if u0 is not None and u1 is not None and str(u0).split("/")[0] != str(u1).split("/")[0]:
                note = f"; {CURRENCY_CHANGED} ({str(u0).split('/')[0]} -> {str(u1).split('/')[0]})"
            elif metric != "revenue":
                a0, q0, a1, q1 = get(e0, "total_assets"), get(e0, "total_equity"), get(e1, "total_assets"), get(e1, "total_equity")
                if all(v is not None and pd.notna(v) for v in (a0, q0, a1, q1)) and a0 and a1:
                    s0, s1 = q0 / a0, q1 / a1
                    if (s0 > 0) != (s1 > 0) or not s0 or not 0.5 <= abs(s1 / s0) <= 2:
                        note = f"; equity/assets {s0:.2f} -> {s1:.2f}: {CHANGED_SHAPE}"
            out.append(issue("newest_jump", "warning", cid, g.fiscal_year_end.iloc[-1], metric,
                             f"{a:,.0f} -> {b:,.0f} ({r:.3g}x the year before; the newest year, no later year to compare){note}"))
    return out


CHANGED_SHAPE = "the balance sheet changed shape, not scale"
CURRENCY_CHANGED = "the currency changed this year"
IN_LINE = "the one in line with the company's other years"


NOT_SCALED = {"eps_basic", "eps_diluted", "shares_weighted_basic"}    # splits change these by whole ratios


RESTATED_ALONE = 0.20          # revenue moved this much by a later report
OTHER_LINES = ("operating_income", "profit_before_tax", "net_income", "total_assets", "operating_cash_flow")


def check_revenue_restated(w: pd.DataFrame) -> list[dict]:
    """A later report changes a year's revenue by over 20% and no other line of that year (battery 2026-11-24: Lumo's
    2024 revenue x1.3 in the new report was published, nothing else objected). A real restatement (gross to net,
    a business sold) puts the year on the next year's basis, so the restated figure lies closer to the next year's
    revenue than the first one did: then it is no finding. Otherwise a warning, for a person."""
    out = []
    if "value_reported" not in w.columns:
        return out
    x = w.assign(e=w.fiscal_year_end.astype(str).str[:10])
    rev = x[x.metric == "revenue"].sort_values(["company_id", "e"])
    rev = rev.assign(next=rev.groupby("company_id").value.shift(-1))
    r = rev[rev.value_reported.notna() & (rev.value_reported != 0) & rev.value.notna()]
    ratio = (r.value / r.value_reported).abs()
    r = r[(ratio - 1).abs() > RESTATED_ALONE]
    ratio = ratio[r.index]
    slip = pd.Series(False, index=r.index)
    for k in (10, 100, 1000, 1e6):                 # a power of ten is restated_scale's, not this check's
        slip |= ((ratio / k - 1).abs() < 0.02) | ((ratio * k - 1).abs() < 0.02)
    r = r[~slip]
    if r.empty:
        return out
    o = x[x.metric.isin(OTHER_LINES) & x.value_reported.notna()]
    o = o.assign(moved=(o.value - o.value_reported).abs() > 0.01 * o.value_reported.abs())
    agg = o.groupby(["company_id", "e"]).agg(n=("metric", "size"), moved=("moved", "sum"))
    r = r.join(agg, on=["company_id", "e"])
    for q in r[(r.n >= 2) & (r.moved == 0)].itertuples():
        if pd.notna(q.next) and abs(q.next / q.value - 1) < abs(q.next / q.value_reported - 1):
            continue                               # the restatement fits the next year: a new basis, not a slip
        out.append(issue("revenue_restated", "warning", q.company_id, q.fiscal_year_end, "revenue",
                         f"a later report has {q.value:,.0f} for the first report's {q.value_reported:,.0f} and no other line of the year moved"
                         + ("" if pd.isna(q.next) else f"; the next year's {q.next:,.0f} fits the first figure better")))
    return out


PROFIT_MOVED = 0.10            # owners' profit moved this much by a later report
STILL_LINES = ("revenue", "operating_income", "total_equity")
STILL = 0.005                  # a line repeated as first reported (rounding only)


def check_profit_restated(w: pd.DataFrame) -> list[dict]:
    """The mirror of revenue_restated, the lasting check of D99 (owner, 2026-11-28): a later report changes a year's
    profit by over 10% while its revenue, operating income and equity stand as first reported. Profit flows into
    equity, so a real restatement of it (a new standard, an error corrected) moves more than the one line; a profit
    moved alone is a year shown from two reports that disagree (the IFRS 17 insurers, Delta 2017 and Salesforce
    FY2017 of D98 were found by hand), or the first report's own slip. A warning for a person, never a rule: a review
    or a named keep_original fix settles it, so a new report cannot bring a mixed year back unseen."""
    out = []
    if "value_reported" not in w.columns:
        return out
    x = w[w.metric.isin(("net_income",) + STILL_LINES) & w.value_reported.notna() & w.value.notna()]
    x = x.assign(e=x.fiscal_year_end.astype(str).str[:10],
                 mv=(x.value - x.value_reported).abs() / x.value_reported.abs().clip(lower=1))
    p = x.pivot_table(index=["company_id", "e"], columns="metric", values="mv", aggfunc="first")
    p = p.reindex(columns=["net_income", *STILL_LINES])
    still = p[list(STILL_LINES)]
    hit = p[(p.net_income > PROFIT_MOVED) & (still.fillna(0) <= STILL).all(axis=1) & (still.notna().sum(axis=1) >= 2)]
    if hit.empty:
        return out
    ni = x[x.metric == "net_income"].set_index(["company_id", "e"])
    for (cid, e) in hit.index:
        r = ni.loc[(cid, e)]
        r = r.iloc[0] if isinstance(r, pd.DataFrame) else r
        if r.value_reported and r.value:
            ratio = abs(r.value / r.value_reported)
            if any(abs(ratio / k - 1) < 0.02 or abs(ratio * k - 1) < 0.02 for k in (10, 100, 1000, 1e6)):
                continue                           # a power of ten: restated_scale's finding, not this one
        out.append(issue("profit_restated", "warning", cid, r.fiscal_year_end, "net_income",
                         f"a later report has {r.value:,.0f} for the first report's {r.value_reported:,.0f}, while revenue, "
                         "operating income and equity stand as first reported: the year mixes two reports"))
    return out


def check_restated_scale(w: pd.DataFrame) -> list[dict]:
    """A figure as first reported and as a later report repeats it, 100x or more apart and exactly a
    power of ten: one of the two reports has the wrong scale (found 2026-11-17: total assets
    31,780,000,000 first reported, 31,000,000 in the next report). Not EPS or share counts: splits.
    A warning: which report is right needs a look (the shown figure may be either)."""
    out = []
    if not {"value_reported", "value_latest"} <= set(w.columns):
        return out
    m = (~w.metric.isin(NOT_SCALED) & w.value_reported.notna() & w.value_latest.notna()
         & (w.value_reported != 0) & (w.value_latest != 0)
         & ((w.value_reported > 0) == (w.value_latest > 0)))       # a sign change is another figure, not a scale (MGM 2011)
    x = w[m]
    series = w[w.value.notna()].assign(e=lambda d: d.fiscal_year_end.astype(str).str[:10]).groupby(["company_id", "metric"])
    lg = np.log10((x.value_latest / x.value_reported).abs())
    k = lg.round()
    hit = (k.abs() >= 2) & ((lg - k).abs() < 0.02)
    for r, kk in zip(x[hit].itertuples(), k[hit]):
        s = series.get_group((r.company_id, r.metric))
        others = s[s.e != str(r.fiscal_year_end)[:10]].value.abs()
        note = ""
        if len(others) >= 2 and others.median() > 0 and r.value:
            alt = r.value_latest if r.value == r.value_reported else r.value_reported
            dist = lambda v: abs(np.log10(abs(v) / others.median()))
            if dist(r.value) < dist(alt):
                note = f": {IN_LINE}"
        out.append(issue("restated_scale", "warning", r.company_id, r.fiscal_year_end, r.metric,
                         f"first reported {r.value_reported:,.6g}, a later report {r.value_latest:,.6g} (10^{kk:+.0f}); "
                         f"the database shows {r.value:,.6g}{note}"))
    return out


def currency_history(w: pd.DataFrame) -> dict:
    """company_id -> the currencies of its total assets in year order, repeats merged: ['NOK', 'USD']."""
    x = w[w.metric == "total_assets"].assign(end=lambda d: _ends(d), cur=lambda d: d.unit.astype(str).str.split("/").str[0])
    x = x.sort_values("end").drop_duplicates(["company_id", "end"], keep="last")
    out = {}
    for cid, g in x.groupby("company_id"):
        runs = []
        for c in g.cur:
            if not runs or runs[-1] != c:
                runs.append(c)
        out[cid] = runs
    return out


ONE_CURRENCY = "the company's own reports use it in every year: Yahoo's label differs"
ONE_SWITCH = "one switch, and Yahoo's financial currency is the new one"


def currency_note(runs: list[str], ours: str, ycur: str | None) -> str:
    """Evidence for a currency finding: one currency throughout, or one clean switch to Yahoo's currency.
    Anything else (A, B, A; or a switch Yahoo does not show) is left for review: a mislabelled unit."""
    if len(runs) == 1 and runs[0] == ours:
        return f"; {ONE_CURRENCY}"
    if len(runs) == 2 and ycur and runs[1] == ycur:
        return f"; {runs[0]} then {runs[1]}: {ONE_SWITCH}"
    return ""


def check_currency_switch(w: pd.DataFrame, tickers: dict | None = None) -> list[dict]:
    """The newest year's currency (of total assets) differs from the year before. Companies do
    switch (a Norwegian company to USD), but a mislabelled unit looks the same (stress test
    2026-11-17), and it also hides the figure from the Yahoo comparison, which needs the same
    currency. A warning, explained when Yahoo's financial currency is the new one."""
    out = []
    hist = currency_history(w)
    x = w[w.metric == "total_assets"].assign(end=lambda d: _ends(d), cur=lambda d: d.unit.astype(str).str.split("/").str[0])
    last = w.assign(end=_ends(w)).groupby("company_id").end.max()
    for cid, g in x.sort_values("end").groupby("company_id"):
        g = g.drop_duplicates("end", keep="last")
        if len(g) < 2 or g.end.iloc[-1] != last[cid]:
            continue
        a, b = g.cur.iloc[-2], g.cur.iloc[-1]
        if a != b:
            y = read_yahoo(YAHOO, str((tickers or {}).get(cid))) if tickers else None
            ycur = (y or {}).get("info", {}).get("financialCurrency")
            note = currency_note(hist.get(cid, []), b, ycur)
            out.append(issue("currency_switch", "warning", cid, g.fiscal_year_end.iloc[-1], "total_assets",
                             f"reported in {b}; the year before in {a}{note}"))
    return out


def check_currency_blip(w: pd.DataFrame) -> list[dict]:
    """A year whose currency (of total assets) differs from both the year before and the year after
    (EUR, DKK, EUR): a mislabelled report, in any year - Yahoo covers only recent years (found
    2026-11-17: 6 such years, all mislabels proven by the next report's comparatives). A warning:
    a fix (reference/value_fixes.csv, action currency) or a review."""
    out = []
    x = w[w.metric == "total_assets"].assign(end=lambda d: _ends(d), cur=lambda d: d.unit.astype(str).str.split("/").str[0])
    x = x.sort_values("end").drop_duplicates(["company_id", "end"], keep="last")
    for cid, g in x.groupby("company_id"):
        c, ends = g.cur.tolist(), g.fiscal_year_end.tolist()
        for i in range(1, len(c) - 1):
            if c[i] != c[i - 1] and c[i] != c[i + 1]:
                out.append(issue("currency_blip", "warning", cid, ends[i], "total_assets",
                                 f"reported in {c[i]}; the year before in {c[i - 1]}, the year after in {c[i + 1]}"))
    return out


FLOW_METRICS = ("cash", "capex", "dividends_paid", "operating_cash_flow")
FLOW_RATIO = 300              # newest year vs the year before: scale-slip size (x1000), far beyond normal swings


def check_newest_flows(w: pd.DataFrame) -> list[dict]:
    """Cash, capex, dividends and operating cash flow in the newest year, 300x or more either way from the
    year before (battery round 3, 2026-11-18: capex x1000 that stays below total assets passed every check;
    these lines swing 8x often, so only a jump of scale-slip size is flagged; found: cash 1,344,000,000 ->
    1,344,000). A warning; cash is explained when Yahoo shows the same figure, the others are reviewed."""
    out = []
    x = w[w.metric.isin(FLOW_METRICS) & w.value.notna()].assign(end=lambda d: _ends(d))
    last = w.assign(end=_ends(w)).groupby("company_id").end.max()
    for (cid, metric), g in x.sort_values("end").groupby(["company_id", "metric"]):
        g = g.drop_duplicates("end", keep="last")
        if len(g) < 2 or g.end.iloc[-1] != last[cid]:
            continue
        a, b = g.value.iloc[-2], g.value.iloc[-1]
        if not a or not b:
            continue
        r = abs(b / a)
        if r >= FLOW_RATIO or r <= 1 / FLOW_RATIO:
            out.append(issue("newest_flow", "warning", cid, g.fiscal_year_end.iloc[-1], metric,
                             f"{a:,.0f} -> {b:,.0f} ({r:.3g}x the year before; the newest year)"))
    return out


VS_ASSETS = {"cash": 1, "capex": 1, "dividends_paid": 1, "operating_cash_flow": 5}   # at most this x total assets


def check_vs_assets(w: pd.DataFrame, tickers: dict | None = None) -> list[dict]:
    """Cash, capex, dividends and operating cash flow against the same year's total assets (bad-data
    battery round 2, 2026-11-18: capex x1000 and operating cash flow x50 reached the database - Yahoo's
    files have no cash-flow statement, so no outside check sees them). Cash is part of total assets;
    a year's capex or dividends above them, or operating cash flow 5x them, means one of the figures is
    off (found: TechnipFMC 2016 and Linde 2017 with a pre-merger shell's balance sheet next to the group's
    figures). Warnings; explained: dividends paid out of an earlier year's assets (a sale's proceeds), and
    cash burnt by a company with almost no assets when Yahoo shows the same total assets (a shell living
    on loans)."""
    out, yahoo = [], {}
    p = w.pivot_table(index=["company_id", "fiscal_year_end"], columns="metric", values="value", aggfunc="first")
    if "total_assets" not in p.columns:
        return out
    p = p[p.total_assets > 0].reset_index()
    p["prev_assets"] = p.sort_values("fiscal_year_end").groupby("company_id").total_assets.shift(1)
    for metric, limit in VS_ASSETS.items():
        if metric not in p.columns:
            continue
        x = p[(p[metric].abs() / p.total_assets) > limit]
        for r in x.itertuples():
            v = getattr(r, metric)
            note = ""
            if metric == "dividends_paid" and pd.notna(r.prev_assets) and abs(v) <= r.prev_assets:
                note = f"; {PAID_FROM_EARLIER} ({r.prev_assets:,.0f})"
            elif metric == "operating_cash_flow" and v < 0 and tickers:
                if r.company_id not in yahoo:
                    y = read_yahoo(YAHOO, str(tickers.get(r.company_id))) or {}
                    yahoo[r.company_id] = {pd.Timestamp(d): b.get("Total Assets") for d, b in y.get("balance", {}).items()}
                ya = next((a for d, a in yahoo[r.company_id].items()
                           if a and abs((d - pd.Timestamp(r.fiscal_year_end)).days) <= 7), None)
                if ya and abs(r.total_assets / ya - 1) <= 0.02:
                    note = f"; {SHELL_CONFIRMED}"
            out.append(issue("vs_assets", "warning", r.company_id, r.fiscal_year_end, metric,
                             f"{metric} {v:,.0f} is {abs(v) / r.total_assets:.3g}x total assets {r.total_assets:,.0f}{note}"))
    return out


PAID_FROM_EARLIER = "covered by the year before's total assets"
SHELL_CONFIRMED = "cash burnt on a tiny asset base that Yahoo confirms"


# Currencies of hundreds or thousands of units to the euro, where 100 trillion is an ordinary large company (Ecopetrol:
# COP 118 trillion of assets, about EUR 25bn; D85 brought Colombian, Chilean and Kazakh SEC filers)
MANY_UNITS_PER_EUR = {"JPY", "KRW", "HUF", "ISK", "IDR", "COP", "CLP", "KZT"}


def check_plausibility(w: pd.DataFrame) -> list[dict]:
    out = []
    for r in w.itertuples():
        if r.metric == "total_assets" and r.value <= 0:
            out.append(issue("plausibility", "error", r.company_id, r.fiscal_year_end, r.metric, f"total assets {r.value:,.0f}"))
        if r.metric == "total_liabilities" and r.value < 0:   # impossible: a sign slip upstream (R8 Capital 2023)
            out.append(issue("plausibility", "error", r.company_id, r.fiscal_year_end, r.metric, f"negative total liabilities {r.value:,.0f}"))
        if r.metric == "cash" and r.value < 0:             # IAS 7.8: cash net of bank overdrafts (Zigup, Mountview, BERI)
            out.append(issue("plausibility", "warning", r.company_id, r.fiscal_year_end, r.metric,
                             f"negative cash {r.value:,.0f} (net of bank overdrafts, as IAS 7 allows)"))
        if r.metric == "revenue" and r.value < 0:          # can be genuine: a contract reversal (Nanobiotix 2024)
            out.append(issue("plausibility", "warning", r.company_id, r.fiscal_year_end, r.metric, f"negative revenue {r.value:,.0f}"))
        if abs(r.value) >= 1e14 and r.unit not in MANY_UNITS_PER_EUR:
            out.append(issue("plausibility", "error", r.company_id, r.fiscal_year_end, r.metric, f"implausibly large {r.value:,.0f} {r.unit}"))
    return out
