"""Follow-up suggestions after an answer (agent step 7): 2-3 natural next questions, written by our code from the
answer's template and parameters - no model call, so they cost no quota. Each is a question the router routes like
any other, phrased the way a person would ask it.
"""

import re

from agent.templates import label

MAX = 3


def follow_ups(reply, names: dict, vals, lang: str = "en") -> list[str]:
    """2-3 next questions; lang 'el': in Greek (phase 5b step 8), for the templates a Greek reader meets most."""
    if lang == "el":                    # a Greek answer never gets English suggestions (2026-11-29): none rather than English
        return _greek(reply, names, vals)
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
    elif t == "custom_query":                       # level 2: the same query a year earlier (one call, no router)
        ys = sorted({int(y) for y in re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", p.get("sql") or "")})
        if len(ys) == 1:
            out.append(f"And in {ys[0] - 1}?")
    elif t == "macro_trend":
        areas = [vals.areas.get(x, x) for x in p.get("areas") or []]
        where = " and ".join(areas)
        for other in _OTHER_INDICATORS.get(p.get("indicator"), [])[:2]:
            out.append(f"{other} in {where}")
        if len(p.get("areas") or []) == 1 and p["areas"][0] in vals.countries:
            out.append(f"Top 10 companies in {_place(p['areas'][0])} by revenue")
    elif t == "company_vs_macro" and name:
        code = p.get("area")
        area = _place(code) if code in vals.countries else vals.areas.get(code, "")
        out.append(f"{name}'s revenue over the last 10 years")
        for other in _OTHER_INDICATORS.get(p.get("indicator"), [])[:1]:
            out.append(f"{name}'s net income against {other.lower()} in {area}")
        if p.get("area") != "XC":
            out.append(f"{_OTHER_NAME.get(p.get('indicator'), 'GDP growth')} in {area} and the euro area")
    return [q for q in dict.fromkeys(out) if q][:MAX]


# the next indicators to look at, written as the resolver reads them back (agent/entities.py INDICATOR_WORDS)
_OTHER_INDICATORS = {"gdp_growth": ["Inflation", "Unemployment"], "inflation": ["GDP growth", "Interest rates"],
                     "unemployment": ["GDP growth", "Inflation"], "gdp_usd": ["GDP growth", "GDP per capita"],
                     "government_debt_pct_gdp": ["GDP growth", "Interest rates"], "lending_rate": ["Inflation", "GDP growth"]}
_OTHER_NAME = {"gdp_growth": "GDP growth", "inflation": "Inflation", "unemployment": "Unemployment", "gdp_usd": "GDP",
               "government_debt_pct_gdp": "Government debt", "lending_rate": "Interest rates"}


GREEK_PLACE = {"GR": "την Ελλάδα", "US": "τις ΗΠΑ", "DE": "τη Γερμανία", "FR": "τη Γαλλία", "IT": "την Ιταλία",
               "ES": "την Ισπανία", "CY": "την Κύπρο", "XC": "την Ευρωζώνη", "EU": "την ΕΕ"}


def _greek(reply, names: dict, vals) -> list[str]:
    """Greek follow-ups, written as a Greek reader asks (the resolver reads them: agent/entities.py Greek stems)."""
    a = reply.answer
    if reply.kind != "answer" or a is None:
        return []
    p, t = a.params, a.template
    one = p.get("company") or ((p.get("companies") or [None])[0] if len(p.get("companies") or []) == 1 else None)
    name = names.get(one, "") if one else ""
    many = [names.get(c, c) for c in p.get("companies") or []]
    joined = (", ".join(many[:-1]) + " και " + many[-1]) if len(many) > 1 else (many[0] if many else "")
    year = p.get("to_year") or p.get("year")
    out = []
    if t == "metric_trend" and name:
        out += [f"Πώς κινήθηκε το καθαρό περιθώριο της {name};", f"Πώς τα πάει η {name} σε σχέση με τον κλάδο της;"]
    elif t == "company_snapshot" and name:
        out += [f"Πώς κινήθηκαν τα έσοδα της {name} την τελευταία δεκαετία;", f"P/E και μερισματική απόδοση της {name}",
                f"Η πορεία της μετοχής της {name} από το 2020"]
    elif t == "compare_companies" and many:
        out += [f"Καθαρό περιθώριο για {joined}", f"P/E για {joined}"]
    elif t == "ratio_trend" and many:
        out += [f"Έσοδα για {joined}"]
    elif t == "ranking" and p.get("country") == "GR":
        out += ["Καθαρά κέρδη των ελληνικών τραπεζών από το 2021", "Απόδοση ιδίων κεφαλαίων των ελληνικών τραπεζών"]
    elif t == "ranking":
        top = [names.get(k, k) for k, _ in reply.rows[:3] if k in names]
        if len(top) >= 2:
            out.append(f"P/E και μερισματική απόδοση για {', '.join(top[:-1])} και {top[-1]}")
        if year:
            out.append(f"Η ίδια κατάταξη για το {year - 1}")
    elif t == "peer_benchmark" and name:
        out += [f"Πώς κινήθηκε η {name} τα τελευταία χρόνια;"]
    elif t == "valuation" and many:
        out += [f"Η πορεία της μετοχής της {many[0]} από το 2020"]
    elif t == "price_history" and many:
        out += [f"P/E για {joined}", f"Έσοδα για {joined}"]
    elif t == "screen":
        out.append("Το ίδιο φίλτρο για την προηγούμενη χρήση")
    elif t == "custom_query":
        ys = sorted({int(y) for y in re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", p.get("sql") or "")})
        if len(ys) == 1:
            out.append(f"Και το {ys[0] - 1};")
    elif t == "macro_trend" and len(p.get("areas") or []) == 1:
        where = GREEK_PLACE.get(p["areas"][0])
        if where:
            out += [f"Ο πληθωρισμός στ{where[1:]}" if p.get("indicator") != "inflation" else f"Η ανεργία στ{where[1:]}",
                    f"Το ΑΕΠ στ{where[1:]} από το 2015"]
    elif t == "company_vs_macro" and name:
        out += [f"Έσοδα της {name} την τελευταία δεκαετία"]
    return out[:MAX]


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
