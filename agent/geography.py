"""Groups of countries a question can name ("Nordic banks", "eurozone companies", "οι σκανδιναβικές τράπεζες"), with
their members (D80). Entity resolution matches the words; templates filter on the members; the model never decides
who belongs.

Definitions, as of 2026:
- EU: the 27 member states. Eurozone: the 21 that use the euro (Bulgaria joined on 1 January 2026).
- Nordic: Denmark, Finland, Iceland, Norway, Sweden; Scandinavia: Denmark, Norway, Sweden. Baltics, Benelux, Iberia,
  DACH (Germany, Austria, Switzerland): as usually meant.
- Northern, Western, Southern and Eastern Europe: the UN's geoscheme (M49), except that Cyprus, which the UN puts in
  Western Asia, is in Southern Europe, as markets and readers place it; the Channel Islands and the Isle of Man are in
  Northern Europe. Central Europe (not a UN region): Austria, Czechia, Germany, Hungary, Liechtenstein, Poland,
  Slovakia, Slovenia, Switzerland.
- The Americas, Latin America, the Middle East, East Asia, Southeast Asia and Greater China: their usual members.
  Since D85 (the SEC filers of the rest of the world) most have companies; a member without any is said to have no data.
- "Emerging markets" and "developed markets" are not defined here: index providers (MSCI, FTSE, S&P) disagree on who
  belongs, so the agent asks which countries are meant instead of choosing a list.
Continents stay regions (countries.region holds them): Europe, North America (with Central America and the
Caribbean), South America, Asia (with the Middle East), Africa, Oceania.
"""

GROUPS = {
    # name: (label in sentences, members, English words, Greek word starts after transliteration (agent.entities.latin))
    "EU": ("the EU", "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE",
           ["eu", "european union", "e u"], ["eyropaiki enosi", "eyropaikis enosis", "ee"]),
    "Eurozone": ("the eurozone", "AT BE BG HR CY EE FI FR DE GR IE IT LV LT LU MT NL PT SK SI ES",
                 ["eurozone", "euro zone", "euro area", "euro countries", "euro-area"], ["eyrozon"]),
    "Nordic": ("the Nordic countries", "DK FI IS NO SE", ["nordic", "nordics", "nordic countries"], ["vorees chores", "voreies chores"]),
    "Scandinavia": ("Scandinavia", "DK NO SE", ["scandinavia", "scandinavian"], ["skandinav"]),
    "Baltics": ("the Baltic states", "EE LV LT", ["baltic", "baltics", "baltic states"], ["valtik"]),
    "Benelux": ("the Benelux", "BE NL LU", ["benelux"], ["mpenelou"]),
    "Iberia": ("Iberia", "ES PT", ["iberia", "iberian"], ["iviri"]),
    "DACH": ("the DACH countries", "DE AT CH", ["dach"], []),
    "Northern Europe": ("Northern Europe", "DK EE FI IS IE LV LT NO SE GB JE GG IM",
                        ["northern europe", "northern european", "north european"], ["voreia eyrop", "vorei eyrop",
                                                                                    "voreies eyrop"]),
    "Western Europe": ("Western Europe", "AT BE FR DE LI LU MC NL CH",
                       ["western europe", "western european", "west european"], ["dytiki eyrop", "dytikes eyrop",
                                                                                 "dytikis eyrop", "dytikon eyrop"]),
    "Southern Europe": ("Southern Europe", "AL AD BA HR CY GR IT MT ME MK PT SM RS SI ES",
                        ["southern europe", "southern european", "south european"], ["notia eyrop", "noties eyrop",
                                                                                     "notias eyrop", "notion eyrop"]),
    "Eastern Europe": ("Eastern Europe", "BY BG CZ HU MD PL RO RU SK UA",
                       ["eastern europe", "eastern european", "east european"], ["anatoliki eyrop", "anatolikes eyrop",
                                                                                 "anatolikis eyrop"]),
    "Central Europe": ("Central Europe", "AT CZ DE HU LI PL SK SI CH",
                       ["central europe", "central european"], ["kentriki eyrop", "kentrikes eyrop"]),
    "Mediterranean": ("the Mediterranean", "AL BA HR CY EG FR GR IL IT LB LY MT MC ME MA SI ES SY TN TR",
                      ["mediterranean"], ["mesogei"]),
    "Balkans": ("the Balkans", "AL BA BG HR GR ME MK RO RS SI XK", ["balkan", "balkans"], ["valkani"]),
    "G7": ("the G7", "US JP DE GB FR IT CA", ["g7", "g 7", "group of seven"], []),
    "Americas": ("the Americas", "US CA MX BR AR CL CO PE UY PA CR BM KY VG BS", ["americas", "the americas"], []),
    "Latin America": ("Latin America", "MX BR AR CL CO PE UY PA CR", ["latin america", "latin american", "latam"],
                      ["latiniki amerik", "latinikis amerik"]),
    "Middle East": ("the Middle East", "AE BH IL JO KW LB OM QA SA TR", ["middle east", "middle eastern"],
                    ["mesi anatoli"]),
    "East Asia": ("East Asia", "CN HK JP KR MO MN TW", ["east asia", "east asian"], ["anatoliki asia", "anatolikis asias"]),
    "Greater China": ("Greater China", "CN HK MO TW", ["greater china"], []),
    "Southeast Asia": ("Southeast Asia", "BN KH ID LA MY MM PH SG TH TL VN", ["southeast asia", "south east asia",
                       "southeast asian", "south east asian", "asean"], ["notioanatoliki asia", "notioanatolikis asias"]),
}
GROUP_MEMBERS = {name: members.split() for name, (_, members, _, _) in GROUPS.items()}
GROUP_LABEL = {name: label for name, (label, _, _, _) in GROUPS.items()}
# one-word group names: never a company on their own ("Nordic", "Baltic"), though a full name still is
# ("Nordic Semiconductor", "Baltic Classifieds Group")
GROUP_WORDS = {w for _, _, words, _ in GROUPS.values() for w in words if " " not in w}

# not defined on purpose: the agent asks which countries are meant
UNDEFINED = {"emerging markets": "emerging markets", "emerging market": "emerging markets",
             "developed markets": "developed markets", "developed market": "developed markets",
             "frontier markets": "frontier markets", "anadyomenes agores": "emerging markets",
             "anadyomenes oikonomies": "emerging markets", "aneptygmenes agores": "developed markets"}

# Greek country and continent words, by the start of the word after transliteration ("γερμανικές" -> "germanikes"):
# Greek case endings vary, so the start is matched. Longer starts first ("aystral" Australia before "aystr" Austria).
GREEK_COUNTRIES = [
    ("aystral", "AU"), ("aystr", "AT"), ("germ", "DE"), ("gall", "FR"), ("ital", "IT"), ("ispan", "ES"),
    ("vretan", "GB"), ("aggl", "GB"), ("ivasileio", "GB"), ("elvet", "CH"), ("oland", "NL"), ("velg", "BE"),
    ("iapon", "JP"), ("kore", "KR"), ("kinez", "CN"), ("kina", "CN"), ("kinas", "CN"), ("kypr", "CY"), ("portog", "PT"),
    ("polon", "PL"), ("souid", "SE"), ("norvig", "NO"), ("dani", "DK"), ("finland", "FI"), ("irland", "IE"),
    ("islandi", "IS"), ("tourk", "TR"), ("amerik", "US"), ("ouggar", "HU"), ("roumani", "RO"),
    ("voulgar", "BG"), ("kroat", "HR"), ("servia", "RS"), ("servik", "RS"), ("tsech", "CZ"), ("slovaki", "SK"), ("sloveni", "SI"),
    ("estoni", "EE"), ("letoni", "LV"), ("lithouan", "LT"), ("louxemvourg", "LU"), ("malt", "MT"), ("kanad", "CA"),
    ("indi", "IN"), ("vrazil", "BR"), ("mexik", "MX"), ("rosi", "RU"), ("oukrani", "UA"), ("israil", "IL"),
    ("notioafrik", "ZA"), ("singapour", "SG"), ("taivan", "TW"), ("malaisi", "MY"), ("indonisi", "ID"),
    ("tailand", "TH"), ("filippin", "PH"), ("kolomvi", "CO"), ("perou", "PE"), ("ourougoua", "UY"),
]
GREEK_REGIONS = [("eyrop", "Europe"), ("asia", "Asia"), ("asiat", "Asia"),
                 ("voreia amerik", "North America"), ("voreioamerik", "North America"),
                 ("notia amerik", "South America"), ("notioamerik", "South America"),
                 ("afrik", "Africa"), ("okeani", "Oceania")]
# Greek words that begin like a place but are not one: "δάνεια" (loans), "κίνηση" (movement), "ινδικές" stays India
GREEK_NOT_PLACES = ("daneia", "daneion", "kinisi", "kinit", "germanio", "indikt", "kinim")
GREEK_WHOLE_WORDS = {"ipa": "US", "ipa's": "US"}          # "ΗΠΑ": only as a word of its own
