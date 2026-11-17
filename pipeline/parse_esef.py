"""Turn one filings.xbrl.org JSON report (xBRL-JSON) into a tidy table of numeric facts.

Date convention (docs/data_notes.md): the JSON stamps period boundaries at midnight
AFTER the day, so '2026-01-01T00:00:00' means the end of 31 Dec 2025. Here every end
date and instant becomes the real calendar day ('2025-12-31'); starts stay as they are.

Columns: concept, period_type ('instant'|'duration'), start, end, unit, value, decimals,
dimensional (True if the fact has extra dimensions, e.g. a segment breakdown).
"""

from datetime import date, datetime, timedelta

import pandas as pd

CORE_KEYS = {"concept", "entity", "period", "unit", "language"}


def _day(stamp: str, is_end: bool) -> date:
    dt = datetime.fromisoformat(stamp)
    d = dt.date()
    if is_end and dt.time() == datetime.min.time() and "T" in stamp:
        d -= timedelta(days=1)          # midnight after the day -> the day itself
    return d


def parse_period(period: str) -> tuple[str, date | None, date]:
    if "/" in period:
        a, b = period.split("/")
        return "duration", _day(a, is_end=False), _day(b, is_end=True)
    return "instant", None, _day(period, is_end=True)


def facts_frame(doc: dict) -> pd.DataFrame:
    rows = []
    for f in doc.get("facts", {}).values():
        dims = f.get("dimensions", {})
        unit = dims.get("unit")
        if unit is None or "period" not in dims:
            continue                                    # text facts have no unit: not numbers
        try:
            value = float(f.get("value"))
        except (TypeError, ValueError):
            continue
        ptype, start, end = parse_period(dims["period"])
        rows.append({"concept": dims["concept"], "period_type": ptype, "start": start, "end": end,
                     "unit": unit, "value": value, "decimals": f.get("decimals"),
                     "dimensional": bool(set(dims) - CORE_KEYS)})
    return pd.DataFrame(rows, columns=["concept", "period_type", "start", "end", "unit", "value", "decimals", "dimensional"])
