"""Follow-up suggestions after an answer (agent step 7): 2-3 natural next questions, written by our code from the
answer's template and parameters - no model call, so they cost no quota. Each is a question the router routes like
any other, phrased the way a person would ask it.
"""

from agent.templates import label

MAX = 3


def follow_ups(reply, names: dict, vals) -> list[str]:
    a = reply.answer
    if reply.kind != "answer" or a is None:
        return []
    p, t = a.params, a.template
    one = p.get("company") or ((p.get("companies") or [None])[0] if len(p.get("companies") or []) == 1 else None)
    name = names.get(one, "") if one else ""
    many = [names.get(c, c) for c in p.get("companies") or []]
    m = p.get("metric")
    lab = label(vals, m).lower() if m and (m in vals.metrics or m in _measures()) else ""
    year = p.get("to_year") or p.get("year")
    out: list[str] = []
    if t == "metric_trend" and name:
        if not p.get("overlay_ratio") and m in ("revenue", "net_income", "operating_income"):
            out.append(f"{name}'s net margin over time")
        out.append(f"How does {name}'s {lab} compare with its sector?")
        out.append(f"Where does {name}'s {year} {lab} come from?" if year else f"{name}'s figures")
    elif t == "company_snapshot" and name:
        out += [f"{name}'s revenue over the last 10 years", f"{name}'s P/E and dividend yield", f"{name}'s share price since 2020"]
    elif t == "compare_companies" and many:
        joined = " and ".join(many)
        since = (year or 2025) - 5
        out += [f"Net margins of {joined}", f"Which grew {lab} fastest since {since}: {joined}?" if lab else "",
                f"P/E of {joined}"]
    elif t == "ratio_trend" and many:
        out += [f"Revenue of {' and '.join(many)}"] + ([f"How does {many[0]}'s {label(vals, p['ratio']).lower()} compare "
                                                       f"with its sector?"] if len(many) == 1 else [])
    elif t == "ranking":
        group = _group(p, vals)
        top = [names.get(k, k) for k, _ in reply.rows[:3] if k in names]
        if len(top) >= 2:
            out.append(f"P/E and dividend yield of {', '.join(top[:-1])} and {top[-1]}")
        if m and vals.unit(m) == "currency" and not p.get("show_share") and m != "market_value":
            out.append(f"What share of the total {lab} of {group} does each hold?")
        if year:
            out.append(f"The same ranking for {year - 1}")
        if m != "market_value":
            out.append(f"Total {lab} of {group} over the last 5 years" if vals.unit(m) == "currency"
                       else f"Median {lab} of {group} over the last 5 years")
    elif t == "peer_benchmark" and name:
        out += [f"{name}'s {lab} over time", f"Top 10 {_group(p, vals)} by {lab}"]
    elif t == "valuation" and many:
        out += [f"{many[0]}'s share price since 2020", f"Net income of {' and '.join(many)}" if len(many) > 1 else
                f"How does {many[0]}'s P/E compare with its sector?"]
    elif t == "price_history" and many:
        out += [f"P/E of {' and '.join(many)}", f"Revenue of {' and '.join(many)}"]
    elif t == "group_trend":
        out.append(f"Top 10 {_group(p, vals)} by {lab}")
    elif t == "screen":
        out.append("The same screen for the year before")
    elif t == "coverage" and p.get("country"):
        out.append(f"Top 10 companies in {_place(p['country'])} by revenue")
    return [q for q in dict.fromkeys(out) if q][:MAX]


def _measures():
    from pipeline.measures import MARKET, RATIOS
    return set(RATIOS) | set(MARKET)


def _group(p: dict, vals) -> str:
    what = (p["sector"].lower() + " " if p.get("sector") else "") + ("banks" if p.get("banks") else "companies")
    where = _place(p["country"]) if p.get("country") else p.get("region")
    return what + (f" in {where}" if where else "")


def _place(code: str) -> str:
    """A country code as the name our resolver reads back ('GR' -> 'Greece', 'US' -> 'the United States')."""
    from agent.entities import DEMONYMS
    names = DEMONYMS.get(code)
    if not names:
        return code
    n = names[0] if code != "US" else "united states"
    return ("the " if n.startswith(("united", "netherlands")) else "") + n.title().replace("The ", "the ")
