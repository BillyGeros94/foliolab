"""The answer composer (agent/compose.py): which blocks an answer shows, chosen by its template and its data's shape."""
import pytest

from agent.compose import layout
from tests.test_templates import db, go  # the small serving database

__all__ = ["db"]
NAMES = {"A": "Alpha", "B": "Beta"}


def test_a_trend_leads_with_the_chart_and_tiles_its_change(db):
    con, vals = db
    a = go(db, "metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023)
    lay = layout(a, vals, NAMES)
    assert lay.lead == "chart" and lay.show_chart
    assert [t.label for t in lay.tiles] == ["Revenue, 2023", "Average growth, 2020-2023"]
    assert lay.tiles[0].change == "+33.3% on 2022" and lay.tiles[0].direction == 1
    assert lay.tiles[1].value == "+58.7% a year"


def test_one_figure_is_a_tile_not_a_chart(db):
    con, vals = db
    lay = layout(go(db, "metric_trend", company="A", metric="revenue", from_year=2023, to_year=2023), vals, NAMES)
    assert lay.lead == "tiles" and not lay.show_chart and len(lay.tiles) == 1


def test_a_ranking_leads_with_the_table(db):
    con, vals = db
    lay = layout(go(db, "ranking", metric="revenue"), vals, NAMES)
    assert lay.lead == "table" and lay.tiles == []


def test_ratios_change_in_points_and_macro_per_area(db):
    con, vals = db
    lay = layout(go(db, "ratio_trend", companies=["A"], ratio="net_margin", from_year=2020, to_year=2023), vals, NAMES)
    assert lay.tiles[0].value == "10.0%" and lay.tiles[0].change == "+0.0 pp since 2020"
    m = layout(go(db, "macro_trend", indicator="gdp_growth", areas=["GR", "XC"]), vals, NAMES)
    assert [(t.label, t.value, t.change) for t in m.tiles] == [("Greece, 2023", "2.3%", "+11.3 pp since 2020"),
                                                              ("Euro area, 2023", "0.4%", "+6.5 pp since 2020")]


def test_company_against_its_economy_tiles_both_for_the_same_year(db):
    con, vals = db
    lay = layout(go(db, "company_vs_macro", company="A", measure="revenue", indicator="gdp_growth"), vals, NAMES)
    assert [t.value for t in lay.tiles] == ["USD 400.0", "2.9%"]
    assert lay.tiles[0].label.endswith(", 2023") and lay.tiles[1].label.endswith(", 2023")


def test_tiles_never_break_an_answer(db):
    con, vals = db
    a = go(db, "metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023)
    a.rows = [("garbage", "not a number")]
    assert layout(a, vals, NAMES).tiles == []                # a bad row: no tiles, the answer still shows


def test_macro_follow_ups_read_back_as_questions(db):
    from agent.suggest import follow_ups

    class R:
        kind = "answer"

    con, vals = db
    r = R()
    r.answer = go(db, "macro_trend", indicator="gdp_growth", areas=["GR"])
    r.rows = r.answer.rows
    assert follow_ups(r, NAMES, vals)[:2] == ["Inflation in Greece", "Unemployment in Greece"]
    r.answer = go(db, "company_vs_macro", company="A", measure="revenue", indicator="gdp_growth")
    assert follow_ups(r, NAMES, vals) == ["Alpha's revenue over the last 10 years", "Alpha's net income against inflation "
                                          "in the United States", "GDP growth in the United States and the euro area"]


def test_greek_tiles_in_greek_number_form(db):
    from agent.i18n import greek_number, label
    con, vals = db
    assert greek_number("EUR 1,234.5 bn") == "1.234,5 δισ. EUR"
    assert greek_number("+4.2% on 2024") == "+4,2% έναντι 2024"
    assert greek_number("+11.3 pp since 2020") == "+11,3 π.μ. από το 2020"
    assert label("Revenue, 2023", "el") == "Έσοδα, 2023" and label("Revenue, 2023", "en") == "Revenue, 2023"
    lay = layout(go(db, "metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023), vals, NAMES, "el")
    assert [(t.label, t.value, t.change) for t in lay.tiles] == [("Έσοδα, 2023", "320,0 EUR", "+33,3% έναντι 2022"),
                                                                ("Μέση ετήσια αύξηση, 2020-2023", "+58,7% τον χρόνο", "")]


def test_greek_follow_ups(db):
    from agent.agent import EXPLAIN
    from agent.suggest import follow_ups

    class R:
        kind = "answer"

    con, vals = db
    r = R()
    r.answer = go(db, "macro_trend", indicator="gdp_growth", areas=["GR"])
    assert follow_ups(r, NAMES, vals, "el") == ["Ο πληθωρισμός στην Ελλάδα", "Το ΑΕΠ στην Ελλάδα από το 2015"]
    r.answer = go(db, "metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023)
    assert follow_ups(r, NAMES, vals, "el")[0] == "Πώς κινήθηκε το καθαρό περιθώριο της Alpha;"   # as a Greek asks
    assert EXPLAIN.match("Τι σημαίνει αυτό;")                  # the Greek button interprets, no new query


def test_greek_frame_charts_notes_and_fallback(db):
    from agent import i18n
    con, vals = db
    a = go(db, "company_vs_macro", company="A", measure="revenue", indicator="gdp_growth")
    assert i18n.note("Source: World Bank WDI (NY.GDP.MKTP.KD.ZG), release 2026-07-01.", "el") == \
        "Πηγή: World Bank WDI (NY.GDP.MKTP.KD.ZG), έκδοση 2026-07-01."
    assert i18n.note("Revenue in USD, as reported.", "el") == "Έσοδα σε USD, όπως δημοσιεύτηκαν."
    assert i18n.note("Something new we have no words for.", "el") == "Something new we have no words for."
    assert all(i18n.note(n, "el") != n for n in a.notes)              # every note of this answer has its Greek
    fig = i18n.figure(go(db, "macro_trend", indicator="gdp_growth", areas=["GR"]).chart, "el")
    assert fig.layout.title.text.startswith("Ανάπτυξη ΑΕΠ (%)") and fig.layout.separators == ",."
    assert [x.text for x in fig.layout.annotations] == ["υψηλό", "ξανά πάνω από το μηδέν"]
    assert i18n.phrase("Fiscal year", "el") == "Οικονομική χρήση" and i18n.phrase("Net income (EUR)", "el") == "Καθαρά κέρδη (EUR)"
    lay = layout(go(db, "metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023), vals, NAMES, "el")
    assert i18n.fallback(lay.tiles) == "Έσοδα, 2023: 320,0 EUR (+33,3% έναντι 2022). Μέση ετήσια αύξηση, 2020-2023: +58,7% τον χρόνο."


def test_a_greek_question_never_gets_the_english_fallback(db):
    from tests.test_agent import FakeLLM, route
    from agent.agent import Agent
    con, vals = db
    con.execute("CREATE OR REPLACE TABLE aliases AS SELECT company_id, name AS alias, 'name' AS kind FROM companies "
                "WHERE company_id = canonical_id")
    llm = FakeLLM([route("metric_trend", company="A", metric="revenue", from_year=2020, to_year=2023),
                   "Τα έσοδα της Alpha ήταν 999,9 EUR.", "Τα έσοδα της Alpha ήταν 888,8 EUR."])   # refused twice
    r = Agent(con, llm).ask("Τα έσοδα της Alpha από το 2020")
    assert r.text.startswith("Έσοδα, 2023: 320,0 EUR") and "Revenue" not in r.text


def test_greek_axis_scale_word():
    import plotly.graph_objects as go_
    from agent import i18n
    fig = go_.Figure(go_.Bar(x=["2021"], y=[1.4]))
    fig.update_yaxes(title_text="Net income bn")
    assert i18n.figure(fig, "el").layout.yaxis.title.text == "Καθαρά κέρδη δισ."


def test_company_and_source_names_stay_as_written_in_greek():
    from agent import i18n
    i18n.keep_names(["National Bank of Greece S.A.", "Air France-KLM SA", "British Land Company PLC", "AO World plc"])
    try:
        assert i18n.phrase("National Bank of Greece S.A.: Net income (EUR)", "el") == "National Bank of Greece S.A.: Καθαρά κέρδη (EUR)"
        assert i18n.phrase("Air France-KLM SA and Greece", "el") == "Air France-KLM SA and Ελλάδα"     # the place still translates
        assert i18n.phrase("British Land Company PLC · AO World plc", "el") == "British Land Company PLC · AO World plc"
        assert i18n.note("Source: World Bank WDI (NY.GDP.MKTP.KD.ZG), release 2026-11-11.", "el").startswith("Πηγή: World Bank WDI")
    finally:
        i18n.keep_names([])
