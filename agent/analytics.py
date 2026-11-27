"""The analyst's toolkit (phase 5b step 2, D92, D95): measures computed by our code from the answer's own figures, never
by the model. Each returns None where the measure means nothing (growth from a loss, P/E on near-zero earnings, a
ratio over a negative denominator), so the writer says "n/m" or leaves it out instead of printing a misleading number.

Inputs are plain numbers or (year, value) pairs, so every function is testable on its own; the templates fetch the
figures (agent/templates.py) and pass them in. The ratios of pipeline/measures.py stay where they are: these are the
measures that need more than one year, more than one company, or a split into parts.
"""

from __future__ import annotations

import math
from statistics import median

Points = list[tuple[str, float | None]]


def _ok(*xs) -> bool:
    return all(x is not None and not (isinstance(x, float) and math.isnan(x)) for x in xs)


def growth(v0: float | None, v1: float | None) -> float | None:
    """Change from v0 to v1 as a fraction; only between two positive figures (from a loss it means nothing)."""
    return v1 / v0 - 1 if _ok(v0, v1) and v0 > 0 and v1 > 0 else None


def yoy(points: Points) -> Points:
    """Year-on-year growth for each year after the first (None where it means nothing)."""
    return [(points[i][0], growth(points[i - 1][1], points[i][1])) for i in range(1, len(points))]


def cagr(v0: float | None, v1: float | None, years: float) -> float | None:
    """Average annual growth between two positive figures `years` apart."""
    if not _ok(v0, v1) or v0 <= 0 or v1 <= 0 or years < 1:
        return None
    return (v1 / v0) ** (1 / years) - 1


def indexed(points: Points, base: str | None = None) -> Points:
    """Rebased to 100 at the base year (default: the first year with a positive figure), for fair comparison of
    companies of different size or currency. Years before a positive base, or non-positive values, are None."""
    vals = dict(points)
    if base is None:
        base = next((y for y, v in points if _ok(v) and v > 0), None)
    b = vals.get(base)
    if base is None or not _ok(b) or b <= 0:
        return [(y, None) for y, _ in points]
    return [(y, 100 * v / b if _ok(v) and v > 0 else None) for y, v in points]


def free_cash_flow(ocf: float | None, capex: float | None) -> float | None:
    """Operating cash flow minus capital expenditure (capex is stored as a positive payment)."""
    return ocf - abs(capex) if _ok(ocf, capex) else None


def fcf_margin(ocf: float | None, capex: float | None, revenue: float | None) -> float | None:
    f = free_cash_flow(ocf, capex)
    return f / revenue if _ok(f, revenue) and revenue > 0 else None


def dividend_cover(net_income: float | None, dividends: float | None) -> float | None:
    """How many times the profit covers the dividends paid (only for a profit and a dividend)."""
    if not _ok(net_income, dividends) or dividends <= 0 or net_income <= 0:
        return None
    return net_income / dividends


def dupont(net_income, revenue, total_assets, equity) -> dict | None:
    """Return on equity = net margin x asset turnover x leverage (year-end figures, as the serving ROE). Only with
    positive revenue, assets and equity: a negative equity makes the split meaningless."""
    if not _ok(net_income, revenue, total_assets, equity) or revenue <= 0 or total_assets <= 0 or equity <= 0:
        return None
    m, t, lev = net_income / revenue, revenue / total_assets, total_assets / equity
    return {"net_margin": m, "asset_turnover": t, "leverage": lev, "roe": m * t * lev}


def dupont_drivers(before: dict | None, after: dict | None) -> list[tuple[str, float]] | None:
    """Which part moved return on equity: each part's share of the change in log terms (they add up to 1). Only when
    the margin is positive in both years (a log of a loss does not exist); sorted by size, largest first."""
    if not before or not after or before["net_margin"] <= 0 or after["net_margin"] <= 0:
        return None
    parts = {k: math.log(after[k] / before[k]) for k in ("net_margin", "asset_turnover", "leverage")}
    total = sum(parts.values())
    if abs(total) < 1e-9:
        return None
    return sorted(((k, v / total) for k, v in parts.items()), key=lambda kv: -abs(kv[1]))


def profit_bridge(rev0, rev1, profit0, profit1) -> dict | None:
    """What moved profit from one year to the next, split into the part from sales and the part from the margin:
    profit1 - profit0 = (rev1 - rev0) x margin0 + rev1 x (margin1 - margin0). Exact (the two parts add up)."""
    if not _ok(rev0, rev1, profit0, profit1) or rev0 <= 0 or rev1 <= 0:
        return None
    m0, m1 = profit0 / rev0, profit1 / rev1
    return {"change": profit1 - profit0, "from_sales": (rev1 - rev0) * m0, "from_margin": rev1 * (m1 - m0),
            "margin_before": m0, "margin_after": m1}


def peer_position(value: float | None, peers: list[float | None]) -> dict | None:
    """Where a figure stands among its peers (the peers without it): their median, its rank (1 = highest) and the
    share of peers below it. At least three peers, or the comparison says nothing."""
    p = sorted(v for v in peers if _ok(v))
    if not _ok(value) or len(p) < 3:
        return None
    below = sum(v < value for v in p)
    return {"median": median(p), "rank": 1 + sum(v > value for v in p), "of": len(p) + 1, "share_below": below / len(p),
            "gap_to_median": value - median(p)}


def own_range(points: Points, min_years: int = 5) -> dict | None:
    """The latest figure against its own history (a multiple against its own range): low, high, median and where the
    latest sits (0 = the lowest, 1 = the highest). Needs `min_years` years with a value."""
    vals = [v for _, v in points if _ok(v)]
    if len(vals) < min_years or not _ok(points[-1][1]):
        return None
    lo, hi, last = min(vals), max(vals), points[-1][1]
    return {"low": lo, "high": hi, "median": median(vals), "latest": last,
            "position": None if hi == lo else (last - lo) / (hi - lo)}


def total_return(p0: float | None, p1: float | None, years: float | None = None) -> dict | None:
    """Price return between two split-adjusted prices, and its annual average when the span is a year or more."""
    if not _ok(p0, p1) or p0 <= 0 or p1 <= 0:
        return None
    return {"total": p1 / p0 - 1, "annual": cagr(p0, p1, years) if years and years >= 1 else None}


def drawdown(prices: Points) -> dict | None:
    """The deepest fall from a previous peak, and how far the last price is below its peak."""
    peak, deepest, at, peak_at = None, 0.0, None, None
    for d, p in prices:
        if not _ok(p) or p <= 0:
            continue
        if peak is None or p > peak:
            peak, peak_at = p, d
        fall = p / peak - 1
        if fall < deepest:
            deepest, at = fall, d
    if peak is None:
        return None
    last = next((p for _, p in reversed(prices) if _ok(p) and p > 0), None)
    return {"max_drawdown": deepest, "at": at, "from_peak_now": last / peak - 1, "peak": peak, "peak_at": peak_at}
