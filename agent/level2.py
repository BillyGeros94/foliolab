"""Level 2: model-written SQL for what no template covers (agent step 8, D79; design: docs/level2_sql.md).

The model writes one SELECT over four curated tables and a small spec (which column labels each row, which holds
the value, its unit, a chart type). Everything after that is our code, as for templates:
  - agent/sql_guard.py checks the query and runs it in a locked sandbox (500 rows, 10 seconds);
  - the spec is checked against the result (the columns exist, the value is a number, the chart fits);
  - names replace IDs, values are formatted by their unit, the chart comes from our builders (never model code),
    and the sources are the reports behind the companies and years the result shows.
One retry with the problem named; a second failure is never guessed around: the agent asks back.
"""

import json
import re
from dataclasses import dataclass

import duckdb
import pandas as pd

from agent import charts
from agent.sql_guard import Sandbox, SqlError
from agent.templates import Answer, money, year_sources

TEMPLATE = "custom_query"          # the Answer's template name: the writer's shape and the app's layout key on it
SQL_TOKENS = 2000                  # the reply's reserved length (reasoning included; 1,200 was cut off, 2026-11-29)
UNITS = ("eur", "percent", "multiple", "count", "year", "text", "number")
CHARTS = ("bar", "line", "none")
MAX_BARS = 30
YEARS = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")

SCHEMA = """Tables (DuckDB). Use only these four; they hold our checked figures, so combine them, never rebuild them.

company_years: one row per company and fiscal year.
  company_id, fiscal_year (integer), fiscal_year_end (date), currency (the reporting currency)
  amounts in EUR (DOUBLE, units not thousands): revenue_eur, operating_income_eur, profit_before_tax_eur,
    net_income_eur (attributable to the parent), net_income_incl_minorities_eur, total_assets_eur,
    total_liabilities_eur, total_equity_eur, equity_parent_eur, cash_eur, operating_cash_flow_eur, capex_eur,
    dividends_paid_eur; banks only: net_interest_income_eur, interest_income_eur, net_fee_income_eur,
    loan_loss_provisions_eur, loans_to_customers_eur, customer_deposits_eur
  ratios as fractions (0.12 = 12%): net_margin, operating_margin, roe, equity_to_assets, payout_ratio,
    cash_conversion, capex_intensity; banks: loan_to_deposit, nii_to_assets, cost_of_risk
  multiples: debt_to_equity, pe, pb, ps; dividend_yield is a fraction
  market_value (EUR, at price_date, the fiscal year end's price)
  eps_basic, eps_diluted: in the reporting currency, so never compare them across companies
companies: company_id, name, country (ISO 2-letter code: 'GR', 'US', 'DE'), sector (Basic Materials, Communication
  Services, Consumer Cyclical, Consumer Defensive, Energy, Financial Services, Healthcare, Industrials, Real Estate,
  Technology, Utilities, or NULL), industry, is_bank (boolean), canonical_id, market_value (EUR, today)
countries: country (ISO code), name, region ('Europe', 'North America', 'Asia', 'South America', 'Africa', 'Oceania')
  (company_years has no country, sector or region: join companies, then countries, for them)
metrics: metric, label, unit_kind, definition (what each measure means)

Rules:
- every company once: join companies and keep c.company_id = c.canonical_id;
- amounts in EUR (the _eur columns); ratios stay fractions (never multiply by 100);
- a NULL is a figure not reported or not meaningful: never COALESCE it to 0; leave NULLs out of rankings;
- "largest" means the measure the question names, else revenue (total_assets_eur for banks);
- groups: Nordic = DK, FI, IS, NO, SE; European = countries.region = 'Europe';
- keep company_id in the result when rows are companies, and fiscal_year when rows are years;
- one SELECT (WITH is fine); no other tables, no files, no settings; at most 500 rows;
- only figures from the tables: no forecasts, nothing from memory."""

SYSTEM = """You answer a question about listed companies' financial data by writing one DuckDB SELECT query.

""" + SCHEMA + """

Reply with one JSON object:
{"sql": "the query",
 "title": "a short title for the answer, with its year(s), in the language of the question",
 "value_label": "the answer's number named for a reader, in the language of the question (e.g. 'Average dividend yield')",
 "label": "the column that names each row (company_id, fiscal_year, sector, a country name, region)",
 "value": "the column holding the answer's number",
 "series": "for rows that are company-years: the column that separates the lines (usually company_id), else null",
 "units": {"each numeric column": "eur" | "percent" | "multiple" | "count" | "year" | "number"},
 "chart": "bar" (companies or groups compared) | "line" (years) | "none" (one row, or a list)}
If the data cannot answer the question, reply {"sql": null, "why": "what is missing"}."""


@dataclass
class Spec:
    sql: str
    title: str
    label: str
    value: str
    series: str | None
    units: dict
    chart: str
    value_label: str = ""       # the number's name for a reader, in the question's language (axis and column)


GENERIC = {"label", "key", "name", "group", "grp", "category", "bucket", "item"}


def _header(con, c: str, values) -> str:
    """A column as the reader sees it: a generic name ('label', live 2026-12-04: "How many companies had negative
    total equity in 2024, by region?" showed "label" over Europe, North America...) named by what its values are;
    every header with a capital."""
    if c.lower() in GENERIC:
        vals = {str(v) for v in values if v is not None and str(v) != "nan"}
        kinds = [("Region", "SELECT DISTINCT region FROM countries"), ("Country", "SELECT DISTINCT name FROM countries"),
                 ("Country", "SELECT DISTINCT country FROM countries"),
                 ("Sector", "SELECT DISTINCT sector FROM companies WHERE sector IS NOT NULL"),
                 ("Company", "SELECT name FROM companies")]
        for head, sql in kinds:
            if vals and vals <= {str(r[0]) for r in con.execute(sql).fetchall()}:
                return head
    c = c.replace("_", " ")
    return c[:1].upper() + c[1:]


def _value_name(s: Spec) -> str:
    """The value column as the reader sees it: the model's name for it when it holds no number of its own, else the
    column's name ('avg_dividend_yield' -> 'avg dividend yield')."""
    v = (s.value_label or "").strip()
    v = v if v and not re.search(r"\d", v) and len(v) <= 60 else s.value.replace("_", " ")
    return v[:1].upper() + v[1:]


def parse(text: str) -> Spec | str:
    """The model's reply as a Spec, or the reason it gave for not writing one (a str)."""
    try:
        d = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        m = re.search(r"\{.*\}", text or "", re.S)
        if not m:
            raise SqlError("the reply was not a JSON object") from None
        try:
            d = json.loads(m.group())
        except json.JSONDecodeError:
            raise SqlError("the reply was not a JSON object") from None
    if not isinstance(d, dict):
        raise SqlError("the reply was not a JSON object")
    if not d.get("sql"):
        return str(d.get("why") or "the data cannot answer this")
    units = d.get("units") if isinstance(d.get("units"), dict) else {}
    chart = str(d.get("chart") or "none").lower()
    return Spec(sql=str(d["sql"]), title=str(d.get("title") or "").strip(), label=str(d.get("label") or ""),
                value=str(d.get("value") or ""), series=(str(d["series"]) if d.get("series") else None),
                units={str(k): str(v).lower() for k, v in units.items()}, chart=chart if chart in CHARTS else "none",
                value_label=str(d.get("value_label") or ""))


def _repair(s: Spec, df: pd.DataFrame) -> None:
    """A spec naming columns the result does not have, when the result leaves no doubt: exactly one text column and
    one number column are the label and the value (2026-11-29: the spec said 'country', the query 'label'). Units given
    for the named column follow it. A series equal to the label is no series (S12, 2026-11-30: both 'company_id', every
    key read 'ID|ID' and the right figures scored as wrong)."""
    if s.series and s.series == s.label:
        s.series = None
    if s.series and s.series not in df.columns:
        s.series = None            # an empty series column was dropped (answer): there is no series
    # the reply format's own names: a spec naming another column, the result holding 'label' / 'value' (S07,
    # 2026-12-01: the spec said 'sector', the right query returned label, value and an empty series; refused)
    if s.label not in df.columns and "label" in df.columns:
        s.label = "label"
    if s.value not in df.columns and "value" in df.columns:
        if s.value in s.units:
            s.units["value"] = s.units.pop(s.value)
        s.value = "value"
    if df.empty or (s.label in df.columns and s.value in df.columns) or s.series or len(df.columns) != 2:
        return
    num = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
    txt = [c for c in df.columns if c not in num]
    if len(num) == 1 and len(txt) == 1:
        if s.value != num[0] and s.value in s.units:
            s.units[num[0]] = s.units.pop(s.value)
        s.label, s.value = txt[0], num[0]


def spec_problems(s: Spec, df: pd.DataFrame) -> list[str]:
    """What in the spec does not fit the result, in words the model can act on."""
    out = []
    if df.empty:
        return out
    _repair(s, df)
    if s.label not in df.columns:
        out.append(f"label column {s.label!r} is not in the result ({', '.join(df.columns)})")
    if s.value not in df.columns:
        out.append(f"value column {s.value!r} is not in the result ({', '.join(df.columns)})")
    elif not pd.api.types.is_numeric_dtype(df[s.value]) and not df[s.value].isna().all():
        out.append(f"value column {s.value!r} is not a number")
    if s.series and s.series not in df.columns:
        out.append(f"series column {s.series!r} is not in the result")
    # a unit given to a text column changes nothing (S11, 2026-11-29: {'label': 'string'} refused a right query);
    # only a number's unit must be one we know
    s.units = {k: ("text" if v in ("string", "str", "name", "label", "category") else v) for k, v in s.units.items()
               if k not in df.columns or pd.api.types.is_numeric_dtype(df[k])}
    bad = {k: v for k, v in s.units.items() if v not in UNITS}
    if bad:
        out.append(f"unknown units {bad}; use {', '.join(UNITS)}")
    return out


def _fmt(v, unit: str) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return "-"
    if unit == "eur":
        return money(v, "EUR")
    if unit == "percent":
        return f"{v:.1%}"
    if unit == "multiple":
        return f"{v:.2f}x"
    if unit in ("count", "year"):
        return f"{int(round(v)):,}" if unit == "count" else str(int(v))
    if isinstance(v, (int, float)):
        return f"{v:,.2f}" if abs(v) >= 1 else f"{v:.4g}"      # a small number keeps its digits (never 0.06 for 0.0634)
    return str(v)


PERCENT_COLS = {"net_margin", "operating_margin", "roe", "equity_to_assets", "payout_ratio", "cash_conversion",
                "capex_intensity", "loan_to_deposit", "nii_to_assets", "cost_of_risk", "dividend_yield"}
MULTIPLE_COLS = {"pe", "pb", "ps", "debt_to_equity"}


def guess_unit(col: str) -> str:
    """A column's unit from its name, when the model gave none: our own columns are named by what they hold."""
    c = col.lower()
    if c.endswith("_eur") or c == "market_value":
        return "eur"
    if c in PERCENT_COLS or any(c.endswith("_" + p) or c.startswith(p + "_") for p in PERCENT_COLS) \
            or c.endswith(("_share", "_pct", "_margin")):
        return "percent"
    if c in MULTIPLE_COLS:
        return "multiple"
    if c in ("fiscal_year", "year"):
        return "year"
    if c in ("n", "count", "companies", "number") or c.startswith(("n_", "count_", "num_")) or c.endswith("_count"):
        return "count"
    return "number"


def _key(v) -> str:
    """A row's key as the evaluation's gold queries write it: years without '.0', IDs and names as they are."""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _title_ok(title: str, question: str, sql: str) -> bool:
    """A model-written title may not bring numbers of its own (a year or a 'top 5' the query does not have)."""
    seen = set(re.findall(r"\d+", question + " " + sql))
    return bool(title) and all(n in seen for n in re.findall(r"\d+", title))


def answer(con: duckdb.DuckDBPyConnection, sandbox: Sandbox, s: Spec, question: str, names: dict) -> Answer:
    """Run a checked spec and build the answer: raises SqlError on a refused query or a spec that does not fit."""
    df = sandbox.run(s.sql)
    # a column empty in every row ("NULL AS series") says nothing: dropped, never the value (S07, 2026-12-01)
    empty = [c for c in df.columns if c != s.value and not df.empty and df[c].isna().all()]
    if empty and len(df.columns) - len(empty) >= 2:
        df = df.drop(columns=empty)
    problems = spec_problems(s, df)
    if problems:
        raise SqlError("; ".join(problems))
    title = s.title if _title_ok(s.title, question, s.sql) else question.strip().rstrip("?")
    params = {"sql": s.sql, "question": question}
    if df.empty:
        return Answer(TEMPLATE, params, title, kind="no_data", sql=[s.sql],
                      text="No company in the data matches that.", notes=["A custom query (level 2)."])
    raw = df.copy()
    units = {c: (s.units.get(c) or (guess_unit(c) if pd.api.types.is_numeric_dtype(df[c]) else ""))
             for c in df.columns}
    s.units = {**s.units, s.value: units[s.value]}        # the chart reads the value's unit too
    named = lambda v: names.get(v, v) if isinstance(v, str) else v       # company IDs become names
    rows = []
    for _, r in raw.iterrows():
        v = r[s.value]
        v = None if v is None or (isinstance(v, float) and v != v) else float(v)
        key = _key(r[s.label]) if not s.series else f"{_key(r[s.series])}|{_key(r[s.label])}"
        rows.append((key, v))
    # the table as the reader sees it: names for IDs, every number by its unit, the ID columns renamed
    shown, heads = pd.DataFrame(), {}
    for c in df.columns:
        col = df[c] if pd.api.types.is_numeric_dtype(df[c]) else df[c].map(named)
        if pd.api.types.is_numeric_dtype(df[c]) and units[c]:
            col = df[c].map(lambda v, u=units[c]: _fmt(v, u))
        heads[c] = "Company" if c == "company_id" else (_value_name(s) if c == s.value else _header(con, c, col))
        shown[heads[c]] = col
    chart = _chart(s, df, title, named)
    # the companies shown: a company_id column, else any column whose values are company IDs (a label named "key")
    id_cols = ["company_id"] if "company_id" in raw.columns else \
        [c for c in raw.columns if not pd.api.types.is_numeric_dtype(raw[c]) and raw[c].dropna().isin(names).all()
         and raw[c].notna().any()]
    cids = sorted({v for c in id_cols for v in raw[c].dropna()})
    years = ([int(y) for y in raw["fiscal_year"].dropna().unique()] if "fiscal_year" in raw.columns
             else sorted({int(y) for y in YEARS.findall(s.sql)}))
    src = year_sources(con, cids, years) if cids and years else year_sources(con, [], [])
    first = shown.iloc[0]
    lab = first[heads[s.label]]
    val = first[_value_name(s)] if s.value != "company_id" else ""
    text = (f"{title}: {lab}, {val}." if len(df) == 1 else f"{title}: {len(df)} rows; the first is {lab}, {val}.")
    notes = ["A custom query (level 2): written for this question and checked before it ran; the figures are the "
             "database's own."]
    if src.empty:
        notes.append("Computed over many companies' reports, so no single report is listed; ask about one company "
                     "to see its sources.")
    if s.chart != "none" and chart is None:
        notes.append("No chart: the result's shape does not fit one.")
    return Answer(TEMPLATE, params, title, table=shown, rows=rows, chart=chart, sources=src, notes=notes,
                  sql=[s.sql], text=text)


def _chart(s: Spec, df: pd.DataFrame, title: str, named):
    unit = s.units.get(s.value, "")
    percent = unit == "percent"
    vals = df[s.value]
    if s.chart == "none" or len(df) < 2 or vals.isna().all():
        return None
    try:
        if s.chart == "bar" and not s.series and len(df) <= MAX_BARS:
            items = [(str(named(k)), None if pd.isna(v) else float(v)) for k, v in zip(df[s.label], vals)]
            return charts.bars(items, title, _value_name(s), percent=percent)
        if s.chart == "line":
            series: dict = {}
            groups = df.groupby(s.series, sort=False) if s.series else [(_value_name(s), df)]
            for name, part in groups:
                series[str(named(name))] = [(_key(x), None if pd.isna(v) else float(v))
                                            for x, v in zip(part[s.label], part[s.value])]
            if len(series) <= 8:
                return charts.line(series, title, _value_name(s), percent=percent)
    except Exception:                     # noqa: BLE001 - a chart is a bonus: the table stands without it
        return None
    return None


def user_message(question: str, companies: dict, previous: dict | None) -> str:
    """The question, the companies the question named (IDs our code resolved), and a custom answer it follows."""
    parts = [f"Question: {question}"]
    if companies:
        parts.append("Companies named (use these IDs): " + "; ".join(f"{k} = {v}" for k, v in companies.items()))
    if previous and previous.get("sql"):
        parts.append(f"This follows the earlier question \"{previous.get('question')}\", answered with:\n"
                     f"{previous['sql']}\nChange only what the new message asks for (a year, a group, a measure).")
    return "\n".join(parts)
