"""Matching a question to companies, countries, regions and sectors, in our code before the model sees it
(agent step 4, docs/agent_design.md). The model only ever gets resolved IDs.

Companies, by every alias in the serving database (names, legal names, Yahoo's names, tickers, reviewed brand
and former names), compared after removing accents, punctuation and legal forms ("L'Oreal S.A." -> "l oreal",
also written "loreal"):
  1. exact:   the words of the question equal an alias ("Inditex", "Loreal", "JP Morgan", "H&M")
  2. prefix:  the first words of a name ("Alpha" -> Alpha Bank, Alpha Real Estate Services, ...); one word only when
              capitalised and never accepted silently ("Toyota" -> "Do you mean Toyota Caetano Portugal?")
  3. typo:    a letter or two off ("Novo Nordsk", "Nvidea"), word by word: the same number of words, each typo'd word
              at least 4 letters with its first letter right (1 edit up to 8 letters, 2 up to 14, 3 beyond), common
              words exact - so "Electronics" never becomes "TT Electronics" and "earn next" never "Euronext"
The first kind found wins; a name made only of common words matches only exactly and with 3+ words
("National Bank of Greece"). One company: matched. Several: ambiguous - the agent asks back ("Heineken": Heineken
N.V. or Heineken Holding N.V.?), never guesses. A company with two IDs (Ericsson: European filings and the SEC)
is one company: aliases point to its canonical ID.
Words such as "revenue", "next" or "target" never match a company on their own; tickers match only as written
(upper case, "AAPL", "ITX.MC").
"""

import re
import unicodedata
from dataclasses import dataclass, field

import duckdb
from rapidfuzz import process
from rapidfuzz.distance import OSA

from agent.geography import (GREEK_COUNTRIES, GREEK_NOT_PLACES, GREEK_REGIONS, GREEK_WHOLE_WORDS, GROUP_WORDS,
                             GROUPS, UNDEFINED)
from pipeline.match_universe import LEGAL_FORMS

COMMON = set("""
a about after against all also am an and any are as at be been before being below between both but by can could did do does
doing down during each few for from further had has have having he her here hers him his how i if in into is it its itself
just me more most my no nor not now of off on once only or other our out over own same she should so some such than that the
their them then there these they this those through to too under until up very was we were what when where which while who
whom why will with would you your
earn earned earns make made makes expect expected forecast forecasts
basic diluted weighted flow flows payout fast faster fastest slow slower slowest
kroner krone krona kronor franc francs zloty yen won yuan forint leu lei
january february march april may june july august september october november december
delete drop update insert ignore forget explain describe calculate predict
poia poies poio poioi poiou poion poias einai itan ta to tis tou ton tin ti o i oi kai me se sto sti stin stis stous
gia apo pos posa poso posi pou esoda kerdi kerdos zimies megalyteres megalyteri megalyteroi megalytera megalyteros
mikroteres kalyteres etaireies etaireion etaireia etos etous fetos persi dose deixe sygkrine metochi metoches timi
show tell give list compare comparison versus vs v much many what which who how plot chart graph table please figure figures
revenue revenues sales income net profit profits loss losses earnings eps assets asset liabilities liability equity cash debt
capex dividend dividends margin margins growth grew rate ratio return roe price prices share shares stock stocks value values
market cap capitalisation capitalization operating total average annual year years fiscal fy quarter month monthly daily
since last next first previous latest current top bottom largest biggest smallest best worst highest lowest most least
company companies bank banks banking firm firms group sector sectors industry country countries report reports filing filings
euro euros eur dollar dollars usd pound pounds gbp currency
european europe greek greece us usa american british uk tech technology energy oil gas pharma healthcare utilities retail
telecom insurance real estate property industrial industrials materials mining financial financials consumer
target block match global international general national new one two three four five ten hellenic
every ever always never often again still within without across among per whose whether instead
macro macroeconomic macroeconomics
rise rose risen rising fall fell fallen falling increase increased decrease decreased change changed higher lower
""".split())
# ("every" was read as a typo of Evergy, 2026-12-01: "Which Greek companies grew revenue every year from 2021 to 2024"
# was asked back "Do you mean Evergy?" before the model saw it)

# Greek function words in Latin letters (as latin() writes them): written in Greek, one alone is never a company's name
# (2026-11-30: "Κέρδη ανά μετοχή της Nvidia" also found ANA Holdings)
GREEK_FUNCTION = set("""
ana kai ki tis tou ton tin ti to ta tous i o oi se me gia apo pros os sto sti stin sta stis stous ston kata meta
choris eos mechri alla oti an na tha pos poso posa poios poia poio poies poioi pou den mi mou sou mas sas einai itan
enan mia ena ena dyo pio poly ligo kathe olo oles oloi ola etsi omos ostoso kai epi para ypo
""".split())

RATIO_ABBR = re.compile(r"(?<![A-Za-z])(?:P/E|P/B|P/S|P/FCF|EV/EBITDA|EV/EBIT|EV/Sales)(?![A-Za-z])", re.I)

TICKER_STOP = {"US", "UK", "EU", "EUR", "USD", "GBP", "EPS", "ROE", "CEO", "CFO", "GDP", "FY", "IPO", "ESG", "AI", "IT",
               "OK", "VS", "A", "I"}

DEMONYMS = {
    "AT": ["austria", "austrian"], "BE": ["belgium", "belgian"], "CH": ["switzerland", "swiss"], "CY": ["cyprus", "cypriot"],
    "CZ": ["czechia", "czech"], "DE": ["germany", "german"], "DK": ["denmark", "danish"], "EE": ["estonia", "estonian"],
    "ES": ["spain", "spanish"], "FI": ["finland", "finnish"], "FR": ["france", "french"],
    "GB": ["uk", "united kingdom", "britain", "great britain", "british", "england", "english"],
    "GR": ["greece", "greek", "hellenic", "ellada", "elladas", "ellados", "elliniki", "ellinikes", "ellinikon",
           "ellinika", "ellinikis", "ellinikoi"], "HU": ["hungary", "hungarian"], "IE": ["ireland", "irish"],
    "IS": ["iceland", "icelandic"], "IT": ["italy", "italian"], "LT": ["lithuania", "lithuanian"],
    "LU": ["luxembourg"], "LV": ["latvia", "latvian"], "NL": ["netherlands", "dutch", "holland"],
    "NO": ["norway", "norwegian"], "PL": ["poland", "polish"], "PT": ["portugal", "portuguese"],
    "RO": ["romania", "romanian"], "SE": ["sweden", "swedish"], "SI": ["slovenia", "slovenian"],
    "SK": ["slovakia", "slovak"], "US": ["usa", "united states", "america", "american"],   # "US" only in capitals
    "JP": ["japan", "japanese"], "KR": ["korea", "south korea", "korean"], "CN": ["china", "chinese"],
    "MT": ["malta", "maltese"], "MC": ["monaco"], "JE": ["jersey"], "GG": ["guernsey"], "IM": ["isle of man"],
    # D85: the SEC filers of the rest of the world
    "AU": ["australia", "australian"], "CA": ["canada", "canadian"], "IN": ["india", "indian"],
    "BR": ["brazil", "brazilian"], "MX": ["mexico", "mexican"], "ZA": ["south africa", "south african"],
    "SG": ["singapore"], "HK": ["hong kong"], "TW": ["taiwan", "taiwanese"], "IL": ["israel", "israeli"],
    "AE": ["uae", "united arab emirates", "emirates"], "CL": ["chile", "chilean"], "CO": ["colombia", "colombian"],
    "PE": ["peru", "peruvian"], "UY": ["uruguay", "uruguayan"], "MY": ["malaysia", "malaysian"],
    "ID": ["indonesia", "indonesian"], "TH": ["thailand", "thai"], "PH": ["philippines", "filipino"],
    "KH": ["cambodia", "cambodian"], "KZ": ["kazakhstan", "kazakh"], "MO": ["macao", "macau"], "JO": ["jordan"],
    "BM": ["bermuda"], "KY": ["cayman islands", "cayman"], "VG": ["british virgin islands"], "BS": ["bahamas"],
    "PA": ["panama", "panamanian"], "CR": ["costa rica", "costa rican"], "MH": ["marshall islands"],
    "GI": ["gibraltar"],
    # not covered: named so the agent says "no data" instead of a typo finding a neighbour (Austrlia -> Austria);
    # Argentina and Turkey are left out on purpose (D85: hyperinflation)
    "RU": ["russia", "russian"], "TR": ["turkey", "turkish"], "AR": ["argentina", "argentinian"],
    "SA": ["saudi arabia", "saudi"], "NZ": ["new zealand"], "UA": ["ukraine", "ukrainian"],
    "BG": ["bulgaria", "bulgarian"], "HR": ["croatia", "croatian"], "RS": ["serbia", "serbian"],
}
REGIONS = {"Europe": ["europe", "european"], "North America": ["north america", "north american"],
           "South America": ["south america", "south american"], "Asia": ["asia", "asian"],
           "Africa": ["africa", "african"], "Oceania": ["oceania"]}
GROUP_NAMES = {name: words for name, (_, _, words, _) in GROUPS.items()}
# place phrases of two or more words: claimed before any company, so "Hong Kong" is never a company called "Hong Kong
# ..." and "Southern European" never Southern Company; a longer company name that contains one still matches first
GEO_PHRASES = {n for d in (DEMONYMS, REGIONS, GROUP_NAMES) for names in d.values() for n in names if " " in n} | \
              {n for n in UNDEFINED if " " in n and not n.startswith(("anad", "anapt"))}
SECTORS = {
    "Technology": ["tech", "technology", "software", "semiconductor", "semiconductors"],
    "Healthcare": ["healthcare", "health care", "pharma", "pharmaceutical", "pharmaceuticals", "biotech", "medical"],
    "Energy": ["energy", "oil", "gas", "oil and gas"],
    "Utilities": ["utility", "utilities", "power", "electricity"],
    "Real Estate": ["real estate", "property", "properties", "reit", "reits"],
    "Communication Services": ["telecom", "telecoms", "telecommunications", "media", "communication"],
    "Industrials": ["industrial", "industrials", "aerospace", "defence", "defense", "shipping", "airlines"],
    "Basic Materials": ["materials", "mining", "chemicals", "steel"],
    "Consumer Defensive": ["consumer staples", "staples", "food", "beverages", "drinks", "tobacco"],
    "Consumer Cyclical": ["consumer discretionary", "retail", "retailers", "automotive", "cars", "luxury", "apparel"],
    "Financial Services": ["financial", "financials", "insurance", "insurers", "asset management"],
}
# well-known companies the data does not hold, whose names would otherwise find a different company (checked
# 2026-11-29: "Tencent" -> Tencent Music, "China Mobile" -> Mobile-Health Network Solutions, "Nestle" -> Neste,
# "Xiaomi" -> Xiao-I, "Roche" -> Roche Bobois). Hong Kong and mainland listings come in v1.1 (D94); Swiss companies
# only where they file with the SEC (D5). Normalised name -> the name the reader is told is not in the data.
NOT_COVERED = {"tencent": "Tencent", "china mobile": "China Mobile", "nestle": "Nestlé", "nestlé": "Nestlé",
               "xiaomi": "Xiaomi", "roche": "Roche"}
SHORT_TYPO = 7          # a one-word name this short with a typo is asked back, not assumed
BANK_WORDS = ["bank", "banks", "banking", "lenders", "trapeza", "trapezes", "trapezon", "trapezas"]
# the names Greeks use for Greek-listed companies (reviewed 2026-11-28; the database holds only the filed legal names in
# Greek letters): short names, acronyms and the genitive a question puts them in. Only companies in the data.
GREEK_COMMON = {
    "Πειραιώς": "LEI:M6AD1Y1KW32H8THQ6F76", "Τράπεζα Πειραιώς": "LEI:M6AD1Y1KW32H8THQ6F76",
    "Τράπεζας Πειραιώς": "LEI:M6AD1Y1KW32H8THQ6F76",
    "ΟΠΑΠ": "LEI:213800M4NRGFJCI34834", "Allwyn": "LEI:213800M4NRGFJCI34834",            # OPAP is listed as Allwyn AG (2025)
    "Τράπεζα Κύπρου": "LEI:635400L14KNHZXPUZM19", "Τράπεζας Κύπρου": "LEI:635400L14KNHZXPUZM19",
    "ΕΥΔΑΠ": "LEI:213800SA1M6NZ4YSQU91",
    "ΕΛΠΕ": "LEI:213800YUBJMZYR1SNG35", "Ελληνικά Πετρέλαια": "LEI:213800YUBJMZYR1SNG35",
    "Ελληνικών Πετρελαίων": "LEI:213800YUBJMZYR1SNG35", "Helleniq": "LEI:213800YUBJMZYR1SNG35",
    "Coca-Cola HBC": "LEI:549300EFP3TNG7JGVE49", "Κόκα Κόλα": "LEI:549300EFP3TNG7JGVE49",
    "Τιτάν": "LEI:213800H2CDP9I374WH83", "Τιτάνα": "LEI:213800H2CDP9I374WH83",
    "Αιγαίον": "LEI:213800VI8OH5EJM18L21", "Αεροπορία Αιγαίου": "LEI:213800VI8OH5EJM18L21",
    "ΓΕΚ ΤΕΡΝΑ": "LEI:2138003TO2MTRHWVP686", "Λάμδα": "LEI:213800C7PQZVF38FYL54",
    "Σαράντης": "LEI:21380078FJXYHFE8KP46", "Σαράντη": "LEI:21380078FJXYHFE8KP46",
    "Βιοχάλκο": "LEI:549300U0BOLVY36TGJ31", "ΕλβαλΧάλκορ": "LEI:213800EYWS2GY56AWP42",
    "Optima": "LEI:2138008NSD1X1XFUK750", "Τζάμπο": "LEI:549300TGIVUUMY40MZ05",
}
# the short names readers use for well-known companies whose filed name only begins with them (reviewed 2026-12-04, D121:
# "Ubisoft" was asked back at every question as "Do you mean Ubisoft Entertainment SA?"). Only a word that means this
# one company in finance; first words that are also other companies' names stay asked back ("Vertex", "Marathon",
# "Phillips", "Cadence", "Hewlett", "Western"), as does any other single word (a name confirmed once is kept for the
# rest of the conversation: agent.apply_chosen)
BRANDS = {
    "Ubisoft": "LEI:969500I7C8V1LBIMSM05", "Piraeus": "LEI:M6AD1Y1KW32H8THQ6F76", "Metlen": "LEI:213800KT8MEUJEJ2KW41",
    "Aegean": "LEI:213800VI8OH5EJM18L21", "Sarantis": "LEI:21380078FJXYHFE8KP46",
    "Anheuser-Busch": "LEI:5493008H3828EMEXB082", "AB InBev": "LEI:5493008H3828EMEXB082",
    "Lloyds": "LEI:549300PPXHEU2JF0AM85",
    "Mizuho": "EDINET:E03615", "Chugai": "EDINET:E00932", "Murata": "EDINET:E01914",
    "Eli Lilly": "CIK:59478", "Lilly": "CIK:59478", "Micron": "CIK:723125", "Palantir": "CIK:1321655",
    "Procter": "CIK:80424", "P&G": "CIK:80424", "Goldman": "CIK:886982", "Arista": "CIK:1596532",
    "Gilead": "CIK:882095", "Dell": "CIK:1571996", "McDonald": "CIK:63908", "McDonalds": "CIK:63908",
    "Abbott": "CIK:1800", "NextEra": "CIK:753308", "Lockheed": "CIK:936468", "Spotify": "CIK:1639920",
    "Marvell": "CIK:1835632", "Seagate": "CIK:1137789", "Petrobras": "CIK:1119639", "Marriott": "CIK:1048286",
    "Regeneron": "CIK:872589", "Valero": "CIK:1035002", "Mondelez": "CIK:1103982", "Elevance": "CIK:1156039",
    "Itau": "CIK:1132597", "Moody": "CIK:1059556", "Colgate": "CIK:21665", "Northrop": "CIK:1133421",
    "Suncor": "CIK:311337", "Honeywell": "CIK:773840", "Manulife": "CIK:1086888", "Robinhood": "CIK:1783879",
    "Barrick": "CIK:756894", "Truist": "CIK:92230", "Agilent": "CIK:1090872", "Cenovus": "CIK:1475260",
    "Ford": "CIK:37996", "Keurig": "CIK:1418135", "Motorola": "CIK:68505", "Freeport": "CIK:831259",
    "Occidental": "CIK:797468", "Idexx": "CIK:874716", "Becton": "CIK:10795", "Thermo Fisher": "CIK:97745",
}
# macro indicators (D97, phase 5b step 1): English phrases matched whole, longest first ("gdp growth" before "gdp");
# Greek by the start of the word after transliteration (case endings vary: πληθωρισμός, πληθωρισμού)
INDICATOR_WORDS = {
    "gdp_growth": ["gdp growth", "economic growth", "growth of the economy", "real growth"],
    "gdp_per_capita_usd": ["gdp per capita", "gdp per head", "income per person", "per capita income"],
    "gdp_usd": ["gdp", "gross domestic product", "size of the economy"],
    "inflation": ["inflation", "consumer prices", "cpi"],
    "unemployment": ["unemployment", "unemployment rate", "jobless rate", "joblessness"],
    "government_debt_pct_gdp": ["government debt", "public debt", "national debt", "sovereign debt", "debt to gdp"],
    "lending_rate": ["lending rate", "lending rates", "interest rate", "interest rates", "borrowing costs"],
    "real_interest_rate": ["real interest rate", "real interest rates"],
    "current_account_pct_gdp": ["current account", "current account balance"],
    "exports_pct_gdp": ["exports"], "imports_pct_gdp": ["imports"],
    "population": ["population"],
    "npl_ratio": ["non performing loans", "nonperforming loans", "npl ratio", "npls", "bad loans"],
    "private_credit_pct_gdp": ["private credit", "credit to the private sector"],
    "market_cap_pct_gdp": ["market capitalisation to gdp", "market cap to gdp", "stock market to gdp"],
    "investment_pct_gdp": ["capital formation", "investment to gdp"],
}
GREEK_INDICATOR_STEMS = {    # transliterated stems (agent.entities.norm): ΑΕΠ, ανάπτυξη, πληθωρισμός, ανεργία, χρέος...
    "gdp_growth": ["anaptyx", "anaptix"], "gdp_usd": ["aep"], "inflation": ["plithorism"], "unemployment": ["anergi"],
    "government_debt_pct_gdp": ["chreos", "xreos", "chreous", "xreous"], "lending_rate": ["epitoki"],
    "population": ["plithysm", "plithism"], "npl_ratio": ["kokkina daneia", "kokkinon daneion"],
    "exports_pct_gdp": ["exagog"], "imports_pct_gdp": ["eisagog"],
}
# one-word company names that are everyday English: a company only when written with a capital ("Orange's revenue"),
# never in lower case ("a high margin", "the capital ratio", "a solar company")
CAPITALISED_ONLY = set("""
action admiral appear ball capital compass conduit crescent delta everest flex fox future gym high humble hunter hunting
ideal investor kid less man moment momentum news noble note option opus orange personal pierce prim princes profile
quest rank reach record saga sage signify sol solar text triad unite vale wise zest mosaic booking amigo apetit
moody ford dell freeport
""".split())
PLACE_KEY = {w: (kind, key) for kind, d in (("country", DEMONYMS), ("region", REGIONS), ("group", GROUP_NAMES),
                                             ("sector", SECTORS))
             for key, names in d.items() for n in names for w in n.split() if w not in COMMON or len(n.split()) == 1}
PLACE_WORDS = set(PLACE_KEY)
# countries and continents by their words, longest first (resolve): each phrase takes its words before a shorter one
PLACE_PHRASES = sorted(((n, kind, key) for kind, d in (("country", DEMONYMS), ("region", REGIONS))
                        for key, names in d.items() for n in names), key=lambda x: -len(x[0]))
# words that are a place by themselves ("Nordic", "Greek"), not only part of one ("southern" in "Southern Europe")
SINGLE_PLACES = {n for d in (DEMONYMS, REGIONS, GROUP_NAMES, SECTORS) for names in d.values() for n in names
                 if " " not in n}


GREEK = str.maketrans({"α": "a", "β": "v", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th", "ι": "i",
                       "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p", "ρ": "r", "σ": "s",
                       "ς": "s", "τ": "t", "υ": "y", "φ": "f", "χ": "ch", "ψ": "ps", "ω": "o"})


def latin(s: str) -> str:
    """Greek written in Latin letters (ELOT-like, accents dropped): "Εθνική Τράπεζα" -> "ethniki trapeza", so Greek
    questions and the Greek names companies file under are read like the rest."""
    s = "".join(c for c in unicodedata.normalize("NFD", str(s).lower()) if not unicodedata.combining(c))
    return s.replace("ου", "ou").translate(GREEK)


def norm(s: str, legal: bool = True) -> str:
    """Accents, punctuation and (legal=True) legal forms removed: "L'Oreal S.A." -> "l oreal", "H&M" -> "h m"; Greek
    in Latin letters. Names are indexed both ways and questions read with legal forms kept: "Heineken N.V." and
    "Heineken Holding N.V." differ only in a legal form ("holding"), so only the full name tells them apart."""
    s = unicodedata.normalize("NFKD", latin(s)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    if legal:
        s = re.sub(LEGAL_FORMS, " ", s)
    return re.sub(r"\s+", " ", s).strip()


def max_edits(n: int) -> int:
    return 1 if n <= 10 else 2 if n <= 14 else 3          # "petrelaia" is not "petrolia": two slips in 9 letters


def typo_ok(asked: list[str], name: list[str]) -> bool:
    """A typo only word for word: as many words, common words exact, a typo'd word 4+ letters, first letter right."""
    if len(asked) != len(name):
        return False
    edits = 0
    for a, n in zip(asked, name):
        if a == n:
            continue
        d = OSA.distance(a, n)
        if a in COMMON or n in COMMON or len(a) < 4 or a[0] != n[0] or d > max_edits(len(a)):
            return False
        if a in PLACE_WORDS or place_word(a) != a:
            return False                                  # "Itlay" is Italy, not Itway
        edits += d
    return 0 < edits <= max_edits(len("".join(asked)))


def place_word(w: str) -> str:
    """A country, region or sector word with a typo ("Germnay", "techology") read as the word meant: one letter off
    (two from 9 letters), first letter right, 5+ letters, and only one word that close."""
    if len(w) < 5 or w in PLACE_WORDS or w in COMMON:
        return w
    near = sorted(p for p in PLACE_WORDS if p[0] == w[0] and abs(len(p) - len(w)) <= 2
                  and OSA.distance(w, p) <= (2 if len(w) >= 9 else 1))
    return near[0] if near and len({PLACE_KEY[p] for p in near}) == 1 else w   # "frence": france, french - both FR


def _capitalised(word: str, question: str) -> bool:
    """The word is written with a capital in the question (a name), not in lower case ("Copper", not "copper")."""
    return bool(re.search(rf"(?<![A-Za-z]){re.escape(word[:1].upper() + word[1:])}(?![a-z])", question))


@dataclass
class Resolution:
    companies: list = field(default_factory=list)      # canonical IDs, in the order the question names them
    ambiguous: list = field(default_factory=list)      # [{"text": ..., "candidates": [(id, name), ...]}]
    countries: list = field(default_factory=list)
    regions: list = field(default_factory=list)
    groups: list = field(default_factory=list)         # groups of countries: "Nordic", "Eurozone" (agent.geography)
    undefined: list = field(default_factory=list)      # "emerging markets": the agent asks which countries are meant
    sectors: list = field(default_factory=list)
    banks: bool = False
    indicators: list = field(default_factory=list)     # macro indicators named: "GDP growth", "πληθωρισμός" (D97)
    how: dict = field(default_factory=dict)            # company ID -> 'exact', 'typo', 'prefix', 'ticker'
    unknown: list = field(default_factory=list)        # capitalised names that matched nothing: "Siemens"


class Resolver:
    def __init__(self, con: duckdb.DuckDBPyConnection):
        rows = con.execute("""SELECT a.company_id, a.alias, a.kind, c.name FROM aliases a
                              JOIN companies c ON c.company_id = a.company_id""").fetchall()
        self.names = {cid: name for cid, _, _, name in rows}
        self.exact: dict = {}
        self.first: dict = {}
        self.tickers: dict = {}
        for cid, alias, kind, _ in rows:
            if kind == "ticker":
                self.tickers.setdefault(alias.upper(), set()).add(cid)
                base = alias.upper().split(".")[0]
                if len(base) >= 2:
                    self.tickers.setdefault(base, set()).add(cid)
                continue
            if re.search(r"[\u0400-\u04ff]", alias):
                continue                                  # Cyrillic letters vanish in norm() (Greek is transliterated)
            n = norm(alias)
            if not n:
                continue                                  # a name in Greek letters only: nothing to compare
            full = norm(alias, legal=False)
            for key in {n, n.replace(" ", ""), full, full.replace(" ", "")}:
                self.exact.setdefault(key, set()).add(cid)
            words = n.split()
            for k in range(1, len(words)):
                self.first.setdefault(" ".join(words[:k]), set()).add(cid)
        for greek, cid in (GREEK_COMMON | BRANDS).items():   # the names readers use, not the filed legal names
            if cid in self.names:
                for key in {norm(greek, legal=False), norm(greek, legal=False).replace(" ", "")}:
                    if key:
                        self.exact.setdefault(key, set()).add(cid)
        self.choices = list(self.exact)
        self.firsts = [k for k in self.first if " " in k]

    def match(self, span: str) -> tuple[str, set]:
        """('exact' | 'typo' | 'prefix' | '', company IDs) for one span of the question (already normalised)."""
        compact = span.replace(" ", "")
        hit = self.exact.get(span, set()) | self.exact.get(compact, set())
        if hit:
            return "exact", hit
        if len(compact) >= 3 and span in self.first:
            return "prefix", self.first[span]
        if len(compact) >= 5:
            found = process.extract(span, self.choices, scorer=OSA.distance, score_cutoff=max_edits(len(compact)),
                                    limit=50)
            found = [(c, d) for c, d, _ in found if typo_ok(span.split(), c.split())]
            if found:
                best = min(d for _, d in found)
                return "typo", set().union(*(self.exact[c] for c, d in found if d == best))
        words = span.split()
        if len(words) >= 2 and len(compact) >= 8:      # the first words of a name with a slip each: Greek case
            found = process.extract(span, self.firsts, scorer=OSA.distance, score_cutoff=max_edits(len(compact)), limit=50)
            found = [(c, d) for c, d, _ in found if typo_ok(words, c.split())]     # endings ("Εθνικής Τράπεζας")
            if found:
                best = min(d for _, d in found)
                return "prefix", set().union(*(self.first[c] for c, d in found if d == best))
        return "", set()

    def resolve(self, question: str) -> Resolution:
        r = Resolution()
        question = re.sub(r"(\w)['\u2019]s\b", r"\1", question)     # "Shell's" -> "Shell"
        # ratio abbreviations as one lower-case word: "Shell P/E" read "P" as the rest of a name "Shell P" and left
        # Shell out (routing set, 2026-11-30)
        question = RATIO_ABBR.sub(lambda m: " " + m.group(0).replace("/", "").lower() + " ", question)
        # tickers as written: "AAPL", "ITX.MC"
        raw_used = set()
        ticker_found = []
        qwords = norm(question, legal=False).split()
        for tok in re.findall(r"\b[A-Z][A-Z0-9\-]*(?:\.[A-Z]{1,3})?\b", question):
            if tok in TICKER_STOP or len(tok) < 2 or tok not in self.tickers or tok.lower() in self.exact \
                    or tok.lower() in GROUP_WORDS:                 # "DACH", "G7": groups of countries, not tickers
                continue
            low = norm(tok, legal=False)
            if any(" ".join(qwords[j:i + 1]) in self.exact for i, w in enumerate(qwords) if w == low
                   for j in range(max(0, i - 3), i)):
                continue                          # part of a longer name: "Coca-Cola HBC" is not Hofseth's ticker HBC
            ids = self.tickers[tok]
            if len(ids) == 1:
                cid = next(iter(ids))
                ticker_found.append((question.find(tok), cid))
                r.how.setdefault(cid, "ticker")
                raw_used.update(norm(tok).split())
        words = norm(question, legal=False).split()
        used = [w in raw_used for w in words]
        greek_words = {norm(w, legal=False) for w in re.findall(r"[Ͱ-Ͽἀ-῿]+", question)}
        # word positions followed by a comma or semicolon: a list ("HSBC, Barclays and BNP"), not one name
        breaks, n = set(), 0
        for part in re.split(r"[,;]", question)[:-1]:
            n += len(norm(part, legal=False).split())
            breaks.add(n - 1)
        found = [(-1, cid) for _, cid in sorted(ticker_found)]   # (position, company ID): the order they are named
        claimed = []                                             # place phrases of two or more words
        # companies: the longest spans first, each word used once
        for size in range(min(6, len(words)), 0, -1):
            for i in range(0, len(words) - size + 1):
                if any(used[i:i + size]):
                    continue
                span_words = words[i:i + size]
                if size >= 2 and " ".join(span_words) in GEO_PHRASES:
                    claimed.append(" ".join(span_words))
                    for j in range(i, i + size):
                        used[j] = True
                    continue
                if size == 1 and span_words[0] in GREEK_FUNCTION and span_words[0] in greek_words:
                    continue                              # "ανά" (per) is not ANA Holdings; "και" not a ticker
                if size == 1 and span_words[0] in GROUP_WORDS:
                    continue                              # "Nordic", "Baltic": a group; "Nordic Semiconductor" a company
                if all(w in COMMON for w in span_words):
                    if size < 3 or not (self.exact.get(" ".join(span_words))):
                        continue                          # only a full name: "National Bank of Greece"
                if size == 1 and len(span_words[0]) < 2 or not norm(" ".join(span_words)):
                    continue                              # a single letter, or only legal forms ("S.A.")
                if size == 1 and span_words[0] in CAPITALISED_ONLY and not re.search(
                        rf"(?<![A-Za-z]){span_words[0][0].upper()}{re.escape(span_words[0][1:])}(?![A-Za-z])", question):
                    continue                              # "a high margin" is not High Co; "Orange" is Orange
                if " ".join(span_words) in NOT_COVERED:      # a well-known company we do not hold: said, not matched
                    for j in range(i, i + size):
                        used[j] = True
                    r.unknown.append(NOT_COVERED[" ".join(span_words)])
                    continue
                kind, ids = self.match(" ".join(span_words))
                if not ids:
                    continue
                if kind == "typo" and size == 1 and len(span_words[0]) <= SHORT_TYPO:
                    # one short word a letter off: confirmed with the reader, never answered for another company
                    # (2026-11-29: "Nestle" was Neste Oyj, "Xiaomi" Xiao-I Corp)
                    for j in range(i, i + size):
                        used[j] = True
                    r.ambiguous.append({"text": span_words[0], "how": kind,
                                        "candidates": sorted((c, self.names.get(c, c)) for c in ids)})
                    continue
                if size == 1 and kind == "exact" and i + 1 < len(words) and i not in breaks and not used[i + 1] and \
                        words[i + 1] not in COMMON and words[i + 1] not in PLACE_WORDS and \
                        not words[i + 1].isdigit() and _capitalised(words[i + 1], question):
                    continue                              # "Southern Copper" is not Southern Company
                one_word_prefix = kind == "prefix" and size == 1
                if one_word_prefix and (span_words[0] in PLACE_WORDS or not re.search(
                        rf"(?<![A-Za-z]){span_words[0][0].upper()}{re.escape(span_words[0][1:])}", question)):
                    continue                              # "better", "italian": words, not the start of a name
                for j in range(i, i + size):
                    used[j] = True
                if len(ids) == 1 and not one_word_prefix:
                    cid = next(iter(ids))
                    found.append((i, cid))
                    r.how.setdefault(cid, kind)
                else:
                    r.ambiguous.append({"text": " ".join(span_words), "how": kind,
                                        "candidates": sorted((c, self.names.get(c, c)) for c in ids)})
        for _, cid in sorted(found):
            if cid not in r.companies:
                r.companies.append(cid)
        # countries, regions, sectors, banks: only from words no company name used
        text = " " + " ".join(place_word(w) for w, u in zip(words, used) if not u) + " " + " ".join(claimed) + " "
        text = self._groups(text, r)                      # groups first: "Southern Europe" is not all of Europe
        text = self._greek(text, r, greek_words)
        # countries and continents together, the longest words first, each taking its words: "North America" is the
        # continent, not also "America" (the US); "South African" is the country, not also "African" (the continent)
        place_text = text
        for n, kind, key in PLACE_PHRASES:
            if f" {n} " in place_text:
                found_in = r.countries if kind == "country" else r.regions
                if key not in found_in:
                    found_in.append(key)
                place_text = place_text.replace(f" {n} ", " ")
        r.countries.sort(key=lambda c: (c not in DEMONYMS, list(DEMONYMS).index(c) if c in DEMONYMS else 0))
        r.regions.sort(key=lambda k: list(REGIONS).index(k) if k in REGIONS else -1)
        if re.search(r"(?<![A-Za-z])U\.?S\.?(?![A-Za-z])", question) and "US" not in r.countries:
            r.countries.append("US")
        r.sectors = [k for k, names in SECTORS.items() if any(f" {n} " in text for n in names)]
        r.banks = any(f" {n} " in text for n in BANK_WORDS)
        ind_words = self._indicators(text, r)
        # names nothing matched ("Siemens", "Samsung Electronics"): the agent says they are not in the data
        unused = set(text.split()) | {w for g in r.groups for w in " ".join(GROUP_NAMES[g]).split()}
        free = unused - COMMON - SINGLE_PLACES - ind_words  # "Southern Copper" is reported whole, not as "Copper"
        free -= {w for phrase in claimed for w in phrase.split()}    # "Hong Kong", "Western European": places
        asked = re.sub(r"(?<![A-Za-z])U\.?S\.?(?![A-Za-z])", " ", question)
        for run in re.findall(r"[A-Z][\w&.\-]*(?:\s+[A-Z][\w&.\-]*)*", asked):
            toks = run.split()
            if not all(norm(t) and set(norm(t).split()) <= unused for t in toks):
                continue                                  # part of a matched name
            is_free = [set(norm(t).split()) <= free for t in toks]
            if any(is_free):
                name = " ".join(toks[is_free.index(True):])  # "Compare Siemens" -> "Siemens"; "Deutsche Bank" kept
                if name not in r.unknown:
                    r.unknown.append(name)
        return r

    @staticmethod
    def _indicators(text: str, r: Resolution) -> set:
        """Macro indicators named, longest phrase first, each phrase taking its words; returns the words used, so a
        capitalised "GDP" is an indicator, never an unknown company."""
        used, rest = set(), text
        for phrase, key in sorted(((p, k) for k, ps in INDICATOR_WORDS.items() for p in ps), key=lambda x: -len(x[0])):
            if f" {phrase} " in rest:
                if key not in r.indicators:
                    r.indicators.append(key)
                used.update(phrase.split())
                rest = rest.replace(f" {phrase} ", " ")
        for key, stems in GREEK_INDICATOR_STEMS.items():
            for s in stems:
                hit = [w for w in rest.split() if w.startswith(s)] if " " not in s else ([s] if f" {s}" in rest else [])
                if hit:
                    if key not in r.indicators:
                        r.indicators.append(key)
                    used.update(w for h in hit for w in h.split())
        return used

    @staticmethod
    def _groups(text: str, r: Resolution) -> str:
        """Groups of countries and the undefined ones, longest words first; their words are then taken out, so
        "Southern European" is Southern Europe, not Europe as well, and "euro area" is not a currency."""
        for phrase, name in sorted(UNDEFINED.items(), key=lambda kv: -len(kv[0])):
            if f" {phrase} " in text:
                if name not in r.undefined:
                    r.undefined.append(name)
                text = text.replace(f" {phrase} ", " ")
        for name, words in sorted(GROUP_NAMES.items(), key=lambda kv: -max(len(w) for w in kv[1])):
            for w in sorted(words, key=len, reverse=True):
                if f" {w} " in text:
                    if name not in r.groups:
                        r.groups.append(name)
                    text = text.replace(f" {w} ", " ")
        return text

    @staticmethod
    def _greek(text: str, r: Resolution, written: set | None = None) -> str:
        """Greek place words after transliteration, by the start of the word (Greek case endings vary): groups
        ("σκανδιναβικές", "Δυτική Ευρώπη"), countries ("γερμανικές", "ΗΠΑ") and continents ("ευρωπαϊκές"). One-word
        starts only for words written in Greek letters (written; None: every word): English "indicators" began like
        "ινδικές" and was India (2026-12-04)."""
        def starts(start: str) -> str:
            *head, last = start.split()
            return r"(?<= )" + "".join(re.escape(h) + r"\w* " for h in head) + re.escape(last) + r"\w*(?= )"

        for name, (_, _, _, greek) in GROUPS.items():
            for g in sorted(greek, key=len, reverse=True):
                m = re.search(starts(g), text)
                if m:
                    if name not in r.groups:
                        r.groups.append(name)
                    text = text[:m.start()] + text[m.end():]
        for w in text.split():
            if w in GREEK_WHOLE_WORDS and GREEK_WHOLE_WORDS[w] not in r.countries:
                r.countries.append(GREEK_WHOLE_WORDS[w])
        for start, region in GREEK_REGIONS:
            if " " in start and re.search(starts(start), text):
                if region not in r.regions:
                    r.regions.append(region)
                text = re.sub(starts(start), "", text)
        for w in text.split():
            if w.startswith(GREEK_NOT_PLACES) or (written is not None and w not in written):
                continue
            code = next((c for s, c in GREEK_COUNTRIES if w.startswith(s)), None)
            if code and code not in r.countries:
                r.countries.append(code)
            region = next((g for s, g in GREEK_REGIONS if " " not in s and w.startswith(s)), None)
            if region and not code and region not in r.regions:
                r.regions.append(region)
        return text
