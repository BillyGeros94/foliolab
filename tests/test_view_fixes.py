"""What the 2026-11-30 view sweeps (tools/stress_view.py, tools/stress_greek.py) found, each fixed and kept fixed."""
import pandas as pd
import pytest

from agent import charts
from agent.templates import Answer, money, nozero, tidy
from tests.test_templates import db  # noqa: F401 - the small serving database, as a fixture


def _labels(fig, axis="xaxis"):
    from tools.stress_greek import chart_problems
    return [p for p in chart_problems(fig) if p.startswith(axis)]


def test_ticks_never_repeat_a_label():
    # one bar of -0.9%: the axis runs from zero, the format follows (was "-1%, -1%, -0%, -0%, 0%")
    assert charts._ticks(True, 1.0, [-0.0092])["tickformat"] == ".1%"
    # close percentages (was "10%, 10%, 10%, 11%")
    assert charts._ticks(True, 1.0, [0.098, 0.117], pad=True)["tickformat"] == ".1%"
    # a flat line gets room around it (was eight ticks all "5.3")
    t = charts._ticks(False, 1e9, [5.30e9, 5.301e9], pad=True)
    assert "range" in t and t["range"][1] - t["range"][0] > 0.5
    pytest.importorskip("kaleido")                    # the ticks plotly draws: a dev tool, not in requirements.txt
    fig = charts.bars([("A", -0.0092)], "Growth", "Growth", percent=True)
    assert not _labels(fig)
    fig = charts.line({"A": [("2025", 5.30e9), ("2026", 5.301e9)]}, "Equity", "Equity")
    assert not _labels(fig, "yaxis")


def test_a_long_title_breaks_once_at_a_natural_place():
    t = ("Companies with liabilities to equity above 20.00x and total equity above EUR 10.0 bn and price to sales "
         "below 20.00x, fiscal 2025")
    w = charts.wrap_title(t)
    assert w.count("<br>") == 1 and w.replace("<br>", " ") == t
    assert max(len(x) for x in w.split("<br>")) <= 80
    assert charts.wrap_title("Apple: revenue (EUR), 2020-2025") == "Apple: revenue (EUR), 2020-2025"


def test_no_negative_zero_and_no_word_none():
    assert nozero("-0.0%") == "0.0%" and nozero("-0.0 pp since 2018") == "0.0 pp since 2018"
    assert nozero("2019-2020") == "2019-2020" and nozero("-0.05%") == "-0.05%"
    assert money(589.3e9, None) == "589.3 bn"                     # was "None 589.3 bn"
    assert money(-0.00001, "EUR", "currency_per_share") == "EUR 0.00"


def test_empty_columns_are_left_out_and_said():
    a = Answer("valuation", {}, "t", table=pd.DataFrame({"Fiscal year": [2023, 2024], "P/E": ["12.0x", "13.1x"],
                                                          "P/S": ["-", "-"], "Notes": ["", ""]}))
    a = tidy(a)
    assert list(a.table.columns) == ["Fiscal year", "P/E"]
    assert a.notes == ["P/S: no figures in the data for these years."]       # the empty Notes column: silent


def test_a_total_of_a_total_is_named_once_and_tiles_carry_the_answers_currency(db):
    """2026-11-30 sweep: "Total total assets"; a snapshot in JPY tiled as "EUR 160.5 tn"."""
    from agent.catalog import Values
    from agent.compose import layout
    from agent.templates import run
    con, _ = db
    vals = Values.load(con)
    a = run(con, vals, "group_trend", {"metric": "total_assets", "stat": "total", "from_year": 2021, "to_year": 2023})
    if a.kind == "answer":
        assert "total total" not in (a.title + a.text + " ".join(map(str, a.table.columns))).lower()
    s = run(con, vals, "company_snapshot", {"company": "A", "year": 2023, "currency": "GBP"})
    tiles = layout(s, vals, {"A": "Alpha"}, "en").tiles
    money_tiles = [t.value for t in tiles if t.value[:3].isalpha()]
    assert money_tiles and all(v.startswith("GBP") for v in money_tiles), money_tiles


def test_what_the_rendered_charts_showed():
    """2026-11-30, the charts looked at one by one: units inside the brackets, no title broken inside an amount,
    whole counts and multiples labelled as such, one number of decimals on an axis."""
    assert charts.axis_title("Profit before tax (GBP)", "bn") == "Profit before tax (GBP bn)"
    assert charts.axis_title("Median operating cash flow", "m") == "Median operating cash flow (m)"
    t = charts.wrap_title("Companies with total liabilities below EUR 100.0 m and operating margin above 10.0%, fiscal 2019")
    assert "EUR<br>" not in t and "100.0<br>" not in t and "<br>m " not in t
    f = charts.bars([("Germany", 7)], "Companies", "Companies")
    assert f.data[0].texttemplate == "%{x:,.0f}"
    f = charts.bars([("UnitedHealth", 2.1), ("Colgate", 43.7)], "Liabilities to equity", "Liabilities to equity",
                    multiple=True)
    assert f.data[0].texttemplate.endswith("x") and f.layout.xaxis.ticksuffix == "x"
    assert charts._ticks(False, 1.0, [1.0, 2.7], pad=True)["tickformat"] == ",.1f"
