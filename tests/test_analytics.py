"""The analyst's toolkit (agent/analytics.py): each measure on small numbers, and where it must say nothing."""
import math

import pytest

from agent import analytics as a


def test_growth_only_between_positive_figures():
    assert a.growth(100, 120) == pytest.approx(0.2)
    assert a.growth(-10, 20) is None and a.growth(10, -5) is None and a.growth(None, 5) is None
    assert a.yoy([("2022", 100), ("2023", 110), ("2024", -5)]) == [("2023", pytest.approx(0.1)), ("2024", None)]


def test_average_growth():
    assert a.cagr(100, 121, 2) == pytest.approx(0.1)
    assert a.cagr(100, 121, 0.5) is None and a.cagr(0, 50, 3) is None and a.cagr(float("nan"), 5, 2) is None


def test_indexed_to_the_first_positive_year():
    pts = [("2020", -4), ("2021", 50), ("2022", 75), ("2023", None)]
    assert a.indexed(pts) == [("2020", None), ("2021", 100.0), ("2022", 150.0), ("2023", None)]
    assert a.indexed(pts, base="2020") == [(y, None) for y, _ in pts]


def test_free_cash_flow_takes_capex_as_a_payment():
    assert a.free_cash_flow(500, 200) == 300 and a.free_cash_flow(500, -200) == 300
    assert a.fcf_margin(500, 200, 3000) == pytest.approx(0.1) and a.fcf_margin(500, 200, -1) is None


def test_dividend_cover_needs_a_profit_and_a_dividend():
    assert a.dividend_cover(300, 100) == 3
    assert a.dividend_cover(-300, 100) is None and a.dividend_cover(300, 0) is None


def test_dupont_multiplies_back_to_roe():
    d = a.dupont(net_income=10, revenue=100, total_assets=200, equity=50)
    assert d["net_margin"] * d["asset_turnover"] * d["leverage"] == pytest.approx(10 / 50) == pytest.approx(d["roe"])
    assert a.dupont(10, 100, 200, -5) is None


def test_dupont_drivers_name_the_part_that_moved():
    before = a.dupont(10, 100, 200, 50)                 # margin 10%, turnover 0.5, leverage 4
    after = a.dupont(20, 100, 200, 50)                  # only the margin doubled
    drv = a.dupont_drivers(before, after)
    assert drv[0][0] == "net_margin" and drv[0][1] == pytest.approx(1.0)
    assert sum(s for _, s in drv) == pytest.approx(1.0)
    assert a.dupont_drivers(a.dupont(-5, 100, 200, 50), after) is None


def test_profit_bridge_adds_up():
    b = a.profit_bridge(1000, 1200, 100, 180)           # margin 10% -> 15%
    assert b["from_sales"] + b["from_margin"] == pytest.approx(b["change"]) == pytest.approx(80)
    assert b["from_sales"] == pytest.approx(20) and b["from_margin"] == pytest.approx(60)


def test_peer_position():
    p = a.peer_position(15, [10, 12, 20, None])
    assert p["median"] == 12 and p["rank"] == 2 and p["of"] == 4 and p["share_below"] == pytest.approx(2 / 3)
    assert a.peer_position(15, [10, 12]) is None


def test_own_range_of_a_multiple():
    pts = [(str(y), v) for y, v in zip(range(2019, 2025), [12, 15, 30, 18, 20, 24])]
    r = a.own_range(pts)
    assert r["low"] == 12 and r["high"] == 30 and r["position"] == pytest.approx(12 / 18)
    assert a.own_range(pts[:3]) is None and a.own_range(pts[:-1] + [("2024", None)]) is None


def test_returns_and_drawdown():
    assert a.total_return(50, 100, years=2)["annual"] == pytest.approx(math.sqrt(2) - 1)
    assert a.total_return(50, 100)["annual"] is None and a.total_return(0, 10) is None
    d = a.drawdown([("m1", 100), ("m2", 150), ("m3", 90), ("m4", 120), ("m5", None)])
    assert d["max_drawdown"] == pytest.approx(-0.4) and d["at"] == "m3" and d["from_peak_now"] == pytest.approx(-0.2)
    assert a.drawdown([("m1", None)]) is None
