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
                   {"sql": None, "why": "the reporting currency of every company is not a question I can count"},
                   {"action": "decline", "template": None, "params": {}, "ask": None, "decline_reason": "advice"},
                   route("metric_trend", company="D", metric="net_income")])
    ag = Agent(con, llm, write=False)
    assert ag.ask("How many companies report in USD?").kind == "decline"     # level 2 said it cannot: declined
    assert "investment advice" in ag.ask("Should I buy Alpha?").text
    r = ag.ask("Delta net income")
    assert r.kind == "decline" and "reports no net income" in r.text          # a figure not in the data: said, not guessed


def test_follow_up_keeps_the_previous_turn(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023),
                   route("metric_trend", company="A", metric="net_income", from_year=2023, to_year=2023)])
    r = Agent(con, llm, write=False).ask("and its net income?", ["Alpha revenue 2023"])
    assert r.rows == [("2023", 32.0)]
    prev = json.loads(llm.sent[1][2])["previous_turn"]
    assert prev["template"] == "metric_trend" and prev["params"]["company"] == "A"


def test_quota_used_up_is_said_plainly(con):
    r = Agent(con, FakeLLM([Busy("quota")]), write=False).ask("Alpha revenue")
    assert r.kind == "busy" and "try again" in r.text


def test_yes_to_do_you_mean_answers_and_no_asks_which(con):
    """2026-11-30: "yes" to "Do you mean Nvidia?" took the misspelt name's place: "yes revnue in 2024"."""
    from agent.agent import Reply
    prev = Reply("ask_back", "Do you mean Alpha?", options=["Alpha"], ambiguous="Alpah")
    prev.question = "Alpah revenue 2023"
    for yes in ["yes", "Yes.", "yes please", "ναι", "Σωστά"]:
        llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023)])
        r = Agent(con, llm, write=False).follow(yes, prev)
        assert r.kind == "answer" and r.question == "Alpha revenue 2023", yes
    llm = FakeLLM([])
    no = Agent(con, llm, write=False).follow("no", prev)
    assert no.kind == "ask_back" and "Which company" in no.text and llm.sent == []
    greek = Reply("ask_back", "Εννοείτε την Alpha;", options=["Alpha"], ambiguous="Alpah")
    greek.question = "Τα έσοδα της Alpah το 2023"
    assert "Ποια εταιρεία" in Agent(con, FakeLLM([]), write=False).follow("όχι", greek).text
    # after the no, the name typed in its place completes the same question
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023)])
    r = Agent(con, llm, write=False).follow("Alpha", no)
    assert r.kind == "answer" and r.question == "Alpha revenue 2023"


def test_a_confirmed_name_is_kept_for_the_conversation(con):
    """2026-12-04, the owner: "Do you mean Ubisoft Entertainment SA?" was asked at every question."""
    from agent.agent import Reply, apply_chosen
    prev = Reply("ask_back", "Do you mean Alpha?", options=["Alpha"], ambiguous="Alpah")
    prev.question = "Alpah revenue 2023"
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023),
                   route("metric_trend", company="A", metric="net_income", from_year=2023, to_year=2023)])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("yes", prev)
    assert r1.chosen == {"alpah": "Alpha"}
    r2 = ag.follow("Alpah net income 2023", r1)                          # no question back this time
    assert r2.kind == "answer" and r2.question == "Alpha net income 2023" and r2.chosen == {"alpah": "Alpha"}
    assert apply_chosen("Ubisoft and Ubisoft Entertainment SA", {"ubisoft": "Ubisoft Entertainment SA"}) ==         "Ubisoft and Ubisoft Entertainment SA"                           # the full name written: left alone
    assert apply_chosen("Ubisofts or ubisoft?", {"ubisoft": "Ubisoft Entertainment SA"}) ==         "Ubisofts or Ubisoft Entertainment SA?"
    assert Agent(con, FakeLLM([]), write=False).follow("Alpah revenue 2023").kind == "ask_back"   # a new chat asks


def test_economic_data_held_answered_without_a_model_call(con):
    llm = FakeLLM([])
    r = Agent(con, llm, write=False).ask("What macro economic data do you have for Greece?")
    assert r.kind == "answer" and r.template == "coverage" and r.params["by"] == "indicator" and llm.sent == []
    assert "GDP growth" in r.text
    # live, 2026-12-04: "What data do you have about Greece?" got the economic data only: the companies, then a line
    llm = FakeLLM([route("coverage", country="GR", by="indicator")])
    r = Agent(con, llm, write=False).ask("What data do you have about Greece?")
    assert r.params["by"] == "list" and "Also 1 economic indicators for Greece" in r.text


def test_a_snapshot_over_several_years_is_told_in_our_own_sentences(con):
    """Live, 2026-12-04: the writer wrote "total equity decreased from EUR 815.7 m in 2022 to EUR 1.1 bn in 2023"."""
    llm = FakeLLM([route("company_snapshot", company="A", from_year=2022, to_year=2023)])
    ag = Agent(con, llm)                                   # the writer on: never called for several years
    r = ag.ask("Alpha's figures for 2022-2023")
    assert r.kind == "answer" and llm.usage.calls == 1 and ag.last_write["skipped"] == "several years"
    assert r.text.startswith("Alpha's figures for fiscal 2022-2023. Revenue went from ")


def test_growth_by_year_is_named_as_growth():
    """Live, 2026-12-04: "the strongest year 2018, the weakest 2019" became "the weakest being 2019 (EUR 1.1 bn)"."""
    from agent.insights import _trend_facts
    out = _trend_facts([("2020", 100.0), ("2021", 150.0), ("2022", 120.0), ("2023", 130.0)], str, "Revenue")
    assert "Year on year, the largest rise was in 2021 (+50.0%) and the largest fall in 2022 (-20.0%)." in out
    out = _trend_facts([("2020", 100.0), ("2021", 90.0), ("2022", 60.0)], str, "Revenue")
    assert "Year on year, the smallest fall was in 2021 (-10.0%) and the largest in 2022 (-33.3%)." in out


def test_a_judgement_gets_figures_and_no_verdict(con):
    """2026-12-04: "Is Aston Martin going bankrupt?" was answered "No." over a net loss (D120)."""
    from agent.agent import judgement, note_problems
    assert judgement("Is Ubisoft failing?") == "health" and judgement("Is Aston Martin going bankrupt?") == "health"
    assert judgement("Is Nvidia a bubble?") == "value" and judgement("Is Tesla overvalued?") == "value"
    assert judgement("Alpha revenue 2023") == "" and judgement("Which companies failed to grow?") == ""
    q = "Is Alpha going bankrupt?"
    for verdict in ["No. Alpha had revenue of 320.", "Unlikely: revenue was 320.", "Revenue was 320, no sign of distress.",
                    "Revenue was 320; bankruptcy is not indicated."]:
        assert any("verdict" in x for x in note_problems(verdict, ["320"], [], q)), verdict
    assert not note_problems("Alpha's revenue was 320.", ["320"], [], q)
    v = "Is Alpha a bubble?"
    for verdict in ["Its P/E of 32 remains high relative to peers.", "A P/E of 32: a premium on its earnings."]:
        assert any("verdict" in x for x in note_problems(verdict, ["32"], [], v)), verdict
    assert not note_problems("Alpha's P/E was 32 at the end of fiscal 2023, up from 20 in 2022.", ["32", "20", "2023",
                                                                                                  "2022"], [], v)
    assert not any("verdict" in x for x in note_problems("No change: 320.", ["320"], [], "Alpha revenue 2023"))
    llm = FakeLLM([route("company_snapshot", company="A", year=2023)])
    r = Agent(con, llm, write=False).ask(q)
    assert r.kind == "answer" and r.text.startswith("Folio does not judge whether a company will fail")
    # five years asked (2019-2023); the fixture starts in 2020, so the answer begins there and says so
    assert r.params["from_year"] == 2020 and r.params["to_year"] == 2023 and r.params["year"] is None


def test_english_only_release_says_so_to_a_greek_question(con, monkeypatch):
    """Owner, 2026-11-30: the release is English only; a question in Greek is told so, with no model call, and the
    conversation goes on; an English question naming a Greek company is answered in English."""
    from agent import agent as ag_mod
    monkeypatch.setattr(ag_mod, "GREEK", False)
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023),
                   route("metric_trend", company="A", metric="revenue", from_year=2022, to_year=2022)])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("Alpha revenue 2023")
    r2 = ag.follow("Ποια ήταν τα έσοδα της Alpha το 2023;", r1)
    assert r2.kind == "decline" and r2.text.startswith("Folio answers in English") and llm.usage.calls == 1
    r3 = ag.follow("and in 2022?", r2)                                # the conversation goes on from the answer
    assert r3.kind == "answer" and r3.template == "metric_trend"
    assert ag_mod.language("revenue of ΟΠΑΠ") == "en" and not ag_mod.written_in_greek("revenue of ΟΠΑΠ")
    for english in ["Net income of Τράπεζα Πειραιώς in 2024", "Compare the revenue of ΔΕΗ and ΟΤΕ in 2024",
                    "Ελληνικά Πετρέλαια revenue", "Τράπεζα Κύπρου ROE"]:
        assert not ag_mod.written_in_greek(english), english
    for greek in ["Τα καθαρά κέρδη της Πειραιώς το 2024", "Τι σημαίνει αυτό;", "Ποια ήταν τα έσοδα της Apple το 2024;",
                  "και το 2023;", "ναι"]:
        assert ag_mod.written_in_greek(greek) or greek == "ναι", greek


def test_a_question_back_is_always_in_the_readers_language(con):
    """2026-11-30: "Transform them to dollars" was asked back in Greek."""
    ask = {"action": "ask_back", "template": None, "params": {}, "decline_reason": None,
           "ask": "Παρακαλώ διευκρινίστε ποια δεδομένα θέλετε να μετατραπούν σε δολάρια."}
    r = Agent(con, FakeLLM([ask, ask]), write=False).ask("Transform them to dollars")
    assert r.kind == "ask_back" and r.text == "Could you say which company and which figure you mean?"
    # 2026-12-04: asked once more first, told the language, and it may answer ("Aston Martin stock price")
    llm = FakeLLM([dict(ask, ask="Ποια εταιρεία;"), route("metric_trend", company="A", metric="revenue", from_year=2023,
                                                         to_year=2023)])
    r = Agent(con, llm, write=False).ask("Alpha revenue 2023")
    assert r.kind == "answer" and "wrong language" in llm.sent[1][2] and r.route["first_try"]["action"] == "ask_back"
    ok = dict(ask, ask="Which figures should I convert to dollars?")
    assert Agent(con, FakeLLM([ok]), write=False).ask("Transform them to dollars").text == ok["ask"]


def test_a_dropped_connection_is_retried_then_said_never_a_crash(con):
    """2026-11-30: a connection reset from Groq crashed the routing run; in the app it would have been an error page."""
    import requests
    from agent.llm import Groq, Unreachable

    class Resp:
        status_code, headers, text = 200, {}, ""

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}], "usage": {}}

    class Session:
        def __init__(self, script):
            self.script, self.calls = list(script), 0

        def post(self, *a, **kw):
            self.calls += 1
            x = self.script.pop(0)
            if isinstance(x, Exception):
                raise x
            return x

    reset = requests.ConnectionError("Connection aborted.")
    g = Groq(key="k", session=Session([reset, Resp()]))
    g._sleep = lambda s: None
    assert g.chat("m", "s", "u", 10)[0] == "ok"                       # one drop: tried again, answered
    down = Groq(key="k", session=Session([reset, requests.Timeout(), reset]))
    down._sleep = lambda s: None
    with pytest.raises(Unreachable):
        down.chat("m", "s", "u", 10)
    for q, word in [("Alpha revenue", "reached"), ("Τα έσοδα της Alpha", "σύνδεση")]:
        r = Agent(con, FakeLLM([Unreachable("x")]), write=False).ask(q)
        assert r.kind == "busy" and word in r.text, q


def test_writer_numbers_must_be_in_the_table(con):
    llm = FakeLLM([route("compare_companies", companies=["A", "B"], metric="revenue", from_year=2023, to_year=2023),
                   "Alpha's revenue was EUR 999.9 bn, far above Beta.",             # an invented number
                   "Alpha's revenue was EUR 888.8 bn."])                          # and again on the retry: never shown
    r = Agent(con, llm).ask("Alpha vs Beta revenue 2023")
    assert r.text.startswith(r.answer.text) and "4.4 times" in r.text          # the plain answer and the observations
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
    llm = FakeLLM([route("ranking", metric="roe", n=10, banks=True), {"sql": None, "why": "no banks in this test"}])
    r = Agent(con, llm, write=False).ask("which bank has the highest ROE among the 10 largest by assets")
    assert r.kind == "decline" and r.route["action"] == "sql" and llm.usage.calls == 2   # the guard sent it to level 2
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


ASK = {"action": "ask_back", "template": None, "params": {}, "ask": "Which years?", "decline_reason": None}


def test_a_reply_to_a_question_back_completes_it_and_keeps_the_context(con):
    llm = FakeLLM([route("compare_companies", companies=["A", "B"], metric="revenue", from_year=2023, to_year=2023),
                   ASK,
                   route("growth_compare", companies=["A", "B"], metric="revenue", from_year=2021, to_year=2023)])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("Alpha vs Beta revenue 2023")
    r2 = ag.follow("Which grew revenue fastest: Alpha and Beta?", r1)
    assert r2.kind == "ask_back"
    r3 = ag.follow("2021-2023", r2)
    sent = json.loads(llm.sent[2][2])
    assert sent["question"] == "Which grew revenue fastest: Alpha and Beta? 2021-2023"      # joined, not alone
    assert sent["previous_turn"]["template"] == "compare_companies"                          # the context kept
    assert r3.kind == "answer" and llm.usage.calls == 3                                      # one call a message


def test_choosing_a_name_puts_it_in_place_of_the_ambiguous_one(con):
    con.execute("INSERT INTO aliases VALUES ('D', 'Betamax Holdings', 'name')")
    llm = FakeLLM([route("metric_trend", company="B", metric="revenue", from_year=2023, to_year=2023)])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("Betamax Holdings revenue 2023")
    assert r1.kind == "ask_back" and llm.usage.calls == 0
    r2 = ag.follow("Beta", r1)
    assert json.loads(llm.sent[0][2])["question"] == "Beta revenue 2023" and r2.rows == [("2023", 72.0)]
    con.execute("DELETE FROM aliases WHERE company_id = 'D' AND alias = 'Betamax Holdings'")


def test_a_conversation_is_never_replayed(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023),
                   route("metric_trend", company="A", metric="revenue", from_year=2022, to_year=2022),
                   route("metric_trend", company="A", metric="revenue", from_year=2021, to_year=2021)])
    ag = Agent(con, llm, write=False)
    r = None
    for q in ("Alpha revenue 2023", "and its net income?", "and the total assets?"):
        r = ag.follow(q, r)
    assert llm.usage.calls == 3 and r.rows == [("2021", 160.0)]          # USD 200 at 1.25 (scripted reply)


def test_several_things_at_once_are_several_answers(con):
    llm = FakeLLM([{"action": "template", "template": None, "ask": None, "decline_reason": None, "params": {},
                    "plans": [{"template": "compare_companies", "params": {"companies": ["A", "B"], "metric": "revenue",
                                                                          "from_year": 2023, "to_year": 2023}},
                              {"template": "ratio_trend", "params": {"companies": ["A", "B"], "ratio": "net_margin",
                                                                    "from_year": 2023, "to_year": 2023}}]}])
    r = Agent(con, llm, write=False).follow("Alpha and Beta: revenue and net margin in 2023")
    assert r.kind == "answer" and [a.template for a in r.answers] == ["compare_companies", "ratio_trend"]
    assert llm.usage.calls == 1


def test_a_new_question_about_a_group_does_not_inherit_the_previous_companies(con):
    llm = FakeLLM([route("compare_companies", companies=["A", "B"], metric="revenue", from_year=2023, to_year=2023),
                   route("ranking", metric="revenue", country="GR", year=2023)])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("Alpha vs Beta revenue 2023")
    r2 = ag.follow("the largest companies in Greece by revenue", r1)
    assert r2.kind == "answer" and r2.template == "ranking"
    _, system, user = llm.sent[1]
    assert "\n- ranking:" in system and json.loads(user)["companies"] == []          # a group: nothing carried


def test_a_period_only_follow_up_needs_no_model_call(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023)])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("Alpha revenue 2023")
    r2 = ag.follow("2021-2022", r1)
    assert r2.kind == "answer" and r2.rows == [("2021", 160.0), ("2022", 240.0)] and llm.usage.calls == 1
    r3 = ag.follow("and in 2020?", r2)
    assert r3.rows == [("2020", 80.0)] and llm.usage.calls == 1


def test_after_a_period_follow_up_the_companies_carry_on(con):
    llm = FakeLLM([route("compare_companies", companies=["A", "B"], metric="revenue", from_year=2023, to_year=2023),
                   route("compare_companies", companies=["A", "B"], metric="net_income", from_year=2022, to_year=2023)])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("Alpha vs Beta revenue 2023")
    r2 = ag.follow("2022-2023", r1)                                   # no model call
    assert r2.companies == ["A", "B"] and llm.usage.calls == 1
    r3 = ag.follow("and their net income?", r2)
    assert r3.kind == "answer" and json.loads(llm.sent[1][2])["companies"] != []


def test_the_analysts_interpretation_uses_only_checked_numbers(con):
    from agent.insights import facts
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023),
                   "Alpha's revenue rose to EUR 320.0 in 2023. It went up +300.0% in total since 2020, the "
                   "strongest year being 2021 (+100.0%) and growth slowing every year since."])
    r = Agent(con, llm).ask("Alpha revenue since 2020")
    assert r.text.startswith("Alpha's revenue rose to EUR 320.0") and llm.usage.calls == 2   # the writer's text accepted
    obs = facts(r.answer, Agent(con, FakeLLM([])).vals, {"A": "Alpha"}, con)
    assert any("+300.0% in total" in o and "a year on average" in o for o in obs)
    assert any("the largest rise was in 2021 (+100.0%)" in o for o in obs)


def test_number_check_reads_typographic_dashes_but_keeps_the_sign():
    assert numbers_ok("a dip in 2023 (\u20111.0 %) and a fall of \u201325.7 %", ["-1.0%", "-25.7%", "2023"])
    assert not numbers_ok("a rise of 25.7 %", ["-25.7%"]) or numbers_ok("a rise of 25.7 %", ["25.7"])
    assert not numbers_ok("all exceed EUR 250 bn", ["EUR 251.0 bn", "EUR 260.8 bn"])          # no rounding


def test_a_fall_written_in_words_matches_its_negative_figure():
    assert numbers_ok("TotalEnergies fell 25.7 % from 2022 to 2024", ["-25.7%", "2022", "2024"])
    assert not numbers_ok("TotalEnergies rose 25.7 % from 2022 to 2024", ["-25.7%", "2022", "2024"])     # wrong direction


def test_interpretation_on_request_needs_no_router_call(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023),
                   "Alpha's revenue grew every year, +300.0% in total, with the strongest year 2021 (+100.0%)."])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("Alpha revenue since 2020")
    r2 = ag.follow("What does this mean?", r1)
    assert r2.kind == "answer" and r2.route["action"] == "interpret" and r2.route["accepted"]
    assert llm.sent[1][0].endswith("20b") and llm.usage.calls == 2                 # the writer only, no router call
    assert r2.template == r1.template and r2.companies == r1.companies             # the conversation goes on from the answer


def test_a_greek_interpretation_without_a_writer_stays_greek(con):
    """2026-11-30: "Τι σημαίνει αυτό;" with the writer out of quota got "Of the 5 others, 5 are higher...". """
    import re
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023),
                   Busy("tokens per day"), Busy("tokens per day")])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("Τα έσοδα της Alpha από το 2020")
    r2 = ag.follow("Τι σημαίνει αυτό;", r1)
    assert r2.kind == "answer" and r2.text
    assert len(re.findall(r"[α-ωΑ-Ω]", r2.text)) > 5 and not re.search(r"\b(the|of|are|higher)\b", r2.text), r2.text


def test_advice_in_an_interpretation_is_never_shown(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023),
                   "Alpha's revenue rose +300.0% in total, so investors should consider buying it."])
    ag = Agent(con, llm, write=False)
    r2 = ag.follow("Is that good?", ag.follow("Alpha revenue since 2020"))
    assert not r2.route["accepted"] and "should" not in r2.text and "+300.0% in total" in r2.text   # the observations


def test_which_messages_ask_for_an_interpretation():
    from agent.agent import EXPLAIN
    for q in ["What does this mean?", "interpret it", "Is that good?", "explain please", "why?", "Why did it fall?",
              "your take?", "τι σημαίνει;", "Σχολίασε"]:
        assert EXPLAIN.match(q), q
    for q in ["Apple revenue 2024", "and in 2023?", "Top 5 banks", "show it in dollars"]:
        assert not EXPLAIN.match(q), q


def test_the_answer_comes_back_in_the_questions_language(con):
    from agent.agent import _decline_text, language
    assert language("Ποια ήταν τα έσοδα της Apple το 2024;") == "el" and language("Apple revenue 2024") == "en"
    assert _decline_text("advice", "el").startswith("Παρουσιάζω")
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023),
                   "Τα έσοδα της Alpha το 2023 ήταν EUR 320,0."])
    r = Agent(con, llm).ask("Ποια ήταν τα έσοδα της Alpha το 2023;")
    assert "Write your whole reply in Greek" in llm.sent[1][2] and llm.sent[1][0].endswith("120b")   # the larger model
    assert r.text == "Τα έσοδα της Alpha το 2023 ήταν EUR 320,0."             # the decimal comma read as 320.0


def test_claims_are_checked_and_greek_advice_is_caught():
    from agent.agent import ADVICE, CLAIMS, WRITER_SYSTEM, EXPLAIN_SYSTEM
    assert CLAIMS in WRITER_SYSTEM and CLAIMS in EXPLAIN_SYSTEM
    assert ADVICE.search("Η μετοχή φαίνεται ελκυστική") and ADVICE.search("Θα πρέπει να αγοράσετε")
    assert not ADVICE.search("Τα έσοδα ήταν ακριβώς EUR 320,0")                   # "exactly" is not "expensive"
    assert numbers_ok("τα έσοδα μειώθηκαν 25,7 %", ["-25.7%"])                    # a fall in Greek words


def test_greek_is_never_written_by_the_smaller_model(con):
    """Owner, 2026-11-30: when the larger writer is out of quota, our own Greek sentences, not the smaller model's
    Greek ("στο 6ο της ρυθμό")."""
    from agent.llm import Busy
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023),
                   Busy("tokens per day"), "Τα έσοδα της Alpha ήταν ρυθμό EUR 320.0."])
    r = Agent(con, llm).ask("Ποια ήταν τα έσοδα της Alpha το 2023;")
    assert [m for m, _, _ in llm.sent][1:] == ["openai/gpt-oss-120b"]          # the smaller model is never asked
    assert r.kind == "answer" and "ρυθμό" not in r.text and "Έσοδα" in r.text


def test_the_readers_display_currency_applies_unless_another_is_asked(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023),
                   route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023, currency="GBP")])
    ag = Agent(con, llm, write=False)
    r = ag.follow("Alpha revenue 2023", currency="USD")
    assert r.params["currency"] == "USD" and r.rows == [("2023", 400.0)]               # as reported in USD
    r = ag.follow("Alpha revenue 2023 in pounds", currency="USD")
    assert r.params["currency"] == "GBP"                                               # asked for: it wins


def test_words_of_direction_must_match_the_observations():
    from agent.agent import direction_ok
    rose = ["Revenue rose in every year shown.", "The strongest year was 2022 (+24.7%), the weakest 2021 (+9.0%, still growth)."]
    assert not direction_ok("Revenue grew, with a modest decline in 2021.", rose, "How did revenue change?")
    assert direction_ok("Revenue grew in every year, fastest in 2022.", rose, "How did revenue change?")
    assert direction_ok("No. In fact revenue did not fall; it rose 9.0%.", rose, "Revenue fell in 2021, right?")
    margin = ["Net margin fell in 2023 and rose or held in the other years."]
    assert not direction_ok("Net margin improved consistently.", margin, "How did net margin change?")
    assert direction_ok("Net margin dipped in 2023, then recovered.", margin, "How did net margin change?")
    assert not direction_ok("Τα έσοδα παρουσίασαν μείωση το 2021.", rose, "Πώς άλλαξαν τα έσοδα;")
    both = ["Revenue rose in every year shown.", "Net margin fell in 2023 and rose or held in the other years."]
    q = "How did revenue and net margin change?"
    assert not direction_ok("Revenue grew each year, with a modest dip in 2023.", both, q)       # the margin fell, not revenue
    assert direction_ok("Net margin improved overall, falling only in 2023.", both, q)
    assert direction_ok("Revenue rose every year while net margin dipped in 2023.", both, q)
    assert not direction_ok("Net margin dipped in 2022.", both, q)                                # wrong year


def test_a_harmless_default_is_dropped_so_the_reply_stands():
    from agent.agent import _normalise
    assert _normalise("growth_compare", {"n": 1, "order": "desc"}) == {"n": 1}      # "highest first" is the default
    assert _normalise("growth_compare", {"n": 1, "order": "asc"}) == {"n": 1, "order": "asc"}   # "lowest": kept, refused
    assert _normalise("ranking", {"n": 1, "order": "desc"}) == {"n": 1, "order": "desc"}      # a real parameter there


def test_top_1_survives_an_extra_order(con):
    llm = FakeLLM([route("growth_compare", country="GR", metric="revenue", from_year=2022, to_year=2023, n=1,
                         order="desc")])
    r = Agent(con, llm, write=False).ask("Which Greek company grew revenue the most from 2022 to 2023?")
    assert r.kind == "answer" and r.params["n"] == 1 and len(llm.sent) == 1        # no retry, the top 1 kept


def test_unstated_current_year_is_dropped():
    """Run 3 (2026-12-01): "Which are the largest Greek banks?" came back with year 2026 and no data for it."""
    from datetime import date

    from agent.agent import _steer
    today = date(2026, 12, 1)
    rank = {"template": "ranking", "params": {"metric": "total_assets", "country": "GR", "year": 2026}}
    assert _steer(rank, "Which are the largest Greek banks?", today)["params"]["year"] is None
    assert _steer(rank, "Largest Greek banks in 2026", today)["params"]["year"] == 2026          # stated: kept
    assert _steer(rank, "Largest Greek banks this year", today)["params"]["year"] == 2026
    assert _steer(rank, "Οι μεγαλύτερες τράπεζες φέτος", today)["params"]["year"] == 2026
    past = {"template": "ranking", "params": {"metric": "revenue", "year": 2025}}
    assert _steer(past, "by revenue instead", today)["params"]["year"] == 2025       # a past year (a follow-up): kept


def test_rules_in_code_profits_and_growth():
    from agent.agent import _steer
    pbt = {"template": "metric_trend", "params": {"company": "A", "metric": "profit_before_tax"}}
    assert _steer(pbt, "Novo Nordisk profits in danish crowns")["params"]["metric"] == "net_income"
    assert _steer(pbt, "Novo Nordisk profit before tax")["params"]["metric"] == "profit_before_tax"
    assert _steer(pbt, "Novo Nordisk pre-tax earnings")["params"]["metric"] == "profit_before_tax"
    assert _steer(pbt, "Τα κέρδη της Novo Nordisk")["params"]["metric"] == "net_income"
    assert _steer(pbt, "Τα κέρδη προ φόρων της Novo Nordisk")["params"]["metric"] == "profit_before_tax"
    trend = {"template": "metric_trend", "params": {"company": "A", "metric": "revenue", "from_year": 2018,
                                                     "to_year": None, "currency": "EUR"}}
    got = _steer(trend, "Microsoft revenue growth per year since 2018")
    assert got["template"] == "growth_compare" and got["params"] == {"companies": ["A"], "metric": "revenue",
                                                                     "from_year": 2018, "to_year": None}
    assert _steer(trend, "Microsoft revenue since 2018")["template"] == "metric_trend"   # amounts asked: amounts


def test_one_year_asked_is_that_year_not_an_open_period():
    from agent.agent import _steer
    g = {"template": "group_trend", "params": {"metric": "net_margin", "stat": "average", "from_year": 2024}}
    assert _steer(g, "Average net margin of US technology companies in 2024")["params"]["to_year"] == 2024
    assert _steer(g, "Μέσο καθαρό περιθώριο το 2024")["params"]["to_year"] == 2024
    for q in ("Average net margin since 2024", "Net margin from 2024", "Net margin 2024 onwards",
              "Καθαρό περιθώριο από το 2024", "Net margin from 2024 to 2025"):
        assert _steer(g, q)["params"].get("to_year") is None, q        # an open period, or two years: left alone
    given = {"template": "group_trend", "params": {"metric": "net_margin", "from_year": 2024, "to_year": 2025}}
    assert _steer(given, "Net margin in 2024")["params"]["to_year"] == 2025          # the model's own end kept


def test_a_growth_question_about_one_company_gets_its_growth(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2021, to_year=2023)])
    r = Agent(con, llm, write=False).ask("Alpha revenue growth per year since 2021")
    assert r.template == "growth_compare" and list(r.answer.table.columns) == ["Fiscal year", "Reported", "Growth"]


def test_an_undefined_group_is_asked_about_with_no_model_call(con):
    llm = FakeLLM([])
    r = Agent(con, llm, write=False).ask("Top 5 emerging markets banks by total assets")
    assert r.kind == "ask_back" and "emerging markets" in r.text and llm.sent == []


def test_the_writer_gets_the_shape_of_its_question_and_no_stock_phrases_pass(con):
    # phase 5b step 6: what leads and how long, by the kind of question; a stock phrase falls back to our sentence
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023),
                   "Alpha's revenue reached EUR 320.0 in 2023. It is worth noting that it rose +300.0% in total.",
                   "Alpha's revenue reached EUR 320.0 in 2023. Notably, it rose +300.0% in total."])   # refused twice
    r = Agent(con, llm).ask("Alpha revenue since 2020")
    _, system, user = llm.sent[1]
    assert "How to write it: answer in one sentence, then at most 3 sentences" in user
    assert "Lead with where the figure ended" in user and "no stock phrases" in system
    assert "worth noting" not in r.text and r.text.startswith("Alpha's revenue in fiscal 2023")    # our own sentence
    llm2 = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023),
                    "Alpha's revenue reached EUR 320.0 in 2023, +300.0% in total since 2020."])
    assert Agent(con, llm2).ask("Alpha revenue since 2020").text.startswith("Alpha's revenue reached EUR 320.0")


def test_depth_on_request(con):
    # phase 5b step 7: "briefly" = the answer only; "in depth" = a fuller note; "show me the table" = the table first
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023)])
    r = Agent(con, llm).ask("Briefly, Alpha revenue since 2020")
    assert llm.usage.calls == 1 and r.text.startswith("Alpha's revenue in fiscal 2023")    # our sentence, no writer call
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023),
                   "Alpha's revenue reached EUR 320.0 in 2023."])
    Agent(con, llm).ask("Alpha revenue since 2020 in depth")
    assert "at most 5 sentences" in llm.sent[1][2]
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023)])
    r = Agent(con, llm, write=False).ask("Show me the table of Alpha revenue since 2020")
    assert r.lead == "table"
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023)])
    r = Agent(con, llm).ask("Briefly, Alpha revenue in 2023")
    assert llm.usage.calls == 1 and r.text.startswith("Alpha's revenue in fiscal 2023")   # nothing to add: no writer call


def test_number_columns_side_by_side_are_read_apart(con):
    # the writer's table is "|"-separated: as CSV, "Greece,2022,9.6%" read as 20229.6 and refused a right note
    llm = FakeLLM([route("ratio_trend", companies=["A"], ratio="net_margin", from_year=2020, to_year=2023),
                   "Alpha's net margin was 10.0% in 2023, as in 2020."])
    r = Agent(con, llm).ask("Alpha's net margin since 2020")
    assert "|" in llm.sent[1][2] and r.text.startswith("Alpha's net margin was 10.0% in 2023")


def test_a_refused_note_gets_one_retry_told_what_was_wrong(con):
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023),
                   "Alpha's revenue stayed above EUR 300 since 2020.",                     # 300: not in the data
                   "Alpha's revenue reached EUR 320.0 in 2023, +300.0% in total since 2020."])
    ag = Agent(con, llm)
    r = ag.ask("Alpha revenue since 2020")
    assert llm.usage.calls == 3 and "numbers not in the data: 300" in llm.sent[2][2]
    assert r.text.startswith("Alpha's revenue reached EUR 320.0") and ag.last_write["retried"]


def test_a_fall_named_after_the_number_keeps_its_sign():
    assert numbers_ok("the weakest year was 2024, a 4.8% decline", ["-4.8%", "2024"])
    assert numbers_ok("2024 brought a 4.8 % drop", ["-4.8%", "2024"])
    assert not numbers_ok("2024 brought a 4.8% rise", ["-4.8%", "2024"])


def test_since_a_year_opens_the_period_even_when_the_router_closes_it(con):
    # "από το 2021" / "since 2021": the router set from and to both 2021; our code opens it to the latest year
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2021, to_year=2021)])
    r = Agent(con, llm, write=False).ask("Alpha revenue since 2021")
    assert r.params["from_year"] == 2021 and r.params["to_year"] == 2023
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2021, to_year=2021)])
    assert Agent(con, llm, write=False).ask("Alpha revenue in 2021").params["to_year"] == 2021     # one year stays one


def test_valuation_plans_per_measure_become_one_answer_and_one_country_is_a_count(con):
    # writer measurement 2026-11-28: N15 split into a P/E plan and a dividend-yield plan with 'metric' (not a parameter);
    # S01 asked how many Greek companies and got a breakdown by country
    plans = [{"template": "valuation", "params": {"companies": ["A"], "metric": "pe", "from_year": 2023, "to_year": 2023}},
             {"template": "valuation", "params": {"companies": ["A"], "metric": "dividend_yield", "from_year": 2023, "to_year": 2023}}]
    llm = FakeLLM([{**route("valuation"), "plans": plans}])
    r = Agent(con, llm, write=False).ask("P/E and dividend yield of Alpha in 2023")
    assert r.kind == "answer" and r.template == "valuation" and r.extra == [] and llm.usage.calls == 1
    llm = FakeLLM([route("coverage", country="GR", by="country")])
    r = Agent(con, llm, write=False).ask("How many companies are from Greece?")
    assert r.rows == [("count", 3)]


def test_a_multiple_in_words_must_be_in_the_data():
    """2026-11-30: "EUR 461.7 bn, more than double that of the second-ranked company" (265.6 bn: 1.7 times)."""
    from agent.agent import note_problems, unstated_multiple
    text = ("ASML has a market value of EUR 461.7 bn, more than double that of the second-ranked company, "
            "NOVARTIS AG at EUR 265.6 bn.")
    sources = ["ASML Holding N.V.|EUR 461.7 bn", "NOVARTIS AG|EUR 265.6 bn"]
    obs = ["ASML Holding N.V. is 1.7 times NOVARTIS AG."]
    assert unstated_multiple(text, sources + obs) == "double"
    assert any("multiple in words" in p for p in note_problems(text, sources + obs, obs, "Top 10 European companies"))
    ok = "ASML's market value of EUR 461.7 bn is 1.7 times NOVARTIS AG's EUR 265.6 bn."
    assert not note_problems(ok, sources + obs, obs, "Top 10 European companies")
    # the reader's own word may be answered: "Is it twice as large?" -> "No, ... 1.7 times"
    assert unstated_multiple("It is not twice as large: 1.7 times.", sources + obs + ["Is ASML twice as large?"]) is None
    assert unstated_multiple("Revenue doubled from 2020 to 2024.", ["Revenue rose 102% (it doubled)"]) is None


def test_a_note_finding_nothing_over_rows_is_refused():
    """S08, 2026-12-01: "No Greek company can be confirmed to have grown revenue every year" over a table of 36."""
    from agent.agent import note_problems
    bad = "No Greek company can be confirmed to have grown revenue every year from 2021 to 2024."
    assert any("nothing was found" in p for p in note_problems(bad, [bad], [], "q", rows=36))
    assert not any("nothing was found" in p for p in note_problems(bad, [bad], [], "q", rows=0))   # an empty answer
    ok = "Alpha leads; no other company comes close to its revenue."
    assert not any("nothing was found" in p for p in note_problems(ok, [ok], [], "q", rows=10))


def test_the_currency_button_changed_in_a_conversation(con):
    """2026-12-01 (the owner: "what if I alter it during a chat"): the router copies the previous turn's currency, so
    a changed button was ignored by a follow-up. Now: a currency the question names; else one an earlier question
    named, while the button is unchanged; else the button."""
    trend = dict(company="A", metric="revenue", from_year=2023, to_year=2023)
    llm = FakeLLM([route("metric_trend", **trend), route("metric_trend", **trend, currency="GBP"),
                   route("metric_trend", **trend, currency="USD"), route("metric_trend", **trend, currency="USD"),
                   route("metric_trend", **trend, currency="USD")])
    ag = Agent(con, llm, write=False)
    r1 = ag.follow("Alpha revenue 2023", None, currency="GBP")
    assert r1.params["currency"] == "GBP" and r1.currency_asked is None
    r2 = ag.follow("and in 2023 again", r1, currency="EUR")          # the router kept GBP; the button says EUR
    assert r2.params["currency"] in (None, "EUR")
    r3 = ag.follow("show it in dollars", r2, currency="EUR")         # named in words: USD
    assert r3.params["currency"] == "USD" and r3.currency_asked == "USD"
    r4 = ag.follow("and for 2023 only", r3, currency="EUR")          # the button unchanged: the dollars stay
    assert r4.params["currency"] == "USD"
    r5 = ag.follow("and for 2023 alone", r4, currency="GBP")         # the button changed: it wins
    assert r5.params["currency"] == "GBP" and r5.currency_asked is None


def test_a_sector_list_keeps_the_one_the_question_names():
    """N07, 2026-12-02: "US technology companies" -> ['Technology', 'Communication Services'], refused, asked back."""
    from agent.agent import _steer
    plan = {"template": "group_trend", "params": {"metric": "operating_margin", "country": "US",
                                                  "sector": ["Technology", "Communication Services"]}}
    assert _steer(plan, "Median operating margin of US technology companies from 2020 to 2024")["params"]["sector"] == "Technology"
    both = _steer(plan, "Technology and communication services companies' margin")["params"]["sector"]
    assert both == ["Technology", "Communication Services"]                  # both named: left to the check
