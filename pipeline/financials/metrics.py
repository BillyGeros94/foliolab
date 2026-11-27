"""The standard metrics of one company, year by year, before the corrections.

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import pandas as pd

from pipeline.financials.common import (BALANCE, DISCONTINUED, NCI_INCOME, PART_SUMS, PART_SUM_CONCEPTS,
                                        RECONCILE_CONCEPTS, REVENUE_PARTS, currency_of, log, unit_kind)
from pipeline.financials.tags import (_choose, _part_as_printed, eps_unit_slips, filing_currencies, part_sum,
                                      per_share_label_copies, pick, relabel_foreign_unit, reporting_currency,
                                      revenue_not_a_fragment, statements_years_only)
from pipeline.financials.balance import assets_equal_to_equity, net_income_after_minorities, reconcile_balance


EARLY_JANUARY = 7     # a 52/53-week year ending on 1-7 January is named after the year before (Marriott: fiscal 2009 ended 1 Jan 2010)


def fiscal_year_of(end) -> int:
    """The fiscal year's name: the calendar year it ends in, except a year ending in the first days of January
    (52/53-week calendars), which companies name after the year before - else two years share one name."""
    return end.year - 1 if end.month == 1 and end.day <= EARLY_JANUARY else end.year


def company_metrics(facts: pd.DataFrame, fiscal_ends: list, mmap: pd.DataFrame, defs: pd.DataFrame, is_bank: bool) -> list[dict]:
    out = []
    needed = set(mmap.concept) | set(REVENUE_PARTS) | {"CurrentAssets", "NoncurrentAssets"} | RECONCILE_CONCEPTS | BALANCE | set(NCI_INCOME.concept)         | PART_SUM_CONCEPTS
    facts = facts[facts.concept.isin(needed) & facts.end.isin(fiscal_ends)]      # filter once: much faster
    facts = statements_years_only(facts, fiscal_ends)
    facts = eps_unit_slips(facts)
    facts = per_share_label_copies(facts)
    by_end = dict(tuple(facts.groupby("end")))
    # candidates for every metric at once (one merge per company instead of one per metric and year)
    kinds = {u: unit_kind(u) for u in facts.unit.unique()}
    days = (pd.to_datetime(facts.end) - pd.to_datetime(facts.start)).dt.days
    period = pd.Series(None, index=facts.index, dtype=object)
    period[facts.period_type == "instant"] = "stock"
    period[(facts.period_type == "duration") & days.between(350, 380)] = "flow"
    cand = facts.assign(kind=period, ukind=facts.unit.map(kinds)).dropna(subset=["kind"])
    cand = cand.merge(mmap[["metric", "taxonomy", "concept", "priority"]], on=["taxonomy", "concept"])
    by_metric = dict(tuple(cand.groupby(["end", "metric", "kind", "ukind"])))
    empty = cand.iloc[0:0]
    for end in fiscal_ends:
        facts_end = by_end.get(end, facts.iloc[0:0])
        got = {}
        cur, used = reporting_currency(facts_end, end)
        by_filing = filing_currencies(facts_end)
        for d in defs.itertuples():
            if d.applies_to == "banks" and not is_bank:
                continue
            if d.applies_to == "non-banks" and is_bank:
                continue
            c = by_metric.get((end, d.metric, d.kind, d.unit_kind), empty)
            if is_bank and d.metric == "cash" and len(c):
                c = c[c.concept != "Cash"]          # a bank's 'Cash' is notes and coins, not its cash (BCP: 0.6bn of 6.5bn)
            if cur and len(c):
                # D32: amounts only in the year's reporting currency - never a convenience translation,
                # never a later report's restatement in a new currency (one row, one currency);
                # per-share figures may fall back (a mislabelled unit is relabelled below)
                own = c[c.unit.map(currency_of) == cur]
                c = own if (len(own) or d.unit_kind == "currency") else c
            r = _choose(c, end)
            if r and d.metric == "revenue":
                r = revenue_not_a_fragment(r, c, end)
            if r:
                relabel_foreign_unit(r, cur, used, by_filing)
                got[d.metric] = r
        # derived values, only when the reported one is missing
        same = lambda a, b: a and b and a["unit"] == b["unit"]
        assets_equal_to_equity(got, facts_end, end)
        net_income_after_minorities(got, facts_end, end)
        if "total_assets" in got and not got["total_assets"]["derived"]:
            reconcile_balance(got, facts_end, end)
        if "total_assets" not in got:
            parts = [pick(facts_end, pd.DataFrame([{"taxonomy": "ifrs-full", "concept": c, "priority": 1}]), end, "stock", "currency")
                     for c in ("CurrentAssets", "NoncurrentAssets")]
            if all(parts) and same(*parts):
                got["total_assets"] = part_sum(parts)            # per report, so one report's balance sheet can be kept (D38)
        if "total_liabilities" not in got and same(got.get("total_assets"), got.get("total_equity")):
            a, e = got["total_assets"], got["total_equity"]
            got["total_liabilities"] = part_sum([a, {**e, **{k: (-e[k] if e.get(k) is not None and pd.notna(e.get(k)) else e.get(k))
                                                           for k in ("value", "value_reported", "value_latest")}}])
            got["total_liabilities"]["concept"] = "derived:total_assets-total_equity"
        for metric, ways in PART_SUMS.items():
            if metric in got or not any(d.metric == metric and not (d.applies_to == "banks" and not is_bank) for d in defs.itertuples()):
                continue
            ukind = "currency_per_share" if metric.startswith("eps") else "currency"
            for tax, main, req, opt in ways:
                one = lambda c: pick(facts_end, pd.DataFrame([{"taxonomy": tax, "concept": c, "priority": 1}]), end, "flow", ukind)
                m0 = one(main)
                if not m0:
                    continue
                parts = [one(c) for c in req]
                if not all(parts) or any(p["unit"] != m0["unit"] for p in parts):
                    continue
                extra = [p for p in (one(c) for c in opt) if p and p["unit"] == m0["unit"]]
                if opt and not extra and "Continuing" in main:
                    disc = pick(facts_end, pd.DataFrame([{"taxonomy": tax, "concept": DISCONTINUED[tax], "priority": 1}]), end, "flow", "currency")
                    if disc and disc["value"]:
                        continue                       # discontinued operations without their own figure: no total
                items = [m0, *parts, *extra]
                if metric.startswith("eps"):
                    items = [_part_as_printed(p, end) for p in items]
                row = part_sum(items)
                if ukind == "currency_per_share":
                    relabel_foreign_unit(row, cur, used, by_filing)
                    if cur and currency_of(row["unit"]) != cur:
                        continue                       # EPS printed only in another currency (Astarta: EUR, statements in UAH)
                got[metric] = row
                break
        if "revenue" not in got and not is_bank:
            parts = [pick(facts_end, pd.DataFrame([{"taxonomy": "ifrs-full", "concept": c, "priority": 1}]), end, "flow", "currency")
                     for c in REVENUE_PARTS]
            parts = [p for p in parts if p]
            if parts and len({p["unit"] for p in parts}) == 1 and any(p["concept"].endswith(("Goods", "Services")) for p in parts):
                got["revenue"] = part_sum(parts)
        if "total_assets" in got and got["total_assets"]["value"] == 0:
            log.info("skipping %s: total assets 0 (a shell company year, e.g. before a merger)", end)
            continue
        for metric in [m for m, r in got.items() if cur and unit_kind(r["unit"]) == "currency" and currency_of(r["unit"]) != cur]:
            log.info("%s %s dropped: %s while the year's report is in %s (D32: one currency per year)",
                     end, metric, got[metric]["unit"], cur)
            del got[metric]
        for metric, r in got.items():
            out.append({"fiscal_year_end": end, "fiscal_year": fiscal_year_of(end), "metric": metric, **r})
    for r in out:
        r.setdefault("correction", "")
    return out
