"""The Greek side of the answer's frame (phase 5b step 8, D74, D92): tab names, tile labels and numbers in Greek form.
A reviewed glossary, never model-written; the writer's own Greek text is checked elsewhere (agent/agent.py).

Greek numbers: decimal comma, thousands point, "δισ." / "εκ." / "χιλ." / "τρισ." for the scales, the currency after the
number ("1,4 δισ. EUR"), as the Greek financial press writes them.
"""

from __future__ import annotations

import re

UI = {
    "Chart": "Γράφημα", "Table": "Πίνακας", "Sources": "Πηγές", "What does this mean?": "Τι σημαίνει αυτό;",
    "Answered in": "Απάντηση σε", "source": "πηγή", "sources": "πηγές",
}
LABELS = {   # tile labels (agent/compose.py) and metric names
    "Revenue": "Έσοδα", "Net income": "Καθαρά κέρδη", "Operating income": "Λειτουργικά κέρδη", "Total assets": "Σύνολο ενεργητικού",
    "Total equity": "Ίδια κεφάλαια", "Shareholders' equity": "Ίδια κεφάλαια μετόχων", "Cash": "Ταμειακά διαθέσιμα",
    "Total liabilities": "Σύνολο υποχρεώσεων", "Operating cash flow": "Λειτουργικές ταμειακές ροές",
    "Capital expenditure": "Επενδυτικές δαπάνες", "Dividends paid": "Μερίσματα που καταβλήθηκαν",
    "Profit before tax": "Κέρδη προ φόρων", "Basic EPS": "Βασικά κέρδη ανά μετοχή", "Diluted EPS": "Απομειωμένα κέρδη ανά μετοχή",
    "Net margin": "Καθαρό περιθώριο", "Operating margin": "Λειτουργικό περιθώριο", "Return on equity": "Απόδοση ιδίων κεφαλαίων",
    "Average growth": "Μέση ετήσια αύξηση", "Peers' median": "Διάμεσος ανταγωνιστών", "Rank": "Θέση", "P/E": "Ρ/Ε",
    "Greece": "Ελλάδα", "Euro area": "Ευρωζώνη", "European Union": "Ευρωπαϊκή Ένωση", "World": "Κόσμος",
    "United States": "ΗΠΑ", "Germany": "Γερμανία", "France": "Γαλλία", "Italy": "Ιταλία", "Spain": "Ισπανία",
    "GDP growth (annual %)": "Ανάπτυξη ΑΕΠ (%)", "Inflation consumer prices (annual %)": "Πληθωρισμός (%)",
    "Unemployment (% of labour force; ILO modelled estimate)": "Ανεργία (%)",
    "General government gross debt (% of GDP)": "Δημόσιο χρέος (% ΑΕΠ)",
}
SCALE = {"tn": "τρισ.", "bn": "δισ.", "m": "εκ.", "k": "χιλ."}
CURRENCY_WORDS = {"EUR": "ευρώ", "USD": "δολάρια"}   # in running Greek text; other codes stay after the number
CURRENCY_CODES = ("EUR|USD|GBP|CHF|SEK|DKK|NOK|PLN|JPY|KRW|CNY|HKD|CAD|AUD|TWD|ISK|CZK|HUF|RON|BGN|TRY|ILS|INR|BRL|"
                  "MXN|SGD|ZAR|NZD")


def ui(word: str, lang: str) -> str:
    return UI.get(word, word) if lang == "el" else word


def greek_number(text: str) -> str:
    """'EUR 1,234.5 bn' -> '1.234,5 δισ. EUR'; '+4.2% on 2024' -> '+4,2% έναντι 2024'; '12.3x' -> '12,3x'."""
    def num(m):
        whole, dec = m.group(1), m.group(2) or ""
        return whole.replace(",", ".") + ("," + dec[1:] if dec else "")
    t = re.sub(r"(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?", num, text)
    m = re.match(r"^([A-Z]{3}) (.+?)(?: (tn|bn|m|k))?$", t)               # currency first, as the English tiles write it
    if m:
        t = f"{m.group(2)}{' ' + SCALE[m.group(3)] if m.group(3) else ''} {m.group(1)}"
    t = (t.replace(" pp since ", " π.μ. από το ").replace(" since ", " από το ").replace(" on ", " έναντι ")
          .replace(" a year", " τον χρόνο").replace(" of ", " από "))
    return t


# chart titles, axis titles and table headers: whole phrases, longest first, so "Net income" is not split
PHRASES = {**LABELS,
           # D95 charts (2026-11-29)
           "rank among the companies compared": "κατάταξη μεταξύ των εταιρειών της σύγκρισης",
           "Rank (1 = largest)": "Κατάταξη (1 = η μεγαλύτερη)", "as % of revenue": "ως % των εσόδων",
           "% of revenue": "% των εσόδων", "Operating cash flow": "Λειτουργικές ταμειακές ροές", "Capex": "Επενδυτικές δαπάνες",
           "Profit before tax": "Κέρδη προ φόρων", "5-year trend": "Τάση 5ετίας",
           "Fiscal year": "Οικονομική χρήση", "As reported": "Όπως δημοσιεύτηκε", "Notes": "Σημειώσεις",
           "Company": "Εταιρεία", "Metric": "Μέγεθος", "Year": "Έτος", "Years": "Έτη", "Area": "Περιοχή",
           "Share of the total": "Μερίδιο επί του συνόλου", "Market value": "Κεφαλαιοποίηση",
           "Price to earnings": "Ρ/Ε", "Price to book": "Τιμή προς λογιστική αξία", "Dividend yield": "Μερισματική απόδοση",
           "Liabilities to equity": "Υποχρεώσεις προς ίδια κεφάλαια", "Equity to assets": "Ίδια κεφάλαια προς ενεργητικό",
           "Payout ratio": "Ποσοστό διανομής", "Share price": "Τιμή μετοχής", "Index": "Δείκτης",
           "Gross capital formation (% of GDP)": "Ακαθάριστος σχηματισμός κεφαλαίου (% ΑΕΠ)",
           "GDP (current US$)": "ΑΕΠ (τρέχοντα USD)", "Population": "Πληθυσμός",
           "Lending interest rate (%)": "Επιτόκιο δανεισμού (%)", "Real interest rate (%)": "Πραγματικό επιτόκιο (%)",
           "Current account balance (% of GDP)": "Ισοζύγιο τρεχουσών συναλλαγών (% ΑΕΠ)",
           "Central government debt (% of GDP)": "Χρέος κεντρικής κυβέρνησης (% ΑΕΠ)"}
# 2026-11-29: the words a Greek answer still showed in English (every template run on the evaluation questions)
METRICS_MORE = {
    "Cash and cash equivalents": "Ταμειακά διαθέσιμα και ισοδύναμα", "Customer deposits": "Καταθέσεις πελατών",
    "Interest income": "Έσοδα από τόκους", "Loan-loss provisions": "Προβλέψεις για πιστωτικές ζημιές",
    "Loans to customers": "Δάνεια σε πελάτες", "Net fee and commission income": "Καθαρά έσοδα από αμοιβές και προμήθειες",
    "Net income incl. minorities": "Καθαρά κέρδη μαζί με τις μειοψηφίες", "Net interest income": "Καθαρά έσοδα από τόκους",
    "Temporary (mezzanine) equity": "Ενδιάμεσα (mezzanine) ίδια κεφάλαια",
    "Weighted average shares (basic)": "Σταθμισμένος μέσος αριθμός μετοχών (βασικός)",
    "Cash conversion (operating cash flow / net income)":
        "Μετατροπή κερδών σε ταμείο (λειτουργικές ταμειακές ροές / καθαρά κέρδη)",
    "Cash conversion": "Μετατροπή κερδών σε ταμείο", "Capex to revenue": "Επενδυτικές δαπάνες προς έσοδα",
    "Loans to deposits": "Δάνεια προς καταθέσεις", "Net interest income to assets": "Καθαρά έσοδα από τόκους προς ενεργητικό",
    "Cost of risk (provisions / loans)": "Κόστος κινδύνου (προβλέψεις / δάνεια)", "Cost of risk": "Κόστος κινδύνου",
    "Price to sales": "Τιμή προς πωλήσεις", "Capital expenditure": "Επενδυτικές δαπάνες",
}
SECTORS = {"Basic Materials": "Βασικά υλικά", "Communication Services": "Επικοινωνίες",
           "Consumer Cyclical": "Κυκλικά καταναλωτικά αγαθά", "Consumer Defensive": "Βασικά καταναλωτικά αγαθά",
           "Energy": "Ενέργεια", "Financial Services": "Χρηματοοικονομικές υπηρεσίες", "Healthcare": "Υγεία",
           "Industrials": "Βιομηχανία", "Real Estate": "Ακίνητα", "Technology": "Τεχνολογία", "Utilities": "Κοινής ωφέλειας"}
PLACES = {
    "Africa": "Αφρική", "Asia": "Ασία", "Europe": "Ευρώπη", "North America": "Βόρεια Αμερική", "Oceania": "Ωκεανία",
    "South America": "Νότια Αμερική", "the EU": "ΕΕ", "the eurozone": "Ευρωζώνη", "the Nordic countries": "Σκανδιναβικές χώρες",
    "Scandinavia": "Σκανδιναβία", "the Baltic states": "Βαλτικές χώρες", "the Benelux": "Μπενελούξ", "Iberia": "Ιβηρική",
    "the DACH countries": "Γερμανόφωνες χώρες (DACH)", "Northern Europe": "Βόρεια Ευρώπη", "Western Europe": "Δυτική Ευρώπη",
    "Southern Europe": "Νότια Ευρώπη", "Eastern Europe": "Ανατολική Ευρώπη", "Central Europe": "Κεντρική Ευρώπη",
    "the Mediterranean": "Μεσόγειος", "the Balkans": "Βαλκάνια", "the G7": "G7", "the Americas": "Αμερική",
    "Australia": "Αυστραλία", "Austria": "Αυστρία", "Bahamas": "Μπαχάμες", "Belgium": "Βέλγιο", "Bermuda": "Βερμούδες",
    "Brazil": "Βραζιλία", "British Virgin Islands": "Βρετανικές Παρθένοι Νήσοι", "Cambodia": "Καμπότζη", "Canada": "Καναδάς",
    "Cayman Islands": "Νησιά Κέιμαν", "Chile": "Χιλή", "China": "Κίνα", "Colombia": "Κολομβία", "Costa Rica": "Κόστα Ρίκα",
    "Cyprus": "Κύπρος", "Czechia": "Τσεχία", "Denmark": "Δανία", "Estonia": "Εσθονία", "Finland": "Φινλανδία",
    "France": "Γαλλία", "Germany": "Γερμανία", "Gibraltar": "Γιβραλτάρ", "Greece": "Ελλάδα", "Guernsey": "Γκέρνσεϊ",
    "Hong Kong": "Χονγκ Κονγκ", "Hungary": "Ουγγαρία", "Iceland": "Ισλανδία", "India": "Ινδία", "Indonesia": "Ινδονησία",
    "Ireland": "Ιρλανδία", "Isle of Man": "Νήσος του Μαν", "Israel": "Ισραήλ", "Italy": "Ιταλία", "Japan": "Ιαπωνία",
    "Jersey": "Τζέρσεϊ", "Jordan": "Ιορδανία", "Kazakhstan": "Καζακστάν", "Latvia": "Λετονία", "Lithuania": "Λιθουανία",
    "Luxembourg": "Λουξεμβούργο", "Macao": "Μακάο", "Malaysia": "Μαλαισία", "Malta": "Μάλτα",
    "Marshall Islands": "Νήσοι Μάρσαλ", "Mexico": "Μεξικό", "Monaco": "Μονακό", "Netherlands": "Ολλανδία",
    "Norway": "Νορβηγία", "Panama": "Παναμάς", "Peru": "Περού", "Philippines": "Φιλιππίνες", "Poland": "Πολωνία",
    "Portugal": "Πορτογαλία", "Romania": "Ρουμανία", "Singapore": "Σιγκαπούρη", "Slovakia": "Σλοβακία",
    "Slovenia": "Σλοβενία", "South Africa": "Νότια Αφρική", "South Korea": "Νότια Κορέα", "Spain": "Ισπανία",
    "Sweden": "Σουηδία", "Switzerland": "Ελβετία", "Taiwan": "Ταϊβάν", "Thailand": "Ταϊλάνδη",
    "United Arab Emirates": "Ηνωμένα Αραβικά Εμιράτα", "United Kingdom": "Ηνωμένο Βασίλειο", "United States": "ΗΠΑ",
    "Uruguay": "Ουρουγουάη",
}
HEADERS = {
    "Companies": "Εταιρείες", "Country": "Χώρα", "Growth": "Αύξηση", "Value": "Αξία", "Reported": "Δημοσιευμένο",
    "Date": "Ημερομηνία", "Close": "Κλείσιμο", "First close": "Πρώτο κλείσιμο", "Last close": "Τελευταίο κλείσιμο",
    "Sector": "Κλάδος", "Ticker": "Σύμβολο", "Filings": "Καταθέσεις", "Price date": "Ημερομηνία τιμής",
    "Change": "Μεταβολή", "Average annual growth": "Μέση ετήσια αύξηση", "Source": "Πηγή", "Region": "Περιοχή",
    "Above this share of peers": "Ξεπερνά τόσους ανταγωνιστές", "Count": "Πλήθος", "Total": "Σύνολο",
    "Median": "Διάμεσος", "Average": "Μέσος όρος", "Period end": "Λήξη περιόδου", "Filed": "Κατάθεση",
    "Report": "Έκθεση", "Peers": "Ανταγωνιστές", "Percentile": "Εκατοστημόριο", "Price": "Τιμή", "Return": "Απόδοση",
    "Drawdown": "Πτώση από την κορυφή",
}
CELLS = {**SECTORS, **PLACES, "European (ESEF)": "Ευρωπαϊκή (ESEF)", "Japan (EDINET)": "Ιαπωνία (EDINET)",
         "Korea (DART)": "Κορέα (DART)", "restated in a later report": "αναθεωρήθηκε σε μεταγενέστερη έκθεση",
         "computed from other lines": "υπολογίστηκε από άλλες γραμμές"}
PHRASES.update(METRICS_MORE)
# the macro indicators by the short names readers see (agent.catalog.SHORT_INDICATORS, 2026-11-30)
PHRASES.update({
    "GDP growth (%)": "Ανάπτυξη ΑΕΠ (%)", "Inflation (%)": "Πληθωρισμός (%)", "Unemployment (%)": "Ανεργία (%)",
    "Government debt (% of GDP)": "Δημόσιο χρέος (% ΑΕΠ)",
    "Central government debt (% of GDP)": "Χρέος κεντρικής κυβέρνησης (% ΑΕΠ)",
    "Current account (% of GDP)": "Ισοζύγιο τρεχουσών συναλλαγών (% ΑΕΠ)",
    "Exports (% of GDP)": "Εξαγωγές (% ΑΕΠ)", "Imports (% of GDP)": "Εισαγωγές (% ΑΕΠ)",
    "Exchange rate (local currency per USD)": "Συναλλαγματική ισοτιμία (τοπικό νόμισμα ανά USD)",
    "GDP per person, PPP (international $)": "ΑΕΠ κατά κεφαλήν σε ΙΑΔ (διεθνή $)",
    "GDP per person (USD)": "ΑΕΠ κατά κεφαλήν (USD)", "GDP (USD)": "ΑΕΠ (USD)",
    "Investment (% of GDP)": "Επενδύσεις (% ΑΕΠ)", "Lending rate (%)": "Επιτόκιο δανεισμού (%)",
    "Stock market value (% of GDP)": "Χρηματιστηριακή αξία (% ΑΕΠ)",
    "Non-performing loans (% of loans)": "Μη εξυπηρετούμενα δάνεια (% των δανείων)",
    "Private credit (% of GDP)": "Πιστώσεις προς τον ιδιωτικό τομέα (% ΑΕΠ)",
    "Real interest rate (%)": "Πραγματικό επιτόκιο (%)",
})
PHRASES.update({k: v for k, v in HEADERS.items() if k not in PHRASES})
PHRASES.update({k: v for k, v in PLACES.items() if not k.startswith("the ")})
# metric names inside sentences ("net income / revenue"): the same words in lower case
_METRIC_NAMES = [k for k in list(LABELS)[:21] + list(METRICS_MORE) if k not in ("Rank", "P/E", "Peers' median")]
# and every ratio and market measure by its own label (2026-11-30: "equity to assets" stayed English in a peer note)
from pipeline.measures import MARKET as _MARKET, RATIOS as _RATIOS  # noqa: E402
_METRIC_NAMES += [x for x in [r.label for r in _RATIOS.values()] + [v[0] for v in _MARKET.values()]
                  if x in PHRASES and x not in _METRIC_NAMES]
PHRASES.update({k[0].lower() + k[1:]: v[0].lower() + v[1:] for k, v in
                ((k, PHRASES[k]) for k in _METRIC_NAMES) if k[0].isupper() and k[1:2].islower()})
SECTOR_GEN = {"basic materials": "εταιρείες βασικών υλικών", "communication services": "εταιρείες επικοινωνιών",
              "consumer cyclical": "εταιρείες κυκλικών καταναλωτικών αγαθών",
              "consumer defensive": "εταιρείες βασικών καταναλωτικών αγαθών", "energy": "εταιρείες ενέργειας",
              "financial services": "εταιρείες χρηματοοικονομικών υπηρεσιών", "healthcare": "εταιρείες υγείας",
              "industrials": "βιομηχανικές εταιρείες", "real estate": "εταιρείες ακινήτων",
              "technology": "εταιρείες τεχνολογίας", "utilities": "εταιρείες κοινής ωφέλειας"}


def group(text: str) -> str:
    """A peer group's words (templates.peer_text: 'technology companies in the United States', 'banks in Greece') in
    Greek: 'εταιρείες τεχνολογίας (ΗΠΑ)', 'τράπεζες (Ελλάδα)'; a group it cannot read stays as written."""
    m = re.fullmatch(r"(?:(.+?) )?(companies|banks)(?: in (.+))?", text)
    if not m or (m.group(1) and m.group(1) not in SECTOR_GEN):
        return text
    what = SECTOR_GEN[m.group(1)] if m.group(1) else ("τράπεζες" if m.group(2) == "banks" else "εταιρείες")
    if not m.group(3):
        return what
    places = [p for p in m.group(3).split(" and ")]
    el = [PLACES.get(p, PLACES.get(p.removeprefix("the "), p)) for p in places]
    return f"{what} ({', '.join(el)})"


def cell(value, lang: str):
    """A table cell in Greek when the whole cell is a word the glossary holds (a sector, a country, a measure, a
    source, a flag); company names and anything else stay as written."""
    if lang != "el" or not isinstance(value, str) or not value:
        return value
    if value in CELLS:
        return CELLS[value]
    if value in PHRASES and not any(ch.isdigit() for ch in value):
        return PHRASES[value]
    parts = value.split("; ")                       # flags: 'restated in a later report; computed from other lines'
    if len(parts) > 1 or value.startswith(("on today's share basis", "corrected: ")):
        out = []
        for p in parts:
            if p in CELLS:
                out.append(CELLS[p])
            elif p.startswith("on today's share basis"):
                out.append(p.replace("on today's share basis (splits since the report:",
                                     "στη σημερινή βάση μετοχών (διασπάσεις μετά την έκθεση:"))
            elif p.startswith("corrected: "):
                out.append("διορθώθηκε: " + p[len("corrected: "):])
            else:
                out.append(p)
        return "; ".join(out)
    return value


def header(text: str, lang: str) -> str:
    """A table header in Greek: 'Fiscal 2024', 'Median operating margin', 'Close (EUR)' and the glossary's phrases."""
    if lang != "el" or not text:
        return text
    m = re.fullmatch(r"Fiscal (\d{4})", text)
    if m:
        return f"Χρήση {m.group(1)}"
    m = re.fullmatch(r"(Average|Median|Total) (.+)", text)
    if m and (m.group(2)[0].upper() + m.group(2)[1:]) in PHRASES:
        stat = {"Average": "μέσος όρος", "Median": "διάμεσος", "Total": "σύνολο"}[m.group(1)]
        return f"{PHRASES[m.group(2)[0].upper() + m.group(2)[1:]]} ({stat})"
    return phrase(text, lang)


MARKS = {"peak": "κορυφή", "to a loss": "σε ζημιά", "back to profit": "ξανά σε κέρδη", "high": "υψηλό",
         "below zero": "κάτω από το μηδέν", "back above zero": "ξανά πάνω από το μηδέν", "peers' median": "διάμεσος"}
# the templates' notes: (pattern, Greek); the captured parts (names, years, codes, dates) are kept as they are
GREEK_MONTHS = {"January": "Ιανουάριος", "February": "Φεβρουάριος", "March": "Μάρτιος", "April": "Απρίλιος",
                "May": "Μάιος", "June": "Ιούνιος", "July": "Ιούλιος", "August": "Αύγουστος", "September": "Σεπτέμβριος",
                "October": "Οκτώβριος", "November": "Νοέμβριος", "December": "Δεκέμβριος"}


def _fy_months(m: re.Match) -> str:
    listed = re.sub(r"\((\w+)\)", lambda x: f"({GREEK_MONTHS.get(x.group(1), x.group(1))})", m.group(1))
    return f"Οι οικονομικές χρήσεις λήγουν σε διαφορετικούς μήνες: {listed}· συγκρίνονται οι χρήσεις κάθε εταιρείας."


NOTES = [
    (r"Source: (.+?) \((.+?)\), release (\S+)\.", r"Πηγή: \1 (\2), έκδοση \3."),
    (r"Fiscal years end in different months: (.+?); each company's own fiscal years are compared\.", _fy_months),
    (r"Past years only, as the source publishes them; no forecasts\.",
     "Μόνο παρελθόντα έτη, όπως τα δημοσιεύει η πηγή· καμία πρόβλεψη."),
    (r"Side by side only: the data shows the two together, not that one caused the other\.",
     "Μόνο δίπλα-δίπλα: τα στοιχεία δείχνουν τα δύο μαζί, όχι ότι το ένα προκάλεσε το άλλο."),
    (r"(.+?)'s fiscal years do not end in December: each is set beside the calendar year it ends in\.",
     r"Οι οικονομικές χρήσεις της \1 δεν λήγουν τον Δεκέμβριο: καθεμία τοποθετείται στο ημερολογιακό έτος όπου λήγει."),
    (r"(.+?) in ([A-Z]{3}), as reported\.", r"\1 σε \2, όπως δημοσιεύτηκαν."),
    (r"No figure for (.+?)\.", r"Δεν υπάρχει στοιχείο για \1."),
    (r"Figures start in (\d{4})\.", r"Τα στοιχεία ξεκινούν το \1."),
    (r"No exchange rate for some years: shown in ([A-Z]{3}) only\.",
     r"Χωρίς συναλλαγματική ισοτιμία για ορισμένα έτη: μόνο σε \1."),
    (r"A negative value can mean negative equity, not only a loss\.",
     "Μια αρνητική τιμή μπορεί να σημαίνει αρνητικά ίδια κεφάλαια, όχι μόνο ζημιά."),
    (r"A total in EUR moves with exchange rates as well as with the figures\.",
     "Ένα σύνολο σε EUR κινείται και με τις συναλλαγματικές ισοτιμίες, όχι μόνο με τα μεγέθη."),
    (r"Daily prices are not available right now: monthly closes shown\.",
     "Οι ημερήσιες τιμές δεν είναι διαθέσιμες τώρα: εμφανίζονται μηνιαία κλεισίματα."),
    (r"Several companies: each indexed to 100 on the first date all of them have a price\.",
     "Πολλές εταιρείες: καθεμία με βάση το 100 την πρώτη ημερομηνία που όλες έχουν τιμή."),
    (r"(.+?): no (.+?) in the data for these years\.", r"\1: δεν υπάρχουν στοιχεία για αυτά τα έτη."),
    # 2026-11-29: every note the templates wrote for the evaluation questions
    (r"Ranked in EUR \(each company's figure at its own rate\), so currencies compare\.",
     "Η κατάταξη γίνεται σε ευρώ: κάθε ποσό μετατρέπεται με τη δική του ισοτιμία, ώστε να συγκρίνονται εταιρείες με διαφορετικό νόμισμα."),
    (r"Amounts in EUR, each company's figure at its own rate, so currencies compare\.",
     "Ποσά σε ευρώ: κάθε ποσό μετατρέπεται με τη δική του ισοτιμία, ώστε να συγκρίνονται εταιρείες με διαφορετικό νόμισμα."),
    (r"(.+?) = (.+?), as reported for the same year( \(a positive denominator only\))?\.",
     lambda m: f"{m.group(1)} = {m.group(2)}, όπως δημοσιεύτηκαν για την ίδια χρήση"
               + (" (μόνο με θετικό παρονομαστή)" if m.group(3) else "") + "."),
    (r"Growth in the reported currency \(currency moves are not growth\); average annual growth = \(fiscal (\d{4}) / "
     r"fiscal (\d{4})\) \^ \((1/\d+)\) - 1\.?",
     r"Αύξηση στο νόμισμα αναφοράς (οι μεταβολές ισοτιμιών δεν είναι αύξηση)· μέση ετήσια αύξηση = (χρήση \1 / "
     r"χρήση \2) ^ (\3) - 1."),
    (r"Growth in the reported currency \(currency moves are not growth\); growth from one year to the next\.",
     "Αύξηση στο νόμισμα αναφοράς (οι μεταβολές ισοτιμιών δεν είναι αύξηση)· αύξηση από έτος σε έτος."),
    (r"Prices adjusted for splits, so they compare over time \(not for dividends\)\.",
     "Τιμές προσαρμοσμένες για διασπάσεις μετοχών, ώστε να συγκρίνονται στον χρόνο (όχι για μερίσματα)."),
    (r"(.+?) trades in ([A-Z]{3}); converted at each day's ECB rate\.",
     r"\1: διαπραγμάτευση σε \2· μετατροπή με την ισοτιμία της ΕΚΤ κάθε ημέρας."),
    (r"Coverage: listed companies filing annual reports with the SEC \(US and foreign filers\) or in the European ESEF "
     r"format; Germany, Switzerland and others file elsewhere and are covered only through the SEC\.",
     "Κάλυψη: εισηγμένες εταιρείες που καταθέτουν ετήσιες εκθέσεις στην SEC (αμερικανικές και ξένες) ή στην "
     "ευρωπαϊκή μορφή ESEF· η Γερμανία, η Ελβετία και άλλες χώρες καταθέτουν αλλού και καλύπτονται μόνο μέσω της SEC."),
    (r"Only companies with a positive (.+?) in (\d{4}): growth from a loss has no meaning\.",
     r"Μόνο εταιρείες με θετικό μέγεθος «\1» το \2: η αύξηση από ζημιά δεν έχει νόημα."),
    (r"(.+?): no (.+?) - it reports no (.+?) for (\d{4}) in the data\.",
     r"\1: χωρίς «\2» - δεν υπάρχει «\3» για το \4 στα δεδομένα."),
    (r"The same (\d+) (.+?) in every year \(those reporting (.+?) for each year (\d{4})-(\d{4})\), so companies "
     r"joining the data are not counted as growth\.",
     lambda m: f"Οι ίδιες {m.group(1)} {group(m.group(2))} σε κάθε έτος (όσες δημοσιεύουν «{m.group(3)}» για κάθε "
               f"έτος {m.group(4)}-{m.group(5)}), ώστε όσες μπαίνουν στα δεδομένα να μη μετρούν ως αύξηση."),
    (r"Market value = the latest month-end share price x the shares the listing stands for \(all classes\)\.",
     "Κεφαλαιοποίηση = η τελευταία τιμή κλεισίματος μήνα επί το σύνολο των μετοχών της εταιρείας (όλων των κατηγοριών)."),
    (r"Shares of the total of all (\d+) companies of the group with the figure\.",
     r"Μερίδια επί του συνόλου και των \1 εταιρειών της ομάδας με το στοιχείο."),
    (r"(\d+) of the (\d+) (.+?) with all the figures for fiscal (\d{4}) meet the conditions(?:; the first (\d+) shown, "
     r"by (.+?))?\.",
     lambda m: f"{m.group(1)} από τις {m.group(2)} {group(m.group(3))} με όλα τα στοιχεία για τη χρήση {m.group(4)} "
               f"πληρούν τα κριτήρια" + (f"· εμφανίζονται οι πρώτες {m.group(5)}, κατά «{m.group(6)}»" if m.group(5)
                                         else "") + "."),
    (r"(\d+) (?:company|companies) left out as not comparable: (.+?)\.",
     lambda m: f"{m.group(1)} {'εταιρεία εξαιρέθηκε' if m.group(1) == '1' else 'εταιρείες εξαιρέθηκαν'} ως μη "
               f"συγκρίσιμες: " + COMPARABLE_WHY.get(m.group(2), m.group(2)) + "."),
    (r"Peers: (\d+) (.+?) with an? (.+?) for fiscal (\d{4})\.?",
     lambda m: f"Ανταγωνιστές: {m.group(1)} {group(m.group(2))} που έχουν «{m.group(3)}» για τη χρήση {m.group(4)}."),
    (r"(\d+) of the (\d+) are property or investment companies, whose profit includes revaluation and investment gains\.",
     r"Οι \1 από τις \2 είναι εταιρείες ακινήτων ή επενδύσεων, που λογίζουν στα κέρδη τους και τις υπεραξίες από "
     r"αποτιμήσεις και επενδύσεις."),
    (r"A custom query \(level 2\): written for this question and checked before it ran; the figures are the "
     r"database's own\.",
     "Ερώτημα γραμμένο ειδικά για αυτή την ερώτηση και ελεγμένο πριν εκτελεστεί· τα νούμερα είναι της βάσης."),
    (r"A custom query \(level 2\)\.", "Ερώτημα γραμμένο ειδικά για αυτή την ερώτηση."),
    (r"Computed over many companies' reports, so no single report is listed; ask about one company to see its sources\.",
     "Υπολογίστηκε από τις οικονομικές καταστάσεις πολλών εταιρειών, γι' αυτό δεν αναφέρεται μία πηγή· ρωτήστε για "
     "μία εταιρεία για να δείτε τις πηγές της."),
    (r"No chart: the result's shape does not fit one\.", "Χωρίς γράφημα: το αποτέλεσμα δεν προσφέρεται για γράφημα."),
    (r"EPS and share counts on today's share basis\.", "Κέρδη ανά μετοχή και αριθμοί μετοχών στη σημερινή βάση μετοχών."),
    (r"Fiscal (\d{4}): the latest year most of these companies have reported \(fiscal (\d{4}) is still coming in\)\.",
     r"Χρήση \1: η πιο πρόσφατη που έχουν δημοσιεύσει οι περισσότερες από αυτές τις εταιρείες (η χρήση \2 "
     r"συμπληρώνεται ακόμη)."),
    (r"Market value = the month-end share price nearest the fiscal year end \(within (\d+) days\) x the year's weighted "
     r"shares; P/E only with a profit \(and (\S+) or more\), P/B only with positive equity; dividend yield = dividends "
     r"paid in the year / market value; all from the company's own report \(IFRS or US GAAP\)\.",
     r"Κεφαλαιοποίηση = η τιμή κλεισίματος μήνα πιο κοντά στη λήξη της χρήσης (έως \1 ημέρες) επί τον μέσο σταθμισμένο "
     r"αριθμό μετοχών της χρήσης· P/E μόνο με κέρδη (και \2 ή περισσότερο), P/B μόνο με θετικά ίδια κεφάλαια· "
     r"μερισματική απόδοση = μερίσματα της χρήσης / κεφαλαιοποίηση· όλα από τις οικονομικές καταστάσεις της εταιρείας "
     r"(ΔΠΧΑ ή US GAAP)."),
    (r"Market measures at fiscal year ends: the month-end price nearest the year end x that year's shares, only where "
     r"the share count matches the listing and was stable through the year\.",
     "Χρηματιστηριακά μεγέθη στη λήξη κάθε χρήσης: η τιμή τέλους μήνα πλησιέστερα στη λήξη x οι μετοχές της χρήσης, "
     "μόνο όπου ο αριθμός μετοχών συμφωνεί με την εισαγωγή και έμεινε σταθερός μέσα στη χρήση."),
]
COMPARABLE_WHY = {
    "revenue under EUR 10m or a margin beyond ±100%": "έσοδα κάτω από 10 εκ. EUR ή περιθώριο πέρα από ±100%",
    "revenue under EUR 10m or capex above revenue": "έσοδα κάτω από 10 εκ. EUR ή επενδύσεις πάνω από τα έσοδα",
    "a return beyond ±100% (equity near zero)": "απόδοση πέρα από ±100% (ίδια κεφάλαια κοντά στο μηδέν)",
    "a payout above 300% (profit near zero)": "διανομή πάνω από 300% (κέρδη κοντά στο μηδέν)",
    "cash conversion beyond ±10x (profit near zero)": "μετατροπή κερδών σε ταμείο πέρα από ±10x (κέρδη κοντά στο μηδέν)",
    "a P/E above 200 (profit near zero)": "P/E πάνω από 200 (κέρδη κοντά στο μηδέν)",
    "revenue under EUR 10m": "έσοδα κάτω από 10 εκ. EUR",
}


KEEP = ("World Bank WDI", "World Bank", "IMF WEO", "ECB")         # source names: never translated ("World" inside them)
_PHRASE_RE = None
_NAMES: list = []           # company names (agent.Agent registers them): never translated, longest first


def keep_names(names) -> None:
    """Register the company names, so a name holding a glossary word stays whole ("National Bank of Greece", "Air
    France-KLM", "British Land Company"): 69 of 4,289 names did before this (2026-11-28)."""
    global _NAMES
    _NAMES = sorted({n for n in names if n}, key=len, reverse=True)


def phrase(text: str, lang: str) -> str:
    """A chart title, axis title or column header in Greek: known phrases replaced whole words only, longest first, in
    one pass (so a replaced phrase is never replaced again); source names and company names stay as written."""
    global _PHRASE_RE
    if lang != "el" or not text:
        return text
    if _PHRASE_RE is None:
        keys = sorted(list(PHRASES) + list(KEEP), key=len, reverse=True)
        _PHRASE_RE = re.compile(r"(?<![\w])(" + "|".join(re.escape(k) for k in keys) + r")(?![\w])")
    masked = []
    for n in _NAMES:                                 # names first: masked, translated around, put back as written
        if n in text:
            text = text.replace(n, f"\x00{len(masked)}\x00")
            masked.append(n)
    out = _PHRASE_RE.sub(lambda m: m.group(1) if m.group(1) in KEEP else PHRASES[m.group(1)], text)
    for i, n in enumerate(masked):
        out = out.replace(f"\x00{i}\x00", n)
    return out


def note(text: str, lang: str) -> str:
    """A template note in Greek when it is one the glossary holds; otherwise as written (never guessed)."""
    if lang != "el":
        return text
    for pat, gr in NOTES:
        new, n = re.subn(f"^{pat}$", gr, text)
        if n:
            return phrase(new, lang)                   # a metric or area named inside the note too
    return text


def figure(fig, lang: str):
    """A plotly figure's title, axis titles and marks in Greek (the numbers stay; plotly formats them)."""
    if lang != "el" or fig is None:
        return fig
    if fig.layout.title and fig.layout.title.text:
        title = fig.layout.title.text.replace("<br>", " ")          # whole, then wrapped again in Greek
        # the peer benchmark's title (2026-11-30: "Eurobank S.A.: equity to assets against banks in Ελλάδα, fiscal 2025")
        m = re.fullmatch(r"(.+?): (.+) against (.+), fiscal (\d{4})", title)
        if m:
            title = f"{m.group(1)}: {m.group(2)} σε σύγκριση με {group(m.group(3))}, χρήση {m.group(4)}"
        from agent.charts import wrap_title
        fig.layout.title.text = wrap_title(phrase(title, lang))
    for ax in [k for k in fig.layout if str(k).startswith(("xaxis", "yaxis"))]:
        a = fig.layout[ax]
        if a.title and a.title.text:
            t = phrase(a.title.text, lang)
            a.title.text = re.sub(r" (tn|bn|m|k)$", lambda m: " " + SCALE[m.group(1)], t)   # the axis's scale word
    for an in fig.layout.annotations or []:
        if an.text in MARKS:
            an.text = MARKS[an.text]
    for tr in fig.data:                                # categories the glossary holds (countries, sectors), whole only
        for axis in ("x", "y"):
            vals = getattr(tr, axis, None)
            if vals is not None and len(vals) and all(isinstance(v, str) for v in vals) and any(v in CELLS for v in vals):
                setattr(tr, axis, [CELLS.get(v, v) for v in vals])
        if getattr(tr, "name", None) in CELLS:
            tr.name = CELLS[tr.name]
    fig.update_layout(separators=",.")                 # decimal comma, thousands point
    return fig


def digits(text: str, lang: str) -> str:
    """A Greek text in Greek form: its numbers (10.3% -> 10,3%, 1,234.5 -> 1.234,5; years and whole numbers stay), and
    the final ν of the feminine article where Greek spelling requires it ("τη υψηλότερη" -> "την υψηλότερη"), the one
    slip of the writer model a rule can fix safely."""
    if lang != "el" or not text:
        return text

    def num(m):
        whole, dec = m.group(1), m.group(2) or ""
        if "," not in whole and not dec:
            return m.group(0)
        return whole.replace(",", ".") + ("," + dec[1:] if dec else "")
    text = re.sub(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\d])", num, text)
    # amounts as Greek writes them (2026-11-30: "EUR 4,6 bn" in a Greek note): "4,6 δισ. ευρώ"; other currencies keep
    # their code after the number
    def amount(m):
        cur, n, sc = m.group(1), m.group(2), m.group(3)
        return f"{n}{' ' + SCALE[sc] if sc else ''} {CURRENCY_WORDS.get(cur, cur)}"
    text = re.sub(rf"\b({CURRENCY_CODES})\s?([-+−]?\d[\d.]*(?:,\d+)?)(?![\d%])(?:\s?(tn|bn|m|k)\b)?", amount, text)
    text = re.sub(r"(\d)\s?(tn|bn)\b", lambda m: f"{m.group(1)} {SCALE[m.group(2)]}", text)
    return re.sub(r"(?<!\w)([Σσ]?[Ττ]η)\s+(?=[αεηιουωάέήίόύώΑΕΗΙΟΥΩΆΈΉΊΌΎΏκπτξψΚΠΤΞΨ]|μπ|ντ|γκ|τσ|τζ)",
                  lambda m: m.group(1) + "ν ", text)


def fallback(tiles) -> str:
    """The Greek answer when the writer's note cannot be shown: the key numbers as sentences (our own figures)."""
    parts = []
    for t in tiles:
        parts.append(f"{t.label}: {t.value}" + (f" ({t.change})" if t.change else "") + ".")
    return " ".join(parts)


def label(text: str, lang: str) -> str:
    """A tile label 'Revenue, 2023' or 'Average growth, 2020-2023' in Greek; unknown words (company names) stay."""
    if lang != "el":
        return text
    head, _, tail = text.rpartition(", ")
    if not head:
        head, tail = text, ""
    parts = head.split(": ")
    head = ": ".join(LABELS.get(p, p) for p in parts)
    return head + (f", {tail}" if tail else "")
