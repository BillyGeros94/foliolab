"""Entity resolution (agent step 4): names written loosely find the right company, never a wrong one."""
import duckdb
import pytest

from agent.entities import Resolver, norm, place_word, typo_ok

ALIASES = [
    ("LEI:I", "Industria de Diseno Textil, S.A.", "name"), ("LEI:I", "Inditex", "reviewed"), ("LEI:I", "ITX.MC", "ticker"),
    ("LEI:L", "L'Oreal S.A.", "name"),
    ("LEI:N", "Novo Nordisk A/S", "name"), ("LEI:N", "NOVO-B.CO", "ticker"),
    ("CIK:1", "Apple Inc.", "name"), ("CIK:1", "AAPL", "ticker"),
    ("CIK:2", "Microsoft", "name"), ("CIK:2", "MSFT", "ticker"),
    ("LEI:H", "Heineken N.V.", "name"), ("LEI:HH", "Heineken Holding N.V.", "name"),
    ("LEI:A", "Alpha Bank S.A.", "name"), ("LEI:A", "ALPHA ΥΠΗΡΕΣΙΩΝ ΚΑΙ ΣΥΜΜΕΤΟΧΩΝ ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ", "filed_name"),
    ("LEI:AR", "Alpha Real Estate Services S.A.", "name"),
    ("LEI:G", "National Bank of Greece S.A.", "name"),
    ("LEI:S", "Shell plc", "name"),
    ("LEI:E", "Euronext N.V.", "name"),
    ("LEI:T", "TT Electronics plc", "name"),
    ("LEI:W", "Itway S.p.A.", "name"),
    ("CIK:3", "Kroger", "name"),
    ("LEI:B", "Basic-Fit N.V.", "name"),
    ("CIK:4", "FactSet", "name"),
    ("CIK:5", "JPMorgan Chase", "name"), ("CIK:5", "JP Morgan", "reviewed"),
    ("LEI:HC", "High Co. SA", "name"), ("LEI:OR", "Orange S.A.", "name"),
    ("LEI:TC", "Toyota Caetano Portugal, S.A.", "name"), ("LEI:BC", "Better Collective A/S", "name"),
    ("LEI:IW", "Italian Wine Brands S.p.A.", "name"),
    ("LEI:G", "ΕΘΝΙΚΗ ΤΡΑΠΕΖΑ ΤΗΣ ΕΛΛΑΔΟΣ Α.Ε.", "filed_name"), ("LEI:PE", "Petrolia SE", "name"),
    ("LEI:EL", "HELLENiQ ENERGY Holdings S.A.", "name"), ("LEI:EL", "Ελληνικά Πετρέλαια", "reviewed"),
    ("CIK:6", "Evergy, Inc.", "name"),
]


@pytest.fixture(scope="module")
def r():
    con = duckdb.connect()
    con.execute("CREATE TABLE aliases (company_id VARCHAR, alias VARCHAR, kind VARCHAR)")
    con.executemany("INSERT INTO aliases VALUES (?, ?, ?)", ALIASES)
    con.execute("""CREATE TABLE companies AS SELECT company_id, first(alias) AS name FROM aliases
                   WHERE kind = 'name' GROUP BY 1""")
    return Resolver(con)


def ids(r, q):
    return r.resolve(q).companies


def test_norm_accents_punctuation_legal_forms():
    assert norm("L'Oréal S.A.") == "l oreal"
    assert norm("Heineken Holding N.V.") == norm("Heineken N.V.")           # why names are also indexed in full
    assert norm("Heineken Holding N.V.", legal=False) == "heineken holding n v"


@pytest.mark.parametrize("q, want", [
    ("Revenue of Inditex since 2020", ["LEI:I"]),          # reviewed brand name
    ("Loreal net income", ["LEI:L"]),                       # written together, no accent
    ("JP Morgan vs Microsoft", ["CIK:5", "CIK:2"]),         # in the order asked
    ("Compare Shell's revenue", ["LEI:S"]),                 # possessive
    ("AAPL vs MSFT", ["CIK:1", "CIK:2"]),                  # tickers as written
    ("National Bank of Greece net income", ["LEI:G"]),      # a name made only of common words, in full
    ("Show me the figures of Heineken N.V.", ["LEI:H"]),    # the full name tells the two Heinekens apart
    ("Alpha Bank results", ["LEI:A"]),
    ("Revenue of Kroger, Shell and Microsoft", ["CIK:3", "LEI:S", "CIK:2"]),   # a list: the first name before a comma
    ("Margins of Shell; Kroger", ["LEI:S", "CIK:3"]),
])
def test_exact(r, q, want):
    assert ids(r, q) == want


@pytest.mark.parametrize("q, want", [
    ("Novo Nordsk margins", "LEI:N"), ("Microsfot revenue", "CIK:2"), ("Novonordisk revenue", "LEI:N"),
])
def test_typos_find_the_company(r, q, want):
    assert ids(r, q) == [want]


@pytest.mark.parametrize("q", [
    "What will Apple earn next year?",                      # "earn next" is not Euronext
    "Revenue of Samsung Electronics",                       # "Electronics" is not TT Electronics
    "Biggest banks in Itlay",                               # Italy, not Itway
    "Novo Nordisk net income in Danish kroner",             # kroner is not Kroger
    "Basic EPS of Apple",                                   # basic is not Basic-Fit
    "Which grew fastest: Apple or Microsoft?",              # fastest is not FactSet
    "Which Greek companies grew revenue every year from 2021 to 2024?",     # every is not Evergy (2026-12-01)
])
def test_words_never_become_wrong_companies(r, q):
    x = r.resolve(q)
    got = set(x.companies) | {c for a in x.ambiguous for c, _ in a["candidates"]}
    assert not got & {"LEI:E", "LEI:T", "LEI:W", "CIK:3", "LEI:B", "CIK:4", "CIK:6"}


def test_ambiguous_asks_back(r):
    x = r.resolve("Show me Heineken's revenue")
    assert x.companies == [] and {c for c, _ in x.ambiguous[0]["candidates"]} == {"LEI:H", "LEI:HH"}
    x = r.resolve("Alpha revenue")                          # the Greek filed name must not make it exact
    assert x.companies == [] and {c for c, _ in x.ambiguous[0]["candidates"]} == {"LEI:A", "LEI:AR"}


def test_countries_regions_sectors_and_their_typos(r):
    x = r.resolve("Top techology companies in Germnay")
    assert x.countries == ["DE"] and x.sectors == ["Technology"]
    x = r.resolve("Frence energy companies")                # france and french: both FR
    assert x.countries == ["FR"] and x.sectors == ["Energy"]
    x = r.resolve("Largest pharmaceutcal companies in Swizerland")
    assert x.countries == ["CH"] and x.sectors == ["Healthcare"]
    assert r.resolve("Largest European banks").regions == ["Europe"] and r.resolve("Greek banks").banks
    assert r.resolve("The 5 largest US companies").countries == ["US"]
    assert r.resolve("U.S. banks").countries == ["US"]
    assert r.resolve("Tell us about Apple").countries == []   # "us" the word is not the US


@pytest.mark.parametrize("q, countries, regions", [
    ("Largest companies in North America", [], ["North America"]),     # the continent, not also the US ("america")
    ("Largest north american banks", [], ["North America"]),
    ("American banks", ["US"], []),
    ("South African miners", ["ZA"], []),                                # the country, not also the continent
    ("African companies", [], ["Africa"]),
    ("Companies in South America", [], ["South America"]),
    ("Chilean and Peruvian miners", ["CL", "PE"], []),
    ("Revenue of Canadian banks", ["CA"], []),
    ("Νοτιοαφρικανικές εταιρείες", ["ZA"], []),
    ("Τράπεζες της Νότιας Αμερικής", [], ["South America"]),
    ("Βορειοαμερικανικές τράπεζες", [], ["North America"]),
])
def test_continents_and_countries_take_their_own_words(r, q, countries, regions):
    x = r.resolve(q)
    assert (x.countries, x.regions) == (countries, regions)


def test_not_covered_and_unknown_names(r):
    x = r.resolve("Largest firms in Austrlia")              # never Austria
    assert x.countries == [] and x.unknown == ["Austrlia"]
    assert r.resolve("Largest firms in Australia").countries == ["AU"]
    x = r.resolve("Compare Siemens with Microsoft")
    assert x.companies == ["CIK:2"] and x.unknown == ["Siemens"]
    assert r.resolve("Deutsche Bank and Commerzbank").unknown == ["Deutsche Bank", "Commerzbank"]
    assert r.resolve("Revenue of Samsung Electronics").unknown == ["Samsung Electronics"]


def test_typo_rules():
    assert typo_ok(["nvidea"], ["nvidia"])
    assert not typo_ok(["electronics"], ["tt", "electronics"])          # a whole word more
    assert not typo_ok(["earn", "next"], ["euronext"])
    assert not typo_ok(["bvidia"], ["nvidia"])                         # first letter wrong
    assert place_word("germnay") == "germany" and place_word("apple") == "apple"


def test_everyday_words_are_companies_only_with_a_capital(r):
    assert ids(r, "Is Apple's 2024 net margin high for a US technology company?") == ["CIK:1"]   # not High Co
    assert ids(r, "Orange revenue 2024") == ["LEI:OR"]
    assert ids(r, "an orange juice maker") == []


def test_one_word_start_of_a_name_is_never_accepted_silently(r):
    x = r.resolve("revenue of Toyota")                       # only Toyota Caetano Portugal starts so
    assert x.companies == [] and [c for c, _ in x.ambiguous[0]["candidates"]] == ["LEI:TC"]
    assert ids(r, "Is Nvidia's ROE better than its peers?") == []     # "better" is a word, not Better Collective
    x = r.resolve("which italian companies do you cover")
    assert x.companies == [] and x.ambiguous == [] and x.countries == ["IT"]


def test_greek_questions_and_greek_names():
    from agent.entities import latin
    assert latin("Εθνική Τράπεζα της Ελλάδος") == "ethniki trapeza tis ellados" and latin("ΔΕΗ") == "dei"


def test_greek_resolution(r):
    assert ids(r, "Κέρδη της Εθνική Τράπεζα της Ελλάδος") == ["LEI:G"]          # a Greek filed name
    assert ids(r, "Έσοδα της Εθνικής Τράπεζας") == ["LEI:G"]                     # the genitive: case endings
    assert ids(r, "Ελληνικά Πετρέλαια έσοδα") == ["LEI:EL"]                     # never Petrolia
    x = r.resolve("Ποιες είναι οι μεγαλύτερες ελληνικές τράπεζες;")
    assert x.companies == [] and x.countries == ["GR"] and x.banks


def test_macro_indicators_in_english_and_greek(r):
    # phase 5b step 1 (D97): the indicator named goes to the router; "GDP" is never an unknown company
    x = r.resolve("Greek GDP growth since 2015")
    assert x.indicators == ["gdp_growth"] and x.countries == ["GR"] and x.unknown == []
    assert r.resolve("GDP of Germany").indicators == ["gdp_usd"]
    assert r.resolve("public debt of Greece against the EU").indicators == ["government_debt_pct_gdp"]
    assert r.resolve("Ο πληθωρισμός στην Ελλάδα").indicators == ["inflation"]
    assert r.resolve("Η ανεργία στην Ισπανία").indicators == ["unemployment"]
    assert r.resolve("Το ΑΕΠ της Ελλάδας").indicators == ["gdp_usd"]
    assert r.resolve("revenue growth of Greek companies").indicators == []           # a company figure, not the economy
    assert r.resolve("net interest income of Greek banks").indicators == []


def test_greek_common_names_and_a_ticker_inside_a_longer_name():
    import duckdb
    from agent.entities import Resolver
    con = duckdb.connect()
    con.execute("CREATE TABLE companies (company_id VARCHAR, name VARCHAR)")
    con.executemany("INSERT INTO companies VALUES (?, ?)", [
        ("LEI:M6AD1Y1KW32H8THQ6F76", "Piraeus Bank S.A."), ("LEI:213800YUBJMZYR1SNG35", "HELLENiQ ENERGY Holdings S.A."),
        ("LEI:549300EFP3TNG7JGVE49", "Coca-Cola HBC AG"), ("LEI:5967007LIEEXZXGGEO44", "Hofseth BioCare ASA"),
        ("CIK:21344", "Coca-Cola Company (The)")])
    con.execute("CREATE TABLE aliases (company_id VARCHAR, alias VARCHAR, kind VARCHAR)")
    con.executemany("INSERT INTO aliases VALUES (?, ?, ?)", [
        ("LEI:M6AD1Y1KW32H8THQ6F76", "Piraeus Bank S.A.", "name"), ("LEI:213800YUBJMZYR1SNG35", "HELLENiQ ENERGY Holdings S.A.", "name"),
        ("LEI:549300EFP3TNG7JGVE49", "Coca-Cola HBC AG", "name"), ("LEI:5967007LIEEXZXGGEO44", "Hofseth BioCare ASA", "name"),
        ("LEI:5967007LIEEXZXGGEO44", "HBC.OL", "ticker"), ("CIK:21344", "Coca-Cola Company (The)", "name")])
    r = Resolver(con)
    assert r.resolve("Τα κέρδη της Πειραιώς").companies == ["LEI:M6AD1Y1KW32H8THQ6F76"]
    assert r.resolve("Τα κέρδη των ΕΛΠΕ").companies == ["LEI:213800YUBJMZYR1SNG35"]
    assert r.resolve("Coca-Cola HBC revenue").companies == ["LEI:549300EFP3TNG7JGVE49"]     # not Hofseth's ticker HBC
    assert r.resolve("HBC revenue").companies == ["LEI:5967007LIEEXZXGGEO44"]               # the ticker alone still works
    # reviewed short names (D121, 2026-12-04: "Piraeus" was asked back at every question)
    assert r.resolve("Piraeus revenue").companies == ["LEI:M6AD1Y1KW32H8THQ6F76"] and not r.resolve("Piraeus revenue").ambiguous


def test_reviewed_short_names_need_their_capital_when_a_word():
    import duckdb
    from agent.entities import Resolver
    con = duckdb.connect()
    con.execute("CREATE TABLE companies (company_id VARCHAR, name VARCHAR)")
    con.executemany("INSERT INTO companies VALUES (?, ?)", [("CIK:37996", "Ford Motor Company"),
                                                            ("CIK:1059556", "Moody's Corporation")])
    con.execute("CREATE TABLE aliases AS SELECT company_id, name AS alias, 'name' AS kind FROM companies")
    r = Resolver(con)
    assert r.resolve("Ford net income 2024").companies == ["CIK:37996"]
    assert r.resolve("Is Moody's profitable?").companies == ["CIK:1059556"]
    for words in ["where to ford the river", "a moody market"]:
        x = r.resolve(words)
        assert x.companies == [] and x.ambiguous == [], words
