"""The templates (agent step 5, D63, D64, D68, D69): fixed SQL and a fixed chart for each kind of question. The
model (step 6) only picks a template and its parameters; everything here is our code, so the numbers are exactly
the database's.

Conventions (docs/agent_design.md):
- EPS and share counts on today's share basis (figures.split_factor), so a series is comparable across splits;
  the figure as reported stays beside it;
- amounts in EUR by default, with the reported figure beside them; another currency through EUR at the rate
  of the figure's own basis (D60, D65): flows and EPS at the fiscal-year average, balances at the year end,
  prices at the day's rate; share counts never converted;
- ratios from the company's own figures of the same year (currencies cancel); growth in the reported currency;
- rankings, screens, peer groups and group totals over canonical companies only (one company, one ID), from one
  table (company_years) so they can never disagree; market measures as defined in pipeline/measures.py;
- nothing is filled in: a missing figure is a note ("Airbus reports no operating income"), never a guess.
"""

import re
from dataclasses import dataclass, field

import duckdb
import pandas as pd

from agent import charts
from agent.geography import GROUP_LABEL, GROUP_MEMBERS
from agent.catalog import TEMPLATES, Values, validate
from agent.data import has_daily
from pipeline.measures import COMPARABLE, MARKET, PRICE_DAYS, RATIOS, comparable_sql

MINOR_UNITS = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}
COMPLETE_SHARE = 0.8        # a group's default year: the latest one with 80% of the most companies reporting
SHARES_AGREE = (0.8, 1.25)  # reported shares against the listing's (as pipeline/measures.py)
MIN_PEERS = 5               # a benchmark needs at least this many peers with the measure
MAX_LIST = 300              # coverage lists at most this many companies
MAX_POINTS = 1500           # a scatter's points at most
# EPS on today's share basis: divided by the splits since its report (shares are multiplied inside the CASE)
PER_SHARE = " / CASE WHEN m.unit_kind = 'currency_per_share' THEN f.split_factor ELSE 1 END"


@dataclass
class Answer:
    template: str
    params: dict
    title: str
    kind: str = "answer"                 # 'answer', or 'no_data' (nothing to show: the agent says so)
    table: pd.DataFrame = field(default_factory=pd.DataFrame)
    rows: list = field(default_factory=list)       # [(key, value)]: the numbers, for checks and the evaluation
    chart: object = None                 # a plotly Figure, or None (a table or a single figure)
    sources: pd.DataFrame = field(default_factory=pd.DataFrame)
    notes: list = field(default_factory=list)
    sql: list = field(default_factory=list)
    text: str = ""                       # the plain template sentence (the writer may replace it, step 6)


FY_COMPARED = {"compare_companies", "growth_compare", "ratio_trend", "valuation", "price_history"}
TREND = "5-year trend"      # a table column of numbers lists: drawn as a sparkline by the app, left out of the writer's table
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def fiscal_year_note(con, cids) -> str:
    """D95: companies compared year by year whose fiscal years end in different months: said, since fiscal 2024 is then
    not the same twelve months for each (Toyota's ends in March, BMW's in December)."""
    rows = con.execute(f"""SELECT company_id, arg_max(month(fiscal_year_end), fiscal_year) AS m FROM figures
                           WHERE company_id IN ({ids(cids)}) GROUP BY 1""").fetchall()
    got = {c: m for c, m in rows if m}
    months = {c: got[c] for c in cids if c in got}          # in the question's order
    if len(set(months.values())) < 2:
        return ""
    nm = names(con, list(months))
    return ("Fiscal years end in different months: " + ", ".join(f"{nm[c]} ({MONTHS[m - 1]})" for c, m in months.items())
            + "; each company's own fiscal years are compared.")


def run(con: duckdb.DuckDBPyConnection, vals: Values, template: str, params: dict, mode: str = "light") -> Answer:
    p = validate(template, params, vals)
    asked_from = p.pop("_asked_from", None)
    a = FUNCS[template](con, vals, p, mode)
    if asked_from is not None and a.kind == "answer":
        a.notes.insert(0, f"You asked from {asked_from}; the data starts in {p['from_year']}, so the answer begins "
                          f"there.")
        a.text = (a.text or "").rstrip() + f" (The data starts in {p['from_year']}.)"
    if template in FY_COMPARED and len(p.get("companies") or []) >= 2 and a.kind == "answer":
        note = fiscal_year_note(con, p["companies"])
        if note:
            a.notes.append(note)
    if p.get("group"):                   # a group only partly in the data says so: never answered as if whole
        have = {r[0] for r in con.execute("SELECT DISTINCT country FROM companies").fetchall()}
        missing = [m for m in GROUP_MEMBERS[p["group"]] if m not in have]
        if missing:
            names = dict(con.execute("SELECT country, name FROM countries").fetchall())
            a.notes.append(f"{GROUP_LABEL[p['group']][0].upper() + GROUP_LABEL[p['group']][1:]}: no companies in the "
                           f"data from " + ", ".join(names.get(m, m) for m in missing) + ".")
    # a missing number is None, never NaN (a P/E in a loss year, a figure without a rate): one rule for every template
    a.rows = [(k, None if v is None or (isinstance(v, float) and v != v) else v) for k, v in a.rows]
    return tidy(a)


def _empty(v) -> bool:
    return v is None or (isinstance(v, float) and v != v) or (isinstance(v, str) and v.strip() in ("", "-"))


def tidy(a: Answer) -> Answer:
    """What every answer shows, cleaned once (2026-11-30 sweep): no negative zero ("-0.0%"); a Notes column with
    nothing in it is left out (four templates showed an empty one); text without doubled spaces."""
    if not a.table.empty:
        t = a.table.copy()
        for c in t.columns:
            if t[c].map(lambda v: isinstance(v, str)).any():
                t[c] = t[c].map(lambda v: nozero(v) if isinstance(v, str) else v)
        if "Notes" in t and len(t) and t["Notes"].map(_empty).all():
            t = t.drop(columns=["Notes"])
        # any other column with no value at all (a bank's P/S, a company without dividends, an indicator the source
        # has not published for those years): left out, and said, so the reader knows it was asked and is missing
        if len(t) > 1:
            for c in list(t.columns[1:]):
                if c != TREND and t[c].map(_empty).all():
                    t = t.drop(columns=[c])
                    a.notes.append(f"{c}: no figures in the data for these years.")
        a.table = t
    a.text = re.sub(r" {2,}", " ", nozero(a.text or ""))
    a.notes = list(dict.fromkeys(re.sub(r" {2,}", " ", nozero(n)) for n in a.notes))
    return a


# ---------------------------------------------------------------- helpers

def q(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def ids(xs) -> str:
    return ", ".join(q(x) for x in xs)


def amount_sql(cur: str | None) -> str:
    """The figure f (joined to metrics m) in the asked currency."""
    if cur in (None, "EUR"):
        return f"CASE WHEN m.unit_kind = 'shares' THEN f.value * f.split_factor ELSE f.value_eur END{PER_SHARE}"
    c = q(cur)
    return f"""(CASE WHEN m.unit_kind = 'shares' THEN f.value * f.split_factor
                    WHEN f.currency = {c} THEN f.value
                    WHEN m.kind = 'flow' THEN f.value_eur * (SELECT avg(r.per_eur) FROM fx_rates r WHERE r.currency = {c}
                                                             AND r.date BETWEEN f.fiscal_year_start AND f.fiscal_year_end)
                    ELSE f.value_eur * (SELECT r.per_eur FROM fx_rates r WHERE r.currency = {c}
                                        AND r.date BETWEEN f.fiscal_year_end - 10 AND f.fiscal_year_end
                                        ORDER BY r.date DESC LIMIT 1) END){PER_SHARE}"""


def names(con, cids) -> dict:
    if not cids:
        return {}
    return dict(con.execute(f"SELECT company_id, name FROM companies WHERE company_id IN ({ids(cids)})").fetchall())


def label(vals: Values, m: str) -> str:
    if m in RATIOS:
        return RATIOS[m].label
    if m in MARKET:
        return MARKET[m][0]
    return vals.metrics[m][0]


def unit_kind(vals: Values, metric: str) -> str:
    return vals.metrics[metric][2]


def cy_col(m: str) -> str:
    """The measure's column in company_years: metrics in EUR, ratios and market measures by name."""
    return m if (m in RATIOS or m in MARKET) else f"{m}_eur"


def comparable(con, measures, year, where) -> tuple[str, list[str]]:
    """Across companies, only ratios over a material base (pipeline.measures.COMPARABLE): the extra SQL condition and
    a note naming how many companies of the group were left out and why (none: no note)."""
    conds = [(m, comparable_sql(m)) for m in dict.fromkeys(measures) if comparable_sql(m)]
    if not conds:
        return "TRUE", []
    notes = []
    for m, c in conds:
        k = con.execute(f"""SELECT count(*) FROM company_years y {GROUP_JOIN} WHERE y.fiscal_year = {year}
                            AND y.{m} IS NOT NULL AND NOT {c} AND {where}""").fetchone()[0]
        if k:
            notes.append(f"{k} {'company' if k == 1 else 'companies'} left out as not comparable: {COMPARABLE[m][1]}.")
    return " AND ".join(c for _, c in conds), notes


_NEG_ZERO = re.compile(r"(?<![\d.])[-−](0(?:\.0+)?)(?![\d.])")


def nozero(s: str) -> str:
    """A value that rounds to zero is written without a sign: "-0.0%" -> "0.0%" (2026-11-30 sweep)."""
    return _NEG_ZERO.sub(r"\1", s)


def money(v, cur: str | None, unit: str = "currency") -> str:
    if v is None or pd.isna(v):
        return "-"
    if unit == "shares":
        div, s = charts.scale([v])
        return nozero(f"{v / div:,.2f} {s} shares".replace("  ", " "))
    cur = cur or ""                         # never the word "None" (2026-11-30 sweep: "None 589.3 bn")
    if unit == "currency_per_share":
        return nozero(f"{cur} {v:,.2f}".strip())
    div, s = charts.scale([v])
    return nozero(f"{cur} {v / div:,.1f} {s}".strip())


def measure_text(v, vals: Values, m: str, cur: str = "EUR") -> str:
    if v is None or pd.isna(v):
        return "-"
    u = vals.unit(m)
    if u == "percent":
        return nozero(f"{v:.1%}")
    if u == "multiple":
        return nozero(f"{v:.2f}x" if m in RATIOS else f"{v:.1f}")
    return money(v, cur, u)


def cy_amount(vals: Values, m: str, cur: str | None, y: str = "y") -> str:
    """A company_years amount (stored in EUR) in the reader's currency, each company-year at its own period's rate:
    a flow at the average of its fiscal year, a balance at its year end, a market value at its price date (as
    amount_sql does for single companies). For group answers, which held EUR only until 2026-12-01 (the owner:
    "check the currency button in general")."""
    col = f"{y}.{cy_col(m)}"
    if cur in (None, "EUR") or vals.unit(m) not in ("currency", "currency_per_share"):
        return col
    c = q(cur)
    if m == "market_value":
        return (f"({col} * (SELECT r.per_eur FROM fx_rates r WHERE r.currency = {c} AND r.date BETWEEN "
                f"{y}.price_date - 10 AND {y}.price_date ORDER BY r.date DESC LIMIT 1))")
    if vals.metrics.get(m, (None, "flow"))[1] == "flow":
        return (f"({col} * (SELECT avg(r.per_eur) FROM fx_rates r WHERE r.currency = {c} AND r.date BETWEEN "
                f"{y}.fiscal_year_end - 364 AND {y}.fiscal_year_end))")
    return (f"({col} * (SELECT r.per_eur FROM fx_rates r WHERE r.currency = {c} AND r.date BETWEEN "
            f"{y}.fiscal_year_end - 10 AND {y}.fiscal_year_end ORDER BY r.date DESC LIMIT 1))")


def converted_note(cur: str) -> str:
    return (f"Shown in {cur}: each company's figure converted from EUR at its own fiscal year's average rate (year-end "
            "rate for balances, the price date's for market values).")


def ratio_text(v, ratio: str) -> str:
    if v is None or pd.isna(v):
        return "-"
    return nozero(f"{v:.1%}" if RATIOS[ratio].percent else f"{v:.2f}x")


def sources(con, pairs) -> pd.DataFrame:
    """The reports behind the figures shown: [(company_id, filing_id)]."""
    fids = sorted({f for _, f in pairs if f})
    if not fids:
        return pd.DataFrame(columns=["company", "report", "period_end", "filed", "url"])
    return con.execute(f"""SELECT c.name AS company, s.form AS report, s.period_end, s.filed, s.url
                           FROM filings s JOIN companies c USING (company_id)
                           WHERE s.filing_id IN ({ids(fids)}) ORDER BY c.name, s.period_end""").df().drop_duplicates()


def year_sources(con, cids, years) -> pd.DataFrame:
    """The reports behind company_years rows: every filing of those companies and years."""
    cids = list(cids)
    if not cids:
        return sources(con, [])
    pairs = con.execute(f"""SELECT DISTINCT company_id, filing_id FROM figures WHERE company_id IN ({ids(cids)})
                            AND fiscal_year IN ({", ".join(str(int(y)) for y in set(years))})""").fetchall()
    return sources(con, pairs)


def latest_year(con, cids, metric: str | None = None) -> int | None:
    m = f"AND metric = {q(metric)}" if metric else ""
    return con.execute(f"SELECT max(fiscal_year) FROM figures WHERE company_id IN ({ids(cids)}) {m}").fetchone()[0]


def peer_where(p: dict) -> str:
    w = ["c.company_id = c.canonical_id"]
    if p.get("country"):
        w.append(f"c.country = {q(p['country'])}")
    if p.get("region"):
        w.append(f"k.region = {q(p['region'])}")
    if p.get("group"):
        w.append(f"c.country IN ({', '.join(q(m) for m in GROUP_MEMBERS[p['group']])})")
    if p.get("sector"):
        w.append(f"c.sector = {q(p['sector'])}")
    if p.get("banks"):
        w.append("c.is_bank")
    return " AND ".join(w)


def peer_text(p: dict, con) -> str:
    """'healthcare companies in Greece', 'banks in Europe', 'companies': every filter named."""
    what = (p["sector"].lower() + " " if p.get("sector") else "") + ("banks" if p.get("banks") else "companies")
    places = []
    if p.get("country"):
        name = (con.execute(f"SELECT name FROM countries WHERE country = {q(p['country'])}").fetchone() or [p["country"]])[0]
        places.append(("the " if name.startswith(("United", "Netherlands", "Czech Republic", "Isle of")) else "") + name)
    if p.get("region"):
        places.append(p["region"])
    if p.get("group"):
        places.append(GROUP_LABEL[p["group"]])
    return what + (" in " + " and ".join(places) if places else "")


GROUP_JOIN = "JOIN companies c USING (company_id) JOIN countries k ON k.country = c.country"


def complete_year(con, col: str, where: str) -> int | None:
    """The latest fiscal year most companies of the group have reported this measure for (the newest is filling up)."""
    counts = con.execute(f"""SELECT y.fiscal_year, count(*) FROM company_years y {GROUP_JOIN}
                             WHERE y.{col} IS NOT NULL AND {where} GROUP BY 1 ORDER BY 1""").fetchall()
    if not counts:
        return None
    peak = max(n for _, n in counts)
    return max(y for y, n in counts if n >= COMPLETE_SHARE * peak)


def newest_note(con, col: str, where: str, year: int) -> list:
    newest = con.execute(f"SELECT max(y.fiscal_year) FROM company_years y {GROUP_JOIN} WHERE y.{col} IS NOT NULL AND {where}").fetchone()[0]
    if newest and newest > year:
        return [f"Fiscal {year}: the latest year most of these companies have reported (fiscal {newest} is still coming in)."]
    return []


def rate_note(row, cur: str) -> str:
    if cur not in (None, "EUR") or row.eur_rate_basis in ("eur", "not_converted"):
        return ""
    if row.eur_rate_basis == "no_rate":
        return f"no EUR rate for {row.currency}"
    basis = "fiscal-year average" if row.eur_rate_basis == "fy_average" else "year-end"
    return f"{row.currency} at the {basis} rate {row.eur_rate:.4g} per EUR"


def flags(row) -> str:
    out = []
    sf = getattr(row, "split_factor", 1.0)
    if sf and sf != 1.0:
        out.append(f"on today's share basis (splits since the report: x{sf:g})")
    if getattr(row, "restated", False):
        out.append("restated in a later report")
    if getattr(row, "derived", False):
        out.append("computed from other lines")
    if getattr(row, "correction", ""):
        out.append(f"corrected: {row.correction}")
    return "; ".join(out)


def measure_note(vals: Values, m: str) -> str:
    if m in RATIOS:
        r = RATIOS[m]
        return (f"{r.label} = {label(vals, r.num).lower()} / {label(vals, r.den).lower()}, as reported for the same year"
                + (" (a positive denominator only)." if r.positive_den else "."))
    if m in MARKET:
        return ("Market measures at fiscal year ends: the month-end price nearest the year end x that year's shares, "
                "only where the share count matches the listing and was stable through the year.")
    return "Amounts in EUR, each company's figure at its own rate, so currencies compare."


def _span(years) -> str:
    lo, hi = int(min(years)), int(max(years))
    return f"{lo}" if lo == hi else f"{lo}-{hi}"


def no_data(template, p, title, note, sql=None) -> Answer:
    return Answer(template, p, title, kind="no_data", notes=[note], sql=[sql] if sql else [], text=note)


# ---------------------------------------------------------------- 1. company_snapshot

def company_snapshot(con, vals, p, mode):
    cid, cur = p["company"], p["currency"] or "EUR"
    name = names(con, [cid])[cid]
    if p["from_year"] or p["to_year"]:
        return _statements(con, vals, p, cid, name, cur)
    year = p["year"] or latest_year(con, [cid])
    sql = f"""SELECT f.metric, m.label, m.unit_kind, f.value, f.currency, {amount_sql(cur)} AS amount, f.eur_rate,
                     f.eur_rate_basis, f.restated, f.derived, f.correction, f.split_factor, f.filing_id
              FROM figures f JOIN metrics m USING (metric)
              WHERE f.company_id = {q(cid)} AND f.fiscal_year = {year} ORDER BY m.rowid"""
    df = con.execute(sql).df()
    title = f"{name}: fiscal {year}"
    if df.empty:
        return no_data("company_snapshot", p, title, f"No figures for {name} in fiscal {year}.", sql)
    table = pd.DataFrame({
        "Metric": df.label,
        f"Value ({cur})": [money(a, cur, u) for a, u in zip(df.amount, df.unit_kind)],
        "As reported": [money(v, c, u) for v, c, u in zip(df.value, df.currency, df.unit_kind)],
        "Notes": ["; ".join(x for x in (rate_note(r, cur), flags(r)) if x) for r in df.itertuples()]})
    keys = {"revenue": "revenue", "net_interest_income": "net interest income", "net_income": "net income",
            "total_assets": "total assets"}
    got = {r.metric: r for r in df.itertuples()}
    parts = [f"{t} {money(got[k].amount, cur, got[k].unit_kind)}" for k, t in keys.items() if k in got]
    # D95: common size - each income and cash line as a share of revenue (not for banks: no revenue line)
    chart = None
    rev = got.get("revenue")
    if rev is not None and pd.notna(rev.amount) and rev.amount > 0:
        lines = [(m, l) for m, l in (("operating_income", "Operating income"), ("profit_before_tax", "Profit before tax"),
                                     ("net_income", "Net income"), ("operating_cash_flow", "Operating cash flow"),
                                     ("capex", "Capex")) if m in got and pd.notna(got[m].amount)]
        if len(lines) >= 2:
            chart = charts.common_size([("Revenue", 1.0)] + [(l, got[m].amount / rev.amount) for m, l in lines],
                                       f"{name}: fiscal {year} as % of revenue", mode=mode)
    return Answer("company_snapshot", p | {"year": year, "currency": cur}, title, table=table,
                  rows=[(r.metric, r.amount) for r in df.itertuples() if pd.notna(r.amount)], chart=chart,
                  sources=sources(con, [(cid, f) for f in df.filing_id]), sql=[sql],
                  text=f"{name}, fiscal {year}: " + ", ".join(parts) + "." if parts else title)


def _statements(con, vals, p, cid, name, cur):
    """Several years side by side: every metric a row, every year a column."""
    to = p["to_year"] or latest_year(con, [cid])
    frm = p["from_year"] or to - 4
    sql = f"""SELECT f.metric, m.label, m.unit_kind, f.fiscal_year, {amount_sql(cur)} AS amount, f.filing_id
              FROM figures f JOIN metrics m USING (metric)
              WHERE f.company_id = {q(cid)} AND f.fiscal_year BETWEEN {frm} AND {to} ORDER BY m.rowid, f.fiscal_year"""
    df = con.execute(sql).df()
    title = f"{name}: figures ({cur}), {frm}-{to}"
    if df.empty:
        return no_data("company_snapshot", p, title, f"No figures for {name} in {frm}-{to}.", sql)
    years = sorted(df.fiscal_year.unique())
    title = f"{name}: figures ({cur}), {_span(years)}"
    order = list(dict.fromkeys(df.label))
    unit = dict(zip(df.label, df.unit_kind))
    cell = {(r.label, r.fiscal_year): money(r.amount, cur, r.unit_kind) for r in df.itertuples()}
    table = pd.DataFrame([{"Metric": lab, **{str(y): cell.get((lab, y), "-") for y in years}} for lab in order])
    notes = ["EPS and share counts on today's share basis."] if any(u != "currency" for u in unit.values()) else []
    return Answer("company_snapshot", p | {"from_year": frm, "to_year": to, "currency": cur}, title, table=table,
                  rows=[(f"{r.metric}|{r.fiscal_year}", r.amount) for r in df.itertuples() if pd.notna(r.amount)],
                  sources=sources(con, [(cid, f) for f in df.filing_id]), notes=notes, sql=[sql],
                  text=f"{name}'s figures for fiscal {_span(years)}, {len(order)} lines.")


# ---------------------------------------------------------------- 2. metric_trend

def metric_trend(con, vals, p, mode):
    cid, metric, cur = p["company"], p["metric"], p["currency"] or "EUR"
    name, lab, unit = names(con, [cid])[cid], label(vals, metric), unit_kind(vals, metric)
    to = p["to_year"] or latest_year(con, [cid], metric)
    if to is None:
        return no_data("metric_trend", p, f"{name}: {lab}", f"{name} reports no {lab.lower()} in the data.")
    frm = p["from_year"] or to - 9
    sql = f"""SELECT f.fiscal_year, f.value, f.currency, {amount_sql(cur)} AS amount, f.eur_rate, f.eur_rate_basis,
                     f.restated, f.derived, f.correction, f.split_factor, f.filing_id
              FROM figures f JOIN metrics m USING (metric)
              WHERE f.company_id = {q(cid)} AND f.metric = {q(metric)} AND f.fiscal_year BETWEEN {frm} AND {to}
              ORDER BY f.fiscal_year"""
    df = con.execute(sql).df()
    span = f"{frm}" if frm == to else f"{frm}-{to}"
    shown_cur = "" if unit == "shares" else f" ({cur})"
    title = f"{name}: {lab}{shown_cur}, {span}"
    if df.empty:
        return no_data("metric_trend", p, title, f"{name} reports no {lab.lower()} for {span} in the data.", sql)
    title = f"{name}: {lab}{shown_cur}, {_span(df.fiscal_year)}"          # the years shown
    notes = []
    missing = sorted(set(range(frm, to + 1)) - set(df.fiscal_year))
    if missing and missing != list(range(frm, df.fiscal_year.min())):
        notes.append(f"No figure for {', '.join(map(str, missing))}.")
    elif missing:
        notes.append(f"Figures start in {df.fiscal_year.min()}.")
    if df.amount.isna().any():
        notes.append(f"No exchange rate for some years: shown in {df.currency.iloc[0]} only.")
    table = pd.DataFrame({"Fiscal year": df.fiscal_year.astype(str),
                          f"{lab}{shown_cur}": [money(a, cur, unit) for a in df.amount],
                          "As reported": [money(v, c, unit) for v, c in zip(df.value, df.currency)],
                          "Notes": ["; ".join(x for x in (rate_note(r, cur), flags(r)) if x) for r in df.itertuples()]})
    years = df.fiscal_year.astype(str).tolist()
    chart = None
    p_out = p | {"from_year": frm, "to_year": to, "currency": cur}
    sqls = [sql]
    if p["overlay_ratio"]:
        rs, rsql = _ratio_rows(con, [cid], p["overlay_ratio"], frm, to)
        sqls.append(rsql)
        rmap = {y: v for (_, y), v in rs.items()}
        rlab = RATIOS[p["overlay_ratio"]].label
        table[rlab] = [ratio_text(rmap.get(int(y)), p["overlay_ratio"]) for y in years]
        chart = charts.bars_and_line(years, df.amount.tolist(), f"{lab}{shown_cur}",
                                     [rmap.get(int(y)) for y in years], rlab, title, mode)
    elif len(df) > 1:
        pts = list(zip(years, df.amount))
        chart = charts.line({name: pts}, title, f"{lab}{shown_cur}", mode=mode,
                            marks=[(name, x, t) for x, t in charts.trend_marks(pts)])
    last = df.iloc[-1]
    text = f"{name}'s {lab.lower()} in fiscal {last.fiscal_year}: {money(last.amount, cur, unit)}"
    if cur != last.currency and unit != "shares" and pd.notna(last.amount):
        text += f" ({money(last.value, last.currency, unit)} as reported)"
    if len(df) > 1 and pd.notna(df.amount.iloc[0]) and df.amount.iloc[0]:
        text += f"; {money(df.amount.iloc[0], cur, unit)} in {df.fiscal_year.iloc[0]}"
    return Answer("metric_trend", p_out, title, table=table, rows=[(str(y), a) for y, a in zip(df.fiscal_year, df.amount)],
                  chart=chart, sources=sources(con, [(cid, f) for f in df.filing_id]), notes=notes, sql=sqls,
                  text=text + ".")


# ---------------------------------------------------------------- 3. compare_companies

def compare_companies(con, vals, p, mode):
    cids, metric, cur = p["companies"], p["metric"], p["currency"] or "EUR"
    nm, lab, unit = names(con, cids), label(vals, metric), unit_kind(vals, metric)
    to = p["to_year"] or latest_year(con, cids, metric)
    if to is None:
        return no_data("compare_companies", p, lab, f"None of these companies reports {lab.lower()} in the data.")
    frm = p["from_year"] or to
    sql = f"""SELECT f.company_id, f.fiscal_year, f.value, f.currency, {amount_sql(cur)} AS amount, f.eur_rate,
                     f.eur_rate_basis, f.restated, f.derived, f.correction, f.split_factor, f.filing_id
              FROM figures f JOIN metrics m USING (metric)
              WHERE f.company_id IN ({ids(cids)}) AND f.metric = {q(metric)} AND f.fiscal_year BETWEEN {frm} AND {to}
              ORDER BY f.fiscal_year, f.company_id"""
    df = con.execute(sql).df()
    span = f"{frm}" if frm == to else f"{frm}-{to}"
    shown_cur = "" if unit == "shares" else f" ({cur})"
    title = f"{lab}{shown_cur}, {span}"
    notes = [f"{nm[c]} reports no {lab.lower()} for {span} in the data." for c in cids if c not in set(df.company_id)]
    if df.empty:
        return no_data("compare_companies", p, title, " ".join(notes), sql)
    title = f"{lab}{shown_cur}, {_span(df.fiscal_year)}"
    table = pd.DataFrame({"Company": df.company_id.map(nm), "Fiscal year": df.fiscal_year.astype(str),
                          f"{lab}{shown_cur}": [money(a, cur, unit) for a in df.amount],
                          "As reported": [money(v, c, unit) for v, c in zip(df.value, df.currency)],
                          "Notes": ["; ".join(x for x in (rate_note(r, cur), flags(r)) if x) for r in df.itertuples()]})
    present = [c for c in cids if c in set(df.company_id)]
    if frm == to:
        d = df.set_index("company_id").amount
        chart = charts.bars([(nm[c], d[c]) for c in present], title, f"{lab}{shown_cur}", mode=mode)
    else:
        years = [str(y) for y in range(int(df.fiscal_year.min()), to + 1)]
        if int(df.fiscal_year.min()) > frm:
            notes.append(f"No figures before {df.fiscal_year.min()} for these companies.")
        val = {(c, str(y)): a for c, y, a in zip(df.company_id, df.fiscal_year, df.amount)}
        series = {nm[c]: [(y, val.get((c, y))) for y in years] for c in present}
        if len(years) == 2:                               # D95: two years - a slope chart
            chart = charts.slope(series, title, f"{lab}{shown_cur}", mode=mode)
        elif len(present) >= 4 and len(years) >= 3:       # D95: many companies over the years - their rank
            chart = charts.bump(series, f"{lab}: rank among the companies compared, {_span(df.fiscal_year)}", mode=mode)
        else:
            chart = charts.line(series, title, f"{lab}{shown_cur}", mode=mode)
    last = df[df.fiscal_year == df.fiscal_year.max()].sort_values("amount", ascending=False)
    text = f"{lab} in fiscal {last.fiscal_year.iloc[0]}: " + ", ".join(
        f"{nm[r.company_id]} {money(r.amount, cur, unit)}" for r in last.itertuples()) + "."
    return Answer("compare_companies", p | {"from_year": frm, "to_year": to, "currency": cur}, title, table=table,
                  rows=[(f"{c}|{y}", a) for c, y, a in zip(df.company_id, df.fiscal_year, df.amount)], chart=chart,
                  sources=sources(con, list(zip(df.company_id, df.filing_id))), notes=notes, sql=[sql], text=text)


# ---------------------------------------------------------------- 4. ranking

def ranking(con, vals, p, mode):
    m = p["metric"]
    n, order = p["n"] or 10, p["order"] or "desc"
    where = peer_where(p)
    group = peer_text(p, con)
    word = ("largest" if vals.unit(m) == "currency" else "highest") if order == "desc" else (
        "smallest" if vals.unit(m) == "currency" else "lowest")
    if m == "market_value" and not p["year"]:
        return _ranking_today(con, vals, p, n, order, where, group, word, mode)
    if m in vals.metrics:
        return _ranking_metric(con, vals, p, n, order, where, group, word, mode)
    col = cy_col(m)
    year = p["year"] or complete_year(con, col, where)
    lab = label(vals, m)
    if year is None:
        return no_data("ranking", p, lab, f"No {group} have a {lab.lower()} in the data.")
    ok, left_out = comparable(con, [m], year, where)
    sql = f"""SELECT y.company_id, c.name, c.sector, c.industry, y.{col} AS v, y.price_date AS d FROM company_years y {GROUP_JOIN}
              WHERE y.fiscal_year = {year} AND y.{col} IS NOT NULL AND {ok} AND {where}
              ORDER BY v {'DESC' if order == 'desc' else 'ASC'}, y.company_id LIMIT {n}"""
    df = con.execute(sql).df()
    # a market value in another currency, at the ECB rate of each company's price date (2026-11-30: the currency
    # button was ignored for a ranking by a past year's market value); the order is the same in any currency
    cur = (p.get("currency") or "EUR") if m == "market_value" else "EUR"
    conv_note = []
    if cur != "EUR" and not df.empty:
        rates = [con.execute(f"""SELECT per_eur FROM fx_rates WHERE currency = {q(cur)} AND date <= DATE '{d:%Y-%m-%d}'
                                 ORDER BY date DESC LIMIT 1""").fetchone() if pd.notna(d) else None for d in df.d]
        if all(r is not None for r in rates):
            df["v"] = [v * r[0] for v, r in zip(df.v, rates)]
            conv_note = [f"Converted from EUR at the ECB rate of each company's price date ({cur} per EUR)."]
        else:
            conv_note, cur = [f"No exchange rate for {cur} at every price date: shown in EUR."], "EUR"
    shown = (lambda v: money(v, cur)) if m == "market_value" else (lambda v: measure_text(v, vals, m))
    title = f"The {len(df)} {group} with the {word} {lab.lower()}{f' ({cur})' if m == 'market_value' else ''}, fiscal {year}"
    if df.empty:
        return no_data("ranking", p, title, f"No {group} have a {lab.lower()} for fiscal {year}.", sql)
    notes = (newest_note(con, col, where, year) if not p["year"] else []) + [measure_note(vals, m)] + left_out + conv_note
    table = pd.DataFrame({"Rank": range(1, len(df) + 1), "Company": df.name, lab: [shown(v) for v in df.v]})
    if not p.get("sector"):                         # across sectors, the reader sees which kind of company leads
        table["Sector"] = df.sector.fillna("-").tolist()
    if m in ("net_margin", "operating_margin") and order == "desc":
        gains = (df.sector.eq("Real Estate") | df.industry.eq("Asset Management")).sum()
        if gains >= max(2, len(df) // 3):
            notes.append(f"{gains} of the {len(df)} are property or investment companies, whose profit includes "
                         "revaluation and investment gains.")
    chart = charts.bars(list(zip(df.name, df.v)), title, lab, percent=vals.unit(m) == "percent",
                        multiple=vals.unit(m) == "multiple" and m in RATIOS, mode=mode)
    text = (f"The {word} {lab.lower()} among {group} in fiscal {year}: "
            + ", ".join(f"{r.name} ({shown(r.v)})" for r in df.head(3).itertuples()) + (" and others" if len(df) > 3 else "") + ".")
    return Answer("ranking", p | {"n": n, "order": order, "year": year}, title, table=table,
                  rows=list(zip(df.company_id, df.v)), chart=chart, sources=year_sources(con, df.company_id, [year]),
                  notes=notes, sql=[sql], text=text)


def _ranking_today(con, vals, p, n, order, where, group, word, mode):
    """Market value today: the latest price x the listing's own share count (ADRs and share classes included); in
    another currency at the ECB rate of the price date (2026-11-30: "Present them in dollars" got EUR and a refusal)."""
    cur = p.get("currency") or "EUR"
    sql = f"""SELECT c.company_id, c.name, c.market_value AS v, c.market_value_date AS d FROM companies c
              JOIN countries k ON k.country = c.country
              WHERE c.market_value IS NOT NULL AND {where}
              ORDER BY v {'DESC' if order == 'desc' else 'ASC'}, c.company_id LIMIT {n}"""
    df = con.execute(sql).df()
    if df.empty:
        return no_data("ranking", p, "Market value", f"No market values for {group}.", sql)
    when = df.d.max()
    notes = ["Market value = the latest month-end share price x the shares the listing stands for (all classes)."]
    if cur != "EUR":
        rate = con.execute(f"""SELECT per_eur, date FROM fx_rates WHERE currency = {q(cur)} AND date <= DATE '{when:%Y-%m-%d}'
                               ORDER BY date DESC LIMIT 1""").fetchone()
        if rate is None:
            cur = "EUR"
            notes.append(f"No exchange rate for {p['currency']} at that date: shown in EUR.")
        else:
            df["v"] = df.v * rate[0]
            notes.append(f"Converted from EUR at the ECB rate of {rate[1]:%d %b %Y}: {rate[0]:,.4g} {cur} per EUR.")
    title = f"The {len(df)} {word} {group} by market value ({cur}), {when:%d %b %Y}"
    table = pd.DataFrame({"Rank": range(1, len(df) + 1), "Company": df.name,
                          f"Market value ({cur})": [money(v, cur) for v in df.v], "Price date": df.d.astype(str)})
    if p["show_share"]:
        _add_share(con, df, table, where, notes, "market_value", today=True)
    chart = _share_chart(df, p, title, mode) or charts.bars(list(zip(df.name, df.v)), title, f"Market value ({cur})",
                                                            mode=mode)
    text = (f"The {word} {group} by market value on {when:%d %b %Y}: "
            + ", ".join(f"{r.name} ({money(r.v, cur)})" for r in df.head(3).itertuples()) + (" and others" if len(df) > 3 else "") + ".")
    return Answer("ranking", p | {"n": n, "order": order, "currency": None if cur == "EUR" else cur}, title, table=table,
                  rows=list(zip(df.company_id, df.v)), chart=chart, notes=notes, sql=[sql], text=text)


def _ranking_metric(con, vals, p, n, order, where, group, word, mode):
    metric, cur = p["metric"], p["currency"] or "EUR"
    lab, unit = label(vals, metric), unit_kind(vals, metric)
    col = cy_col(metric)
    year = p["year"] or complete_year(con, col, where)
    if year is None:
        return no_data("ranking", p, lab, f"No {group} report {lab.lower()} in the data.")
    sql = f"""SELECT f.company_id, c.name, f.value, f.currency, f.value_eur AS v, {amount_sql(cur)} AS amount, f.eur_rate,
                     f.eur_rate_basis, f.restated, f.derived, f.correction, f.split_factor, f.filing_id
              FROM figures f JOIN metrics m USING (metric) {GROUP_JOIN}
              WHERE f.metric = {q(metric)} AND f.fiscal_year = {year} AND f.value_eur IS NOT NULL AND {where}
              ORDER BY f.value_eur {'DESC' if order == 'desc' else 'ASC'}, f.company_id LIMIT {n}"""
    df = con.execute(sql).df()
    shown_cur = f" ({cur})"
    title = f"The {len(df)} {word} {group} by {lab.lower()}{shown_cur}, fiscal {year}"
    if df.empty:
        return no_data("ranking", p, title, f"No {group} report {lab.lower()} for fiscal {year}.", sql)
    notes = (newest_note(con, col, where, year) if not p["year"] else []) + [
        "Ranked in EUR (each company's figure at its own rate), so currencies compare."]
    table = pd.DataFrame({"Rank": range(1, len(df) + 1), "Company": df.name,
                          f"{lab}{shown_cur}": [money(a, cur, unit) for a in df.amount],
                          "As reported": [money(v, c, unit) for v, c in zip(df.value, df.currency)],
                          "Notes": ["; ".join(x for x in (rate_note(r, cur), flags(r)) if x) for r in df.itertuples()]})
    if p["show_share"]:
        _add_share(con, df, table, where, notes, col, year=year)
    # D95: a sparkline per company - its EUR figure over the five years to the ranked one (a list the app draws)
    tr = con.execute(f"""SELECT company_id, fiscal_year, value_eur FROM figures WHERE metric = {q(metric)}
                         AND company_id IN ({ids(df.company_id)}) AND fiscal_year BETWEEN {year - 4} AND {year}
                         AND value_eur IS NOT NULL""").fetchall()
    by = {(c, y): v for c, y, v in tr}
    trend = [[by[(c, y)] for y in range(year - 4, year + 1) if (c, y) in by] for c in df.company_id]
    if sum(len(t) >= 2 for t in trend) >= 2:
        table[TREND] = [t if len(t) >= 2 else None for t in trend]
    chart = _share_chart(df, p, title, mode) or charts.bars(list(zip(df.name, df.amount)), title, f"{lab}{shown_cur}", mode=mode)
    text = (f"The {word} {group} by {lab.lower()} in fiscal {year}: "
            + ", ".join(f"{r.name} ({money(r.amount, cur, unit)})" for r in df.head(3).itertuples())
            + (" and others" if len(df) > 3 else "") + ".")
    if p["show_share"]:
        text += f" Together {df.share.sum():.0%} of the group's total."
    return Answer("ranking", p | {"n": n, "order": order, "year": year, "currency": cur}, title, table=table,
                  rows=list(zip(df.company_id, df.amount)), chart=chart,
                  sources=sources(con, list(zip(df.company_id, df.filing_id))), notes=notes, sql=[sql], text=text)


def _add_share(con, df, table, where, notes, col, year=None, today=False):
    """Each company's share of the whole group's total (not only of those shown)."""
    if today:
        total, k = con.execute(f"""SELECT sum(c.market_value), count(*) FROM companies c JOIN countries k ON k.country = c.country
                                   WHERE c.market_value IS NOT NULL AND {where}""").fetchone()
    else:
        total, k = con.execute(f"""SELECT sum(y.{col}), count(*) FROM company_years y {GROUP_JOIN}
                                   WHERE y.fiscal_year = {year} AND y.{col} IS NOT NULL AND {where}""").fetchone()
    df["share"] = df.v / total if total else None
    table["Share of the total"] = [f"{s:.1%}" if pd.notna(s) else "-" for s in df.share]
    notes.append(f"Shares of the total of all {k} companies of the group with the figure.")


def _share_chart(df, p, title, mode):
    """Shares of a total as one segmented bar: the companies shown (5 or fewer) and all the others."""
    if not p["show_share"] or "share" not in df or len(df) > 5 or df.share.isna().any() or (df.v < 0).any():
        return None
    parts = [(r.name, r.share) for r in df.itertuples()]
    rest = 1 - df.share.sum()
    if rest > 0.0005:
        parts.append(("All others", rest))
    return charts.segmented(parts, title, mode)


# ---------------------------------------------------------------- 5. screen

OP_TEXT = {">": "above", ">=": "at least", "<": "below", "<=": "at most"}


def screen(con, vals, p, mode):
    conds = p["conditions"]
    where = peer_where(p)
    group = peer_text(p, con)
    first = conds[0]["measure"]
    year = p["year"] or complete_year(con, cy_col(first), where)
    sort = p["sort_by"] or first
    # 'P/E below 12' lists the cheapest first; 'margin above 20%' the highest first
    order = p["order"] or ("asc" if not p["sort_by"] and conds[0]["op"] in ("<", "<=") else "desc")
    n = p["n"] or 25
    measures = list(dict.fromkeys([c["measure"] for c in conds] + [sort]))
    test = " AND ".join(f"y.{cy_col(c['measure'])} {c['op']} {c['threshold']!r}" for c in conds)
    cols = ", ".join(f"y.{cy_col(m)} AS {m}" for m in measures)
    if not year:
        return no_data("screen", p, "Screen", f"No {group} have the figures to screen in any year.")
    ok, left_out = comparable(con, measures, year, where)
    sql = f"""SELECT y.company_id, c.name, {cols} FROM company_years y {GROUP_JOIN}
              WHERE y.fiscal_year = {year} AND {test} AND {ok} AND {where}
              ORDER BY y.{cy_col(sort)} {'DESC' if order == 'desc' else 'ASC'} NULLS LAST, y.company_id"""
    df = con.execute(sql).df()
    rule = " and ".join(f"{label(vals, c['measure']).lower()} {OP_TEXT[c['op']]} "
                        f"{measure_text(c['threshold'], vals, c['measure'])}" for c in conds)
    Group = group[0].upper() + group[1:]
    # three conditions or more make a title of 150+ characters: the title counts them, a note lists them (2026-11-30)
    many = len(conds) >= 3
    title = (f"{Group} meeting {len(conds)} conditions, fiscal {year}" if many else
             f"{Group} with {rule}, fiscal {year}")
    if df.empty:
        return no_data("screen", p, title, f"No {group} meet {rule} in fiscal {year}.", sql)
    screened = con.execute(f"""SELECT count(*) FROM company_years y {GROUP_JOIN} WHERE y.fiscal_year = {year}
                               AND {" AND ".join(f"y.{cy_col(c['measure'])} IS NOT NULL" for c in conds)} AND {where}""").fetchone()[0]
    shown = df.head(n)
    notes = ([f"The conditions: {rule}."] if many else []) + \
        [f"{len(df)} of the {screened} {group} with all the figures for fiscal {year} meet the conditions"
         + (f"; the first {n} shown, by {label(vals, sort).lower()}." if len(df) > n else ".")]
    notes += [measure_note(vals, m) for m in measures if m in MARKET][:1] + left_out
    if p.get("currency") not in (None, "EUR") and any(vals.unit(x) in ("currency", "currency_per_share") for x in measures):
        # thresholds and amounts stay in EUR: one scale for every company, whatever it reports in (2026-12-01)
        notes.append(f"A screen tests and shows amounts in EUR, one scale for every company; your {p['currency']} "
                     "setting applies to the other answers.")
    table = pd.DataFrame({"Company": shown.name, **{label(vals, m): [measure_text(v, vals, m) for v in shown[m]] for m in measures}})
    if len({c["measure"] for c in conds}) >= 2 and len(df) >= 3:
        x, y = conds[0]["measure"], conds[1]["measure"]
        every = df.head(MAX_POINTS)                  # the chart shows every match; the table the first n
        chart = charts.scatter(list(zip(every.name, every[x], every[y])), title, label(vals, x), label(vals, y),
                               vals.unit(x) == "percent", vals.unit(y) == "percent", mode)
    else:
        chart = charts.bars(list(zip(shown.name, shown[sort])), title,
                            label(vals, sort) + (" (EUR)" if vals.unit(sort) == "currency" else ""),
                            percent=vals.unit(sort) == "percent",
                            multiple=vals.unit(sort) == "multiple" and sort in RATIOS, mode=mode)
    text = (f"{len(df)} {group} meet {rule} in fiscal {year}: "
            + ", ".join(shown.name.head(5)) + (" and others" if len(df) > 5 else "") + ".")
    return Answer("screen", p | {"year": year, "sort_by": sort, "order": order, "n": n}, title, table=table,
                  rows=list(zip(shown.company_id, shown[sort])), chart=chart,
                  sources=year_sources(con, shown.company_id, [year]), notes=notes, sql=[sql], text=text)


# ---------------------------------------------------------------- 6. group_trend

def group_trend(con, vals, p, mode):
    m = p["metric"]
    col = cy_col(m)
    unit = vals.unit(m)
    stat = p["stat"] or ("total" if unit == "currency" else "median")
    where = peer_where(p)
    group = peer_text(p, con)
    to = p["to_year"] or complete_year(con, col, where)
    if to is None:
        return no_data("group_trend", p, label(vals, m), f"No {group} have {label(vals, m).lower()} in the data.")
    frm = p["from_year"] or to - 5
    k = to - frm + 1
    agg = {"total": "sum", "median": "median", "average": "avg"}[stat]
    cur = (p.get("currency") or "EUR") if unit in ("currency", "currency_per_share") else "EUR"

    def query(cur):
        # the same companies every year: those with the measure in each year of the span; v in the reader's currency
        sql = f"""WITH g AS (SELECT y.company_id, y.fiscal_year, {cy_amount(vals, m, cur)} AS v FROM company_years y
                             {GROUP_JOIN} WHERE y.fiscal_year BETWEEN {frm} AND {to} AND y.{col} IS NOT NULL AND {where}),
                       members AS (SELECT company_id FROM g GROUP BY 1 HAVING count(DISTINCT fiscal_year) = {k})
                  SELECT fiscal_year, {agg}(v) AS v, count(*) AS n, count(v) AS n_rate FROM g JOIN members USING (company_id)
                  GROUP BY 1 ORDER BY 1"""
        return sql, con.execute(sql).df()
    sql, df = query(cur)
    conv = []
    if cur != "EUR" and (df.n_rate < df.n).any():
        sql, df = query("EUR")                           # a company-year without a rate: the whole answer in EUR, said
        conv, cur = [f"No {p['currency']} rate for every company's year: shown in EUR."], "EUR"
    elif cur != "EUR":
        conv = [converted_note(cur)]
    lab = label(vals, m)
    # "total total assets" (2026-11-30 sweep): a total of a figure already called a total is named once
    what = lab.lower() if stat == "total" and lab.lower().startswith("total ") else f"{stat} {lab.lower()}"
    What = what[0].upper() + what[1:]
    amount = unit in ("currency", "currency_per_share")
    title = f"{group[0].upper() + group[1:]}: {what}{f' ({cur})' if amount else ''}, {frm}-{to}"
    if df.empty or df.n.iloc[0] < 3:
        return no_data("group_trend", p, title, f"Fewer than 3 {group} report {lab.lower()} in every year {frm}-{to}; "
                       "a shorter span may have more.", sql)
    members = int(df.n.iloc[0])
    notes = [f"The same {members} {group} in every year (those reporting {lab.lower()} for each year {frm}-{to}), so "
             "companies joining the data are not counted as growth.", measure_note(vals, m)] + conv
    if unit == "currency" and stat == "total":
        notes.append(f"A total in {cur} moves with exchange rates as well as with the figures.")
    years = [str(y) for y in df.fiscal_year]
    chart = charts.line({f"{stat.capitalize()} of {members} companies": list(zip(years, df.v))}, title,
                        What + (f" ({cur})" if amount else ""), percent=unit == "percent", mode=mode)
    table = pd.DataFrame({"Fiscal year": years, What: [measure_text(v, vals, m, cur) for v in df.v],
                          "Companies": df.n})
    a, b = df.v.iloc[0], df.v.iloc[-1]
    text = f"{What} of {members} {group}: {measure_text(b, vals, m, cur)} in fiscal {to}"
    if unit == "currency" and a and a > 0:
        text += f", {b / a - 1:+.1%} since {frm}"
    elif unit == "percent":
        text += f", against {measure_text(a, vals, m)} in {frm}"
    p = p | {"currency": None if cur == "EUR" else cur}
    return Answer("group_trend", p | {"stat": stat, "from_year": frm, "to_year": to}, title, table=table,
                  rows=list(zip(years, df.v)), chart=chart, notes=notes, sql=[sql], text=text + ".")


# ---------------------------------------------------------------- 7. peer_benchmark

def peer_benchmark(con, vals, p, mode):
    cid, m = p["company"], p["metric"]
    col = cy_col(m)
    name = names(con, [cid])[cid]
    lab = label(vals, m)
    year = p["year"] or con.execute(f"""SELECT max(fiscal_year) FROM company_years WHERE company_id = {q(cid)}
                                        AND {col} IS NOT NULL""").fetchone()[0]
    if year is None:
        return no_data("peer_benchmark", p, f"{name}: {lab}", f"{name} has no {lab.lower()} in the data.")
    cur = (p.get("currency") or "EUR") if vals.unit(m) in ("currency", "currency_per_share") else "EUR"
    conv = []
    if cur != "EUR":
        # a rate for every company-year of that fiscal year in the asked currency, else the answer in EUR, said
        missing = con.execute(f"""SELECT count(*) FROM company_years y WHERE y.fiscal_year = {year}
                                  AND y.{col} IS NOT NULL AND {cy_amount(vals, m, cur)} IS NULL""").fetchone()[0]
        conv, cur = (([f"No {cur} rate for every company's year: shown in EUR."], "EUR") if missing
                     else ([converted_note(cur)], cur))
    amt = cy_amount(vals, m, cur)
    me = con.execute(f"""SELECT {amt}, c.sector, c.country, k.region, c.is_bank FROM company_years y {GROUP_JOIN}
                         WHERE y.company_id = {q(cid)} AND y.fiscal_year = {year}""").fetchone()
    if me is None or me[0] is None:
        return no_data("peer_benchmark", p, f"{name}: {lab}", f"{name} has no {lab.lower()} for fiscal {year}.")
    value, sector, country, region, is_bank = me
    given = {k: p[k] for k in ("country", "region", "group", "sector", "banks") if p.get(k)}
    tries = [given] if given else [
        {"sector": sector, "region": region, **({"banks": True} if is_bank else {})},
        {"sector": sector, **({"banks": True} if is_bank else {})}, {"region": region}]
    for g in tries:
        g = {k: v for k, v in g.items() if v}
        where = peer_where(g)
        sql = f"""SELECT y.company_id, c.name, {amt} AS v FROM company_years y {GROUP_JOIN}
                  WHERE y.fiscal_year = {year} AND y.{col} IS NOT NULL AND {where} ORDER BY v DESC, y.company_id"""
        df = con.execute(sql).df()
        if len(df[df.company_id != cid]) >= MIN_PEERS or given:
            break
    group = peer_text(g, con)
    title = f"{name}: {lab.lower()} against {group}, fiscal {year}"
    if cid not in set(df.company_id):
        df = pd.concat([df, pd.DataFrame([{"company_id": cid, "name": name, "v": value}])]).sort_values("v", ascending=False)
    peers = df[df.company_id != cid]
    if len(peers) < 3:
        return no_data("peer_benchmark", p, title, f"Fewer than 3 {group} have a {lab.lower()} for fiscal {year}.", sql)
    med = float(peers.v.median())
    rank = int((df.v > value).sum()) + 1
    below = float((peers.v < value).mean())
    notes = [f"Peers: {len(peers)} {group} with a {lab.lower()} for fiscal {year}"
             + ("" if given else " (the company's own sector and region, widened when fewer than "
                f"{MIN_PEERS} peers)") + ".", measure_note(vals, m)] + conv
    pct = vals.unit(m) == "percent"
    axis = lab + (f" ({cur})" if vals.unit(m) in ("currency", "currency_per_share") else "")
    chart = charts.strip(list(zip(df.name, df.v)), name, med, title, axis, percent=pct, mode=mode)
    table = pd.DataFrame({"": [name, "Peers' median", "Rank", "Above this share of peers"],
                          axis: [measure_text(value, vals, m, cur), measure_text(med, vals, m, cur),
                                 f"{rank} of {len(df)}", f"{below:.0%}"]})
    text = (f"{name}'s {lab.lower()} in fiscal {year} is {measure_text(value, vals, m, cur)} against a median of "
            f"{measure_text(med, vals, m, cur)} for {len(peers)} {group}: {rank} of {len(df)}, above {below:.0%} of them.")
    p = p | {"currency": None if cur == "EUR" else cur}
    return Answer("peer_benchmark", p | {"year": year} | g, title, table=table,
                  rows=[(cid, value), ("median", med), ("rank", rank)], chart=chart,
                  sources=year_sources(con, [cid], [year]), notes=notes, sql=[sql], text=text)


# ---------------------------------------------------------------- 8. ratio_trend

def _ratio_rows(con, cids, ratio, frm, to):
    r = RATIOS[ratio]
    cond = "b.value > 0" if r.positive_den else "b.value <> 0"
    sql = f"""SELECT a.company_id, a.fiscal_year, a.value / b.value AS ratio, a.filing_id, b.filing_id AS filing_id_b
              FROM figures a JOIN figures b ON a.company_id = b.company_id AND a.fiscal_year = b.fiscal_year
              WHERE a.metric = {q(r.num)} AND b.metric = {q(r.den)} AND {cond}
                AND a.company_id IN ({ids(cids)}) AND a.fiscal_year BETWEEN {frm} AND {to}
              ORDER BY a.fiscal_year, a.company_id"""
    df = con.execute(sql).df()
    return {(r_.company_id, r_.fiscal_year): r_.ratio for r_ in df.itertuples()}, sql


def ratio_trend(con, vals, p, mode):
    cids, ratio = p["companies"], p["ratio"]
    r = RATIOS[ratio]
    num, den, lab = r.num, r.den, r.label
    nm = names(con, cids)
    both = con.execute(f"""SELECT max(a.fiscal_year) FROM figures a JOIN figures b USING (company_id, fiscal_year)
                           WHERE a.metric = {q(num)} AND b.metric = {q(den)} AND a.company_id IN ({ids(cids)})""").fetchone()[0]
    if both is None:
        return no_data("ratio_trend", p, lab, _missing_parts(con, vals, cids, nm, num, den, lab))
    to = p["to_year"] or both
    frm = p["from_year"] or (to - 9 if len(cids) == 1 else to - 4)
    rs, sql = _ratio_rows(con, cids, ratio, frm, to)
    span = f"{frm}" if frm == to else f"{frm}-{to}"
    title = f"{lab}, {span}"
    notes = []
    for c in cids:
        if not any(k[0] == c for k in rs):
            notes.append(_missing_parts(con, vals, [c], nm, num, den, lab, frm, to))
    if not rs:
        return no_data("ratio_trend", p, title, " ".join(notes), sql)
    title = f"{lab}, {_span([y for _, y in rs])}"
    notes.append(measure_note(vals, ratio))
    if any(v < 0 for v in rs.values()) and ratio in ("roe", "debt_to_equity", "equity_to_assets"):
        notes.append("A negative value can mean negative equity, not only a loss.")
    keys = sorted(rs, key=lambda k: (k[1], cids.index(k[0])))
    table = pd.DataFrame({"Company": [nm[c] for c, _ in keys], "Fiscal year": [str(y) for _, y in keys],
                          lab: [ratio_text(rs[k], ratio) for k in keys]})
    present = [c for c in cids if any(k[0] == c for k in rs)]
    if frm == to:
        chart = charts.bars([(nm[c], rs.get((c, to))) for c in present], title, lab, percent=r.percent,
                            multiple=not r.percent, mode=mode)
    else:
        years = [str(y) for y in range(min(y for _, y in rs), to + 1)]
        chart = charts.line({nm[c]: [(y, rs.get((c, int(y)))) for y in years] for c in present}, title, lab,
                            percent=r.percent, mode=mode)
    ly = max(y for _, y in rs)
    text = f"{lab} in fiscal {ly}: " + ", ".join(f"{nm[c]} {ratio_text(rs[(c, ly)], ratio)}" for c in present if (c, ly) in rs) + "."
    df = con.execute(sql).df()
    return Answer("ratio_trend", p | {"from_year": frm, "to_year": to}, title, table=table,
                  rows=[(f"{c}|{y}", rs[(c, y)]) for c, y in keys], chart=chart,
                  sources=sources(con, list(zip(df.company_id, df.filing_id)) + list(zip(df.company_id, df.filing_id_b))),
                  notes=notes, sql=[sql], text=text)


def _missing_parts(con, vals, cids, nm, num, den, lab, frm=None, to=None) -> str:
    yr = f" AND fiscal_year BETWEEN {frm} AND {to}" if frm else ""
    have = {(c, m) for c, m in con.execute(f"""SELECT DISTINCT company_id, metric FROM figures WHERE company_id IN ({ids(cids)})
                                               AND metric IN ({q(num)}, {q(den)}){yr}""").fetchall()}
    out = []
    for c in cids:
        lacking = [label(vals, m).lower() for m in (num, den) if (c, m) not in have]
        span = f" for {frm}-{to}" if frm and frm != to else (f" for {frm}" if frm else "")
        out.append(f"{nm[c]}: no {lab.lower()}" + (f" - it reports no {' and no '.join(lacking)}{span} in the data."
                                                   if lacking else f"{span} (no year with both figures)."))
    return " ".join(out)


# ---------------------------------------------------------------- 9. growth_compare

def growth_compare(con, vals, p, mode):
    metric = p["metric"]
    lab = label(vals, metric)
    named = bool(p["companies"])
    where = f"c.company_id IN ({ids(p['companies'])})" if named else peer_where(p)
    to = p["to_year"] or con.execute(f"""SELECT max(f.fiscal_year) FROM figures f {GROUP_JOIN}
                                         WHERE f.metric = {q(metric)} AND {where}""").fetchone()[0]
    frm = p["from_year"] or (to - 5 if to else None)       # no period named: the last five years
    start_note = None
    if named and to and frm:
        # companies named whose figures start after the year asked (European filings from fiscal 2020): growth is
        # measured from the first year they all have, and said - never "no growth to show" for all (2026-12-01:
        # "since 2019: Shell, BP or TotalEnergies?")
        firsts = dict(con.execute(f"""SELECT company_id, min(fiscal_year) FROM figures
                                      WHERE metric = {q(metric)} AND value > 0 AND company_id IN ({ids(p['companies'])})
                                      GROUP BY 1""").fetchall())
        if firsts and all(c in firsts for c in p["companies"]) and max(firsts.values()) > frm:
            later = max(firsts.values())
            if later < to:
                nm0 = names(con, p["companies"])
                late = [nm0[c] for c in p["companies"] if firsts[c] > frm]
                start_note = (f"{', '.join(late)}: figures in the data start in fiscal "
                              f"{min(firsts[c] for c in p['companies'] if firsts[c] > frm)}, so growth is measured "
                              f"from fiscal {later}, the first year all have.")
                frm = later
    if to is None or to <= frm:
        return no_data("growth_compare", p, lab, f"No later year than {frm} to measure growth to.")
    yrs = to - frm
    n = p["n"] or (len(p["companies"]) if named else 10)
    growth = "b.value / a.value - 1" if yrs == 1 else f"power(b.value / a.value, 1.0 / {yrs}) - 1"
    sql = f"""SELECT a.company_id, c.name, a.value AS v_from, b.value AS v_to, a.currency, {growth} AS growth,
                     a.filing_id, b.filing_id AS filing_id_b
              FROM figures a JOIN figures b ON a.company_id = b.company_id AND b.metric = a.metric AND b.fiscal_year = {to}
              JOIN companies c ON c.company_id = a.company_id JOIN countries k ON k.country = c.country
              WHERE a.metric = {q(metric)} AND a.fiscal_year = {frm} AND a.value > 0 {'' if yrs == 1 else 'AND b.value > 0'}
                AND {where}
              ORDER BY growth DESC, a.company_id LIMIT {n}"""
    df = con.execute(sql).df()
    kind = "growth" if yrs == 1 else "average annual growth"
    group = "" if named else f" of {peer_text(p, con)}"
    title = f"{lab}: {kind}{group}, {frm}-{to}"
    notes = [f"Growth in the reported currency (currency moves are not growth); {kind} "
             + ("from one year to the next." if yrs == 1 else f"= (fiscal {to} / fiscal {frm}) ^ (1/{yrs}) - 1.")]
    if start_note:
        notes.insert(0, start_note)
    if named:
        nm = names(con, p["companies"])
        for c in p["companies"]:
            if c not in set(df.company_id):
                notes.append(f"{nm[c]}: no growth to show - it needs a positive {lab.lower()} in {frm}"
                             + ("" if yrs == 1 else f" and {to}") + " in the data.")
    else:
        notes.append(f"Only companies with a positive {lab.lower()} in {frm}: growth from a loss has no meaning.")
    if df.empty:
        reason = (" ".join(notes[1:]) if named else
                  f"No {peer_text(p, con)} have a positive {lab.lower()} in {frm} and a figure for {to}.")
        return no_data("growth_compare", p, title, reason + " " + notes[0], sql)
    u = unit_kind(vals, metric)                 # shares and per-share figures are no amount of money
    table = pd.DataFrame({"Company": df.name, f"Fiscal {frm}": [money(v, c, u) for v, c in zip(df.v_from, df.currency)],
                          f"Fiscal {to}": [money(v, c, u) for v, c in zip(df.v_to, df.currency)],
                          kind.capitalize(): [nozero(f"{g:+.1%}") for g in df.growth]})
    chart = charts.bars(list(zip(df.name, df.growth)), title, kind.capitalize(), percent=True, mode=mode)
    yearly = _yearly_growth(con, metric, df.iloc[0], frm, to) if named and len(p["companies"]) == 1 and yrs > 1 else None
    if yearly is not None:          # one company over several years: each year's growth, the average in the headline
        table = yearly
        pts = [(y, float(g.rstrip("%")) / 100) for y, g in zip(yearly["Fiscal year"], yearly["Growth"]) if g != "-"]
        chart = charts.bars(pts, f"{df.iloc[0]['name']}: {lab.lower()} growth by year, {frm}-{to}", "Growth",
                            percent=True, mode=mode)
    top = df.iloc[0]
    text = f"{top['name']} grew {lab.lower()} the most, {top.growth:+.1%}" + ("" if yrs == 1 else " a year") + f" from {frm} to {to}."
    if named and len(df) > 1:
        text = "Average annual growth" if yrs > 1 else "Growth"
        text += f" of {lab.lower()}, {frm}-{to}: " + ", ".join(f"{r.name} {r.growth:+.1%}" for r in df.itertuples()) + "."
    if start_note:
        text += f" Measured from fiscal {frm}, the first year all of them have in the data."
    return Answer("growth_compare", p | {"from_year": frm, "to_year": to, "n": n}, title, table=table, rows=list(zip(df.company_id, df.growth)),
                  chart=chart, sources=sources(con, list(zip(df.company_id, df.filing_id)) + list(zip(df.company_id, df.filing_id_b))),
                  notes=notes, sql=[sql], text=text)


def _yearly_growth(con, metric, row, frm, to):
    """One company's figure for every year from frm to to, and each year's growth on the year before (from a
    positive base only; a missing year leaves a gap, never a growth over two years)."""
    s = con.execute("""SELECT fiscal_year, value, currency FROM figures WHERE company_id = ? AND metric = ?
                       AND fiscal_year BETWEEN ? AND ? ORDER BY fiscal_year""",
                    [row["company_id"], metric, frm, to]).df()
    if len(s) < 3:
        return None
    growth, prev = [], {}
    for y, v in zip(s.fiscal_year, s.value):
        b = prev.get(y - 1)
        growth.append(f"{v / b - 1:+.1%}" if b and b > 0 and v is not None else "-")
        prev[y] = v
    return pd.DataFrame({"Fiscal year": s.fiscal_year.astype(str), "Reported": [money(v, c) for v, c in zip(s.value, s.currency)],
                         "Growth": growth})


# ---------------------------------------------------------------- 10. peer_scatter


def peer_scatter(con, vals, p, mode):
    x, y = p["x"], p["y"]
    where = peer_where(p)
    year = p["year"] or complete_year(con, cy_col(x), where)
    group = peer_text(p, con)
    ok, left_out = comparable(con, [x, y], year, where) if year else ("TRUE", [])
    sql = f"""SELECT c.company_id, c.name, y.{cy_col(x)} AS x, y.{cy_col(y)} AS y FROM company_years y {GROUP_JOIN}
              WHERE y.fiscal_year = {year} AND y.{cy_col(x)} IS NOT NULL AND y.{cy_col(y)} IS NOT NULL AND {ok} AND {where}
              ORDER BY c.company_id LIMIT {MAX_POINTS}"""
    df = con.execute(sql).df() if year else pd.DataFrame()
    title = f"{label(vals, y)} against {label(vals, x).lower()}: {group}, fiscal {year}"
    if len(df) < 3:
        when = f"for fiscal {year}" if year else "in any year"
        return no_data("peer_scatter", p, title, f"Fewer than 3 {group} have both figures {when}.", sql)
    xl = label(vals, x) + (" (EUR)" if vals.unit(x) == "currency" else "")
    yl = label(vals, y) + (" (EUR)" if vals.unit(y) == "currency" else "")
    y_range, out = None, pd.DataFrame()
    if len(df) >= 20:
        lo, hi = df.y.quantile(0.02), df.y.quantile(0.98)
        pad = (hi - lo) * 0.1 or abs(hi) * 0.1 or 1.0
        y_range = (lo - pad, hi + pad)
        out = df[(df.y < y_range[0]) | (df.y > y_range[1])]
    chart = charts.scatter(list(zip(df.name, df.x, df.y)), title, xl, yl, vals.unit(x) == "percent",
                           vals.unit(y) == "percent", mode, y_range=y_range if len(out) else None)
    table = pd.DataFrame({"Company": df.name, xl: [measure_text(v, vals, x) for v in df.x],
                          yl: [measure_text(v, vals, y) for v in df.y]})
    notes = [f"{len(df)} {group} with both figures."] + left_out
    if len(out):
        notes.append("Beyond the chart's range (in the table): " + ", ".join(
            f"{r.name} ({measure_text(r.y, vals, y)})" for r in out.sort_values("y").head(8).itertuples())
            + (" and others" if len(out) > 8 else "") + ".")
    if len(df) == MAX_POINTS:
        notes.append(f"Shown: the first {MAX_POINTS}; narrow the group for all.")
    corr = df.x.rank().corr(df.y.rank())             # Spearman's rank correlation, without scipy
    text = (f"{len(df)} {group} in fiscal {year}; the rank correlation between {label(vals, x).lower()} and "
            f"{label(vals, y).lower()} is {corr:.2f}.")
    return Answer("peer_scatter", p | {"year": year}, title, table=table, rows=list(zip(df.company_id, df.y)), chart=chart,
                  notes=notes, sql=[sql], text=text)


# ---------------------------------------------------------------- 11. price_history

def price_history(con, vals, p, mode):
    cids = p["companies"]
    nm = names(con, cids)
    cur = p["currency"] or "EUR"
    last = con.execute(f"SELECT max(price_date) FROM prices_monthly WHERE company_id IN ({ids(cids)})").fetchone()[0]
    if last is None:
        return no_data("price_history", p, "Share price", "No share prices for " + ", ".join(nm[c] for c in cids) + " in the data.")
    to = pd.Timestamp(p["to_date"] or last).date()
    frm = pd.Timestamp(p["from_date"]).date() if p["from_date"] else (pd.Timestamp(to) - pd.DateOffset(years=5)).date()
    freq = p["frequency"] or ("daily" if (to - frm).days <= 92 else "monthly")
    notes = ["Prices adjusted for splits, so they compare over time (not for dividends)."]
    if freq == "daily" and not has_daily(con):
        freq = "monthly"
        notes.append("Daily prices are not available right now: monthly closes shown.")
    frames, sqls = [], []
    unadj = bool(con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'prices_unadjusted'").fetchone()[0])
    for cid in cids:
        tcur = con.execute(f"SELECT trading_currency FROM companies WHERE company_id = {q(cid)}").fetchone()[0]
        tcur = MINOR_UNITS.get(tcur, tcur)          # prices are stored in major units (GBP, not pence)
        sql = _price_sql(cid, cur, tcur, freq, frm, to, unadj)
        sqls.append(sql)
        df = con.execute(sql).df().assign(company_id=cid)
        if df.empty:
            notes.append(f"No share prices for {nm[cid]} between {frm} and {to}.")
        elif cur != tcur:
            notes.append(f"{nm[cid]} trades in {tcur}; converted at each day's ECB rate.")
        frames.append(df)
    df = pd.concat(frames)
    if df.empty:
        return no_data("price_history", p, "Share price", " ".join(notes[1:]), sqls[0])
    p_out = p | {"from_date": str(frm), "to_date": str(to), "frequency": freq, "currency": cur}
    if len(cids) == 1:
        name = nm[cids[0]]
        title = f"{name}: share price ({cur}), {frm:%b %Y} - {to:%b %Y}"
        chart = charts.line({name: list(zip(pd.to_datetime(df.d), df.price))}, title, f"Price ({cur})", mode=mode, dates=True)
        table = pd.DataFrame({"Date": df.d.astype(str), f"Close ({cur})": [f"{v:,.2f}" if pd.notna(v) else "-" for v in df.price]})
        a, b = df.price.iloc[0], df.price.iloc[-1]
        text = f"{name}'s share price: {cur} {b:,.2f} on {df.d.iloc[-1]:%d %b %Y}"
        if pd.notna(a) and a:
            text += f", {b / a - 1:+.1%} since {df.d.iloc[0]:%d %b %Y}"
        return Answer("price_history", p_out, title, table=table, rows=list(zip(df.key, df.price)), chart=chart,
                      notes=notes, sql=sqls, text=text + ".")
    # several: performance from a common start, 100 = the first date all have a price
    start = df.groupby("company_id").d.min().max()
    df = df[df.d >= start] if freq == "daily" else df[df.key >= df[df.d == start].key.min()]
    first = df.sort_values("d").groupby("company_id").price.first()
    df = df.assign(index=df.price / df.company_id.map(first) * 100)
    title = f"Share price performance ({cur}, 100 = {pd.Timestamp(start):%d %b %Y}), to {to:%b %Y}"
    present = [c for c in cids if c in set(df.company_id)]
    chart = charts.line({nm[c]: list(zip(pd.to_datetime(df[df.company_id == c].d), df[df.company_id == c]["index"]))
                         for c in present}, title, "Index (100 = start)", mode=mode, dates=True, index=True)
    lastv = df.sort_values("d").groupby("company_id").last()
    table = pd.DataFrame({"Company": [nm[c] for c in present],
                          f"First close ({cur})": [f"{first[c]:,.2f}" for c in present],
                          f"Last close ({cur})": [f"{lastv.loc[c].price:,.2f}" for c in present],
                          "Change": [f"{lastv.loc[c]['index'] / 100 - 1:+.1%}" for c in present]})
    notes.append("Several companies: each indexed to 100 on the first date all of them have a price.")
    text = f"From {pd.Timestamp(start):%d %b %Y}: " + ", ".join(
        f"{nm[c]} {lastv.loc[c]['index'] / 100 - 1:+.1%}" for c in sorted(present, key=lambda c: -lastv.loc[c]["index"])) + "."
    return Answer("price_history", p_out, title, table=table,
                  rows=[(f"{c}|{k}", v) for c, k, v in zip(df.company_id, df.key, df["index"])], chart=chart,
                  notes=notes, sql=sqls, text=text)


def _price_sql(cid, cur, tcur, freq, frm, to, unadjusted: bool = False) -> str:
    if freq == "daily":
        conv = ("p.close" if cur == tcur else
                "CASE WHEN p.currency = 'EUR' THEN p.close ELSE p.close / r.per_eur END" if cur == "EUR" else
                "(CASE WHEN p.currency = 'EUR' THEN p.close ELSE p.close / r.per_eur END) * t.per_eur")
        if unadjusted:      # a split Yahoo left unadjusted: the closes before it on the basis after (D103, as prices_monthly)
            conv = (f"({conv}) * coalesce((SELECT product(1.0 / x.ratio) FROM prices_unadjusted x "
                    f"WHERE x.company_id = p.company_id AND x.date > p.date::DATE), 1.0)")
        return f"""SELECT strftime(p.date, '%Y-%m-%d') AS key, p.date AS d, {conv} AS price
                   FROM prices_daily p
                   ASOF LEFT JOIN fx_rates r ON r.currency = p.currency AND r.date <= p.date
                   ASOF LEFT JOIN (SELECT * FROM fx_rates WHERE currency = {q(cur)}) t ON t.date <= p.date
                   WHERE p.company_id = {q(cid)} AND p.date BETWEEN '{frm}' AND '{to}' ORDER BY p.date"""
    conv = ("m.close" if cur == tcur else "m.close_eur" if cur == "EUR" else "m.close_eur * t.per_eur")
    return f"""SELECT strftime(m.month, '%Y-%m') AS key, m.price_date AS d, {conv} AS price
               FROM prices_monthly m ASOF LEFT JOIN (SELECT * FROM fx_rates WHERE currency = {q(cur)}) t
                    ON t.date <= m.price_date
               WHERE m.company_id = {q(cid)} AND m.month BETWEEN date_trunc('month', DATE '{frm}') AND DATE '{to}'
               ORDER BY m.month"""


# ---------------------------------------------------------------- 12. valuation

def valuation(con, vals, p, mode):
    cids = p["companies"]
    nm = names(con, cids)
    to = p["to_year"] or latest_year(con, cids, "net_income")
    if to is None:
        return no_data("valuation", p, "Valuation", "No figures to value these companies against.")
    frm = p["from_year"] or to - 4
    cur = p.get("currency") or "EUR"
    sql = f"""SELECT company_id, fiscal_year, price_date, market_value, {cy_amount(vals, 'market_value', cur)} AS mv,
                     pe, pb, ps, dividend_yield
              FROM company_years y WHERE company_id IN ({ids(cids)}) AND fiscal_year BETWEEN {frm} AND {to}
              ORDER BY fiscal_year, company_id"""
    df = con.execute(sql).df()
    conv = []
    if cur != "EUR":
        if (df.market_value.notna() & df.mv.isna()).any():
            df["mv"], conv, cur = df.market_value, [f"No {cur} rate at every price date: market values in EUR."], "EUR"
        else:
            conv = [f"Market values in {cur} at the exchange rate of each price date."]
    title = f"Valuation at fiscal year ends, {frm}-{to}" if frm != to else f"Valuation at the end of fiscal {to}"
    # the serving step checks each year's share count and reads the reviewed ADS ratios (D103), so a market value
    # it gives stands; the listing check here only says why a company has none (2026-12-01: Ryanair's right
    # values, 1 ADS = 2 shares, came with "no valuation - its listed share stands for 2.13 reported shares")
    valued = set(df.company_id[df.market_value.notna()])
    _, notes = _shares_agree(con, [c for c in cids if c not in valued], nm) if set(cids) - valued else (set(), [])
    for c in cids:
        gone = df[(df.company_id == c) & df.market_value.isna()]
        if c in set(df.company_id) and len(gone) and not any(nm[c] in n for n in notes):
            notes.append(f"{nm[c]}: no market value for fiscal {', '.join(map(str, gone.fiscal_year))} (no year-end price, "
                         "shares issued or bought back in bulk that year, or price to book beyond 0.02-200x).")
    df = df[df.market_value.notna()]
    if df.empty:
        return no_data("valuation", p, title, " ".join(notes) or "No share price and share count at these year ends.", sql)
    notes.append(f"Market value = the month-end share price nearest the fiscal year end (within {PRICE_DAYS} days) x the "
                 "year's weighted shares; P/E only with a profit (and 1 or more), P/B only with positive equity; dividend "
                 "yield = dividends paid in the year / market value; all from the company's own report (IFRS or US GAAP).")
    table = pd.DataFrame({"Company": df.company_id.map(nm), "Fiscal year": df.fiscal_year.astype(str),
                          f"Market value ({cur})": [money(v, cur) for v in df.mv],
                          "P/E": [f"{v:.1f}" if pd.notna(v) else "-" for v in df.pe],
                          "P/B": [f"{v:.2f}" if pd.notna(v) else "-" for v in df.pb],
                          "P/S": [f"{v:.2f}" if pd.notna(v) else "-" for v in df.ps],
                          "Dividend yield": [f"{v:.1%}" if pd.notna(v) else "-" for v in df.dividend_yield]})
    last = df[df.fiscal_year == df.fiscal_year.max()]
    text = f"At the end of fiscal {last.fiscal_year.iloc[0]}: " + ", ".join(
        f"{nm[r.company_id]} P/E {r.pe:.1f}" if pd.notna(r.pe) else f"{nm[r.company_id]} no P/E (a loss)"
        for r in last.itertuples()) + "."
    return Answer("valuation", p | {"from_year": frm, "to_year": to, "currency": None if cur == "EUR" else cur}, title,
                  table=table,
                  rows=[(f"{c}|{y}", v) for c, y, v in zip(df.company_id, df.fiscal_year, df.pe)],
                  sources=year_sources(con, df.company_id.unique(), df.fiscal_year.unique()), notes=notes + conv, sql=[sql], text=text)


def _shares_agree(con, cids, nm) -> tuple[set, list]:
    """Companies whose reported share count matches their listing's (after splits): price x shares is then
    their market value. An ADR or a second share class breaks it (Ryanair: 1 ADR = 2.1 reported shares)."""
    rows = con.execute(f"""WITH s AS (SELECT company_id, arg_max(shares, fiscal_year) AS shares FROM company_years
                                      WHERE shares > 0 AND company_id IN ({ids(cids)}) GROUP BY 1)
                           SELECT c.company_id, s.shares, c.listed_shares
                           FROM companies c LEFT JOIN s USING (company_id) WHERE c.company_id IN ({ids(cids)})""").fetchall()
    ok, notes = set(), []
    for cid, shares, listed in rows:
        if not shares or not listed:
            notes.append(f"{nm[cid]}: no valuation - " + ("no share count (neither reported nor from net income / EPS)."
                                                          if not shares else "no listing share count to check it against."))
            continue
        ratio = shares / listed                      # both on today's share basis
        if SHARES_AGREE[0] <= ratio <= SHARES_AGREE[1]:
            ok.add(cid)
        else:
            notes.append(f"{nm[cid]}: no valuation - its listed share stands for {ratio:.3g} reported shares "
                         "(an ADR, another share class, or a share count to check).")
    return ok, notes


# ---------------------------------------------------------------- 13. filing_source

def filing_source(con, vals, p, mode):
    cid = p["company"]
    name = names(con, [cid])[cid]
    year = p["year"] or latest_year(con, [cid], p["metric"])
    mf = f"AND f.metric = {q(p['metric'])}" if p["metric"] else ""
    sql = f"""SELECT f.metric, m.label, m.unit_kind, f.value, f.currency, f.concept, f.derived, f.restated, f.correction,
                     f.filing_id, s.form, s.period_end, s.filed, s.url
              FROM figures f JOIN metrics m USING (metric) LEFT JOIN filings s USING (company_id, filing_id)
              WHERE f.company_id = {q(cid)} AND f.fiscal_year = {year} {mf} ORDER BY m.rowid"""
    df = con.execute(sql).df() if year else pd.DataFrame()
    what = label(vals, p["metric"]).lower() if p["metric"] else "figures"
    title = f"{name}: where the fiscal {year} {what} {'comes' if p['metric'] else 'come'} from"
    if df.empty:
        return no_data("filing_source", p, title, f"No {what} for {name} in fiscal {year}." if year else
                       f"{name} reports no {what} in the data.", sql)
    table = pd.DataFrame({"Metric": df.label, "As reported": [money(v, c, u) for v, c, u in zip(df.value, df.currency, df.unit_kind)],
                          "Report line": df.concept, "Report": df.form, "Filed": df.filed.astype(str), "Link": df.url,
                          "Notes": [flags(r) for r in df.itertuples()]})
    forms = df.drop_duplicates("filing_id")
    text = (f"{name}'s fiscal {year} {what}: from " + ", ".join(f"the {r.form} filed {r.filed:%d %b %Y}"
                                                               for r in forms.itertuples() if pd.notna(r.filed)) + ".")
    return Answer("filing_source", p | {"year": year}, title, table=table, rows=list(zip(df.metric, df.value)),
                  sources=sources(con, [(cid, f) for f in df.filing_id]), sql=[sql], text=text)


# ---------------------------------------------------------------- 14. coverage

def _macro_where(p: dict) -> str:
    """The economies a coverage question names, as macro areas: a country, a region's or a group's countries."""
    if p.get("country"):
        return f"m.area = {q(p['country'])}"
    if p.get("group"):
        return f"m.area IN ({', '.join(q(m) for m in GROUP_MEMBERS[p['group']])})"
    if p.get("region"):
        return f"m.area IN (SELECT country FROM countries WHERE region = {q(p['region'])})"
    return "true"


def _macro_held(con, p: dict) -> tuple[pd.DataFrame, str]:
    sql = f"""SELECT i.indicator, i.name, i.unit, min(m.year) AS first_year, max(m.year) AS last_year,
                     count(DISTINCT m.area) AS areas, string_agg(DISTINCT m.source, ', ' ORDER BY m.source) AS source
              FROM macro m JOIN macro_indicators i USING (indicator)
              WHERE {_macro_where(p)} AND m.value IS NOT NULL GROUP BY 1, 2, 3 ORDER BY i.name"""
    return con.execute(sql).df(), sql


def _place(p: dict, con) -> str:
    return peer_text({k: p.get(k) for k in ("country", "region", "group")}, con).removeprefix("companies").strip() \
        .removeprefix("in ") or "every economy"


def macro_line(con, p: dict) -> str:
    """One line on the economic data held for the place a coverage list names (2026-12-04, the owner: "I asked what
    data do you have about Greece and he answered I have 116 companies. I want the macro data")."""
    if not (p.get("country") or p.get("region") or p.get("group")) or p.get("sector") or p.get("banks"):
        return ""
    df, _ = _macro_held(con, p)
    if df.empty:
        return ""
    return (f" Also {len(df)} economic indicators for {_place(p, con)}, {int(df.first_year.min())}-"
            f"{int(df.last_year.max())} (GDP, inflation, unemployment and more).")


def macro_coverage(con, p, mode):
    """The economic indicators held for a country, region or group (by: indicator): which, which years, from whom."""
    df, sql = _macro_held(con, p)
    place = _place(p, con)
    if df.empty:
        return no_data("coverage", p, f"Economic data: {place}", f"No economic indicators for {place} in the data.")
    many = df.areas.max() > 1
    table = pd.DataFrame({"Indicator": df.name, "Unit": df.unit,
                          "Years": [f"{a}-{b}" for a, b in zip(df.first_year, df.last_year)],
                          **({"Economies": df.areas} if many else {}), "Source": df.source})
    sources = sorted({s for x in df.source for s in x.split(", ")})
    text = (f"{len(df)} economic indicators for {place} in the data ({' and '.join(sources)}), "
            f"{int(df.first_year.min())}-{int(df.last_year.max())}: " + ", ".join(df.name) + ".")
    notes = ["Past years only, as the World Bank and the IMF publish them; no forecasts.",
             "Ask for one by name, e.g. \"Greece's GDP growth since 2015\" or \"inflation in Greece and Italy\"."]
    return Answer("coverage", p | {"by": "indicator"}, f"Economic data: {place}", table=table,
                  rows=[("count", len(df))], notes=notes, sql=[sql], text=text)


def coverage(con, vals, p, mode):
    if p.get("by") == "indicator":
        return macro_coverage(con, p, mode)
    where = peer_where(p)
    group = peer_text(p, con)
    total = con.execute(f"SELECT count(*) FROM companies c JOIN countries k ON k.country = c.country WHERE {where}").fetchone()[0]
    by = p["by"] or ("list" if total <= MAX_LIST and any(p.get(k) for k in ("country", "region", "group", "sector", "banks"))
                     else ("sector" if p.get("country") else "country"))
    if total == 0:
        return no_data("coverage", p, f"Coverage: {group}", f"No {group} in the data.")
    if by == "list":
        sql = f"""SELECT c.company_id, c.name, k.name AS country, c.sector, c.ticker, c.first_year, c.last_year, c.source
                  FROM companies c JOIN countries k ON k.country = c.country WHERE {where} ORDER BY c.name LIMIT {MAX_LIST}"""
        df = con.execute(sql).df()
        title = f"{group[0].upper() + group[1:]} in the data: {total}"
        table = pd.DataFrame({"Company": df.name, "Country": df.country, "Sector": df.sector.fillna("-"),
                              "Ticker": df.ticker.fillna("-"),
                              "Years": [f"{a}-{b}" if pd.notna(a) else "-" for a, b in zip(df.first_year, df.last_year)],
                              "Filings": df.source.map({"sec": "SEC", "esef": "European (ESEF)", "dart": "Korea (OpenDART)", "edinet": "Japan (EDINET)"})})
        notes = [f"The first {MAX_LIST} of {total} shown."] if total > MAX_LIST else []
        counts = df.sector.fillna("No sector").value_counts()
        chart = charts.bars(list(counts.items()), f"{group[0].upper() + group[1:]} by sector", "Companies", mode=mode) if len(df) > 8 else None
        text = f"{total} {group} in the data: " + ", ".join(df.name.head(8)) + (" and others" if total > 8 else "") + "."
        text += macro_line(con, p)
        return Answer("coverage", p | {"by": by}, title, table=table, rows=[("count", total)],
                      chart=chart, notes=notes, sql=[sql], text=text)
    key = "k.name" if by == "country" else "coalesce(c.sector, 'No sector')"
    top = p.get("n")                                     # "the 3 countries with the most banks": only those
    sql = f"""SELECT {key} AS k, count(*) AS n, min(c.first_year) AS first_year, max(c.last_year) AS last_year
              FROM companies c JOIN countries k ON k.country = c.country WHERE {where} GROUP BY 1 ORDER BY n DESC, k
              {f'LIMIT {int(top)}' if top else ''}"""
    df = con.execute(sql).df()
    title = (f"{group[0].upper() + group[1:]} in the data: the top {len(df)} {by}s of {total}" if top else
             f"{group[0].upper() + group[1:]} in the data by {by}: {total}")
    table = pd.DataFrame({by.capitalize(): df.k, "Companies": df.n,
                          "Years": [f"{a}-{b}" for a, b in zip(df.first_year, df.last_year)]})
    chart = charts.bars(list(zip(df.k, df.n)), title, "Companies", mode=mode)
    notes = ["Coverage: listed companies filing annual reports with the SEC (US and foreign filers) or in the "
             "European ESEF format; Germany, Switzerland and others file elsewhere and are covered only through the SEC."]
    text = f"{total} {group} in the data; most from " + ", ".join(f"{r.k} ({r.n})" for r in df.head(top or 3).itertuples()) + "."
    text += macro_line(con, p)
    return Answer("coverage", p | {"by": by}, title, table=table, rows=list(zip(df.k, df.n)), chart=chart, notes=notes,
                  sql=[sql], text=text)


# ---------------------------------------------------------------- 15-16. macro (D97, D92)

def macro_value(v, unit: str) -> str:
    """An indicator as its source publishes it: 5.2 = 5.2% (never a fraction), amounts scaled, people counted."""
    if v is None or pd.isna(v):
        return "-"
    if unit == "%":
        return f"{v:.1f}%"
    if unit in ("USD", "intl $"):
        div, s = charts.scale([v])
        return f"{'USD' if unit == 'USD' else 'intl $'} {v / div:,.1f} {s}".strip()
    if unit == "people":
        div, s = charts.scale([v])
        return f"{v / div:,.1f} {s} people".replace("  ", " ")
    if unit == "LCU per USD":                        # the World Bank's "local currency units"
        return f"{v:,.2f} per USD"
    return f"{v:,.2f} {unit}"


def _macro_rows(con, indicator, areas, frm=None, to=None) -> pd.DataFrame:
    yr = (f" AND year >= {int(frm)}" if frm else "") + (f" AND year <= {int(to)}" if to else "")
    return con.execute(f"""SELECT m.area, a.name AS area_name, m.year, m.value, m.source, m.code, m.release
                           FROM macro m JOIN macro_areas a USING (area)
                           WHERE m.indicator = {q(indicator)} AND m.area IN ({ids(areas)}){yr}
                           ORDER BY m.year, m.area""").df()


def _macro_sources(df: pd.DataFrame) -> pd.DataFrame:
    """The series behind a macro answer, one row per source and code, with its release and the source's page."""
    out = []
    for (src, code), g in df.groupby(["source", "code"]):
        url = (f"https://data.worldbank.org/indicator/{code}" if src == "World Bank WDI"
               else f"https://www.imf.org/external/datamapper/{code}")
        out.append({"company": ", ".join(sorted(g.area_name.unique())), "report": f"{src} {code}",
                    "period_end": None, "filed": g.release.max(), "url": url})
    return pd.DataFrame(out, columns=["company", "report", "period_end", "filed", "url"])


def _macro_notes(df: pd.DataFrame) -> list:
    notes = [f"Source: {s} ({c}), release {pd.Timestamp(r).date()}." for (s, c), r in
             df.groupby(["source", "code"]).release.max().items()]
    notes.append("Past years only, as the source publishes them; no forecasts.")
    return notes


def macro_trend(con, vals, p, mode):
    ind, areas = p["indicator"], p["areas"]
    name, unit = vals.indicators[ind]
    df = _macro_rows(con, ind, areas, p["from_year"], p["to_year"])
    if df.empty:
        return no_data("macro_trend", p, name, f"No {name.lower()} for {', '.join(vals.areas.get(a, a) for a in areas)}"
                       + (" in those years." if p["from_year"] or p["to_year"] else "."))
    to = p["to_year"] or int(df.year.max())
    frm = p["from_year"] or max(int(df.year.min()), to - 9)
    df = df[(df.year >= frm) & (df.year <= to)]
    title = f"{name}, {_span(df.year.unique())}"
    notes = _macro_notes(df)
    for a in areas:
        if a not in set(df.area):
            notes.append(f"{vals.areas.get(a, a)}: no {name.lower()} in the data for these years.")
    present = [a for a in areas if a in set(df.area)]
    v = {(r.area, int(r.year)): r.value for r in df.itertuples()}
    years = sorted(df.year.unique())
    table = pd.DataFrame({"Area": [vals.areas[a] for a in present for y in years if (a, y) in v],
                          "Year": [str(y) for a in present for y in years if (a, y) in v],
                          name: [macro_value(v[(a, y)], unit) for a in present for y in years if (a, y) in v]})
    if frm == to:
        chart = charts.bars([(vals.areas[a], v.get((a, to))) for a in present], title, name, mode=mode)
    else:
        series = {vals.areas[a]: [(str(y), v.get((a, y))) for y in years] for a in present}
        marks = [(n, x, t) for n, s in series.items() for x, t in charts.trend_marks(s, words=charts.RATE_WORDS)] \
            if len(series) == 1 else []
        chart = charts.line(series, title, name, mode=mode, marks=marks)
    ly = max(years)
    text = f"{name} in {ly}: " + ", ".join(f"{vals.areas[a]} {macro_value(v[(a, ly)], unit)}" for a in present if (a, ly) in v) + "."
    sql = f"SELECT area, year, value, source, code, release FROM macro WHERE indicator = {q(ind)} AND area IN ({ids(areas)})"
    return Answer("macro_trend", p | {"from_year": frm, "to_year": to}, title, table=table,
                  rows=[(f"{a}|{y}", v[(a, y)]) for a in present for y in years if (a, y) in v], chart=chart,
                  sources=_macro_sources(df), notes=notes, sql=[sql], text=text)


def company_vs_macro(con, vals, p, mode):
    cid, measure, ind = p["company"], p["measure"], p["indicator"]
    nm = names(con, [cid])
    home = con.execute(f"SELECT country FROM companies WHERE company_id = {q(cid)}").fetchone()
    area = p["area"] or (home[0] if home and home[0] in vals.areas else None)
    if area is None:
        return no_data("company_vs_macro", p, nm.get(cid, cid), f"No macro figures for {nm.get(cid, cid)}'s country; "
                       "name a country or an area (EU, euro area, World).")
    iname, unit = vals.indicators[ind]
    lab = label(vals, measure)
    is_ratio = measure in RATIOS
    if is_ratio:
        last = con.execute(f"""SELECT max(a.fiscal_year) FROM figures a JOIN figures b USING (company_id, fiscal_year)
                               WHERE a.company_id = {q(cid)} AND a.metric = {q(RATIOS[measure].num)}
                                 AND b.metric = {q(RATIOS[measure].den)}""").fetchone()[0]
    else:
        last = latest_year(con, [cid], measure)
    if last is None:
        return no_data("company_vs_macro", p, f"{nm[cid]}: {lab}", f"{nm[cid]} reports no {lab.lower()} in the data.")
    to = p["to_year"] or last
    frm = p["from_year"] or to - 9
    if is_ratio:
        rs, csql = _ratio_rows(con, [cid], measure, frm, to)
        comp = {y: v for (_, y), v in rs.items()}
        pairs = [(cid, f) for f in con.execute(csql).df().filing_id]
        cur = None
    else:
        csql = f"""SELECT fiscal_year, value, currency, filing_id, fiscal_year_end FROM figures
                   WHERE company_id = {q(cid)} AND metric = {q(measure)} AND fiscal_year BETWEEN {frm} AND {to} ORDER BY 1"""
        cdf = con.execute(csql).df()
        comp = dict(zip(cdf.fiscal_year.astype(int), cdf.value))
        pairs = list(zip([cid] * len(cdf), cdf.filing_id))
        cur = cdf.currency.mode().iloc[0] if not cdf.empty else None
    if not comp:
        return no_data("company_vs_macro", p, f"{nm[cid]}: {lab}", f"{nm[cid]} reports no {lab.lower()} for {frm}-{to}.")
    frm, to = max(frm, min(comp)), min(to, max(comp))          # the company's own years: the economy is the context
    comp = {y: v for y, v in comp.items() if frm <= y <= to}
    mdf = _macro_rows(con, ind, [area], frm, to)
    mac = dict(zip(mdf.year.astype(int), mdf.value))
    years = list(range(frm, to + 1))
    title = f"{nm[cid]}: {lab} · {vals.areas[area]}: {iname}, {_span(years)}"   # "·": no word to translate
    notes = _macro_notes(mdf) if not mdf.empty else [f"No {iname} for {vals.areas[area]} in these years."]
    ends = con.execute(f"SELECT DISTINCT month(fiscal_year_end) FROM figures WHERE company_id = {q(cid)} "
                       f"AND fiscal_year BETWEEN {frm} AND {to}").fetchall()
    if any(m[0] != 12 for m in ends):
        notes.append(f"{nm[cid]}'s fiscal years do not end in December: each is set beside the calendar year it ends in.")
    notes.append("Side by side only: the data shows the two together, not that one caused the other.")
    if not is_ratio:
        notes.append(f"{lab} in {cur}, as reported.")
    fmt_c = (lambda v: ratio_text(v, measure)) if is_ratio else (lambda v: money(v, cur, unit_kind(vals, measure)))
    table = pd.DataFrame({"Year": [str(y) for y in years], f"{nm[cid]}: {lab}": [fmt_c(comp.get(y)) for y in years],
                          f"{vals.areas[area]}: {iname}": [macro_value(mac.get(y), unit) for y in years]})
    chart = charts.two_panels([str(y) for y in years], [comp.get(y) for y in years], lab,             # the chart title names the company and the area
                              [mac.get(y) for y in years], iname, title,
                              top_percent=is_ratio and RATIOS[measure].percent, top_bars=not is_ratio,
                              bottom_suffix="%" if unit == "%" else "", mode=mode,
                              bottom_amount=unit in ("USD", "intl $", "people"))
    ly = max(comp)
    text = (f"{nm[cid]}'s {lab.lower()} in fiscal {ly}: {fmt_c(comp[ly])}"
            + (f"; {vals.areas[area]}, {iname} in {ly}: {macro_value(mac[ly], unit)}." if ly in mac else
               f"; {vals.areas[area]}: no {iname} published for {ly} yet."))
    srcs = pd.concat([sources(con, pairs), _macro_sources(mdf)], ignore_index=True) if not mdf.empty else sources(con, pairs)
    return Answer("company_vs_macro", p | {"area": area, "from_year": frm, "to_year": to}, title, table=table,
                  rows=[(f"{cid}|{y}", comp[y]) for y in sorted(comp)] + [(f"{area}|{y}", mac[y]) for y in sorted(mac)],
                  chart=chart, sources=srcs, notes=notes, sql=[csql], text=text)


FUNCS = {"company_snapshot": company_snapshot, "metric_trend": metric_trend, "compare_companies": compare_companies,
         "ranking": ranking, "screen": screen, "group_trend": group_trend, "peer_benchmark": peer_benchmark,
         "ratio_trend": ratio_trend, "growth_compare": growth_compare, "peer_scatter": peer_scatter,
         "price_history": price_history, "valuation": valuation, "filing_source": filing_source, "coverage": coverage,
         "macro_trend": macro_trend, "company_vs_macro": company_vs_macro}
assert set(FUNCS) == set(TEMPLATES)
