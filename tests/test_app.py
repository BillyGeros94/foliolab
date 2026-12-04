"""The Streamlit app (agent step 7), headless, with a scripted model on the small serving database."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from agent.agent import Agent
from tests.test_agent import FakeLLM, route
from tests.test_templates import db  # the small serving database, as a fixture

__all__ = ["db"]
APP = Path(__file__).resolve().parents[1] / "app.py"


@pytest.fixture
def make(db):
    con, _ = db
    con.execute("CREATE OR REPLACE TABLE aliases AS SELECT company_id, name AS alias, 'name' AS kind FROM companies "
                "WHERE company_id = canonical_id")

    def _make(replies):
        at = AppTest.from_file(str(APP), default_timeout=60)
        at.session_state["_agent"] = Agent(con, FakeLLM(replies), write=False)
        at.session_state["_no_typing"] = True
        return at.run()
    return _make, con


def test_the_interface_in_greek(make):
    """D84 (2026-11-28): EN | ΕΛ in the top bar turns the app's own words Greek; examples become Greek questions."""
    _make, _ = make
    at = _make([])
    assert any("START WITH" in m.value.upper() for m in at.markdown)
    at.session_state["ui_lang"] = "ΕΛ"
    at.run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    # the small-capitals labels in Greek capitals carry no accents (2026-11-29)
    assert "ΔΟΚΙΜΑΣΤΕ" in text and "ΜΟΝΟ ΓΙΑ ΕΝΗΜΕΡΩΣΗ" in text and "Start with" not in text
    assert "ΆΣ" not in text and "Ή " not in text
    assert at.chat_input[0].placeholder.startswith("Ρωτήστε το Folio")
    assert any("Νέα συζήτηση" in b.label for b in at.button)
    assert any("Σύγκρινε τα έσοδα" in b.label for b in at.button)                 # a Greek example question


def test_an_answer_with_chart_table_and_how(make):
    _make, _ = make
    at = _make([route("compare_companies", companies=["A", "B"], metric="revenue", from_year=2023, to_year=2023)])
    at.chat_input[0].set_value("Alpha vs Beta revenue 2023").run()
    assert not at.exception
    assert any("Revenue in fiscal 2023" in m.value for m in at.markdown)
    assert len(at.get("plotly_chart")) == 1 and len(at.dataframe) >= 1
    assert [t.label for t in at.tabs] == ["Chart", "Table", "Sources"]


def test_an_ambiguous_name_offers_buttons_that_ask_again(make):
    _make, con = make
    con.execute("INSERT INTO aliases VALUES ('D', 'Betamax Holdings', 'name'), ('B', 'Betamax Holdings', 'name')")
    at = _make([route("metric_trend", company="B", metric="revenue", from_year=2023, to_year=2023)])
    at.chat_input[0].set_value("Betamax Holdings revenue 2023").run()
    chip = at.button_group[-1]                                           # the choices, as chips
    assert set(chip.options) >= {"Beta", "Delta"}
    chip.set_value("Beta").run()
    assert not at.exception
    assert any(m.value.startswith("Beta's revenue in fiscal 2023") for m in at.markdown)   # asked again for Beta
    con.execute("DELETE FROM aliases WHERE alias = 'Betamax Holdings'")


def test_the_session_question_limit(make, monkeypatch):
    _make, _ = make
    at = _make([])
    at.session_state["asked"] = 40
    at.chat_input[0].set_value("anything").run()
    assert any("question limit" in w.value for w in at.warning)



def test_examples_and_follow_ups_as_chips(make):
    _make, _ = make
    at = _make([route("metric_trend", company="A", metric="revenue", from_year=2022, to_year=2023)])
    assert any("Apple's revenue and net margin since 2020" in b.label for b in at.button)                  # the landing cards
    at.chat_input[0].set_value("Alpha revenue 2022-2023").run()
    assert not at.exception
    nxt = at.button_group[-1].options
    assert nxt[0] == "What does this mean?" and "Alpha's net margin over time" in nxt and len(nxt) <= 4   # no model call


def test_places_read_back_as_names():
    from agent.suggest import _place
    assert _place("GR") == "Greece" and _place("US") == "the United States" and _place("NL") == "the Netherlands"


def test_browse_and_method_views(make):
    """D112: Browse opens a ready question on the Ask view; Method is a page with the coverage by source."""
    _make, _ = make
    at = _make([route("ranking", metric="market_value", n=10, order="desc", country="GR")])
    at.session_state["view"] = "Method"
    at.run()
    assert not at.exception
    page = " ".join(m.value for m in at.markdown)
    assert "How the numbers are made" in page and 'class="cover"' in page
    at.session_state["view"] = "Browse"
    at.run()
    assert not at.exception and any("Browse the data" in m.value for m in at.markdown)
    pills = {p.key: p for p in at.button_group}
    assert {"b_country", "b_sector", "b_ind"} <= set(pills)
    pick = next(p for p in (pills["b_country"], pills["b_sector"], pills["b_ind"]) if p.options)
    pick.set_value(pick.options[0]).run()
    assert not at.exception
    assert at.session_state["view"] == "Ask" and len(at.session_state["messages"]) == 2      # asked and answered
    assert at.session_state["messages"][0]["text"].startswith(("Top 10 ", "GDP", "Inflation", "Unemployment"))


def test_the_currency_button_through_the_app(make):
    """2026-12-01 (the owner: "check the currency button ... what if I alter it during a chat"): the selectbox reaches
    the agent; changed mid-chat, the next answer follows it while the earlier one keeps its own labelled currency."""
    _make, _ = make
    trend = dict(company="A", metric="revenue", from_year=2023, to_year=2023)
    at = _make([route("metric_trend", **trend), route("metric_trend", **trend, currency="GBP")])
    at.selectbox(key="currency").set_value("GBP").run()
    at.chat_input[0].set_value("Alpha revenue 2023").run()
    assert not at.exception
    first = at.session_state["messages"][-1]["reply"]
    assert first.params["currency"] == "GBP" and "GBP" in first.answer.table.columns[1]
    at.selectbox(key="currency").set_value("USD").run()
    at.chat_input[0].set_value("and in 2023 again").run()                 # the router copied GBP
    assert not at.exception
    second = at.session_state["messages"][-1]["reply"]
    assert second.params["currency"] == "USD" and "USD" in second.answer.table.columns[1]
    assert at.session_state["messages"][1]["reply"].params["currency"] == "GBP"     # the earlier answer unchanged


def test_a_dollar_sign_is_never_a_formula(make):
    """2026-12-04, live: "GDP (current US$), ... (current US$)" was set as maths between the two dollar signs."""
    _make, con = make
    con.execute("INSERT INTO macro_indicators VALUES ('gdp_usd', 'GDP (current US$)', 'USD'), "
                "('gdp_per_capita_usd', 'GDP per capita (current US$)', 'USD')")
    con.execute("INSERT INTO macro VALUES ('US', 'gdp_usd', 2023, 2.7e13, 'World Bank WDI', 'x', DATE '2026-07-01'), "
                "('US', 'gdp_per_capita_usd', 2023, 8.1e4, 'World Bank WDI', 'x', DATE '2026-07-01')")
    try:
        at = _make([])
        at.chat_input[0].set_value("What macro economic data do you have for the United States?").run()
        assert not at.exception
        texts = [m.value for m in at.markdown if "economic indicators" in m.value]
        assert texts and all("US\\$" in t and "$" not in t.replace("\\$", "") for t in texts), texts
    finally:
        con.execute("DELETE FROM macro WHERE indicator IN ('gdp_usd', 'gdp_per_capita_usd')")
        con.execute("DELETE FROM macro_indicators WHERE indicator IN ('gdp_usd', 'gdp_per_capita_usd')")
