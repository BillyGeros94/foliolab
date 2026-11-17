"""Which dimensional ESEF facts are really the company's own statements (D44).

Every reader of European facts works on the non-dimensional ones (the consolidated statements).
Two kinds of report tag their primary statements with a dimension instead:

1. A company without subsidiaries files only its own (separate) statements, and some tag every
   figure ConsolidatedAndSeparateFinancialStatementsAxis = SeparateMember (FluoGuide 2023-25,
   Brondby IF, RTX, Strategic Investments). When a report has almost no non-dimensional facts
   (under 5%), facts whose only dimension is SeparateMember are its statements.
2. A filer puts a stray dimension on everything (FNM 2021-24: every fact carries
   CategoriesOfRelatedPartiesAxis = ParentMember). Reviewed cases are listed in
   reference/esef_dimension_defaults.csv (lei, axis, member, reason); that axis-member pair is
   ignored for the company.

The facts on disk stay as filed; this only decides what readers treat as non-dimensional.
"""

import json

import pandas as pd

from pipeline import paths

DEFAULTS = paths.ESEF_DIMENSION_DEFAULTS
SEPARATE = ("ifrs-full:ConsolidatedAndSeparateFinancialStatementsAxis", "ifrs-full:SeparateMember")
_DEFAULTS = pd.read_csv(DEFAULTS, dtype=str) if DEFAULTS.exists() else pd.DataFrame(columns=["lei", "axis", "member"])


def own_statements(facts: pd.DataFrame, lei: str | None = None, defaults: pd.DataFrame | None = None) -> pd.DataFrame:
    """The facts with `dimensions` set to "" wherever the dimension only marks the company's own
    statements (rules 1 and 2 above). Other dimensional facts are returned unchanged."""
    if "dimensions" not in facts or facts.empty:
        return facts
    dims = facts.dimensions.fillna("")
    ignore, balance_only = set(), set()
    d = _DEFAULTS if defaults is None else defaults
    if lei is not None and len(d):
        mine = d[d.lei == lei]
        only = mine.instants_only.fillna("").astype(str).str.lower().isin(["1", "true", "yes"]) if "instants_only" in mine else pd.Series(False, index=mine.index)
        ignore |= {(a, m) for a, m in zip(mine.axis[~only], mine.member[~only])}
        # a member that means "the whole" only on the balance sheet: Quest's continuing-and-discontinued
        # aggregate is the total there, but differs from the continuing-only income lines
        balance_only |= {(a, m) for a, m in zip(mine.axis[only], mine.member[only])}
    if (dims == "").mean() < 0.05:
        ignore.add(SEPARATE)
    if not ignore and not balance_only:
        return facts

    def strip(s: str, extra: set) -> str:
        if not s:
            return s
        try:
            parts = json.loads(s)
        except ValueError:
            return s
        kept = {a: m for a, m in parts.items() if (a, m) not in ignore and (a, m) not in extra}
        return "" if not kept else (s if len(kept) == len(parts) else json.dumps(kept))

    if "period_type" in facts:
        instant = facts.period_type.fillna("").eq("instant")
    elif "start" in facts:
        instant = facts.start.isna()
    else:
        instant = pd.Series(False, index=facts.index)       # cannot tell: balance-only defaults not applied
    out = [strip(s, balance_only if i else set()) for s, i in zip(dims, instant)]
    return facts.assign(dimensions=pd.Series(out, index=facts.index, dtype=object))
