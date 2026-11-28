"""The variety measure of the written notes (evaluation/variety.py, phase 5b step 9)."""
from evaluation.variety import measure, opening, report


def test_variety_counts_repeated_openings_stock_phrases_and_charts():
    log = [{"kind": "answer", "text": "Apple's revenue reached EUR 300 bn.", "chart": "scatter", "write": {"accepted": True}},
           {"kind": "answer", "text": "Apple's revenue reached EUR 320 bn. Notably, it grew.", "chart": "bar",
            "write": {"accepted": False}},
           {"kind": "answer", "text": "Shell leads BP by 2.1 times.", "chart": "bar", "write": {"accepted": True}},
           {"kind": "decline", "text": "I cannot forecast."}]
    m = measure(log)
    assert m["notes"] == 3 and opening(log[0]["text"]) == "apple s revenue"
    assert m["repeated_openings"] == 2 / 3 and m["stock_phrases"] == 1 and m["accepted"] == 2 / 3
    assert m["chart_kinds"] == 2 and "repeated openings 67%" in report(m)
    assert "no written notes" in report(measure([]))


def test_chart_kind_names_lines_bars_and_two_panels():
    from agent import charts
    from evaluation.score import chart_kind
    assert chart_kind(None) is None
    assert chart_kind(charts.line({"A": [("2022", 1.0), ("2023", 2.0)]}, "t", "y")) == "line"
    assert chart_kind(charts.bars([("A", 1.0), ("B", 2.0)], "t", "x")) == "bar"
    assert chart_kind(charts.two_panels(["2022"], [1.0], "a", [2.0], "b", "t")) == "two panels"
