"""What an analyst would point out about an answer (agent step 7): observations computed by our code from the
answer's own numbers - the change over the period, the average annual growth, the best and worst year, a swing from
loss to profit, who leads and by how much, where a company stands against its peers, how concentrated a group is.

The writer (agent/agent.py) turns them into a short interpretation; it may only use the numbers written here or in
the table, so the commentary is as exact as the answer. No causes from outside the data, no advice, no forecasts.
"""

import re

import duckdb

from agent import analytics
from agent.templates import money, measure_text
from pipeline.measures import RATIOS


def pct(x) -> str:
    return f"{x:+.1%}"


def pp(x) -> str:
    return f"{x * 100:+.1f} percentage points"


def times(a, b) -> str:
    return f"{a / b:.1f} times"


def facts(a, vals, names: dict, con: duckdb.DuckDBPyConnection | None = None) -> list[str]:
    """Observations about one answer, each a short sentence with its numbers already written as shown."""
    try:
        f = _FACTS.get(a.template)
        return [s for s in (f(a, vals, names, con) if f else []) if s][:6]
    except Exception:                     # noqa: BLE001 - an observation is a bonus: never break the answer for it
        return []


def _series(rows) -> list[tuple[str, float]]:
    return [(k, v) for k, v in rows if v is not None]


def _trend_facts(points: list[tuple[str, float]], fmt, what: str) -> list[str]:
    """Change, average annual growth, best and worst year-on-year moves, peak, loss/profit swings."""
    if len(points) < 2:
        return []
    out = []
    (y0, v0), (y1, v1) = points[0], points[-1]
    n = int(y1[:4]) - int(y0[:4])
    if v0 > 0 and v1 > 0:
        out.append(f"{what} went from {fmt(v0)} in {y0} to {fmt(v1)} in {y1}, {pct(v1 / v0 - 1)} in total"
                   + (f", {pct((v1 / v0) ** (1 / n) - 1)} a year on average" if n > 1 else "") + ".")
    elif (v0 < 0) != (v1 < 0):
        out.append(f"{what} swung from {fmt(v0)} in {y0} to {fmt(v1)} in {y1}.")
    moves = [(points[i][0], points[i][1] / points[i - 1][1] - 1) for i in range(1, len(points))
             if points[i - 1][1] and points[i - 1][1] > 0 and points[i][1] > 0]
    if len(moves) >= 2:
        best, worst = max(moves, key=lambda m: m[1]), min(moves, key=lambda m: m[1])
        # growth, named as growth: "the strongest year 2018, the weakest 2019" was written as amounts, "the weakest
        # being 2019 (EUR 1.1 bn)" over a loss in 2016 (live, 2026-12-04)
        if best[1] > 0:
            out.append(f"Year on year, the largest rise was in {best[0]} ({pct(best[1])}) and the "
                       + (f"smallest rise in {worst[0]} ({pct(worst[1])})." if worst[1] > 0 else
                          f"largest fall in {worst[0]} ({pct(worst[1])})."))
        else:
            out.append(f"Year on year, the smallest fall was in {best[0]} ({pct(best[1])}) and the largest in "
                       f"{worst[0]} ({pct(worst[1])}).")
    out.append(_direction([(points[i][0], points[i][1] - points[i - 1][1]) for i in range(1, len(points))], what))
    peak = max(points, key=lambda p: p[1])
    if peak[0] not in (y1,) and len(points) >= 3:
        out.append(f"The peak was {fmt(peak[1])} in {peak[0]}; the latest year is {pct(v1 / peak[1] - 1)} below it."
                   if peak[1] > 0 and v1 > 0 else "")
    return out


def _direction(steps: list[tuple[str, float]], what: str) -> str:
    """Rose every year, or which years it fell: the writer may not guess direction from sizes of change."""
    if len(steps) < 2:
        return ""
    down = [y for y, d in steps if d < 0]
    if not down:
        return f"{what} rose in every year shown."
    if len(down) == len(steps):
        return f"{what} fell in every year shown."
    return f"{what} fell in {', '.join(down)} and rose or held in the other years."


def _metric_trend(a, vals, names, con):
    p = a.params
    unit = vals.metrics[p["metric"]][2]
    cur = p.get("currency") or "EUR"
    fmt = lambda v: money(v, cur, unit)
    pts = _series(a.rows)
    lab = vals.metrics[p["metric"]][0]
    if len(pts) == 1 and con is not None:      # one year: against the year before
        y = int(pts[0][0])
        prev = con.execute("""SELECT CASE WHEN m.unit_kind = 'shares' THEN f.value * f.split_factor
                                          WHEN m.unit_kind = 'currency_per_share' THEN f.value_eur / f.split_factor
                                          ELSE f.value_eur END FROM figures f JOIN metrics m USING (metric)
                              WHERE f.company_id = ? AND f.metric = ? AND f.fiscal_year = ?""",
                           [p["company"], p["metric"], y - 1]).fetchone()
        if prev and prev[0] and cur == "EUR" and prev[0] > 0 and pts[0][1] > 0:
            return [f"Against {y - 1} ({fmt(prev[0])}), that is {pct(pts[0][1] / prev[0] - 1)}."]
        return []
    out = _trend_facts(pts, fmt, lab)
    if p["metric"] in ("net_income", "operating_income") and con is not None and len(pts) >= 2:
        out.append(_bridge(con, p["company"], p["metric"], lab, int(pts[-2][0]), int(pts[-1][0])))
    if p.get("overlay_ratio"):
        col = RATIOS[p["overlay_ratio"]].label
        if col in a.table:
            vals_ = [v for v in a.table[col] if v != "-"]
            if len(vals_) >= 2:
                change = ""
                if vals_[0].endswith("%") and vals_[-1].endswith("%"):
                    d = (float(vals_[-1].rstrip("%")) - float(vals_[0].rstrip("%"))) / 100
                    change = f" ({pp(d)})"
                out.append(f"{col} moved from {vals_[0]} to {vals_[-1]} over the same years{change}.")
                years = [str(y) for y, v in zip(a.table.iloc[:, 0], a.table[col]) if v != "-"]
                nums = [float(str(v).rstrip("%x").replace(",", "")) for v in vals_]
                if len(years) == len(nums):
                    out.append(_direction([(years[i], nums[i] - nums[i - 1]) for i in range(1, len(nums))], col))
    return out


def _reported(con, cid, metrics, years) -> dict:
    """The company's own reported figures (one currency: ratios and splits need no conversion)."""
    rows = con.execute(f"""SELECT metric, fiscal_year, value FROM figures WHERE company_id = ? AND fiscal_year IN
                           ({", ".join(str(int(y)) for y in years)}) AND metric IN ({", ".join("?" for _ in metrics)})""",
                       [cid, *metrics]).fetchall()
    return {(m, int(y)): v for m, y, v in rows}


def _bridge(con, cid, metric, lab, y0, y1) -> str:
    """What moved profit from y0 to y1: the part from sales (at the old margin) and the part from the margin (D95)."""
    f = _reported(con, cid, ["revenue", metric], [y0, y1])
    b = analytics.profit_bridge(f.get(("revenue", y0)), f.get(("revenue", y1)), f.get((metric, y0)), f.get((metric, y1)))
    base = f.get((metric, y0))
    if not b or not b["change"] or not base:
        return ""
    k = abs(base)                                  # each part as a share of last year's profit: the two add up
    cur = con.execute("SELECT currency FROM figures WHERE company_id = ? AND metric = ? AND fiscal_year = ?",
                      [cid, metric, y1]).fetchone()
    in_cur = f" in {cur[0]} as reported" if cur and cur[0] else " in the reported currency"   # EUR tiles can differ
    return (f"From {y0} to {y1}, {lab.lower()} changed {b['change'] / k:+.1%}{in_cur}: {b['from_sales'] / k:+.1%} from sales "
            f"({f[('revenue', y1)] / f[('revenue', y0)] - 1:+.1%}) and {b['from_margin'] / k:+.1%} from the margin "
            f"({b['margin_before']:.1%} -> {b['margin_after']:.1%}).")


def _dupont_fact(con, cid, name, y0, y1) -> str:
    """Return on equity from y0 to y1 split into margin, asset turnover and leverage: which part moved it."""
    f = _reported(con, cid, ["net_income", "revenue", "total_assets", "total_equity"], [y0, y1])
    d0, d1 = (analytics.dupont(*(f.get((m, y)) for m in ("net_income", "revenue", "total_assets", "total_equity"))) for y in (y0, y1))
    drv = analytics.dupont_drivers(d0, d1)
    if not drv:
        return ""
    words = {"net_margin": "net margin", "asset_turnover": "asset turnover", "leverage": "leverage"}
    k, share = drv[0]
    return (f"{name}'s return on equity went from {d0['roe']:.1%} ({y0}) to {d1['roe']:.1%} ({y1}); the {words[k]} did most "
            f"of it ({d0[k]:.2f} -> {d1[k]:.2f}" + (f", net margin {d0['net_margin']:.1%} -> {d1['net_margin']:.1%}" if k != "net_margin" else "")
            + ").")


def _compare(a, vals, names, con):
    p = a.params
    unit = vals.metrics[p["metric"]][2]
    cur = p.get("currency") or "EUR"
    fmt = lambda v: money(v, cur, unit)
    by = {}
    for k, v in _series(a.rows):
        c, y = k.split("|")
        by.setdefault(c, []).append((y, v))
    last = {c: s[-1][1] for c, s in by.items()}
    out = []
    ranked = sorted(last, key=last.get, reverse=True)
    if len(ranked) >= 2 and last[ranked[1]] > 0:
        out.append(f"{names.get(ranked[0])} leads with {fmt(last[ranked[0]])}, {times(last[ranked[0]], last[ranked[1]])} "
                   f"{names.get(ranked[1])}'s {fmt(last[ranked[1]])}: a gap of {fmt(last[ranked[0]] - last[ranked[1]])}.")
    for c, s in by.items():
        if len(s) >= 2 and s[0][1] > 0 and s[-1][1] > 0:
            out.append(f"{names.get(c)}: {pct(s[-1][1] / s[0][1] - 1)} from {s[0][0]} to {s[-1][0]}.")
    return out


def _ranking(a, vals, names, con):
    p = a.params
    m = p["metric"]
    pts = _series(a.rows)
    if len(pts) < 2:
        return []
    fmt = (lambda v: money(v, p.get("currency") or "EUR", vals.metrics[m][2])) if m in vals.metrics else \
        (lambda v: measure_text(v, vals, m))
    (c1, v1), (c2, v2) = pts[0], pts[1]
    out = []
    if v2 and v1 > 0 and v2 > 0 and vals.unit(m) == "currency":
        out.append(f"{names.get(c1)} is {times(v1, v2)} the size of {names.get(c2)}, the next one.")
    elif vals.unit(m) == "percent":
        out.append(f"{names.get(c1)} leads at {fmt(v1)}; {names.get(pts[-1][0])} is last of those shown at {fmt(pts[-1][1])}.")
    if "Share of the total" in a.table:
        shares = [float(s.strip("%")) / 100 for s in a.table["Share of the total"] if s != "-"]
        if len(shares) >= 3:
            out.append(f"The top 3 together hold {sum(shares[:3]):.1%} of the group's total.")
    return out


def _ratio(a, vals, names, con):
    r = RATIOS[a.params["ratio"]]
    fmt = (lambda v: f"{v:.1%}") if r.percent else (lambda v: f"{v:.2f}x")
    by = {}
    for k, v in _series(a.rows):
        c, y = k.split("|")
        by.setdefault(c, []).append((y, v))
    out = []
    for c, s in by.items():
        if len(s) >= 3:
            out.append(_direction([(s[i][0], s[i][1] - s[i - 1][1]) for i in range(1, len(s))],
                                  f"{names.get(c)}'s {r.label.lower()}"))
        if len(s) >= 2:
            d = s[-1][1] - s[0][1]
            out.append(f"{names.get(c)}'s {r.label.lower()} went from {fmt(s[0][1])} in {s[0][0]} to {fmt(s[-1][1])} in "
                       f"{s[-1][0]} ({pp(d) if r.percent else f'{d:+.2f}x'}).")
    last = {c: s[-1][1] for c, s in by.items()}
    if len(last) >= 2:
        hi, lo = max(last, key=last.get), min(last, key=last.get)
        out.append(f"Highest: {names.get(hi)} ({fmt(last[hi])}); lowest: {names.get(lo)} ({fmt(last[lo])}).")
    if a.params["ratio"] == "roe" and con is not None:
        for c, s in by.items():
            if len(s) >= 2:
                out.append(_dupont_fact(con, c, names.get(c, c), int(s[0][0]), int(s[-1][0])))
    return out


def _growth(a, vals, names, con):
    pts = _series(a.rows)
    out = []
    if len(pts) >= 2:
        out.append(f"The gap between the fastest, {names.get(pts[0][0])} ({pct(pts[0][1])}), and the slowest shown, "
                   f"{names.get(pts[-1][0])} ({pct(pts[-1][1])}), is {pp(pts[0][1] - pts[-1][1])}.")
    out += _currency_effect(a, pts, names, con)
    return out


def _currency_effect(a, pts, names, con) -> list[str]:
    """D95: growth is measured in the reporting currency; the same rate from the EUR figures shows what the exchange
    rate added or took away, named only where it differs by half a point or more."""
    m = re.search(r"(\d{4})-(\d{4})$", a.title or "")
    if con is None or not m or "|" in (pts[0][0] if pts else "|"):
        return []
    frm, to = int(m.group(1)), int(m.group(2))
    yrs = to - frm
    out = []
    for cid, g in pts[:3]:
        r = con.execute("""SELECT max(value_eur) FILTER (WHERE fiscal_year = ?), max(value_eur) FILTER (WHERE fiscal_year = ?),
                                  any_value(currency) FROM figures WHERE company_id = ? AND metric = ?""",
                        [frm, to, cid, a.params["metric"]]).fetchone()
        e0, e1, cur = r
        if not cur or cur == "EUR" or not e0 or not e1 or e0 <= 0 or e1 <= 0:
            continue
        ge = (e1 / e0) ** (1 / yrs) - 1 if yrs > 1 else e1 / e0 - 1
        if abs(ge - g) >= 0.005:
            out.append(f"In euros, {names.get(cid)}'s growth is {pct(ge)} against {pct(g)} in {cur}: the exchange rate "
                       f"{'added' if ge > g else 'took away'} {pp(abs(ge - g))[1:]}.")
    return out


def _mcap_rank(con, cid, names) -> str:
    """D95: where the company's market value today ranks among the companies of its region."""
    if con is None:
        return ""
    r = con.execute("""WITH v AS (SELECT c.company_id, c.market_value, k.region FROM companies c JOIN countries k USING (country)
                                  WHERE c.company_id = c.canonical_id AND c.market_value > 0)
                       SELECT (SELECT count(*) + 1 FROM v x WHERE x.region = v.region AND x.market_value > v.market_value),
                              (SELECT count(*) FROM v x WHERE x.region = v.region), region
                       FROM v WHERE company_id = ?""", [cid]).fetchone()
    if not r:
        return ""
    return f"{names.get(cid, cid)}'s market value today ranks {r[0]:,} of {r[1]:,} companies in {r[2]}."


def _group(a, vals, names, con):
    m = a.params["metric"]
    fmt = lambda v: measure_text(v, vals, m)
    return _trend_facts(_series(a.rows), fmt, f"The group's {a.params.get('stat') or 'total'}")


def _benchmark(a, vals, names, con):
    d = dict(a.rows)
    m = a.params["metric"]
    me = next((v for k, v in a.rows if k not in ("median", "rank")), None)
    med = d.get("median")
    if me is None or med is None:
        return []
    out = []
    rank = d.get("rank")
    total = next((int(str(v).split(" of ")[1]) for v in a.table.iloc[:, 1] if " of " in str(v)), None)
    if rank and total:
        out.append(f"Of the {total - 1} others, {rank - 1} {'is' if rank - 1 == 1 else 'are'} higher and {total - rank} lower.")
    if vals.unit(m) == "percent":
        out.append(f"That is {pp(me - med)} against the peers' median.")
    elif med > 0 and me > 0:
        out.append(f"That is {times(me, med)} the peers' median.")
    return out


def _prices(a, vals, names, con):
    pts = _series(a.rows)
    if not pts:
        return []
    if "|" not in pts[0][0]:
        vs = [v for _, v in pts]
        hi = max(range(len(vs)), key=lambda i: vs[i])
        dd = min((vs[j] / max(vs[:j + 1]) - 1 for j in range(len(vs))), default=0)
        return [f"The highest close was {vs[hi]:,.2f} ({pts[hi][0]}); the deepest fall from a previous high was {pct(dd)}."]
    last = {}
    for k, v in pts:
        last[k.split("|")[0]] = v
    if len(last) >= 2:
        best, worst = max(last, key=last.get), min(last, key=last.get)
        return [f"{names.get(best)} did best (index {last[best]:.0f}), {names.get(worst)} least (index {last[worst]:.0f}): "
                f"a gap of {last[best] - last[worst]:.0f} index points."]
    return []


def _valuation(a, vals, names, con):
    pts = [(k, v) for k, v in _series(a.rows)]
    if not pts:
        return []
    last_year = max(k.split("|")[1] for k, _ in pts)
    pe = {k.split("|")[0]: v for k, v in pts if k.endswith(last_year)}
    out = []
    if len(pe) >= 2:
        hi, lo = max(pe, key=pe.get), min(pe, key=pe.get)
        out.append(f"In {last_year} the market paid {pe[hi]:.1f} times earnings for {names.get(hi)} against {pe[lo]:.1f} for "
                   f"{names.get(lo)}, a difference of {pe[hi] - pe[lo]:.1f}.")
    for cid in list(dict.fromkeys(k.split("|")[0] for k, _ in pts))[:2]:
        out.append(_mcap_rank(con, cid, names))
    return out


SNAPSHOT_TRENDS = ("revenue", "net_income", "operating_cash_flow", "total_equity", "cash")


def _snapshot_years(a, vals) -> list[str]:
    """A snapshot over several years (rows "revenue|2022"): where the main lines went, and in which years they fell,
    so the writer can say "fell" and "swung to a loss" only where our code did (2026-12-04: "Is Ubisoft failing?"
    over five years had no observation, and every direction the writer wrote was refused)."""
    by: dict[str, list] = {}
    for k, v in _series(a.rows):
        if "|" in k:
            m, y = k.split("|", 1)
            by.setdefault(m, []).append((y, v))
    cur = a.params.get("currency") or "EUR"
    out = []
    for m in SNAPSHOT_TRENDS:
        s = sorted(by.get(m, []))
        if len(s) < 2:
            continue
        lab = vals.metrics[m][0] if m in vals.metrics else m.replace("_", " ")
        (y0, v0), (y1, v1) = s[0], s[-1]
        verb = "swung" if (v0 < 0) != (v1 < 0) else "went"
        steps = [(s[i][0], s[i][1] - s[i - 1][1]) for i in range(1, len(s))]
        way = _direction(steps, lab)
        out.append(f"{lab} {verb} from {money(v0, cur)} in {y0} to {money(v1, cur)} in {y1}"
                   + (f"; {way[0].lower() + way[1:]}" if way else "."))
    return out


def _snapshot(a, vals, names, con):
    d = dict(a.rows)
    if any("|" in str(k) for k in d):
        out = _snapshot_years(a, vals)[:5]
        if a.params.get("company"):
            out.append(_mcap_rank(con, a.params["company"], names))
        return out
    out = []
    if d.get("revenue") and d.get("net_income") is not None and d["revenue"] > 0:
        out.append(f"Net margin: {d['net_income'] / d['revenue']:.1%}.")
    if d.get("total_equity") and d.get("total_assets"):
        out.append(f"Equity is {d['total_equity'] / d['total_assets']:.1%} of total assets.")
    fcf = analytics.free_cash_flow(d.get("operating_cash_flow"), d.get("capex"))
    if fcf is not None:
        m = analytics.fcf_margin(d.get("operating_cash_flow"), d.get("capex"), d.get("revenue"))
        out.append(f"Free cash flow (operating cash flow less capex): {money(fcf, 'EUR')}"
                   + (f", {m:.1%} of revenue." if m is not None else "."))
    du = None
    if con is not None and a.params.get("year"):       # a ratio from the reported currency, as ratio_trend's ROE
        y, cid = int(a.params["year"]), a.params["company"]
        f = _reported(con, cid, ["net_income", "revenue", "total_assets", "total_equity"], [y])
        du = analytics.dupont(*(f.get((m, y)) for m in ("net_income", "revenue", "total_assets", "total_equity")))
    if du:
        out.append(f"Return on equity {du['roe']:.1%} = net margin {du['net_margin']:.1%} x asset turnover "
                   f"{du['asset_turnover']:.2f} x leverage {du['leverage']:.2f}.")
    if a.params.get("company"):
        out.append(_mcap_rank(con, a.params["company"], names))
    return out


def _pp_source(d: float) -> str:
    """A change of an indicator published in percent (5.2 = 5.2%): in percentage points."""
    return f"{d:+.1f} percentage points"


def _macro(a, vals, names, con):
    """An economy's indicator: the change over the years shown, the latest year against the period's average, and
    which area is highest and lowest in the latest year. Rates change in percentage points, amounts in percent."""
    name, unit = vals.indicators[a.params["indicator"]]
    by = {}
    for k, v in _series(a.rows):
        area, y = k.split("|")
        by.setdefault(area, []).append((y, v))
    out = []
    for area, s in by.items():
        an = vals.areas.get(area, area)
        if len(s) < 2:
            continue
        (y0, v0), (y1, v1) = s[0], s[-1]
        avg = sum(v for _, v in s) / len(s)
        if unit == "%":
            out.append(f"{an}: {v0:.1f}% in {y0}, {v1:.1f}% in {y1} ({_pp_source(v1 - v0)}); the average over these "
                       f"years was {avg:.1f}%.")
            lo, hi = min(s, key=lambda p: p[1]), max(s, key=lambda p: p[1])
            if len(s) >= 4 and lo[0] not in (y0, y1):
                out.append(f"{an}'s lowest year was {lo[0]} ({lo[1]:.1f}%), its highest {hi[0]} ({hi[1]:.1f}%).")
        else:
            g = analytics.cagr(v0, v1, int(y1) - int(y0))
            out.append(f"{an}: {pct(v1 / v0 - 1)} from {y0} to {y1}" + (f", {pct(g)} a year on average." if g is not None
                                                                         and int(y1) - int(y0) > 1 else ".")
                       if v0 > 0 and v1 > 0 else "")
    last = {area: s[-1] for area, s in by.items()}
    if len(last) >= 2 and len({y for y, _ in last.values()}) == 1:
        hi, lo = max(last, key=lambda k: last[k][1]), min(last, key=lambda k: last[k][1])
        out.append(f"Highest in {last[hi][0]}: {vals.areas.get(hi, hi)}; lowest: {vals.areas.get(lo, lo)}.")
    return out


def _company_macro(a, vals, names, con):
    """The company's change beside the economy's: average growth, and in how many years the two moved the same way
    (a count, never a cause: the answer's note says so)."""
    cid, area = a.params["company"], a.params["area"]
    comp = [(k.split("|")[1], v) for k, v in _series(a.rows) if k.startswith(cid + "|")]
    mac = dict((k.split("|")[1], v) for k, v in _series(a.rows) if k.startswith(area + "|"))
    out = []
    if len(comp) >= 2 and a.params["measure"] not in RATIOS:
        (y0, v0), (y1, v1) = comp[0], comp[-1]
        g = analytics.cagr(v0, v1, int(y1) - int(y0))
        if g is not None:
            out.append(f"{names.get(cid)}'s {a.params['measure'].replace('_', ' ')} grew {pct(g)} a year on average "
                       f"from {y0} to {y1}.")
    both = [(y, v) for y, v in comp if y in mac]
    steps = [(both[i][1] - both[i - 1][1], mac[both[i][0]] - mac[both[i - 1][0]]) for i in range(1, len(both))]
    if len(steps) >= 3:
        same = sum((c > 0) == (m > 0) for c, m in steps if c and m)
        out.append(f"In {same} of {len(steps)} years the two moved in the same direction.")
    return out


_FACTS = {"metric_trend": _metric_trend, "compare_companies": _compare, "ranking": _ranking, "ratio_trend": _ratio,
          "growth_compare": _growth, "group_trend": _group, "peer_benchmark": _benchmark, "price_history": _prices,
          "valuation": _valuation, "company_snapshot": _snapshot, "macro_trend": _macro,
          "company_vs_macro": _company_macro}
