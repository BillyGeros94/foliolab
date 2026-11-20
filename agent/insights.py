"""What an analyst would point out about an answer (agent step 7): observations computed by our code from the
answer's own numbers - the change over the period, the average annual growth, the best and worst year, a swing from
loss to profit, who leads and by how much, where a company stands against its peers, how concentrated a group is.

The writer (agent/agent.py) turns them into a short interpretation; it may only use the numbers written here or in
the table, so the commentary is as exact as the answer. No causes from outside the data, no advice, no forecasts.
"""

import duckdb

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
        out.append(f"The strongest year was {best[0]} ({pct(best[1])}), the weakest {worst[0]} ({pct(worst[1])}"
                   + (", still growth)." if worst[1] > 0 else ")."))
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
                   f"{names.get(ranked[1])}'s {fmt(last[ranked[1]])}.")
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
    return out


def _growth(a, vals, names, con):
    pts = _series(a.rows)
    if len(pts) >= 2:
        return [f"The gap between the fastest, {names.get(pts[0][0])} ({pct(pts[0][1])}), and the slowest shown, "
                f"{names.get(pts[-1][0])} ({pct(pts[-1][1])}), is {pp(pts[0][1] - pts[-1][1])}."]
    return []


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
    if len(pe) >= 2:
        hi, lo = max(pe, key=pe.get), min(pe, key=pe.get)
        return [f"In {last_year} the market paid {pe[hi]:.1f} times earnings for {names.get(hi)} against {pe[lo]:.1f} for "
                f"{names.get(lo)}, a difference of {pe[hi] - pe[lo]:.1f}."]
    return []


def _snapshot(a, vals, names, con):
    d = dict(a.rows)
    out = []
    if d.get("revenue") and d.get("net_income") is not None and d["revenue"] > 0:
        out.append(f"Net margin: {d['net_income'] / d['revenue']:.1%}.")
    if d.get("total_equity") and d.get("total_assets"):
        out.append(f"Equity is {d['total_equity'] / d['total_assets']:.1%} of total assets.")
    return out


_FACTS = {"metric_trend": _metric_trend, "compare_companies": _compare, "ranking": _ranking, "ratio_trend": _ratio,
          "growth_compare": _growth, "group_trend": _group, "peer_benchmark": _benchmark, "price_history": _prices,
          "valuation": _valuation, "company_snapshot": _snapshot}
