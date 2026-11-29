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
    "Average growth": "Μέση ετήσια αύξηση", "Peers' median": "Διάμεσος ομοίων", "Rank": "Θέση", "P/E": "Ρ/Ε",
    "Greece": "Ελλάδα", "Euro area": "Ευρωζώνη", "European Union": "Ευρωπαϊκή Ένωση", "World": "Κόσμος",
    "United States": "ΗΠΑ", "Germany": "Γερμανία", "France": "Γαλλία", "Italy": "Ιταλία", "Spain": "Ισπανία",
    "GDP growth (annual %)": "Ανάπτυξη ΑΕΠ (%)", "Inflation consumer prices (annual %)": "Πληθωρισμός (%)",
    "Unemployment (% of labour force; ILO modelled estimate)": "Ανεργία (%)",
    "General government gross debt (% of GDP)": "Δημόσιο χρέος (% ΑΕΠ)",
}
SCALE = {"tn": "τρισ.", "bn": "δισ.", "m": "εκ.", "k": "χιλ."}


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
           "Share of the total": "Μερίδιο επί του συνόλου", "Market value": "Χρηματιστηριακή αξία",
           "Price to earnings": "Ρ/Ε", "Price to book": "Τιμή προς λογιστική αξία", "Dividend yield": "Μερισματική απόδοση",
           "Liabilities to equity": "Υποχρεώσεις προς ίδια κεφάλαια", "Equity to assets": "Ίδια κεφάλαια προς ενεργητικό",
           "Payout ratio": "Ποσοστό διανομής", "Share price": "Τιμή μετοχής", "Index": "Δείκτης",
           "Gross capital formation (% of GDP)": "Ακαθάριστος σχηματισμός κεφαλαίου (% ΑΕΠ)",
           "GDP (current US$)": "ΑΕΠ (τρέχοντα USD)", "Population": "Πληθυσμός",
           "Lending interest rate (%)": "Επιτόκιο δανεισμού (%)", "Real interest rate (%)": "Πραγματικό επιτόκιο (%)",
           "Current account balance (% of GDP)": "Ισοζύγιο τρεχουσών συναλλαγών (% ΑΕΠ)",
           "Central government debt (% of GDP)": "Χρέος κεντρικής κυβέρνησης (% ΑΕΠ)"}
MARKS = {"peak": "κορυφή", "to a loss": "σε ζημιά", "back to profit": "ξανά σε κέρδη", "high": "υψηλό",
         "below zero": "κάτω από το μηδέν", "back above zero": "ξανά πάνω από το μηδέν"}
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
]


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
        fig.layout.title.text = phrase(fig.layout.title.text, lang)
    for ax in [k for k in fig.layout if str(k).startswith(("xaxis", "yaxis"))]:
        a = fig.layout[ax]
        if a.title and a.title.text:
            t = phrase(a.title.text, lang)
            a.title.text = re.sub(r" (tn|bn|m|k)$", lambda m: " " + SCALE[m.group(1)], t)   # the axis's scale word
    for an in fig.layout.annotations or []:
        if an.text in MARKS:
            an.text = MARKS[an.text]
    fig.update_layout(separators=",.")                 # decimal comma, thousands point
    return fig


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
