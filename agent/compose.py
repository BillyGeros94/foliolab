"""The answer composer (phase 5b step 4, D92): which blocks an answer shows and in what order, chosen by the question's
template and the data's shape, never one fixed shape. Blocks: figure tiles (one to four key numbers, each with its
change), the chart, the table, the commentary (the writer's text, above), the data notes, the follow-ups (below).

  one figure            tiles only (a chart of one bar says nothing)
  a trend               tiles (latest, change on the year, average growth), the chart first, the table behind it
  a comparison          one tile per company or area, the chart first
  a ranking or a screen the table first (what the reader scans), the chart behind it
  a benchmark           the company, the peers' median and its rank as tiles

Every number on a tile comes from the answer's own rows, formatted by the templates' functions; nothing is computed
that the answer does not already hold, except a change between two of its own numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from agent import analytics
from agent.templates import macro_value, measure_text, money, ratio_text
from pipeline.measures import RATIOS

MAX_TILES = 4


@dataclass
class Tile:
    label: str
    value: str
    change: str = ""          # "+4.2% on 2024", "+1.3 pp since 2015", "rank 3 of 41"
    direction: int = 0        # +1 up, -1 down, 0 none: the app colours only the arrow, never the number


@dataclass
class Layout:
    tiles: list = field(default_factory=list)
    lead: str = "chart"       # the first tab: 'chart', 'table', or 'tiles' (no chart, no table: a single figure)
    show_chart: bool = True


def _pct(x: float) -> str:
    return f"{x:+.1%}"


def _dir(x) -> int:
    return 0 if x is None or x == 0 else (1 if x > 0 else -1)


def _split(rows) -> dict:
    """'key|year' rows into {key: [(year, value)]} in order."""
    by: dict = {}
    for k, v in rows:
        if v is None or "|" not in str(k):
            continue
        key, y = str(k).rsplit("|", 1)
        by.setdefault(key, []).append((y, v))
    return by


def _trend_tiles(label: str, pts, fmt) -> list[Tile]:
    """Latest value with its change on the year before; the average annual growth over the years shown."""
    pts = [(y, v) for y, v in pts if v is not None]
    if not pts:
        return []
    (y1, v1) = pts[-1]
    out = []
    if len(pts) >= 2:
        g = analytics.growth(pts[-2][1], v1)
        out.append(Tile(f"{label}, {y1}", fmt(v1), f"{_pct(g)} on {pts[-2][0]}" if g is not None else "", _dir(g)))
    else:
        out.append(Tile(f"{label}, {y1}", fmt(v1)))
    if len(pts) >= 3:
        n = int(str(y1)[:4]) - int(str(pts[0][0])[:4])
        c = analytics.cagr(pts[0][1], v1, n)
        if c is not None:
            out.append(Tile(f"Average growth, {pts[0][0]}-{y1}", _pct(c) + " a year", "", _dir(c)))
    return out


def layout(a, vals, names: dict, lang: str = "en") -> Layout:
    """The blocks for one answer (an Answer of agent.templates); lang 'el' writes the tiles in Greek (agent/i18n.py)."""
    t, p, rows = a.template, a.params, a.rows
    try:
        f = _BUILD.get(t)
        lay = f(a, p, rows, vals, names) if f else Layout()
    except Exception:                     # noqa: BLE001 - tiles are a bonus: never break the answer for them
        lay = Layout()
    lay.tiles = lay.tiles[:MAX_TILES]
    # a change that rounds to zero has no sign and no arrow (2026-11-30 sweep: "-0.0 pp since 2018")
    from agent.templates import nozero
    flat = re.compile(r"^[+−-]?0(?:\.0+)?(?:%| pp)?(?:\s|$)")
    lay.tiles = [Tile(x.label, nozero(x.value), nozero(x.change),
                      0 if flat.match(nozero(x.change).lstrip("+")) else x.direction) for x in lay.tiles]
    if lang == "el":
        from agent import i18n
        lay.tiles = [Tile(i18n.label(x.label, "el"), i18n.greek_number(x.value), i18n.greek_number(x.change), x.direction)
                     for x in lay.tiles]
    if a.chart is None:
        lay.show_chart = False
        if lay.lead == "chart":
            lay.lead = "table" if not a.table.empty else "tiles"
    return lay


def _metric_trend(a, p, rows, vals, names):
    unit = vals.metrics[p["metric"]][2]
    cur = p.get("currency") or "EUR"
    pts = [(k, v) for k, v in rows]
    lab = vals.metrics[p["metric"]][0]
    tiles = _trend_tiles(lab, pts, lambda v: money(v, cur, unit))
    if len(pts) == 1:
        return Layout(tiles=tiles, lead="tiles", show_chart=False)
    return Layout(tiles=tiles, lead="chart")


def _per_key(a, p, rows, vals, names, fmt, label_of, pp_change: bool = False, pp_scale: float = 100.0):
    """One tile per company or area: its latest value and its change since the first year shown. A change of a rate is
    in percentage points: pp_scale 100 for our ratios (0.10 = 10%), 1 for macro rates (the source's 2.3 = 2.3%)."""
    tiles = []
    for key, s in _split(rows).items():
        (y0, v0), (y1, v1) = s[0], s[-1]
        if len(s) >= 2:
            if pp_change:
                d = v1 - v0
                ch, di = f"{d * pp_scale:+.1f} pp since {y0}", _dir(d)
            else:
                g = analytics.growth(v0, v1)
                ch, di = (f"{_pct(g)} since {y0}" if g is not None else ""), _dir(g)
        else:
            ch, di = "", 0
        tiles.append(Tile(f"{label_of(key)}, {y1}", fmt(v1), ch, di))
    return tiles


def _compare(a, p, rows, vals, names):
    unit = vals.metrics[p["metric"]][2]
    cur = p.get("currency") or "EUR"
    tiles = _per_key(a, p, rows, vals, names, lambda v: money(v, cur, unit), lambda c: names.get(c, c))
    return Layout(tiles=tiles if len(tiles) <= MAX_TILES else [], lead="chart")


def _ratio(a, p, rows, vals, names):
    r = RATIOS[p["ratio"]]
    tiles = _per_key(a, p, rows, vals, names, lambda v: ratio_text(v, p["ratio"]), lambda c: names.get(c, c),
                     pp_change=r.percent)
    return Layout(tiles=tiles if len(tiles) <= MAX_TILES else [], lead="chart")


def _macro(a, p, rows, vals, names):
    unit = vals.indicators[p["indicator"]][1]
    tiles = _per_key(a, p, rows, vals, names, lambda v: macro_value(v, unit), lambda k: vals.areas.get(k, k),
                     pp_change=unit == "%", pp_scale=1.0)
    return Layout(tiles=tiles if len(tiles) <= MAX_TILES else [], lead="chart")


def _company_macro(a, p, rows, vals, names):
    """The company's latest figure and the economy's for the same year, as the table writes them (the company's in its
    reported currency)."""
    by = _split(rows)
    cid, area = p["company"], p["area"]
    if cid not in by or a.table.empty:
        return Layout(lead="chart")
    y = by[cid][-1][0]
    row = a.table[a.table.Year == y]
    if row.empty:
        return Layout(lead="chart")
    company_col, macro_col = a.table.columns[1], a.table.columns[2]
    tiles = [Tile(f"{company_col}, {y}", row[company_col].iloc[0])]
    if row[macro_col].iloc[0] != "-":
        tiles.append(Tile(f"{macro_col}, {y}", row[macro_col].iloc[0]))
    return Layout(tiles=tiles, lead="chart")


def _benchmark(a, p, rows, vals, names):
    d = dict(rows)
    m = p["metric"]
    me = next((v for k, v in rows if k not in ("median", "rank")), None)
    cid = next((k for k, _ in rows if k not in ("median", "rank")), None)
    tiles = []
    if me is not None:
        tiles.append(Tile(names.get(cid, cid), measure_text(me, vals, m)))
    if d.get("median") is not None:
        tiles.append(Tile("Peers' median", measure_text(d["median"], vals, m)))
    total = next((str(v).split(" of ")[1] for v in a.table.iloc[:, 1] if " of " in str(v)), None) if not a.table.empty else None
    if d.get("rank"):
        tiles.append(Tile("Rank", f"{int(d['rank'])}" + (f" of {total}" if total else "")))
    return Layout(tiles=tiles, lead="chart")


def _snapshot(a, p, rows, vals, names):
    d = {k: v for k, v in rows if "|" not in str(k)}
    tiles = []
    for m in ("revenue", "net_income", "total_assets"):
        if d.get(m) is not None and m in vals.metrics:
            # the answer's currency (2026-11-30 sweep: yen amounts labelled "EUR 160.5 tn")
            tiles.append(Tile(vals.metrics[m][0], money(d[m], p.get("currency") or "EUR")))
    if d.get("revenue") and d.get("net_income") is not None and d["revenue"] > 0:
        tiles.append(Tile("Net margin", f"{d['net_income'] / d['revenue']:.1%}"))
    # D95: the common-size chart (the year's lines as % of revenue) beside the table; the table still leads
    return Layout(tiles=tiles, lead="table", show_chart=a.chart is not None)


def _table_first(a, p, rows, vals, names):
    return Layout(lead="table")


def _valuation(a, p, rows, vals, names):
    by = _split(rows)
    tiles = [Tile(f"P/E {names.get(c, c)}, {s[-1][0]}", f"{s[-1][1]:.1f}" if s[-1][1] is not None else "n/m")
             for c, s in by.items()]
    return Layout(tiles=tiles if len(tiles) <= MAX_TILES else [], lead="table")


_BUILD = {"metric_trend": _metric_trend, "compare_companies": _compare, "ratio_trend": _ratio, "macro_trend": _macro,
          "company_vs_macro": _company_macro, "peer_benchmark": _benchmark, "company_snapshot": _snapshot,
          "ranking": _table_first, "screen": _table_first, "coverage": _table_first, "filing_source": _table_first,
          "valuation": _valuation}
