"""Groups of countries and continents (D80): the words a question uses for them, in English and Greek, resolve to
the right group; full company names that contain a place word stay companies; nothing silently becomes a company
or vanishes; templates filter on the members and say which members have no companies."""
import duckdb
import pytest

from agent.entities import Resolver
from agent.geography import GROUP_MEMBERS, GROUPS, UNDEFINED
from tests.test_templates import db, go  # the small serving database, as a fixture

__all__ = ["db"]                                        # pytest finds the fixture by this name

SERVING = "data/serving.duckdb"


@pytest.fixture(scope="module")
def real():
    from pathlib import Path
    if not Path(SERVING).exists():
        pytest.skip("the serving database is not built here")
    return Resolver(duckdb.connect(SERVING, read_only=True))


def ask(r, place):
    return r.resolve(f"Top 5 {place} banks by total assets in 2024")


GROUP_WORDS = [("Nordic", "Nordic"), ("Scandinavian", "Scandinavia"), ("Baltic", "Baltics"), ("Benelux", "Benelux"),
               ("Iberian", "Iberia"), ("DACH", "DACH"), ("Eurozone", "Eurozone"), ("euro area", "Eurozone"),
               ("EU", "EU"), ("Western European", "Western Europe"), ("Eastern European", "Eastern Europe"),
               ("Southern European", "Southern Europe"), ("Northern European", "Northern Europe"),
               ("Central European", "Central Europe"), ("Mediterranean", "Mediterranean"), ("Balkan", "Balkans"),
               ("G7", "G7"), ("Americas", "Americas"), ("Latin American", "Latin America"),
               ("σκανδιναβικές", "Scandinavia"), ("της ευρωζώνης", "Eurozone"), ("της Νότιας Ευρώπης", "Southern Europe"),
               ("της Ευρωπαϊκής Ένωσης", "EU"), ("της Δυτικής Ευρώπης", "Western Europe")]


@pytest.mark.parametrize("place,group", GROUP_WORDS)
def test_group_words_resolve_to_their_group_and_nothing_else(real, place, group):
    res = ask(real, place)
    assert res.groups == [group] and not res.companies and not res.ambiguous and not res.unknown
    assert not res.regions                               # "Southern European" is not all of Europe as well


@pytest.mark.parametrize("place,country", [("Hong Kong", "HK"), ("Greek", "GR"), ("ελληνικές", "GR"), ("γερμανικές", "DE"),
                                           ("των ΗΠΑ", "US"), ("ιταλικές", "IT"), ("ισπανικές", "ES"), ("Swiss", "CH"),
                                           ("Japanese", "JP"), ("Αυστριακές", "AT"), ("αυστραλιανές", "AU")])
def test_countries_in_english_and_greek(real, place, country):
    res = ask(real, place)
    assert res.countries == [country] and not res.companies and not res.ambiguous


@pytest.mark.parametrize("place,region", [("European", "Europe"), ("Ευρωπαϊκές", "Europe"), ("Asian", "Asia"),
                                          ("Ασιατικές", "Asia")])
def test_continents_in_english_and_greek(real, place, region):
    res = ask(real, place)
    assert res.regions == [region] and not res.groups and not res.companies


def test_undefined_groups_are_asked_about_never_guessed(real):
    for place in ("emerging markets", "developed markets"):
        assert ask(real, place).undefined == [place]


@pytest.mark.parametrize("question,name", [("Nordic Semiconductor revenue 2024", "Nordic Semiconductor ASA"),
                                           ("Baltic Classifieds Group net income", "Baltic Classifieds Group PLC"),
                                           ("Western Digital revenue", "Western Digital"),
                                           ("Northern Trust net income", "Northern Trust"),
                                           ("Scandinavian Tobacco Group revenue", "Scandinavian Tobacco Group A/S")])
def test_full_company_names_with_a_place_word_stay_companies(real, question, name):
    res = real.resolve(question)
    assert [real.names[c] for c in res.companies] == [name] and not res.groups


def test_a_one_word_match_followed_by_another_name_is_not_that_company(real):
    res = real.resolve("Southern Copper revenue")             # Southern Copper is not in the data
    assert not res.companies and res.unknown == ["Southern Copper"]   # not silently Southern Company


def test_the_definitions_hold_together():
    eu, euro = set(GROUP_MEMBERS["EU"]), set(GROUP_MEMBERS["Eurozone"])
    assert len(eu) == 27 and len(euro) == 21 and euro <= eu
    assert eu - euro == {"CZ", "DK", "HU", "PL", "RO", "SE"}           # Bulgaria uses the euro since 2026
    assert set(GROUP_MEMBERS["Scandinavia"]) <= set(GROUP_MEMBERS["Nordic"])
    assert all(len(m) == 2 and m.isupper() for ms in GROUP_MEMBERS.values() for m in ms)
    assert "emerging markets" in UNDEFINED.values() and "Emerging" not in GROUPS


def test_templates_filter_on_the_members_and_name_the_missing_ones(db):   # noqa: F811
    a = go(db, "coverage", group="G7")                 # the fixture has US and Greek companies only
    assert a.rows == [("count", 2)] and "the G7" in a.title
    note = next(n for n in a.notes if "no companies in the data from" in n)
    for member in ("JP", "DE", "GB", "FR", "IT", "CA"):          # by name where the countries table has it, else code
        assert member in note or {"JP": "Japan", "DE": "Germany", "GB": "United Kingdom", "FR": "France",
                                  "IT": "Italy", "CA": "Canada"}[member] in note
    assert "United States" not in note and " US" not in note       # the US has companies
    a = go(db, "coverage", group="Southern Europe")
    assert a.rows == [("count", 3)]                    # the Greek ones
