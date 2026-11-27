"""World Bank statistics (D57): codes, empty years left out, source on every figure, and what stops the run."""
import json

import pandas as pd
import pytest

from pipeline import fetch_macro as fm

COUNTRIES = json.dumps([{"pages": 1}, [
    {"id": "GRC", "iso2Code": "GR", "name": "Greece", "region": {"value": "Europe & Central Asia"}},
    {"id": "EMU", "iso2Code": "XC", "name": "Euro area", "region": {"value": "Aggregates"}},
    {"id": "HIC", "iso2Code": "XD", "name": "High income", "region": {"value": "Aggregates"}}]])
CODE = "NY.GDP.MKTP.KD.ZG"
ISO2 = {"GRC": "GR", "EMU": "XC", "HIC": "XD"}


def row(iso3, year, value, code=CODE, iso2=None, given=None):
    return {"indicator": {"id": code, "value": "x"}, "country": {"id": iso2 or ISO2.get(iso3, "??"), "value": iso3},
            "countryiso3code": iso3 if given is None else given, "date": str(year), "value": value}


def answer(*rows, pages=1):
    return json.dumps([{"pages": pages, "lastupdated": "2026-10-07"}, list(rows)])


def obs(text):
    return fm.observations(text, "gdp_growth", CODE, "%", fm.countries(COUNTRIES))


def test_countries_and_aggregates_are_told_apart():
    assert fm.countries(COUNTRIES).set_index("iso3").is_aggregate.to_dict() == {"GRC": False, "EMU": True, "HIC": True}


def test_income_groups_without_a_three_letter_code_are_known_by_the_two_letter_one():
    assert list(obs(answer(row("HIC", 2024, 1.5, given=""))).iso3) == ["HIC"]


def test_figures_keep_their_source_and_empty_years_are_not_filled():
    d = obs(answer(row("GRC", 2024, 2.1), row("GRC", 2025, None), row("EMU", 2024, 0.9)))
    assert list(d.iso3) == ["GRC", "EMU"] and list(d.iso2) == ["GR", "XC"] and list(d.year) == [2024, 2024]
    assert set(d.source) == {"World Bank WDI"} and set(d.code) == {CODE} and set(d.release) == {"2026-10-07"}


@pytest.mark.parametrize("text", [
    answer(row("XXX", 2024, 1.0)),                                  # a code the Bank's list does not hold
    answer(row("GRC", 2024, 1.0, iso2="XC")),                       # the two codes disagree
    answer(row("GRC", 2024, 1.0), row("GRC", 2024, 2.0)),           # one country-year twice
    answer(row("GRC", 2024, float("nan"))),                         # not a number
    answer(row("GRC", 2024, 1.0, code="SP.POP.TOTL")),              # another indicator
    answer(row("GRC", 2024, 1.0), pages=2),                         # a cut answer
    answer(row("GRC", 2024, None)),                                 # nothing at all
    json.dumps([{"message": [{"value": "The indicator was not found"}]}]),
])
def test_bad_answers_stop_the_run(text):
    with pytest.raises(fm.BadMacroData):
        obs(text)


def test_values_outside_the_range_are_reported_not_changed():
    d = obs(answer(row("GRC", 2023, 999.0), row("GRC", 2024, 2.1)))
    ind = pd.DataFrame([{"indicator": "gdp_growth", "low": -80.0, "high": 160.0}])
    odd = fm.out_of_range(d, ind)
    assert list(odd.value) == [999.0] and list(d.value) == [999.0, 2.1]
    no_limit = pd.DataFrame([{"indicator": "gdp_growth", "low": float("nan"), "high": float("nan")}])
    assert fm.out_of_range(d, no_limit).empty


def test_the_reviewed_list():
    ind = pd.read_csv(fm.INDICATORS)
    wb, imf = ind[ind.source == "WB"], ind[ind.source == "IMF"]
    assert len(wb) == 18 and wb.indicator.is_unique and wb.code.is_unique and set(ind.source) == {"WB", "IMF"}
    assert imf.indicator.is_unique and set(imf.indicator) - set(wb.indicator) == {"government_debt_pct_gdp"}      # two kinds of debt
    same = wb.merge(imf, on="indicator")
    assert (same.unit_x == same.unit_y).all()


def weo(*series, published="2026-10-13T02:00:00Z"):
    body = "".join(f'<Series COUNTRY="{c}" INDICATOR="{i}" FREQUENCY="A">' + "".join(f'<Obs TIME_PERIOD="{y}" OBS_VALUE="{v}"/>' for y, v in obs)
                   + "</Series>" for c, i, obs in series)
    return f'<m:D xmlns:m="urn:x"><m:DataSet PUBLICATION_DATE="{published}">{body}</m:DataSet></m:D>'.encode()


IMF = pd.DataFrame([{"indicator": "gdp_growth", "code": "NGDP_RPCH", "unit": "%"}])
KNOWN = pd.concat([fm.countries(COUNTRIES), fm.IMF_ONLY], ignore_index=True)


def test_imf_years_before_the_release_only_and_groups_left_out():
    d, left = fm.imf_observations(weo(("TWN", "NGDP_RPCH", [(2024, "4.3"), (2025, "3.1"), (2026, "2.0"), (2031, "2.4")]),
                                      ("G001", "NGDP_RPCH", [(2024, "3.2")]), ("GRC", "NGDP_RPCH", [(2024, "NaN")])), IMF, KNOWN)
    assert list(d.year) == [2024, 2025] and set(d.iso2) == {"TW"} and set(d.release) == {"2026-10-13"} and left == ["G001"]
    for bad in (weo(("TWN", "XXX", [(2024, "1")])), weo(("TWN", "NGDP_RPCH", [(2024, "inf")])), weo(("TWN", "NGDP_RPCH", [(2024, "1")]), published=""),
                weo(("TWN", "NGDP_RPCH", [(2024, "1"), (2024, "2")]))):
        with pytest.raises(fm.BadMacroData):
            fm.imf_observations(bad, IMF, KNOWN)


def test_one_source_per_series():
    wb = obs(answer(row("GRC", 2023, 2.0)))
    imf, _ = fm.imf_observations(weo(("GRC", "NGDP_RPCH", [(2023, "9"), (2024, "9")]), ("TWN", "NGDP_RPCH", [(2024, "4.3")])), IMF, KNOWN)
    d = fm.one_source_per_series(wb, imf)
    assert d[d.iso3 == "GRC"][["year", "source"]].values.tolist() == [[2023, "World Bank WDI"]]        # its 2024 gap is not filled from the IMF
    assert d[d.iso3 == "TWN"].source.tolist() == ["IMF WEO"]


def test_impossible_values_are_found():
    d = obs(answer(row("GRC", 2023, -1.17), row("EMU", 2023, 2.0)))
    assert list(fm.impossible(d, pd.DataFrame([{"indicator": "gdp_growth", "low": 0.0}]))) == [True, False]
    assert not fm.impossible(d, pd.DataFrame([{"indicator": "gdp_growth", "low": -80.0}])).any()


def test_a_source_that_is_down_keeps_the_figures_and_does_not_stop_the_update(tmp_path, monkeypatch):
    import requests

    def down(*a, **k):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(fm, "download", down)
    monkeypatch.setattr(fm, "RAW", tmp_path)
    monkeypatch.setattr(fm, "OUT", tmp_path / "macro.parquet")
    assert fm.main([]) == 1                                           # never downloaded: there is nothing to go on with
    (tmp_path / "macro.parquet").write_bytes(b"the figures on disk")
    assert fm.main([]) == 0 and (tmp_path / "macro.parquet").read_bytes() == b"the figures on disk"
    assert fm.main(["--if-older", "25"]) == 0
