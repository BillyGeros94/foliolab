"""The template catalog (agent step 5, D64, D68, D69): what each template answers, its parameters and their allowed
values, and how many named companies it takes. One source for three users: the validation below, the templates,
and (step 6) the router's prompt and strict JSON schema - so the model can only choose values that exist.

Routing is narrowed in code before the model chooses: the companies a question names (resolved by
agent/entities.py) decide which templates are candidates at all (`candidates`), so a question naming two
companies can never land on a ranking, and one naming none can never land on a company snapshot.

Parameter kinds:
  company / companies  canonical company IDs (resolved in our code before the model)
  metric               a reported metric (the database's metrics)
  ratio                a ratio (pipeline/measures.py RATIOS)
  measure              a metric, a ratio or a market measure (market value, P/E, P/B, P/S, dividend yield)
  year                 a fiscal year with data; None = the latest (complete) year
  indicator            a macro indicator (macro_indicators: GDP, growth, inflation, unemployment, rates, debt...)
  area / areas         a macro area: a country's ISO code or an aggregate the source publishes (EU, euro area, World)
  macro_year           a calendar year with macro figures
  country, region, sector, currency, n, order, frequency, date, bool, stat, conditions   as named
"""

from dataclasses import dataclass, field
from datetime import date

import duckdb

from pipeline.measures import MARKET, RATIOS

MAX_COMPANIES = 6          # a comparison stays readable
MAX_AREAS = 6              # economies on one chart
MACRO_AGGREGATES = {"EU": "European Union", "XC": "euro area", "1W": "World", "XU": "North America", "OE": "OECD members"}
MAX_N = 50
MAX_CONDITIONS = 5
SCALES = {"": 1.0, "k": 1e3, "m": 1e6, "bn": 1e9, "tn": 1e12}
OPS = (">", ">=", "<", "<=")

GROUP = {"country": ("country", False), "region": ("region", False), "group": ("group", False),
         "sector": ("sector", False),
         "banks": ("bool", False)}

TEMPLATES = {
    "company_snapshot": {
        "companies": (1, 1),
        "answers": "ALL of one company's figures when no single metric is named: one year, or a few years side by "
                   "side (its statements).",
        "use_when": ["Show me Nestle's figures", "How is Apple doing?", "Heineken N.V.'s figures for 2021-2024"],
        "not_when": "any question naming a metric such as revenue, net income, cash or assets (metric_trend); "
                    "against its peers (peer_benchmark)",
        "params": {"company": ("company", True), "year": ("year", False), "from_year": ("year", False),
                   "to_year": ("year", False), "currency": ("currency", False)},
        "chart": "table"},
    "metric_trend": {
        "companies": (1, 1),
        "answers": "One company and one NAMED reported metric (revenue, net income, cash, assets, EPS...), one or more "
                   "years, also a single figure; a metric AND a ratio together ('revenue and net margin') = the metric "
                   "with overlay_ratio.",
        "use_when": ["Apple's revenue in 2024", "Toyota revenue since 2020", "Apple's revenue and net margin"],
        "not_when": "several companies (compare_companies); a ratio alone (ratio_trend); its rank or peers "
                    "(peer_benchmark)",
        "params": {"company": ("company", True), "metric": ("metric", True), "from_year": ("year", False),
                   "to_year": ("year", False), "currency": ("currency", False), "overlay_ratio": ("ratio", False)},
        "chart": "line; bars with the ratio in a panel below when overlay_ratio is given"},
    "compare_companies": {
        "companies": (2, MAX_COMPANIES),
        "answers": f"2-{MAX_COMPANIES} named companies, one reported metric, one or more years.",
        "use_when": ["revenue of VW, BMW and Renault", "Total assets of HSBC and Barclays 2021-2024"],
        "not_when": "the top N of a group (ranking); a ratio (ratio_trend); growth (growth_compare); share prices "
                    "(price_history); P/E (valuation)",
        "params": {"companies": ("companies", True), "metric": ("metric", True), "from_year": ("year", False),
                   "to_year": ("year", False), "currency": ("currency", False)},
        "chart": "bars for one year, lines for several"},
    "ranking": {
        "companies": (0, 0),
        "answers": "The top or bottom N companies of a group (or all) by one measure in one year; with show_share, "
                   "each one's share of the group's total.",
        "use_when": ["the 10 largest Greek banks by assets", "Top 5 US companies by revenue in 2024",
                     "largest European companies by market value", "highest dividend yields in Spain",
                     "what share of Greek bank deposits does each bank hold?"],
        "not_when": "named companies (compare_companies); several conditions (screen); growth (growth_compare); "
                    "a group's total over time (group_trend); ranked by one measure but showing another, e.g. 'the "
                    "equity ratio of the 5 largest banks by assets' (sql)",
        "params": {"metric": ("measure", True), "n": ("n", False), "order": ("order", False), "year": ("year", False),
                   **GROUP, "currency": ("currency", False), "show_share": ("bool", False)},
        "chart": "horizontal bars, ranked; one segmented bar for shares of a total (6 or fewer)"},
    "screen": {
        "companies": (0, 0),
        "answers": f"Companies meeting 1-{MAX_CONDITIONS} conditions on measures in one year, in a group or all.",
        "use_when": ["companies with a net margin above 20% and revenue over 10bn", "banks with ROE above 15%",
                     "European companies with P/E below 10 and a dividend yield above 5%"],
        "not_when": "simply the top N by one measure (ranking)",
        "params": {"conditions": ("conditions", True), "year": ("year", False), **GROUP,
                   "sort_by": ("measure", False), "order": ("order", False), "n": ("n", False),
                   "currency": ("currency", False)},
        "chart": "scatter of the first two measures (table when one)"},
    "group_trend": {
        "companies": (0, 0),
        "answers": "A group's total, median or average of one measure over years, over the same companies every "
                   "year (so coverage changes are not growth).",
        "use_when": ["total profit of Greek banks since 2020", "median net margin of European retailers over time",
                     "how did US tech revenue grow overall?"],
        "not_when": "single companies (metric_trend, compare_companies); one year's ranking (ranking)",
        "params": {"metric": ("measure", True), "stat": ("stat", False), "from_year": ("year", False),
                   "to_year": ("year", False), **GROUP, "currency": ("currency", False)},
        "chart": "line"},
    "peer_benchmark": {
        "companies": (1, 1),
        "answers": "One company against its peers on one measure in one year: its value, the peers' median, its "
                   "rank and percentile; peers = its sector and region unless a group is given.",
        "use_when": ["How does Apple's margin compare with its sector?", "Is Eurobank's ROE high for a Greek bank?",
                     "Shell's P/E against European energy companies"],
        "not_when": "the company's own history (metric_trend, ratio_trend); several named companies "
                    "(compare_companies)",
        "params": {"company": ("company", True), "metric": ("measure", True), "year": ("year", False), **GROUP,
                   "currency": ("currency", False)},
        "chart": "all peers as dots on one axis, the company highlighted, the median marked"},
    "ratio_trend": {
        "companies": (1, MAX_COMPANIES),
        "answers": "A ratio for one or more named companies over years: " + ", ".join(RATIOS) + ".",
        "use_when": ["Apple's net margin since 2021", "ROE of the four Greek banks in 2024"],
        "not_when": "a reported figure (metric_trend, compare_companies); a group's ratio (group_trend); P/E, "
                    "P/B, dividend yield (valuation)",
        "params": {"companies": ("companies", True), "ratio": ("ratio", True), "from_year": ("year", False),
                   "to_year": ("year", False)},
        "chart": "lines (bars for one year)"},
    "growth_compare": {
        "companies": (0, MAX_COMPANIES),
        "answers": "Growth of a reported metric between two years (average annual growth over several years), for "
                   "named companies or the top N of a group. In the reported currency. No period named: the last 5 years.",
        "use_when": ["Which grew revenue fastest: ASML, SAP or Nokia?", "Which Greek company grew net income most?",
                     "Microsoft's average annual revenue growth since 2019"],
        "not_when": "the levels themselves (compare_companies, ranking); a group's total (group_trend)",
        "params": {"companies": ("companies", False), "metric": ("metric", True), "from_year": ("year", False),
                   "to_year": ("year", False), **{k: v for k, v in GROUP.items() if k != "banks"}, "n": ("n", False)},
        "chart": "horizontal bars, ranked"},
    "peer_scatter": {
        "companies": (0, 0),
        "answers": "Two measures across the companies of a group, one year: how they relate.",
        "use_when": ["margin against size for European retailers", "assets against ROE of Greek banks"],
        "not_when": "one measure (ranking); conditions (screen)",
        "params": {"x": ("measure", True), "y": ("measure", True), "year": ("year", False), **GROUP},
        "chart": "scatter"},
    "price_history": {
        "companies": (1, MAX_COMPANIES),
        "answers": "Share prices over a period, monthly or daily; several companies as performance from a common "
                   "start (100 = the first day).",
        "use_when": ["Apple's price in March 2025", "Nvidia share price since 2020", "Apple vs Microsoft stock since 2020"],
        "not_when": "market value against figures (valuation); market value rankings (ranking)",
        "params": {"companies": ("companies", True), "from_date": ("date", False), "to_date": ("date", False),
                   "frequency": ("frequency", False), "currency": ("currency", False)},
        "chart": "line (indexed lines for several)"},
    "valuation": {
        "companies": (1, MAX_COMPANIES),
        "answers": "Named companies' market value, P/E, P/B, price to sales and dividend yield at fiscal year ends.",
        "use_when": ["P/E of Apple and Microsoft", "Is ASML expensive against its book value?", "Shell's dividend yield"],
        "not_when": "the share price itself (price_history); the cheapest of a group (ranking or screen)",
        "params": {"companies": ("companies", True), "from_year": ("year", False), "to_year": ("year", False),
                   "currency": ("currency", False)},
        "chart": "table"},
    "filing_source": {
        "companies": (1, 1),
        "answers": "Where a company's figures come from: the report, its line, filing date, link.",
        "use_when": ["Where does this figure come from?", "Show the filing behind Shell's 2024 revenue"],
        "not_when": "the figures themselves (metric_trend, company_snapshot)",
        "params": {"company": ("company", True), "year": ("year", False), "metric": ("metric", False)},
        "chart": "table with links"},
    "coverage": {
        "companies": (0, 0),
        "answers": "Which companies the data holds: a list for a group, or counts by country and sector, with the "
                   "years covered; or which economic indicators it holds for a country, region or group (by: indicator).",
        "use_when": ["Which Greek companies do you have? (a list)", "How many banks are in the data?",
                     "Which countries have the most banks? (by: country)", "What do you cover? (by: country)",
                     "Which 3 countries have the most banks? (by: country, n: 3)",
                     "What macro data do you have for Greece? (by: indicator)"],
        "not_when": "any figure (the other templates)",
        "params": {**GROUP, "by": ("by", False), "n": ("n", False)},
        "chart": "bars of company counts (the list as a table)"},
    "macro_trend": {
        "companies": (0, 0),
        "answers": f"An economy's indicator over years (GDP, growth, inflation, unemployment, interest rates, "
                   f"government debt...) for 1-{MAX_AREAS} countries or areas (EU, euro area, World), as the World Bank "
                   "or IMF publish it; past years only, never forecasts.",
        "use_when": ["Greece's GDP growth since 2015", "inflation in Germany, France and Italy",
                     "euro area unemployment over time", "government debt of Greece against the EU"],
        "not_when": "a company's figures (metric_trend); a company beside its economy (company_vs_macro); "
                    "a forecast (decline)",
        "params": {"indicator": ("indicator", True), "areas": ("areas", True), "from_year": ("macro_year", False),
                   "to_year": ("macro_year", False)},
        "chart": "lines (bars for one year)"},
    "company_vs_macro": {
        "companies": (1, 1),
        "answers": "One company's reported figure or ratio over years beside an indicator of an economy (its home "
                   "country unless another area is named), in two small charts sharing the years; shown side by "
                   "side, never as a cause.",
        "use_when": ["Eurobank's net income against Greek GDP growth", "Inditex revenue and Spanish inflation",
                     "Apple's revenue against US GDP since 2015"],
        "not_when": "the company alone (metric_trend, ratio_trend); the economy alone (macro_trend)",
        "params": {"company": ("company", True), "measure": ("metric_or_ratio", True), "indicator": ("indicator", True),
                   "area": ("area", False), "from_year": ("year", False), "to_year": ("year", False)},
        "chart": "two small charts, one above the other, sharing the years (never two y-axes)"},
}

ROUTING = """How to choose (the companies named are already resolved; only the candidates are offered):
- No company named: a top/bottom N by one measure -> ranking; conditions such as 'above', 'below', 'at least' ->
  screen; a group's total, median or average over years -> group_trend; two measures across a group ->
  peer_scatter; the fastest growers -> growth_compare; which companies exist -> coverage.
- One company: all its figures -> company_snapshot; one metric -> metric_trend; a ratio -> ratio_trend; against its
  sector or peers -> peer_benchmark; its share price -> price_history; P/E, P/B, dividend yield -> valuation;
  where a figure comes from -> filing_source; its growth -> growth_compare; against GDP, inflation or another
  indicator of its economy -> company_vs_macro.
- No company, an economy's indicator (GDP, inflation, unemployment, debt, rates) -> macro_trend.
- Two or more companies: a reported metric -> compare_companies; a ratio -> ratio_trend; growth -> growth_compare;
  share prices -> price_history; P/E, P/B, dividend yield -> valuation.
- A forecast, advice, or anything not in the data -> decline; a question missing what it asks about -> ask back."""


def candidates(n_companies: int) -> list[str]:
    """The templates a question naming n companies can use."""
    return [t for t, s in TEMPLATES.items() if s["companies"][0] <= n_companies <= s["companies"][1]]


class ParamError(ValueError):
    """Parameters the database cannot answer: the agent asks back instead of guessing."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class Values:
    """The allowed values, read from the serving database once."""
    metrics: dict             # metric -> (label, kind, unit_kind, applies_to)
    countries: set
    regions: set
    sectors: set
    currencies: set
    years: tuple              # (first, last) fiscal year with figures
    companies: set            # canonical IDs
    indicators: dict = field(default_factory=dict)   # macro indicator -> (name, unit); empty without macro tables
    areas: dict = field(default_factory=dict)        # macro area code -> name
    macro_years: tuple = (None, None)

    @classmethod
    def load(cls, con: duckdb.DuckDBPyConnection) -> "Values":
        m = {r[0]: r[1:] for r in con.execute("SELECT metric, label, kind, unit_kind, applies_to FROM metrics").fetchall()}
        one = lambda sql: {r[0] for r in con.execute(sql).fetchall() if r[0] is not None}
        tables = one("SELECT table_name FROM duckdb_tables()")
        macro = {"macro", "macro_indicators", "macro_areas"} <= tables       # a database built without macro still works
        return cls(metrics=m,
                   countries=one("SELECT country FROM countries"),
                   regions=one("SELECT DISTINCT region FROM countries"),
                   sectors=one("SELECT DISTINCT sector FROM companies"),
                   currencies=one("SELECT DISTINCT currency FROM fx_rates") | {"EUR"},
                   years=con.execute("SELECT min(fiscal_year), max(fiscal_year) FROM figures").fetchone(),
                   companies=one("SELECT company_id FROM companies WHERE company_id = canonical_id"),
                   indicators={r[0]: (SHORT_INDICATORS.get(r[0], r[1]), r[2]) for r in con.execute(
                       "SELECT indicator, name, unit FROM macro_indicators").fetchall()} if macro else {},
                   areas={a: " ".join(str(n).split()) for a, n in con.execute("SELECT area, name FROM macro_areas").fetchall()} if macro else {},
                   macro_years=con.execute("SELECT min(year), max(year) FROM macro").fetchone() if macro else (None, None))

    def unit(self, measure: str) -> str:
        """'currency', 'currency_per_share', 'shares', 'percent' or 'multiple'."""
        if measure in RATIOS:
            return "percent" if RATIOS[measure].percent else "multiple"
        if measure in MARKET:
            return MARKET[measure][1]
        return self.metrics[measure][2]


def _check(kind: str, v, vals: Values, problems: list[str], name: str):
    def bad(msg):
        problems.append(f"{name}: {msg}")
        return None
    if kind == "company":
        return v if v in vals.companies else bad(f"unknown company {v!r}")
    if kind == "companies":
        if not isinstance(v, list) or not v:
            return bad("a list of companies is needed")
        out = list(dict.fromkeys(v))
        unknown = [c for c in out if c not in vals.companies]
        if unknown:
            return bad(f"unknown companies {unknown}")
        return out if len(out) <= MAX_COMPANIES else bad(f"at most {MAX_COMPANIES} companies")
    if kind == "metric":
        return v if v in vals.metrics else bad(f"unknown metric {v!r}")
    if kind == "ratio":
        return v if v in RATIOS else bad(f"unknown ratio {v!r}")
    if kind == "measure":
        return v if v in vals.metrics or v in RATIOS or v in MARKET else bad(f"unknown measure {v!r}")
    if kind == "metric_or_ratio":
        return v if v in vals.metrics or v in RATIOS else bad(f"a reported metric or a ratio, not {v!r}")
    if kind == "indicator":
        return v if v in vals.indicators else bad(f"unknown indicator {v!r}")
    if kind == "area":
        return v if v in vals.areas else bad(f"no macro figures for {v!r}")
    if kind == "areas":
        v = [v] if isinstance(v, str) else v                  # one area named as a string
        if not isinstance(v, list) or not v:
            return bad("a list of areas is needed")
        out = list(dict.fromkeys(v))
        unknown = [a for a in out if a not in vals.areas]
        if unknown:
            return bad(f"no macro figures for {unknown}")
        return out if len(out) <= MAX_AREAS else bad(f"at most {MAX_AREAS} areas")
    if kind == "macro_year":
        if not isinstance(v, int) or isinstance(v, bool):
            return bad("a year is a whole number")
        lo, hi = vals.macro_years
        return v if lo is not None and lo <= v <= hi else bad(f"{v} is outside the years with macro figures ({lo}-{hi})")
    if kind == "year":
        if not isinstance(v, int) or isinstance(v, bool):
            return bad("a year is a whole number")
        lo, hi = vals.years
        return v if lo <= v <= hi else bad(f"{v} is outside the years with data ({lo}-{hi})")
    if kind == "country":
        return v if v in vals.countries else bad(f"no companies from {v!r}")
    if kind == "region":
        return v if v in vals.regions else bad(f"unknown region {v!r}")
    if kind == "group":
        from agent.geography import GROUP_MEMBERS
        return v if v in GROUP_MEMBERS else bad(f"unknown group of countries {v!r}")
    if kind == "sector":
        return v if v in vals.sectors else bad(f"unknown sector {v!r}")
    if kind == "currency":
        return v if v in vals.currencies else bad(f"no exchange rates for {v!r}")
    if kind == "n":
        return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= MAX_N else bad(f"between 1 and {MAX_N}")
    if kind == "order":
        return v if v in ("desc", "asc") else bad("'desc' or 'asc'")
    if kind == "frequency":
        return v if v in ("monthly", "daily") else bad("'monthly' or 'daily'")
    if kind == "stat":
        return v if v in ("total", "median", "average") else bad("'total', 'median' or 'average'")
    if kind == "by":
        return v if v in ("list", "country", "sector", "indicator") else bad("'list', 'country', 'sector' or 'indicator'")
    if kind == "bool":
        return v if isinstance(v, bool) else bad("true or false")
    if kind == "date":
        try:
            return date.fromisoformat(str(v)).isoformat()
        except ValueError:
            return bad(f"not a date (YYYY-MM-DD): {v!r}")
    if kind == "conditions":
        return _conditions(v, vals, bad)
    raise KeyError(kind)


def _conditions(v, vals: Values, bad):
    """[{measure, op, value, unit}] -> [{measure, op, threshold}]: units explicit, so '20%' and '10bn' cannot be
    misread ('%' for percentages, '' / 'k' / 'm' / 'bn' / 'tn' for EUR amounts, 'x' or '' for multiples)."""
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_CONDITIONS:
        return bad(f"1-{MAX_CONDITIONS} conditions")
    out = []
    for c in v:
        if not isinstance(c, dict) or set(c) - {"measure", "op", "value", "unit"}:
            return bad(f"a condition is {{measure, op, value, unit}}: {c!r}")
        m, op, x, unit = c.get("measure"), c.get("op"), c.get("value"), c.get("unit", "")
        if not (m in vals.metrics or m in RATIOS or m in MARKET):
            return bad(f"unknown measure {m!r}")
        if op not in OPS:
            return bad(f"operator one of {OPS}")
        if not isinstance(x, (int, float)) or isinstance(x, bool):
            return bad(f"{m}: the value is a number")
        kind = vals.unit(m)
        if kind == "percent":
            if unit != "%":
                return bad(f"{m} is a percentage: unit '%' (20 = 20%)")
            t = x / 100
        elif kind == "multiple":
            if unit not in ("", "x"):
                return bad(f"{m} is a multiple: unit 'x'")
            t = float(x)
        elif kind == "currency":
            if unit not in SCALES:
                return bad(f"{m} is an amount in EUR: unit one of {list(SCALES)}")
            t = x * SCALES[unit]
        else:
            return bad(f"{m}: per-share figures and share counts are not screened")
        c2 = {"measure": m, "op": op, "value": x, "unit": unit, "threshold": t}
        if c2 not in out:                 # the same condition twice is one (2026-11-30 sweep: "above 1 bn and above 1 bn")
            out.append(c2)
    return out


# The names a reader sees for the macro indicators (titles, headers, sentences); the source's full name and code stay in
# the database and in each answer's source note (2026-11-30 sweep: "Official exchange rate (local currency per US$
# period average)" made a chart title of 150 characters).
SHORT_INDICATORS = {
    "central_government_debt_pct_gdp": "Central government debt (% of GDP)",
    "current_account_pct_gdp": "Current account (% of GDP)",
    "exports_pct_gdp": "Exports (% of GDP)",
    "fx_per_usd": "Exchange rate (local currency per USD)",
    "gdp_growth": "GDP growth (%)",
    "gdp_per_capita_ppp": "GDP per person, PPP (international $)",
    "gdp_per_capita_usd": "GDP per person (USD)",
    "gdp_usd": "GDP (USD)",
    "government_debt_pct_gdp": "Government debt (% of GDP)",
    "imports_pct_gdp": "Imports (% of GDP)",
    "inflation": "Inflation (%)",
    "investment_pct_gdp": "Investment (% of GDP)",
    "lending_rate": "Lending rate (%)",
    "market_cap_pct_gdp": "Stock market value (% of GDP)",
    "npl_ratio": "Non-performing loans (% of loans)",
    "population": "Population",
    "private_credit_pct_gdp": "Private credit (% of GDP)",
    "real_interest_rate": "Real interest rate (%)",
    "unemployment": "Unemployment (%)",
}


def validate(template: str, params: dict, vals: Values) -> dict:
    """Checked parameters, every declared one present (None = the template's default); raises ParamError."""
    if template not in TEMPLATES:
        raise ParamError([f"unknown template {template!r}"])
    spec = TEMPLATES[template]["params"]
    problems = [f"{k}: not a parameter of {template}" for k in params if k not in spec]
    out = {}
    for name, (kind, required) in spec.items():
        v = params.get(name)
        if v is None:
            if required:
                problems.append(f"{name}: needed")
            out[name] = None
            continue
        if kind not in ("companies", "conditions", "areas"):
            if isinstance(v, list) and len(v) == 1:
                v = v[0]                              # ["Technology"] for one sector: the sector
            if isinstance(v, (list, dict)):
                problems.append(f"{name}: one value, not {v!r}")
                out[name] = None
                continue
        if name == "from_year" and kind in ("year", "macro_year") and isinstance(v, int) and not isinstance(v, bool):
            # a start before the data ("since 2008", the data from 2009): answered from the first year held, and said
            # (owner 2026-12-01: "answer with what I have and say I got since 2020")
            lo = (vals.macro_years if kind == "macro_year" else vals.years)[0]
            if lo is not None and v < lo:
                out["_asked_from"] = v                # agent.templates.run takes it out and says it in a note
                v = lo
        try:
            out[name] = _check(kind, v, vals, problems, name)
        except (TypeError, ValueError, AttributeError):      # a value of the wrong shape: refused, never a crash
            problems.append(f"{name}: not a valid value ({v!r})"[:200])
            out[name] = None
    for a, b in (("from_year", "to_year"), ("from_date", "to_date")):
        if out.get(a) is not None and out.get(b) is not None and out[a] > out[b]:
            problems.append(f"{a} is after {b}")
    if template == "growth_compare" and not out.get("companies") and not any(out.get(k) for k in ("country", "region", "group", "sector")):
        problems.append("companies, or a country, region or sector to rank")
    if template == "compare_companies" and out.get("companies") and len(out["companies"]) < 2:
        problems.append("companies: two or more to compare (one company: metric_trend)")
    if template == "group_trend" and out.get("metric") and out.get("stat") == "total" and vals.unit(out["metric"]) != "currency":
        problems.append(f"stat: a total only of amounts; {out['metric']} takes 'median' or 'average'")
    if template in ("group_trend", "ranking", "peer_benchmark", "peer_scatter", "screen"):
        for k in ("metric", "x", "y", "sort_by"):
            if out.get(k) and vals.unit(out[k]) in ("shares", "currency_per_share"):
                problems.append(f"{k}: share counts and per-share figures do not compare across companies "
                                "(different share sizes and currencies)")
    if template == "company_snapshot" and out.get("year") and (out.get("from_year") or out.get("to_year")):
        problems.append("year, or from_year/to_year - not both")
    if problems:
        raise ParamError(problems)
    return out
