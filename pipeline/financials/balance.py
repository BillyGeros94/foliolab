"""Balance sheet: equity, minorities, temporary equity, totals (D28, D29).

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import pandas as pd

from pipeline.financials.common import (BLOCK, EQUITY_VARIANTS, FIT_LOOSE, FIT_TIGHT, NCI_INCOME, TEMP_EQUITY,
                                        _add_note, _sign, clean_unit, log)
from pipeline.financials.tags import pick
from pipeline.hints import DateLike


def net_income_after_minorities(got: dict, facts_end: pd.DataFrame, end: DateLike) -> None:
    """Net income falls back to profit INCLUDING minorities when the parent's share is not tagged.
    When the same filing tags the minorities' share, net income = profit - minorities' share
    (D31). Interactive Brokers tags only ProfitLoss ($2.8bn in 2023) and the minorities' $2.2bn:
    the parent's $600m is what EPS and Yahoo use. Each value (reported, latest) uses its own filing."""
    ni = got.get("net_income")
    if not ni:
        return
    if not str(ni.get("concept", "")).endswith(":ProfitLoss"):
        # the parent's own tag: when the same filing's minorities' share and total add up, the
        # signs are proven by the filing itself (B.F. 2021: -509k + 1,134k = 625k) - D32
        nic = got.get("net_income_incl_minorities")
        if nic and nic.get("filing_id") == ni.get("filing_id"):
            p = pick(facts_end[facts_end.filing_id == ni.get("filing_id")], NCI_INCOME, end, "flow", "currency")
            a, t = ni.get("value"), nic.get("value")
            if p and a and t and p["value"] is not None and _sign(a) != _sign(t)                     and abs(a + p["value"] - t) <= 0.005 * max(abs(t), abs(a)):
                _add_note(ni, "sign confirmed: owners + minorities = total in the filing")
        return
    done, nci = [], {}
    for key, fkey in (("value_reported", "filing_id"), ("value_latest", "filing_id_latest")):
        v = ni.get(key)
        if v is None or pd.isna(v):
            continue
        p = pick(facts_end[facts_end.filing_id == ni.get(fkey)], NCI_INCOME, end, "flow", "currency")
        if p and p["value"] and clean_unit(p["unit"]) == ni["unit"]:
            nci[key] = p["value"]
            ni[key] = v - p["value"]
            done.append(f"{key}: minus {p['concept'].split(':')[-1] if ':' in p['concept'] else p['concept']} {p['value']:,.0f}")
    if "value_reported" in nci and "value_latest" not in nci and ni.get("value_latest") is not None and pd.notna(ni.get("value_latest")):
        # the later report tags profit but not the minorities' share: its figure would still include
        # the minorities (Freeport 2011: $5,747m, not the owners' $4,560m), so the original stands
        ni["value_latest"] = ni["value_reported"]
        done.append("value_latest: later report without the minorities' share, original kept")
    if done:
        rep = ni.get("value_reported")
        ni["value"] = rep if rep is not None and pd.notna(rep) else ni["value_latest"]
        ni["concept"] = f"derived:{ni['concept'].split(':')[0]}:ProfitLoss-minorities"
        ni["derived"] = True
        _add_note(ni, "net income = profit including minorities - minorities' share (" + "; ".join(done) + ")")


def assets_equal_to_equity(got: dict, facts_end: pd.DataFrame, end: DateLike) -> None:
    """A filer that tags net assets as 'Assets' (Johnson Service Group 2025: Assets = Equity =
    GBP 275.1m, while its current + non-current assets are GBP 579.5m, Yahoo's figure). Only
    when the same filing's two subtotals are more than 1% larger: a holding with no liabilities
    has assets = equity AND subtotals that add up to it, and is left alone."""
    a, e = got.get("total_assets"), got.get("total_equity")
    if not a or not e or a["derived"] or a["unit"] != e["unit"] or not a["value"] or abs(e["value"] / a["value"] - 1) > 0.001:
        return
    f = facts_end[facts_end.filing_id == a["filing_id"]] if "filing_id" in facts_end else facts_end
    parts = [pick(f, pd.DataFrame([{"taxonomy": "ifrs-full", "concept": c, "priority": 1}]), end, "stock", "currency")
             for c in ("CurrentAssets", "NoncurrentAssets")]
    if not all(parts) or {p["unit"] for p in parts} != {a["unit"]}:
        return
    total = parts[0]["value"] + parts[1]["value"]
    if total > a["value"] * 1.01:
        log.info("%s: 'Assets' %.0f equals equity; current + non-current assets %.0f used", end, a["value"], total)
        got["total_assets"] = {**a, "value": total, "value_reported": total if a.get("value_reported") is not None else None,
                               "value_latest": total, "restated": False, "concept": "derived:CurrentAssets+NoncurrentAssets",
                               "derived": True, "correction": "assets_tag_held_equity"}


def _balance_row(template: dict, fid: str, value: float, concept: str, derived: bool, note: str) -> dict:
    """A balance row rebuilt from the anchor filing (its later-report value is not tracked)."""
    own = template.get("value_source") == "own_report"
    return {**template, "value": value, "value_reported": value if own else None, "value_latest": value, "restated": False,
            "concept": concept, "priority": 0, "derived": derived, "filing_id": fid, "filing_id_latest": fid,
            "conflicting_values_in_filing": False, "correction": note}


SUMMARY_ONLY = ("jpsum:",)          # taxonomies of key-figure summaries, never a full balance sheet


def reconcile_balance(got: dict, facts_end: pd.DataFrame, end: DateLike) -> None:
    """Make liabilities, temporary equity and equity agree with total assets, using only the
    filing that gave total assets (D28). Filers tag the same balance sheet in different ways:
    mezzanine equity under ten different tags, equity with or without minorities, a stray
    'redeemable' disclosure tag already inside equity, or 'total equity and liabilities' tagged
    as Liabilities. Values from other filings (later reports, amendments) are never mixed into
    one year's balance sheet. When nothing fits, the picks stay and check_financials reports it."""
    a = got["total_assets"]
    fid, A = a["filing_id"], a["value"]
    if not A:
        return
    if str(a.get("concept", "")).startswith(SUMMARY_ONLY):
        # a summary of business results is not a balance sheet (D93: Japan's US GAAP filers, ORIX and Nomura): it
        # gives total assets and owners' equity but no liabilities or minorities; owners' equity as total equity and
        # liabilities derived from it would be wrong whenever there are minorities (D91 in reverse)
        return
    f = facts_end[(facts_end.filing_id == fid) & (facts_end.period_type == "instant") & (facts_end.end == end)]
    f = f[f.unit.map(clean_unit) == a["unit"]]
    first = f.drop_duplicates("concept")
    vals = dict(zip(first.concept, first.value))
    tax = dict(zip(first.concept, first.taxonomy))
    a["balance_total"] = vals.get("LiabilitiesAndStockholdersEquity", vals.get("EquityAndLiabilities"))   # the filing's own total
    tag = lambda cs: "+".join(f"{tax[c]}:{c}" for c in cs)
    resid = lambda l, t, e: abs(A - l - t - e) / abs(A)
    cur = {m: got[m] for m in BLOCK if m in got}
    if "total_liabilities" in cur and "total_equity" in cur and all(r["filing_id"] == fid for r in cur.values()) \
            and resid(cur["total_liabilities"]["value"], cur["temporary_equity"]["value"] if "temporary_equity" in cur else 0.0,
                      cur["total_equity"]["value"]) <= FIT_TIGHT:
        return                                                     # already consistent
    L = vals.get("Liabilities")
    equities = [(v, sum(vals[c] for c in v)) for v in EQUITY_VARIANTS if all(c in vals for c in v)]
    # total equity including minorities cannot be far below the owners' equity of the same report:
    # a variant under half of it is a mis-tagged line (Nike FY2015-16 tagged its accumulated other
    # comprehensive income, $1,246m and $318m, as total equity; owners' equity $12.7bn)
    parent = vals.get("StockholdersEquity", vals.get("EquityAttributableToOwnersOfParent"))
    if parent and parent > 0:
        equities = [x for x in equities if x[1] >= 0.5 * parent] or equities
    if not equities:
        return
    temps = [((), 0.0)] + [((c,), vals[c]) for c in TEMP_EQUITY if c in vals]
    temps += [((c1, c2), vals[c1] + vals[c2]) for i, c1 in enumerate(TEMP_EQUITY) for c2 in TEMP_EQUITY[i + 1:]
              if c1 in vals and c2 in vals]
    l_note, sign_note = "", ""
    mapped = [x for x in temps[1:] if len(x[0]) == 1 and x[0][0] in TEMP_EQUITY[:4]]
    if L is not None and abs(L / A - 1) < FIT_TIGHT and abs(equities[0][1]) > FIT_TIGHT * abs(A):
        L, l_note = None, "Liabilities tag held total equity and liabilities: derived instead"
    if L is not None:
        choice = None
        for tol in (FIT_TIGHT, FIT_LOOSE):
            choice = next(((ev, e, tv, t) for ev, e in equities for tv, t in temps if resid(L, t, e) <= tol), None)
            if choice:
                break
        if choice is None:
            # a sign slip (D31): liabilities and/or equity tagged negative; accepted only when the
            # flipped values balance exactly (Coats 2021, Berkeley 2022, Digital Bros 2022). Genuine
            # negative equity (Edenred) balances unflipped and never gets here.
            for sl, se, what in ((-1, 1, "liabilities"), (1, -1, "equity"), (-1, -1, "liabilities and equity")):
                choice = next(((ev, se * e, tv, t) for ev, e in equities for tv, t in temps
                               if resid(sl * L, t, se * e) <= FIT_TIGHT), None)
                if choice:
                    L, sign_note = sl * L, f"sign_flipped: {what} tagged with the wrong sign (the flipped values balance)"
                    break
        te = cur.get("temporary_equity", {}).get("value") if "temporary_equity" in cur else None
        if choice is None and te and resid(L, te, equities[0][1]) <= FIT_LOOSE:
            return              # mezzanine equity tagged only in a later filing closes the gap (Coherent 2023): keep
        if choice is None and a["balance_total"] and abs(a["balance_total"] / A - 1) <= FIT_TIGHT \
                and resid(L, 0.0, equities[0][1]) > 0.10:
            # the filing balances, but its 'Liabilities' tag is a subtotal (D31: insurers such as
            # Alm. Brand; Edenred): total liabilities = the filing's total - equity
            choice = (*equities[0], *(mapped[0] if mapped else temps[0]))
            L, l_note = None, f"Liabilities tag ({L:,.0f}) is a subtotal: derived from the filing's total equity and liabilities"
        if choice is None:
            return                                                 # nothing fits: leave for check_financials
    else:
        choice = (*equities[0], *(mapped[0] if mapped else temps[0]))
    ev, e, tv, t = choice
    template = {k: v for k, v in a.items() if k not in ("value", "concept", "derived", "correction")}
    if "total_equity" not in cur or (cur["total_equity"]["concept"], cur["total_equity"]["value"], cur["total_equity"]["filing_id"]) != (tag(ev), e, fid):
        was = f" (was {cur['total_equity']['concept']} {cur['total_equity']['value']:,.0f})" if "total_equity" in cur else ""
        got["total_equity"] = _balance_row({**cur.get("total_equity", template)}, fid, e, tag(ev), len(ev) > 1, "balance_reconciled" + was)
    if tv:
        if "temporary_equity" not in cur or (cur["temporary_equity"]["concept"], cur["temporary_equity"]["value"]) != (tag(tv), t):
            got["temporary_equity"] = _balance_row({**cur.get("temporary_equity", template), "unit": a["unit"]}, fid, t, tag(tv),
                                                   len(tv) > 1, "balance_reconciled")
    elif "temporary_equity" in got:
        del got["temporary_equity"]
        _add_note(got["total_equity"], f"temporary_equity {cur['temporary_equity']['concept']} dropped: the balance sheet adds up without it")
    if L is None:
        got["total_liabilities"] = _balance_row({**template}, fid, A - t - e, "derived:total_assets-temporary_equity-total_equity", True,
                                                l_note or "derived in balance reconciliation")
    elif "total_liabilities" not in cur or (cur["total_liabilities"]["value"], cur["total_liabilities"]["filing_id"]) != (L, fid):
        got["total_liabilities"] = _balance_row({**cur.get("total_liabilities", template)}, fid, L, tag(("Liabilities",)), False,
                                                "balance_reconciled")
    if sign_note:
        for m in ("total_liabilities", "total_equity"):
            if m in got and got[m] is not cur.get(m):
                _add_note(got[m], sign_note)
        # the parent's share mirrors a slipped total (Digital Bros, Trondelag Sparebank) or is its
        # exact negative (Pricer 2022): flip it with the total
        ep = got.get("equity_parent")
        if ep and ep.get("filing_id") == fid and ep["value"] and e and _sign(ep["value"]) == -_sign(e) \
                and abs(ep["value"]) <= 1.005 * abs(e):
            for k in ("value", "value_reported"):
                if ep.get(k) is not None and pd.notna(ep.get(k)) and ep.get("filing_id") == fid:
                    ep[k] = -ep[k]
            _add_note(ep, "sign_flipped with total equity")
