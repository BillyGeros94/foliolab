"""What Groq run 1 (2026-11-29, 89%) showed, fixed: a cut-off company ID (M15), 'grew every year' (S08), a company
counted twice in model SQL (S10), a unit on a text column (S11), a Greek name the router did not connect (G02), a
famous company not in the data matched to another (D03), and short one-word typos answered for another company."""
import duckdb
import pandas as pd
import pytest

from agent.agent import EVERY_YEAR
from agent.entities import Resolver
from agent.level2 import Spec, spec_problems


@pytest.fixture(scope="module")
def r():
    con = duckdb.connect()
    con.execute("CREATE TABLE aliases (company_id VARCHAR, alias VARCHAR, kind VARCHAR)")
    con.executemany("INSERT INTO aliases VALUES (?, ?, ?)", [
        ("CIK:1", "TENCENT MUSIC ENTERTAINMENT GROUP", "name"), ("LEI:N", "Neste Oyj", "name"),
        ("CIK:2", "Microsoft", "name"), ("CIK:3", "Nvidia", "name"), ("LEI:R", "Roche Bobois S.A.", "name")])
    con.execute("CREATE TABLE companies AS SELECT company_id, first(alias) AS name FROM aliases GROUP BY 1")
    return Resolver(con)


def test_well_known_companies_not_in_the_data_are_said_not_matched(r):
    for q, name in [("Revenue of Tencent in 2024", "Tencent"), ("Nestle net income", "Nestlé"),
                    ("China Mobile revenue", "China Mobile"), ("Roche margins", "Roche")]:
        res = r.resolve(q)
        assert res.companies == [] and res.ambiguous == [] and res.unknown == [name], q
    assert r.resolve("Tencent Music revenue").companies == ["CIK:1"]            # the company we hold, by its name
    assert r.resolve("Roche Bobois revenue").companies == ["LEI:R"]


def test_a_short_one_word_typo_is_asked_a_long_one_found(r):
    res = r.resolve("Nvidea revenue")
    assert res.companies == [] and res.ambiguous[0]["candidates"] == [("CIK:3", "Nvidia")]
    assert r.resolve("Microsfot revenue").companies == ["CIK:2"]               # 9 letters: no other name that close


def test_a_greek_function_word_is_never_a_company():
    """2026-11-30: "Κέρδη ανά μετοχή της Nvidia" also found ANA Holdings ("ανά" = per)."""
    con = duckdb.connect()
    con.execute("CREATE TABLE aliases (company_id VARCHAR, alias VARCHAR, kind VARCHAR)")
    con.executemany("INSERT INTO aliases VALUES (?, ?, ?)", [("CIK:3", "Nvidia", "name"), ("J:1", "ANA", "name"),
                                                             ("J:1", "ANA Holdings Inc.", "name")])
    con.execute("CREATE TABLE companies AS SELECT company_id, first(alias) AS name FROM aliases GROUP BY 1")
    r = Resolver(con)
    assert r.resolve("Κέρδη ανά μετοχή της Nvidia από το 2020").companies == ["CIK:3"]
    assert r.resolve("ANA revenue 2024").companies == ["J:1"]          # the English word is still the company


def test_a_ratio_abbreviation_is_not_the_rest_of_a_name(r):
    """Routing set, 2026-11-30: "what's Shell's P/E" read "Shell P" as an unknown name and lost Shell."""
    for q in ["what's Nvidia's P/E", "Nvidia P/E vs Microsoft P/B", "EV/EBITDA of Nvidia"]:
        res = r.resolve(q)
        assert "CIK:3" in res.companies and res.unknown == [], q
    assert r.resolve("Nvidia P/E vs Microsoft P/B").companies == ["CIK:3", "CIK:2"]


def test_every_year_is_a_condition_for_sql():
    for q in ["Which Greek companies grew revenue every year from 2021 to 2024, and by how much in total?",
              "Ποιες εταιρείες αύξησαν τα έσοδά τους κάθε χρόνο από το 2020;", "Banks that cut costs each year"]:
        assert EVERY_YEAR.search(q), q
    for q in ["Apple's revenue for every year since 2020", "Revenue growth of Shell and BP since 2020"]:
        assert not EVERY_YEAR.search(q), q


def test_a_unit_on_a_text_column_is_ignored():
    df = pd.DataFrame({"label": ["Europe"], "value": [12]})
    s = Spec("q", "t", "label", "value", None, {"label": "string", "value": "count"}, "bar")
    assert spec_problems(s, df) == [] and s.units == {"value": "count"}
    s = Spec("q", "t", "label", "value", None, {"value": "dollars"}, "bar")
    assert spec_problems(s, df)                                                  # a number's unit must be known


def test_the_sandbox_holds_each_company_once():
    from agent.sql_guard import Sandbox
    src = duckdb.connect()
    src.execute("CREATE TABLE companies AS SELECT * FROM (VALUES ('A', 'A', 'GR'), ('A2', 'A', 'GR')) t(company_id, "
                "canonical_id, country)")
    src.execute("CREATE TABLE company_years AS SELECT * FROM (VALUES ('A', 2024, 0.05), ('A2', 2024, 0.05)) "
                "t(company_id, fiscal_year, dividend_yield)")
    src.execute("CREATE TABLE countries AS SELECT 'GR' AS country, 'Greece' AS name, 'Europe' AS region")
    src.execute("CREATE TABLE metrics AS SELECT 'x' AS metric")
    sb = Sandbox(src)
    got = sb.run("SELECT count(*) AS n FROM company_years y JOIN companies c ON y.company_id = c.canonical_id")
    assert got.n.iloc[0] == 1                                                    # was 3: A twice and A2


def test_a_cut_off_id_is_completed_when_one_company_begins_it():
    from agent.agent import Agent
    ag = Agent.__new__(Agent)
    route = {"action": "template", "template": "metric_trend",
             "params": {"company": "LEI:549300DAQ1CVT6CXN", "metric": "net_income"}}
    problems = ag._check(route, {"LEI:549300DAQ1CVT6CXN342"}, ["metric_trend"])
    assert problems == [] and route["params"]["company"] == "LEI:549300DAQ1CVT6CXN342"
    route["params"]["company"] = "LEI:5493"                                     # too little to know: still refused
    assert ag._check(route, {"LEI:549300DAQ1CVT6CXN342"}, ["metric_trend"])


def test_the_router_is_told_the_name_the_question_used():
    import json
    from agent.entities import Resolution
    from agent.prompt import user_message
    res = Resolution(companies=["LEI:213800M4NRGFJCI34834"])
    m = json.loads(user_message("Τα κέρδη του ΟΠΑΠ το 2024", res, {"LEI:213800M4NRGFJCI34834": "Allwyn AG"}, [], None))
    assert m["companies"] == [{"id": "LEI:213800M4NRGFJCI34834", "name": "Allwyn AG", "asked_as": "ΟΠΑΠ"}]


def test_a_garbled_id_is_the_question_company_clearly_nearest():
    """M15, 2026-12-01: the model copied Novo Nordisk's LEI with four letters doubled, then with its end garbled."""
    from agent.agent import Agent, nearest_id
    novo = "LEI:549300DAQ1CVT6CXN342"
    ag = Agent.__new__(Agent)
    for garbled in ("LEI:549300DAQ1CVT1CVT6CXN342", "LEI:549300DAQ1CVT6CXN6"):
        route = {"action": "template", "template": "metric_trend", "params": {"company": garbled, "metric": "net_income"}}
        assert ag._check(route, {novo}, ["metric_trend"]) == [] and route["params"]["company"] == novo
    assert nearest_id("CIK:549300DAQ1CVT6CXN342", {novo}) is None              # another kind of ID: never
    assert nearest_id("LEI:213800ABCDEFGHIJKL99", {novo}) is None              # far from every one: refused
    twins = {"LEI:549300DAQ1CVT6CXN342", "LEI:549300DAQ1CVT6CXN399"}
    assert nearest_id("LEI:549300DAQ1CVT6CXN3", twins) is None                 # two as near: not guessed
