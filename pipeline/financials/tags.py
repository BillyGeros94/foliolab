"""Picking one value per metric and year from a filing's tags (D23, D32, D40).

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import pandas as pd

from pipeline.financials.common import RESTATED, _refresh_value, clean_unit, currency_of, unit_kind
from pipeline.financials.fixes import apply_printed_eps
from pipeline.hints import DateLike


def pick(facts: pd.DataFrame, rules: pd.DataFrame, end: DateLike, kind: str, unit_needed: str) -> dict | None:
    """Best-priority fact for one metric at one fiscal year end."""
    stock = kind == "stock"
    f = facts[(facts.end == end) & ((facts.period_type == "instant") if stock else (facts.period_type == "duration"))]
    if not stock:
        f = f[(pd.to_datetime(f.end) - pd.to_datetime(f.start)).dt.days.between(350, 380)]
    f = f.merge(rules[["taxonomy", "concept", "priority"]], on=["taxonomy", "concept"])
    f = f[f.unit.map(unit_kind) == unit_needed]
    return _choose(f, end)


def revenue_not_a_fragment(r: dict, cands: pd.DataFrame, end: DateLike) -> dict:
    """The top revenue tag sometimes holds one line, not the total: P&G FY2012-14 'Revenues'
    $28bn next to SalesRevenueNet $84bn in the same 10-K; Eaton $0; General Mills $2bn of $19bn.
    When another mapped revenue tag of the SAME filing is more than twice as large, the top tag
    is a fragment and the next tag is used (D32). Under 2x it is left: a net total below a gross
    figure is normal (Mastercard net of rebates 0.68, Williams and Vistra after hedging 0.6-0.7).
    A reviewed per-company override (priority 0) is never overruled: Nomura's net revenue is 0.33-0.38 of its
    gross revenues in FY2024-26, and net revenue is its headline (D93)."""
    if r.get("priority") == 0:
        return r
    own = cands[(cands.filing_id == r.get("filing_id")) & (cands.concept != r["concept"].split(":")[-1])]
    if own.empty or own.value.max() <= 2 * abs(r["value"] or 0.0):        # Eaton tags 'Revenues' 0
        return r
    alt = _choose(cands[cands.concept != r["concept"].split(":")[-1]], end)
    if alt:
        note = f"revenue tag {r['concept']} ({r['value']:,.0f}) is a fragment of the filing's total: {alt['concept']} used"
        alt["correction"] = (alt.get("correction") + "; " if alt.get("correction") else "") + note
        return alt
    return r


def reporting_currency(facts_end: pd.DataFrame, end: DateLike | None = None) -> tuple[str | None, set]:
    """The currency most monetary facts of the year's OWN report use (all reports if there is
    none), and every currency used. Some filers add convenience translations for a few key
    figures (Essity: SEK and EUR); some change currency, and the next report restates the year
    (Betsson SEK -> EUR in 2022, Fresenius Medical Care USD -> EUR)."""
    if facts_end.empty:
        return None, set()
    f = facts_end
    if end is not None and "current_end" in f:
        own = f[f.current_end == end]
        f = own if len(own) else f
    u = f.unit[f.unit.map(unit_kind) == "currency"].map(currency_of)
    return (u.value_counts().idxmax() if len(u) else None), set(u)


def filing_currencies(facts_end: pd.DataFrame) -> dict:
    """filing_id -> its own currency: the one most of its monetary facts use. Not every currency it
    mentions: one stray mis-tagged amount (Lanakam 2021, a EUR report with an 'EGP' fact) would
    otherwise vouch for an EPS carrying the same wrong label."""
    if facts_end.empty or "filing_id" not in facts_end:
        return {}
    m = facts_end[facts_end.unit.map(unit_kind) == "currency"]
    return {f: u.map(currency_of).value_counts().idxmax() for f, u in m.groupby("filing_id").unit}


def relabel_foreign_unit(r: dict, cur: str | None, used: set, by_filing: dict | None = None) -> None:
    """A per-share figure in a currency that NO monetary fact of the filing uses is a unit label
    slip: ESEF filers often tag EPS 'AED' (the first currency in the list). Relabelled to the
    report's currency; a real second currency (a convenience translation) is never relabelled,
    nor is a figure in the currency of the later report it comes from (Vipshop's 2014 EPS, CNY 7.42,
    only in its FY2016 report, the first in yuan, while the FY2014 report was in dollars)."""
    u = clean_unit(r.get("unit", ""))
    if not cur or "/" not in u or unit_kind(u) != "currency_per_share":
        return
    c = currency_of(u)
    if by_filing and c == by_filing.get(r.get("filing_id")):
        return
    if c != cur and c not in used:
        r["unit"] = cur + u[len(c):]
        r["correction"] = (r.get("correction") + "; " if r.get("correction") else "") + f"unit_relabelled: tagged {c}, the report's currency is {cur}"


def _precision(d) -> float:
    """XBRL decimals as a number: higher = more precise ('INF' = exact; missing = unknown)."""
    if d is None or (isinstance(d, float) and pd.isna(d)):
        return -99.0
    return 99.0 if str(d).upper() == "INF" else float(d)


def resolve_in_filing(cands: pd.DataFrame, others: pd.Series) -> tuple[pd.Series, bool]:
    """One filing can carry the same tag and period twice. Usually it is the same number at two
    roundings (284.5m and 284m): take the most precise. When the values really differ (a slipped
    digit: 1.2bn and 12.2bn), take the one closest to what the company's OTHER filings say for
    that period; with no other filing, the most precise. Returns (row, genuine_conflict)."""
    if cands.value.nunique() == 1:
        return cands.iloc[0], False
    v = cands.value
    ref = v.abs().max()
    if ref and (v.max() - v.min()) <= 0.01 * ref:
        return cands.loc[cands.decimals.map(_precision).idxmax()] if "decimals" in cands else cands.iloc[0], False
    if len(others):
        target = others.median()
        return cands.loc[(v - target).abs().idxmin()], True
    return (cands.loc[cands.decimals.map(_precision).idxmax()] if "decimals" in cands else cands.iloc[0]), True


def _choose(f: pd.DataFrame, end) -> dict | None:
    """From the candidate facts of one metric (right period and unit kind), the reported and
    latest values of the best-priority tag."""
    f = f[f.value.notna()]                      # a fact with no value (seen in SEC companyfacts) is no candidate
    if f.empty:
        return None
    best = f[f.priority == f.priority.min()]
    own = best[best.current_end == end].sort_values("filed")
    by_filed = best.sort_values("filed")
    conflict = False
    reported = None
    if len(own):
        fid = own.iloc[0].filing_id
        reported, conflict = resolve_in_filing(own[own.filing_id == fid], best[best.filing_id != fid].value)
    lid = by_filed.iloc[-1].filing_id
    latest, c2 = resolve_in_filing(by_filed[by_filed.filing_id == lid], best[best.filing_id != lid].value)
    chosen = reported if reported is not None else latest
    conflict = conflict or (reported is None and c2)
    restated = reported is not None and reported.value != 0 and abs(latest.value / reported.value - 1) > RESTATED
    return {"value": chosen.value, "value_reported": None if reported is None else reported.value, "value_latest": latest.value,
            "restated": bool(restated), "unit": clean_unit(chosen.unit), "concept": f"{chosen.taxonomy}:{chosen.concept}",
            "priority": int(chosen.priority), "derived": False, "value_source": "own_report" if reported is not None else "later_report",
            "filing_id": chosen.filing_id, "filing_id_latest": latest.filing_id, "filed": chosen.filed,
            "conflicting_values_in_filing": bool(conflict)}


def eps_unit_slips(facts: pd.DataFrame) -> pd.DataFrame:
    """An EPS element tagged with a plain currency unit ('EUR', 'PEN') instead of currency per
    share: an EPS element can only be per share, so the unit is read as such."""
    eps = facts.concept.str.contains("EarningsLossPerShare|EarningsPerShare", regex=True) & (facts.unit.map(unit_kind) == "currency")
    if not eps.any():
        return facts
    facts = facts.copy()
    facts.loc[eps, "unit"] = facts.loc[eps, "unit"].astype(str) + "/shares"
    return facts


def per_share_label_copies(facts: pd.DataFrame) -> pd.DataFrame:
    """A report that tags one per-share figure twice, under its own currency and under another, with
    the same number: the copy under the other currency is a label slip, not a translation, and is
    dropped. Volaris's FY2022 report, its first in dollars, tags 2020 EPS -0.191 as USD and as MXN
    (the MXN figure is -4.203); kept, the MXN copy became the 'latest' peso EPS. A filing's own
    currency is the one most of its monetary facts use."""
    if facts.empty or "filing_id" not in facts:
        return facts
    kind = facts.unit.map(unit_kind)
    ps = facts[kind == "currency_per_share"]
    if ps.empty:
        return facts
    money = facts[kind == "currency"]
    own = money.groupby("filing_id").unit.agg(lambda u: u.map(currency_of).value_counts().idxmax())
    cur = ps.unit.map(currency_of)
    keys = [ps.filing_id.astype(str), ps.concept, ps.start.astype(str), ps.end.astype(str), ps.value]
    copies = cur.groupby(keys).transform("nunique") > 1
    home = ps.filing_id.map(own)
    drop = ps.index[copies & home.notna() & (cur != home)]
    return facts.drop(drop) if len(drop) else facts


def statements_years_only(facts: pd.DataFrame, fiscal_ends: list) -> pd.DataFrame:
    """An IFRS report's primary statements cover its year and the year before. A figure it tags for
    an earlier year comes from elsewhere: a multi-year table (Iceland Seafood's FY2025 report gives
    2022-23 profit as 4.1m and 4.6m, the audited figures -9.7m and -20.2m), the cash-flow
    statement's opening cash, net of overdrafts (Sligro 2022: 4m against 59m on the balance
    sheet), or the equity statement's opening balance. Such figures are not restatements and are
    not used (D49). A third balance sheet (IAS 1.40A, after a retrospective restatement) is: a
    balance-sheet figure further back counts when the same report tags total assets at that date.
    ESEF only: a US 10-K's statements cover three years of income and cash flows."""
    if facts.empty or "current_end" not in facts or "filing_id" not in facts:
        return facts
    esef = facts.filing_id.astype(str).str.contains("-ESEF-", regex=False)
    if not esef.any():
        return facts
    ends = sorted(fiscal_ends)
    prior = {e: max((x for x in ends if x < e), default=None) for e in set(facts.current_end.dropna())}
    cur, end = facts.current_end, facts.end
    pe = cur.map(prior)
    lag = (pd.to_datetime(cur) - pd.to_datetime(end)).dt.days
    ok = (end == cur) | ((end == pe) & (lag <= 560))
    third = set(zip(facts.filing_id[(facts.concept == "Assets") & (facts.period_type == "instant")],
                    facts.end[(facts.concept == "Assets") & (facts.period_type == "instant")]))
    ok |= (facts.period_type == "instant") & pd.Series([(f, e) in third for f, e in zip(facts.filing_id, end)], index=facts.index)
    return facts[ok | ~esef]


def _part_as_printed(p: dict, end) -> dict:
    """One part of a derived EPS (continuing, discontinued) with the printed-EPS fix applied to
    its own tag: the parts carry the same scale slips as a total does (Renta 4 "0,53" tagged x1000)."""
    r = apply_printed_eps([{**p, "metric": "eps_basic", "fiscal_year_end": end, "correction": p.get("correction") or ""}])[0]
    return {k: v for k, v in r.items() if k in p or k == "correction"}      # the lookup's metric label must not leak


def part_sum(items: list[dict]) -> dict:
    """A total from its parts (D46). The original and the latest figure are summed separately, each
    only when every part comes from the same report: the EPS correctors then work on a derived
    figure as on a tagged one (scale slips, share-count fit, one report per year)."""
    row = {**items[0], "concept": "derived:" + "+".join(p["concept"].split(":")[-1] for p in items), "derived": True,
           "value": sum(p["value"] for p in items),
           "correction": "; ".join(dict.fromkeys(c for p in items for c in str(p.get("correction") or "").split("; ") if c))}
    for key, fk in (("value_reported", "filing_id"), ("value_latest", "filing_id_latest")):
        vals = [p.get(key) for p in items]
        ok = all(v is not None and pd.notna(v) for v in vals) and len({p.get(fk) for p in items}) == 1
        row[key] = sum(vals) if ok else None
    _refresh_value(row)
    return row
