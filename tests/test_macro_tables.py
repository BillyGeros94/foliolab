"""The macro tables and their gates (D57, D97)."""
import duckdb
import pandas as pd
import pytest

from pipeline import macro_tables as mt

AREAS = pd.DataFrame([{"iso2": "GR", "iso3": "GRC", "name": "Greece", "is_aggregate": False}, {"iso2": "NA", "iso3": "NAM", "name": "Namibia", "is_aggregate": False},
                      {"iso2": "XC", "iso3": "EMU", "name": "Euro area", "is_aggregate": True}])
IND = pd.DataFrame([{"indicator": "gdp_growth", "name": "GDP growth", "unit": "%", "source": "WB"}, {"indicator": "gdp_growth", "name": "GDP growth", "unit": "%", "source": "IMF"},
                    {"indicator": "unemployment", "name": "Unemployment", "unit": "%", "source": "WB"}])


def fig(area="GR", indicator="gdp_growth", year=2024, value=2.1, source="World Bank WDI", code="X", release="2026-11-11"):
    return {"iso3": "x", "iso2": area, "indicator": indicator, "year": year, "value": value, "unit": "%", "source": source, "code": code, "release": release}


def tables(*rows):
    con = duckdb.connect()
    mt.add_macro(con, pd.DataFrame(list(rows)), AREAS, IND)
    return con


def test_figures_areas_and_indicators_are_loaded_and_pass():
    con = tables(fig(), fig("NA"), fig("XC", year=2025), fig("GR", "unemployment", source="IMF WEO", year=2025, release="2026-10-13"))
    assert mt.problems(con) == {}
    assert con.execute("SELECT count(*) FROM macro").fetchone()[0] == 4 and con.execute("SELECT count(*) FROM macro_indicators").fetchone()[0] == 2
    assert con.execute("SELECT name FROM macro_areas WHERE area = 'NA'").fetchone()[0] == "Namibia"


@pytest.mark.parametrize("gate, rows", [
    ("without source, code or release", [fig(source=None)]), ("without source, code or release", [fig(source="Yahoo")]), ("without source, code or release", [fig(release=None)]),
    ("twice", [fig(), fig(value=3.0)]),
    ("a series with two sources", [fig(), fig(year=2023, source="IMF WEO", release="2026-10-13")]),
    ("after its release", [fig(year=2031)]), ("after its release", [fig(source="IMF WEO", year=2026, release="2026-10-13")]),
    ("area not in its list", [fig("ZZ")]), ("indicator not in its list", [fig(indicator="happiness")]),
    ("not a number", [fig(value=float("inf"))]), ("impossible", [fig(indicator="unemployment", value=-1.0)]),
])
def test_each_gate_finds_its_error(gate, rows):
    assert gate in mt.problems(tables(*rows))


def test_the_serving_copy_and_a_database_from_before_the_tables(tmp_path):
    src = tmp_path / "src.duckdb"
    con = duckdb.connect(str(src))
    mt.add_macro(con, pd.DataFrame([fig()]), AREAS, IND)
    con.close()
    old = tmp_path / "old.duckdb"
    duckdb.connect(str(old)).close()
    for f, n in ((src, 1), (old, 0)):
        s = duckdb.connect()
        s.execute(f"ATTACH '{f.as_posix()}' AS src (READ_ONLY)")
        mt.copy_to_serving(s)
        assert s.execute("SELECT count(*) FROM macro").fetchone()[0] == n
        for t, (text, cols) in mt.DOCS.items():
            assert {r[0] for r in s.execute(f"SELECT column_name FROM duckdb_columns() WHERE table_name = '{t}' AND database_name <> 'src'").fetchall()} == set(cols)
