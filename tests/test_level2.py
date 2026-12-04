"""Level 2 (step 8, D79) with a scripted model, no quota: a good reply answers through our checks and builders; a
refused query or a spec that does not fit is retried once with the problem named, then asked back; a follow-up
reuses the custom query; a title may not bring numbers of its own."""
import pytest

from agent import level2
from agent.agent import Agent
from agent.sql_guard import SqlError
from tests.test_agent import FakeLLM, con, route  # noqa: F401 - the fixture and the scripted model
from tests.test_templates import db  # noqa: F401

SQL_ROUTE = {"action": "sql", "template": None, "params": {}, "ask": None, "decline_reason": None}
TOP = ("SELECT y.company_id, y.revenue_eur, y.net_margin FROM company_years y JOIN companies c USING (company_id) "
       "WHERE y.fiscal_year = 2023 AND c.company_id = c.canonical_id AND y.revenue_eur IS NOT NULL "
       "ORDER BY y.revenue_eur DESC")


def spec(sql=TOP, **kw):
    return {"sql": sql, "title": "Revenue by company, 2023", "label": "company_id", "value": "revenue_eur",
            "series": None, "units": {"revenue_eur": "eur", "net_margin": "percent"}, "chart": "bar", **kw}


def test_a_good_query_becomes_an_answer_built_by_our_code(con):
    llm = FakeLLM([SQL_ROUTE, spec()])
    r = Agent(con, llm, write=False).ask("Revenue of every company in 2023, largest first")
    gold = [(k, float(v)) for k, v, _ in con.execute(TOP).fetchall()]
    assert r.kind == "answer" and r.template is None and r.rows == gold and llm.usage.calls == 2
    a = r.answer
    assert a.template == level2.TEMPLATE and a.chart is not None and not a.sources.empty
    assert "Company" in a.table.columns and "Alpha" in set(a.table["Company"])          # names, never IDs
    assert a.table["Net margin"].iloc[0].endswith("%") and "EUR" in a.table["Revenue eur"].iloc[0]
    assert r.params["sql"] == TOP and any("custom query" in n for n in a.notes)
    assert "Companies named" not in llm.sent[1][2]
    from agent.suggest import follow_ups
    from agent.catalog import Values
    assert "And in 2022?" in follow_ups(r, {}, Values.load(con))                   # the follow-up level 2 answers


def test_a_refused_query_is_retried_once_then_asked_back(con):
    llm = FakeLLM([SQL_ROUTE, spec("DROP TABLE companies"), spec("SELECT * FROM figures")])
    r = Agent(con, llm, write=False).ask("Revenue of every company in 2023")
    assert r.kind == "ask_back" and llm.usage.calls == 3
    assert "could not run" in llm.sent[2][2] and "only one SELECT" in llm.sent[2][2]
    assert "figures" in r.route["level2"][-1]["problem"]
    assert con.execute("SELECT count(*) FROM companies").fetchone()[0] > 0               # nothing was dropped


def test_a_spec_that_does_not_fit_the_result_is_fixed_on_the_retry(con):
    llm = FakeLLM([SQL_ROUTE, spec(value="revenue"), spec()])
    r = Agent(con, llm, write=False).ask("Revenue of every company in 2023")
    assert r.kind == "answer" and "value column 'revenue' is not in the result" in llm.sent[2][2]


def test_a_reply_cut_off_is_a_failed_attempt_never_a_crash(con):
    """2026-11-29: Groq's 400 'max completion tokens reached before a valid document' ended the evaluation run."""
    from agent.llm import BadReply
    llm = FakeLLM([SQL_ROUTE, BadReply("no complete JSON reply"), spec()])
    r = Agent(con, llm, write=False).ask("Revenue of every company in 2023")
    assert r.kind == "answer" and "was cut off" in llm.sent[2][2]
    llm = FakeLLM([SQL_ROUTE, BadReply("x"), BadReply("x")])
    r = Agent(con, llm, write=False).ask("Revenue of every company in 2023")
    assert r.kind == "ask_back"


def test_the_scorer_records_an_error_and_goes_on(con):
    from evaluation.score import score
    qs = [{"id": "X1", "level": "easy", "question": "q1", "history": [], "kind": "decline", "template": None,
           "params": {}, "gold_sql": None, "ordered": False},
          {"id": "X2", "level": "easy", "question": "q2", "history": [], "kind": "decline", "template": None,
           "params": {}, "gold_sql": None, "ordered": False}]
    calls = []

    def agent(q, h):
        calls.append(q)
        if q == "q1":
            raise RuntimeError("Groq 500")
        return {"kind": "decline"}
    saved = []
    res = score(agent, con, qs, after=lambda r: saved.append(len(r)))
    assert calls == ["q1", "q2"] and res[0]["error"].startswith("RuntimeError") and res[1]["ok"] and saved == [1, 2]


def test_the_model_saying_the_data_cannot_answer_is_a_decline(con):
    llm = FakeLLM([SQL_ROUTE, {"sql": None, "why": "employee numbers are not in the data"}])
    r = Agent(con, llm, write=False).ask("Which company has the most employees?")
    assert r.kind == "decline" and "employee numbers" in r.text


def test_an_empty_result_is_said_not_guessed(con):
    llm = FakeLLM([SQL_ROUTE, spec(TOP.replace("2023", "1990"))])
    r = Agent(con, llm, write=False).ask("Revenue of every company in 1990")
    assert r.kind == "decline" and "No company" in r.text


def test_a_period_follow_up_reuses_the_custom_query_with_one_call(con):
    later = TOP.replace("2023", "2022")
    llm = FakeLLM([SQL_ROUTE, spec(), spec(later, title="Revenue by company, 2022")])
    r = Agent(con, llm, write=False).ask("and in 2022?", ["Revenue of every company in 2023, largest first"])
    assert r.kind == "answer" and llm.usage.calls == 3 and r.params["sql"] == later    # no router call for the follow-up
    assert TOP in llm.sent[2][2] and "Change only what the new message asks" in llm.sent[2][2]


def test_a_title_with_numbers_of_its_own_gives_way_to_the_question(con):
    llm = FakeLLM([SQL_ROUTE, spec(title="Top 7 companies by revenue, 2019")])
    r = Agent(con, llm, write=False).ask("Revenue of every company in 2023")
    assert r.answer.title == "Revenue of every company in 2023"


def test_a_ranking_inside_a_ranking_goes_to_level_2(con):
    two = ("WITH top AS (SELECT y.company_id, y.net_margin FROM company_years y JOIN companies c USING (company_id) "
           "WHERE y.fiscal_year = 2023 AND c.company_id = c.canonical_id AND y.revenue_eur IS NOT NULL "
           "ORDER BY y.revenue_eur DESC LIMIT 2) SELECT company_id, net_margin FROM top WHERE net_margin IS NOT NULL "
           "ORDER BY net_margin DESC LIMIT 1")
    llm = FakeLLM([route("ranking", metric="net_margin", n=2),
                   spec(two, value="net_margin", title="Highest net margin among the 2 largest, 2023", chart="none")])
    r = Agent(con, llm, write=False).ask("the highest net margin among the 2 largest companies by revenue in 2023")
    assert r.kind == "answer" and r.route["guard"] and len(r.rows) == 1 and r.answer.chart is None


def test_parse_and_spec_checks():
    with pytest.raises(SqlError):
        level2.parse("not json at all")
    s = level2.parse('Here it is: {"sql": "SELECT 1 AS n", "label": "n", "value": "n", "chart": "pie"}')
    assert s.sql == "SELECT 1 AS n" and s.chart == "none"                   # an unknown chart is no chart
    assert level2.parse('{"sql": null, "why": "no such data"}') == "no such data"
    import pandas as pd
    bad = level2.Spec("x", "", "name", "name", None, {"v": "furlongs"}, "bar")
    probs = level2.spec_problems(bad, pd.DataFrame({"name": ["a"], "v": [1.0]}))
    assert any("not a number" in p for p in probs) and any("unknown units" in p for p in probs)


def test_a_series_equal_to_the_label_is_dropped():
    """S12, 2026-11-30: label and series both company_id made every key 'ID|ID'; the right figures scored as wrong."""
    import pandas as pd
    s = level2.Spec("x", "", "company_id", "equity_to_assets", "company_id", {}, "bar")
    df = pd.DataFrame({"company_id": ["A"], "fiscal_year": [2023], "equity_to_assets": [0.06]})
    assert level2.spec_problems(s, df) == [] and s.series is None


def test_a_value_without_a_unit_is_read_from_its_name_and_a_group_result_says_why_no_sources(con):
    group = ("SELECT CAST(y.fiscal_year AS VARCHAR) AS yr, avg(y.net_margin) AS avg_net_margin, count(*) AS n "
             "FROM company_years y JOIN companies c USING (company_id) WHERE c.company_id = c.canonical_id "
             "AND y.net_margin IS NOT NULL GROUP BY 1 ORDER BY 1")
    llm = FakeLLM([SQL_ROUTE, spec(group, label="yr", value="avg_net_margin", units={}, chart="line")])
    a = Agent(con, llm, write=False).ask("Average net margin each year").answer
    assert a.table["Avg net margin"].iloc[0].endswith("%") and "," not in a.table["N"].iloc[0]
    assert any("many companies" in n for n in a.notes)
    assert level2.guess_unit("revenue_eur") == "eur" and level2.guess_unit("pe") == "multiple"
    assert level2.guess_unit("loss_share") == "percent" and level2.guess_unit("value") == "number"
    assert level2._fmt(0.0633861, "number") == "0.06339"


def test_schema_names_only_columns_that_exist():
    """Against the real serving database (the small fixture has fewer metrics): a column the prompt names but the
    database lacks would send the model into errors on every question that uses it."""
    import re
    from pathlib import Path

    import duckdb
    if not Path("data/serving.duckdb").exists():
        pytest.skip("no serving database")
    real = duckdb.connect("data/serving.duckdb", read_only=True)
    cols = {r[0] for t in ("company_years", "companies", "countries", "metrics")
            for r in real.execute(f"DESCRIBE {t}").fetchall()}
    real.close()
    named = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", level2.SCHEMA)) - {"canonical_id"}
    missing = {n for n in named if n not in cols and n not in ("company_years", "unit_kind")}
    assert not missing, missing


def test_the_comparison_modes(con):
    """The README comparison (2026-11-30): SQL only skips the router; templates only never writes SQL."""
    import pytest as _pt
    from tests.test_agent import route as _route
    llm = FakeLLM([spec()])                                     # no router reply scripted: the SQL writer is first
    r = Agent(con, llm, write=False, mode="sql").ask("Revenue of every company in 2023, largest first")
    assert r.kind == "answer" and r.params["sql"] == TOP and llm.usage.calls == 1
    llm = FakeLLM([SQL_ROUTE])                                  # the router picks SQL: templates only asks back
    r = Agent(con, llm, write=False, mode="templates").ask("Revenue of every company in 2023, largest first")
    assert r.kind == "ask_back" and r.text.startswith("None of my fixed analyses") and llm.usage.calls == 1
    llm = FakeLLM([_route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023)])
    r = Agent(con, llm, write=False, mode="templates").ask("Alpha revenue 2023")
    assert r.kind == "answer" and r.template == "metric_trend"          # a template still answers
    with _pt.raises(ValueError):
        Agent(con, FakeLLM([]), mode="other")


def test_values_match_ignores_keys_never_numbers():
    from evaluation.score import values_match
    gold = [("CIK:1", 10.0), ("CIK:2", 20.0)]
    assert values_match([("Apple", 20.0), ("Microsoft", 10.0)], gold)
    assert not values_match([("Apple", 20.0), ("Microsoft", 11.0)], gold)
    assert not values_match([("Apple", 20.0)], gold)


def test_an_empty_column_and_the_reply_formats_own_names_are_not_refusals(con):
    """S07, 2026-12-01: the right query returned label, value and NULL AS series; the spec named 'sector' and
    'median_operating_margin'; the answer was refused. Now the empty column is dropped and label / value are used."""
    sql = ("SELECT c.sector AS label, median(y.net_margin) AS value, NULL AS series FROM company_years y "
           "JOIN companies c USING (company_id) WHERE y.fiscal_year = 2023 AND y.net_margin IS NOT NULL "
           "GROUP BY c.sector ORDER BY value DESC LIMIT 1")
    llm = FakeLLM([SQL_ROUTE, spec(sql, label="sector", value="median_net_margin", series="series",
                                   units={"median_net_margin": "percent"})])
    r = Agent(con, llm, write=False).ask("Which sector had the highest median net margin in 2023?")
    assert r.kind == "answer" and len(r.rows) == 1 and llm.usage.calls == 2            # no retry, no question back
    assert "series" not in r.answer.table.columns and r.answer.table.iloc[0, 1].endswith("%")


def test_a_generic_column_is_named_by_its_values(con):
    """Live, 2026-12-04: "How many companies had negative total equity in 2024, by region?" showed "label"."""
    from agent.level2 import _header
    assert _header(con, "label", ["Europe", "North America"]) == "Region"
    assert _header(con, "label", ["Greece", "United States"]) == "Country"
    assert _header(con, "key", ["Alpha", "Beta"]) == "Company"
    assert _header(con, "label", ["Europe", "something else"]) == "Label"
    assert _header(con, "fiscal_year", [2023]) == "Fiscal year"
