"""The Greek frame of an answer (2026-11-29): every note, header and fixed word the templates write has its Greek;
company names stay as written; Greek capitals carry no accents; a ratio needs a positive base."""
from agent import i18n
from pipeline.measures import ratio_sql


def test_table_cells_headers_and_groups():
    assert i18n.cell("Industrials", "el") == "Βιομηχανία" and i18n.cell("United Kingdom", "el") == "Ηνωμένο Βασίλειο"
    assert i18n.cell("restated in a later report; computed from other lines", "el") == (
        "αναθεωρήθηκε σε μεταγενέστερη έκθεση; υπολογίστηκε από άλλες γραμμές")
    assert i18n.cell("Net interest income", "el") == "Καθαρά έσοδα από τόκους"
    assert i18n.cell("Apple Inc.", "el") == "Apple Inc." and i18n.cell("Industrials", "en") == "Industrials"
    assert i18n.header("Fiscal 2024", "el") == "Χρήση 2024"
    assert i18n.header("Median operating margin", "el") == "Λειτουργικό περιθώριο (διάμεσος)"
    assert i18n.header("Close (EUR)", "el") == "Κλείσιμο (EUR)"
    assert i18n.group("technology companies in the United States") == "εταιρείες τεχνολογίας (ΗΠΑ)"
    assert i18n.group("banks in Greece") == "τράπεζες (Ελλάδα)"
    assert i18n.group("something else entirely") == "something else entirely"        # never guessed


def test_notes_the_templates_write():
    n = i18n.note("Net margin = net income / revenue, as reported for the same year (a positive denominator only).", "el")
    assert n == ("Καθαρό περιθώριο = καθαρά κέρδη / έσοδα, όπως δημοσιεύτηκαν για την ίδια χρήση "
                 "(μόνο με θετικό παρονομαστή).")
    n = i18n.note("12 of the 40 technology companies in the United States with all the figures for fiscal 2024 meet "
                  "the conditions.", "el")
    assert n.startswith("12 από τις 40 εταιρείες τεχνολογίας (ΗΠΑ)")
    n = i18n.note("3 companies left out as not comparable: revenue under EUR 10m or a margin beyond ±100%.", "el")
    assert n == "3 εταιρείες εξαιρέθηκαν ως μη συγκρίσιμες: έσοδα κάτω από 10 εκ. EUR ή περιθώριο πέρα από ±100%."
    assert "Κεφαλαιοποίηση" in i18n.note("Market value = the latest month-end share price x the shares the listing "
                                         "stands for (all classes).", "el")


def test_greek_capitals_without_accents():
    """app.caps, read from app.py's own source (importing app.py would start the Streamlit page)."""
    import re
    from pathlib import Path
    src = Path("app.py").read_text(encoding="utf-8")
    ns = {"re": re}
    exec(src[src.index("def caps("):src.index("MARK = ")], ns)
    assert ns["caps"]("Αναφορές έως τη χρήση 2026") == "ΑΝΑΦΟΡΕΣ ΕΩΣ ΤΗ ΧΡΗΣΗ 2026"
    assert ns["caps"]("Ταΐζω") == "ΤΑΪΖΩ"                                     # the diaeresis stays
    assert ns["caps"]("Examples") == "Examples"                                # English: left to CSS


def test_ranking_countries_or_sectors_goes_to_sql():
    """2026-11-29: 'Ποιες 5 ευρωπαϊκές χώρες είχαν την υψηλότερη μέση μερισματική απόδοση' got a list of companies."""
    from agent.agent import GROUP_UNIT, PERIOD_ONLY
    for q in ["Ποιες 5 ευρωπαϊκές χώρες είχαν την υψηλότερη μέση μερισματική απόδοση το 2024;",
              "Which 5 European countries had the highest average dividend yield in 2024?",
              "Which sectors have the highest median operating margin?", "Μέση απόδοση ιδίων κεφαλαίων ανά χώρα"]:
        assert GROUP_UNIT.search(q), q
    for q in ["Top 10 European companies by net margin in 2024", "Οι 10 μεγαλύτερες εταιρείες της Ευρώπης",
              "Companies in the Nordic countries with a P/E below 10"]:
        assert not GROUP_UNIT.search(q), q
    for q in ["και το 2023;", "Και το 2023;", "and in 2023?", "για το 2022", "2021 έως το 2023"]:
        assert PERIOD_ONLY.fullmatch(q.strip().lower()), q


def test_greek_answers_get_greek_suggestions_or_none():
    from types import SimpleNamespace
    from agent.suggest import follow_ups
    a = SimpleNamespace(template="ranking", params={"metric": "dividend_yield", "year": 2024})
    reply = SimpleNamespace(kind="answer", answer=a, answers=[a], rows=[("X", 1), ("Y", 2)])
    out = follow_ups(reply, {"X": "Vend", "Y": "Assystem"}, None, "el")
    assert out == ["P/E και μερισματική απόδοση για Vend και Assystem", "Η ίδια κατάταξη για το 2023"]
    a = SimpleNamespace(template="group_trend", params={"metric": "revenue"})
    reply = SimpleNamespace(kind="answer", answer=a, answers=[a], rows=[])
    assert follow_ups(reply, {}, None, "el") == []                   # nothing in Greek: nothing, never English


def test_greek_digits_and_chart_categories():
    assert i18n.digits("Κύπρος 10.3%, Πορτογαλία 7.4% το 2024", "el") == "Κύπρος 10,3%, Πορτογαλία 7,4% το 2024"
    assert i18n.digits("1,234.5 δισ. EUR, 37 εταιρείες", "el") == "1.234,5 δισ. EUR, 37 εταιρείες"
    assert i18n.digits("10.3%", "en") == "10.3%"
    assert i18n.digits("με τη υψηλότερη απόδοση στη Ευρώπη, τη μερισματική, στη κορυφή", "el") == (
        "με την υψηλότερη απόδοση στην Ευρώπη, τη μερισματική, στην κορυφή")
    from agent import charts
    fig = i18n.figure(charts.bars([("Cyprus", 0.103), ("Apple Inc.", 0.07)], "t", "v", percent=True), "el")
    assert list(fig.data[0].y if isinstance(fig.data[0].y[0], str) else fig.data[0].x)[:2] == ["Κύπρος", "Apple Inc."]


def test_custom_answer_names_its_number_for_the_reader():
    from agent.level2 import Spec, _value_name
    s = Spec("q", "t", "country", "avg_dividend_yield", None, {}, "bar", value_label="Μέση μερισματική απόδοση")
    assert _value_name(s) == "Μέση μερισματική απόδοση"
    s.value_label = "Top 5 in 2024"                                   # a number of its own: the column's name instead
    assert _value_name(s) == "avg dividend yield"


def test_the_agents_own_replies_follow_the_question():
    from agent.agent import SAY, say
    assert all(el and el != en for en, el in SAY.values())
    assert say("no_query", "el").startswith("Δεν μπόρεσα") and say("no_query", "en").startswith("I could not")
    assert say("undefined", "el", g="emerging markets") .startswith("Ποιες χώρες εννοείτε")


def test_a_spec_whose_two_columns_are_unambiguous_is_repaired():
    """2026-11-29: the query named its columns label, value; the spec said 'country' - the answer was lost."""
    import pandas as pd
    from agent.level2 import Spec, spec_problems
    df = pd.DataFrame({"label": ["Cyprus", "Portugal"], "value": [0.103, 0.074]})
    s = Spec("q", "t", "country", "avg_yield", None, {"avg_yield": "percent"}, "bar")
    assert spec_problems(s, df) == [] and (s.label, s.value) == ("label", "value") and s.units == {"value": "percent"}
    three = pd.DataFrame({"a": ["x"], "b": ["y"], "v": [1.0]})            # not unambiguous: still a problem to fix
    s = Spec("q", "t", "country", "v", None, {}, "bar")
    assert spec_problems(s, three)


def test_a_ratio_needs_a_positive_base():
    """uniQure 2024: a loss of 221m over equity of -6m showed as a return on equity of +3,548%."""
    for r in ("roe", "net_margin", "operating_margin", "debt_to_equity"):
        assert "> 0" in ratio_sql(r, "n", "d")
