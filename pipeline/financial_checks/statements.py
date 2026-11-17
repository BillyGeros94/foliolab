"""Checks within the filings: balance identity, signs, currency, jumps, scale, plausibility.

Part of the financials checks: pipeline/check_financials.py runs them in order."""

import pandas as pd

from pipeline.financial_checks.common import issue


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
        out.append(issue("sign", "warning" if backed else "error", idx[0], idx[1], "net_income",
                         f"net income {ni:,.0f} vs including minorities {nic:,.0f} ({k})"
                         + (": EPS agrees with net income (minorities larger than the parent's result, or a wrong "
                            "including-minorities tag)" if backed else ": one tag has the wrong sign")))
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
        if abs(r.value) >= 1e14 and r.unit not in ("JPY", "KRW", "HUF", "ISK", "IDR"):
            out.append(issue("plausibility", "error", r.company_id, r.fiscal_year_end, r.metric, f"implausibly large {r.value:,.0f} {r.unit}"))
    return out
