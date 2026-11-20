"""The agent's logic with a scripted model (no API calls): what reaches the model, retries, guards, the writer check."""
import json

import pytest

from agent.agent import Agent, numbers_ok
from agent.llm import Busy, Usage
from tests.test_templates import db  # the small serving database, as a fixture

__all__ = ["db"]                                        # pytest finds the fixture by this name


class FakeLLM:
    """Returns scripted replies in order and records what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []
        self.usage = Usage()

    def chat(self, model, system, user, max_tokens, json_mode=True, reasoning="low"):
        self.sent.append((model, system, user))
        self.usage.calls += 1
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return (json.dumps(r) if isinstance(r, dict) else r), {}


@pytest.fixture
def con(db):                                              # noqa: F811
    c, _ = db
    c.execute("CREATE OR REPLACE TABLE aliases AS SELECT company_id, name AS alias, 'name' AS kind FROM companies "
              "WHERE company_id = canonical_id")
    c.execute("INSERT INTO aliases VALUES ('B', 'Betamax Holdings', 'name')")     # 'Beta' is now two companies
    return c


def route(template, **params):
    return {"action": "template", "template": template, "params": params, "ask": None, "decline_reason": None}


def test_one_call_routes_runs_and_answers(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023)])
    r = Agent(con, llm, write=False).ask("Alpha revenue 2023")
    assert r.kind == "answer" and r.rows == [("2023", 320.0)] and llm.usage.calls == 1
    _, system, user = llm.sent[0]
    assert '"id": "A"' in user and "\n- metric_trend:" in system and "\n- ranking:" not in system   # only the candidates


def test_ambiguous_name_asked_back_without_a_model_call(con):
    con.execute("INSERT INTO aliases VALUES ('D', 'Betamax Holdings', 'name')")
    llm = FakeLLM([])
    r = Agent(con, llm).ask("Betamax Holdings revenue")
    assert r.kind == "ask_back" and "Beta" in r.text and llm.usage.calls == 0
    con.execute("DELETE FROM aliases WHERE company_id = 'D' AND alias = 'Betamax Holdings'")


def test_a_choice_that_cannot_run_gets_one_retry_with_the_problem(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="ebitda"),
                   route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023)])
    r = Agent(con, llm, write=False).ask("Alpha revenue 2023")
    assert r.kind == "answer" and llm.usage.calls == 2 and "unknown metric 'ebitda'" in llm.sent[1][2]


def test_a_company_the_question_did_not_name_is_refused(con):
    llm = FakeLLM([route("metric_trend", company="D", metric="revenue"), route("metric_trend", company="D", metric="revenue")])
    r = Agent(con, llm, write=False).ask("Alpha revenue")
    assert r.kind == "ask_back" and "company IDs not in the question" in r.text


def test_sql_decline_and_no_data(con):
    llm = FakeLLM([{"action": "sql", "template": None, "params": {}, "ask": None, "decline_reason": None},
                   {"action": "decline", "template": None, "params": {}, "ask": None, "decline_reason": "advice"},
                   route("metric_trend", company="D", metric="net_income")])
    ag = Agent(con, llm, write=False)
    assert "custom query" in ag.ask("How many companies report in USD?").text
    assert "investment advice" in ag.ask("Should I buy Alpha?").text
    r = ag.ask("Delta net income")
    assert r.kind == "decline" and "reports no net income" in r.text          # a figure not in the data: said, not guessed


def test_follow_up_keeps_the_previous_turn(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023),
                   route("metric_trend", company="A", metric="revenue", from_year=2022, to_year=2022)])
    r = Agent(con, llm, write=False).ask("and in 2022?", ["Alpha revenue 2023"])
    assert r.rows == [("2022", 240.0)]
    prev = json.loads(llm.sent[1][2])["previous_turn"]
    assert prev["template"] == "metric_trend" and prev["params"]["company"] == "A"


def test_quota_used_up_is_said_plainly(con):
    r = Agent(con, FakeLLM([Busy("quota")]), write=False).ask("Alpha revenue")
    assert r.kind == "busy" and "try again" in r.text


def test_writer_numbers_must_be_in_the_table(con):
    llm = FakeLLM([route("compare_companies", companies=["A", "B"], metric="revenue", from_year=2023, to_year=2023),
                   "Alpha's revenue was EUR 999.9 bn, far above Beta."])           # an invented number
    r = Agent(con, llm).ask("Alpha vs Beta revenue 2023")
    assert r.text == r.answer.text                                               # the template's own sentence stands
    assert numbers_ok("Revenue was EUR 320.0 in 2023.", ["EUR 320.0", "2023"])
    assert not numbers_ok("Revenue was EUR 321.0.", ["EUR 320.0"])


def test_slips_mapped_to_the_templates_parameters(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", year=2023)])   # 'year' for a range template
    r = Agent(con, llm, write=False).ask("Alpha revenue 2023")
    assert r.kind == "answer" and r.rows == [("2023", 320.0)] and llm.usage.calls == 1


def test_one_name_unresolved_is_asked_even_with_others_found(con):
    con.execute("INSERT INTO aliases VALUES ('D', 'Betamax Holdings', 'name')")
    llm = FakeLLM([])
    r = Agent(con, llm).ask("Alpha vs Betamax Holdings revenue")
    assert r.kind == "ask_back" and llm.usage.calls == 0                  # not Alpha alone
    con.execute("DELETE FROM aliases WHERE company_id = 'D' AND alias = 'Betamax Holdings'")


def test_a_ranking_inside_a_ranking_goes_to_sql_whatever_the_router_says(con):
    llm = FakeLLM([route("ranking", metric="roe", n=10, banks=True)])
    r = Agent(con, llm, write=False).ask("which bank has the highest ROE among the 10 largest by assets")
    assert r.kind == "decline" and r.route["action"] == "sql" and "custom query" in r.text
    from agent.agent import TWO_STEP
    assert TWO_STEP.search("Equity to assets of the 5 largest European banks by total assets")
    assert not TWO_STEP.search("Top 5 Greek banks by return on equity") and not TWO_STEP.search("the 10 largest banks")


def test_any_shape_the_model_sends_is_handled(con):
    llm = FakeLLM([route("ranking", metric="revenue", sector=["Technology"], year=2023),
                   route("ranking", metric="revenue", sector=["Technology", "Energy"], year=2023),
                   route("ranking", metric="revenue", year=2023)])
    ag = Agent(con, llm, write=False)
    assert ag.ask("tech companies by revenue 2023").kind == "answer"          # a one-item list is the value
    r = ag.ask("tech and energy companies by revenue 2023")                     # two values: a retry, never a crash
    assert r.kind == "answer" and "one value" in llm.sent[2][2]
