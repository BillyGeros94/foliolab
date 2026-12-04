"""FolioLab: ask Folio about listed companies' financials and get the answer with its chart, table and sources (agent
step 7).

    streamlit run app.py

The data come from the serving database (data/serving.duckdb); the model only routes the question and writes the
commentary under a number check (agent/agent.py). Every number is computed by our code.

The look: monochrome and type-led (ink on off-white, the inverse in dark), hairlines instead of boxes, small mono
labels; colour only inside charts, where it tells series apart.
"""

import html
import json
import re
import time

import pandas as pd
import streamlit as st

BRAND = "FolioLab"          # the app's name, written only here (page title, top bar, method)
ASSISTANT = "Folio"         # the one you ask (the input), written only here
TAGLINE = "Companies and economies, analysed at the source."
MAX_QUESTIONS = 40          # a visitor's questions per session: the free model quota is shared
NO = "\x00no"              # the "No, another company" chip: answered here, no model call
CURRENCIES = ["EUR", "USD", "GBP", "CHF", "SEK", "DKK", "NOK", "PLN", "JPY"]
CARDS = [   # (title, question): the home page's six starting points, one per kind of analysis (D112)
    ("Trends", "Apple's revenue and net margin since 2020"),
    ("Rankings", "Top 10 European companies by market value"),
    ("Against peers", "How does Eurobank's return on equity compare with the other Greek banks?"),
    ("Comparisons", "Compare the revenue of Shell, BP and TotalEnergies in 2024"),
    ("Screens", "European companies with a P/E below 12 and a dividend yield above 5% in 2024"),
    ("Economies", "GDP growth in Greece, the euro area and the United States since 2015"),
]
VIEWS = ["Ask", "Browse", "Method"]
CARDS_EL = [   # the same examples in Greek (D84, 2026-11-28): the agent answers them in Greek
    # written as a Greek would ask, not translated (owner, 2026-11-29: the first version read unnaturally)
    ("Διαχρονικά", "Πώς κινήθηκαν τα έσοδα και το καθαρό περιθώριο της Apple από το 2020;"),
    ("Κατατάξεις", "Ποιες είναι οι 10 μεγαλύτερες εταιρείες της Ευρώπης σε κεφαλαιοποίηση;"),
    ("Ανταγωνιστές", "Πού βρίσκεται η Eurobank σε απόδοση ιδίων κεφαλαίων σε σχέση με τις άλλες ελληνικές τράπεζες;"),
    ("Συγκρίσεις", "Σύγκρινε τα έσοδα της Shell, της BP και της TotalEnergies το 2024"),
    ("Κριτήρια", "Ευρωπαϊκές εταιρείες με P/E κάτω από 12 και μερισματική απόδοση πάνω από 5% το 2024"),
    ("Οικονομίες", "Πώς κινήθηκε η ανάπτυξη στην Ελλάδα, την ευρωζώνη και τις ΗΠΑ από το 2015;"),
]
# the app's own words in the interface language (D84): the answers follow the question's language, as before
TEXT = {
    "tagline": ("Companies and economies, analysed at the source.", "Εταιρείες και οικονομίες, απευθείας από την πηγή."),
    "coverage": ("{n} companies · {k} countries · filings to FY{y}", "{n} εταιρείες · {k} χώρες · στοιχεία έως τη χρήση {y}"),
    "intro": ("Results, ratios, peer comparisons and valuations for listed companies in Europe, the US, Japan and Korea, "
              "and for companies from around the world listed in New York, with the economies they work in. Every "
              "figure comes with its source.",
              "Αποτελέσματα, αριθμοδείκτες, συγκρίσεις με ανταγωνιστές και αποτιμήσεις για εισηγμένες της Ευρώπης, των "
              "ΗΠΑ, της Ιαπωνίας και της Κορέας, αλλά και για εταιρείες απ' όλο τον κόσμο που διαπραγματεύονται στη Νέα "
              "Υόρκη. Ρωτήστε στα ελληνικά ή στα αγγλικά· κάθε νούμερο έχει δίπλα την πηγή του."),
    "examples": ("Start with", "Δοκιμάστε"),
    "nav_Ask": ("Ask", "Ερώτηση"), "nav_Browse": ("Browse", "Περιήγηση"), "nav_Method": ("Method", "Μεθοδολογία"),
    "stat_companies": ("Companies", "Εταιρείες"), "stat_countries": ("Countries", "Χώρες"),
    "stat_years": ("Financial years", "Οικονομικές χρήσεις"), "stat_filed": ("Latest filing", "Πιο πρόσφατη κατάθεση"),
    "sources_line": ("SEC · ESEF · EDINET · OpenDART · World Bank · IMF · ECB",
                     "SEC · ESEF · EDINET · OpenDART · Παγκόσμια Τράπεζα · ΔΝΤ · ΕΚΤ"),
    "browse_title": ("Browse the data", "Περιήγηση στα δεδομένα"),
    "browse_intro": ("Pick a country, a sector or an economic indicator: Folio answers the question it opens, and you "
                     "can go on from there.",
                     "Διαλέξτε χώρα, κλάδο ή οικονομικό δείκτη: το Folio απαντά στην αντίστοιχη ερώτηση και συνεχίζετε "
                     "από εκεί."),
    "rank_by": ("Rank companies by", "Κατάταξη εταιρειών κατά"),
    "by_country": ("By country", "Ανά χώρα"), "by_sector": ("By sector", "Ανά κλάδο"),
    "economies": ("Economies", "Οικονομίες"),
    "companies_n": ("{n} companies", "{n} εταιρείες"), "indicators_n": ("{n} indicators", "{n} δείκτες"),
    "method_title": ("How the numbers are made", "Πώς προκύπτουν τα νούμερα"),
    "method_intro": ("Every figure comes from the reports the companies file with their regulators, checked before it "
                     "is published. The language model chooses how to answer; it never supplies a number.",
                     "Κάθε νούμερο προέρχεται από τις εκθέσεις που καταθέτουν οι εταιρείες στις εποπτικές αρχές και "
                     "ελέγχεται πριν δημοσιευτεί. Το γλωσσικό μοντέλο διαλέγει πώς θα απαντήσει· δεν δίνει ποτέ αριθμό."),
    "notes": ("Notes and method", "Σημειώσεις και μέθοδος"),
    "next": ("Ask next", "Επόμενη ερώτηση"),
    "foot": ("For information only · not investment advice", "Μόνο για ενημέρωση · δεν αποτελεί επενδυτική συμβουλή"),
    "method": ("Method", "Μεθοδολογία"),
    "currency_help": ("Show amounts in this currency. Each figure is converted at the exchange rate of its own period. "
                      "A change applies to your next answers; a currency named in a question comes first.",
                      "Σε ποιο νόμισμα βλέπετε τα ποσά. Κάθε ποσό μετατρέπεται με την ισοτιμία της περιόδου στην οποία "
                      "αναφέρεται. Η αλλαγή ισχύει για τις επόμενες απαντήσεις· αν η ερώτηση ορίζει νόμισμα, "
                      "ισχύει εκείνο."),
    "new_chat": ("New", "Νέα συζήτηση"),
    "ask": ("Ask {b} about a company, a country or a sector", "Ρωτήστε το {b} για μια εταιρεία, μια χώρα ή έναν κλάδο"),
    "limit": ("This session has reached its question limit. Please start a new session later.",
              "Φτάσατε το όριο ερωτήσεων για αυτή την επίσκεψη. Δοκιμάστε ξανά λίγο αργότερα."),
    "thinking": ("Analysing the filings...", "Ψάχνω στις οικονομικές καταστάσεις..."),
    "yes": ("Yes, {x}", "Ναι, {x}"),
    "no_other": ("No, another company", "Όχι, άλλη εταιρεία"),
    "no_reply": ("Then that company is not in the data I hold. Ask which companies I cover for a country or sector, or "
                 "try its full name.",
                 "Τότε δεν την έχω στα στοιχεία μου. Δοκιμάστε με την πλήρη επωνυμία της ή ρωτήστε ποιες εταιρείες "
                 "καλύπτω σε μια χώρα ή έναν κλάδο."),
    "name": ("{b}: a folio is a numbered page of a book or a report. Here every answer is read from the reports the "
             "companies themselves publish.",
             "{b}: folio λέγεται το αριθμημένο φύλλο ενός βιβλίου ή μιας έκθεσης. Εδώ κάθε απάντηση προέρχεται από "
             "τις εκθέσεις που δημοσιεύουν οι ίδιες οι εταιρείες."),
}


def lang_ui() -> str:
    """The interface language the reader chose: 'en' or 'el' ('en' only while Greek is off: agent.agent.GREEK)."""
    from agent import agent as _ag
    return "el" if _ag.GREEK and st.session_state.get("ui_lang") == "ΕΛ" else "en"


def t(key: str, **kw) -> str:
    """The app's own text in the interface language."""
    en, el = TEXT[key]
    return (el if lang_ui() == "el" else en).format(**kw)


def thousands(n: int) -> str:
    """A whole number in the interface language's form: 4,301 in English, 4.301 in Greek."""
    s = f"{n:,}"
    return s.replace(",", ".") if lang_ui() == "el" else s


def caps(s: str) -> str:
    """Text for the small capitals labels. CSS capitals keep Greek accents (ΑΝΑΦΟΡΈΣ), which Greek capitals never
    carry, so Greek text is put in capitals here without its tonos (the diaeresis stays)."""
    if not re.search("[Ͱ-Ͽἀ-῿]", s):
        return s
    import unicodedata
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", s.upper()).replace("́", ""))
MARK = """<svg class="mark" width="26" height="26" viewBox="0 0 26 26" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
<rect width="26" height="26" rx="7"/><polyline points="6,17.5 10.5,12.5 14,15 20,8" fill="none" stroke-width="2.2"
stroke-linecap="round" stroke-linejoin="round"/><circle cx="20" cy="8" r="1.7"/></svg>"""
PALETTE = {   # the same tokens as .streamlit/config.toml
    "light": {"bg": "#fbfbfa", "ink": "#0b0b0b", "ink2": "#4f4e4a", "muted": "#74736e", "line": "rgba(11,11,11,.10)",
              "soft": "#f1f1ef"},
    "dark": {"bg": "#0d0d0d", "ink": "#ededea", "ink2": "#bdbcb6", "muted": "#8f8e88", "line": "rgba(237,237,234,.12)",
             "soft": "#1a1a19"},
}

st.set_page_config(page_title=f"{BRAND} · {TAGLINE}", page_icon=":material/show_chart:", layout="centered",
                   initial_sidebar_state="collapsed")

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');
:root { --bg: %(bg)s; --ink: %(ink)s; --ink2: %(ink2)s; --muted: %(muted)s; --line: %(line)s; --soft: %(soft)s;
  --mono: 'JetBrains Mono', ui-monospace, monospace; --radius: 12px; }
.stApp, .stApp p, .stApp li, .stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp textarea, .stApp button p,
.hero, .hero .title, .brand, .note, .part, .q, .page h2 { font-family: 'Inter', system-ui, sans-serif; }
.block-container { max-width: 960px; padding-top: .4rem; padding-bottom: 3rem; }
/* Streamlit's header is invisible but lies over the page: let clicks through, except on its own buttons */
header[data-testid="stHeader"] { background: transparent; pointer-events: none; }
header[data-testid="stHeader"] * { pointer-events: none; }
header[data-testid="stHeader"] button, header[data-testid="stHeader"] a { pointer-events: auto; }
.mono { font-family: var(--mono); font-size: .7rem; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); }

/* ---- the top bar: brand, the three views, currency, new ---- */
.mark rect { fill: var(--ink); } .mark polyline { stroke: var(--bg); } .mark circle { fill: var(--bg); }
.brand { display: flex; align-items: center; gap: .55rem; height: 2.4rem; }
.st-key-topbar .brand { transform: translateY(-8px); }   /* measured: its container sits 8px below the bar's centre */
.brand b { font-size: 1.05rem; font-weight: 600; letter-spacing: -.02em; color: var(--ink); }
[data-testid="stLayoutWrapper"]:has(> .st-key-topbar) { position: sticky; top: 0; z-index: 1000; background: var(--bg); }
.st-key-topbar { border-bottom: 1px solid var(--line); padding: .5rem 0; }
.st-key-nav [data-testid="stButtonGroup"], .st-key-nav [data-testid="stButtonGroup"] > div { flex-wrap: nowrap !important;
  gap: 1.4rem !important; }
.st-key-nav [data-testid="stButtonGroup"] button { border: 0 !important; border-radius: 0 !important;
  background: transparent !important; padding: .45rem 0 !important; min-height: 0;
  border-bottom: 2px solid transparent !important; box-shadow: none !important; }
.st-key-nav [data-testid="stButtonGroup"] button p { font-size: .9rem; color: var(--muted); font-weight: 500; }
.st-key-nav [data-testid="stButtonGroup"] button:hover p { color: var(--ink); }
.st-key-nav button[aria-checked="true"] { border-bottom-color: var(--ink) !important; }
.st-key-nav button[aria-checked="true"] p { color: var(--ink) !important; }
.st-key-currency [role="group"] { background: transparent !important; border: 1px solid var(--line) !important;
  border-radius: 999px !important; min-height: 2.1rem; }
.st-key-currency input { font-size: .84rem !important; background: transparent !important; }
.st-key-newchat button { border-radius: 999px; min-height: 2.1rem; font-size: .84rem; padding: 0 .9rem; }
.st-key-newchat button p, .st-key-newchat button span, .st-key-newchat button svg { color: var(--bg) !important;
  fill: currentColor; }
.st-key-totop, .st-key-tonew { display: none; }
/* EN | ΕΛ (when Greek is on): one small pill pair side by side */
.st-key-uilang [data-testid="stButtonGroup"], .st-key-uilang [data-testid="stButtonGroup"] > div { flex-wrap: nowrap !important; }
.st-key-uilang [data-testid="stButtonGroup"] button { padding: .1rem .55rem !important; min-height: 2.1rem; }

/* ---- the home page: headline, the question box, coverage, where to start ---- */
.hero { margin: 7vh 0 1.4rem; }
.hero .title { font-size: 2.6rem; font-weight: 600; letter-spacing: -.04em; line-height: 1.06; margin: 0 0 .9rem;
  color: var(--ink); }
.hero .title span { color: var(--muted); }
.hero p { color: var(--ink2); font-size: 1rem; line-height: 1.6; margin: 0; max-width: 620px; }
.st-key-askbox [data-testid="stChatInput"] { border-radius: 16px !important; border: 1px solid var(--ink) !important;
  box-shadow: 0 1px 0 var(--line), 0 10px 30px -18px rgba(0,0,0,.35); }
.st-key-askbox [data-testid="stChatInput"] textarea { font-size: 1.02rem; padding-top: .9rem; padding-bottom: .9rem; }
/* a phone: the hint wraps to two lines and the box kept one (the second line was cut, 2026-12-01) */
@media (max-width: 640px) {
  .st-key-askbox [data-testid="stChatInput"] textarea { min-height: 4.6rem !important; font-size: .98rem; }
}
.stats { display: grid; grid-template-columns: repeat(4, 1fr); margin: 1.6rem 0 2.6rem;
  border-top: 1px solid var(--line); border-bottom: 1px solid var(--line); }
.stat { padding: .8rem 1rem .85rem 0; border-right: 1px solid var(--line); }
.stat + .stat { padding-left: 1rem; }
.stat:last-child { border-right: 0; }
.stat .v { font-size: 1.3rem; font-weight: 600; letter-spacing: -.02em; color: var(--ink); margin-top: .25rem;
  font-variant-numeric: tabular-nums; }
.section-label { display: flex; justify-content: space-between; align-items: baseline; margin: 0 0 .8rem; }
[class*="st-key-card_"] button { width: 100%%; height: 100%%; min-height: 9.2rem; display: flex; align-items: flex-start;
  justify-content: flex-start; text-align: left; padding: 1rem 1.1rem 2.2rem; border: 1px solid var(--line);
  border-radius: var(--radius); background: transparent; position: relative; transition: border-color .15s, background .15s; }
[class*="st-key-card_"] button:hover { border-color: var(--ink); background: var(--soft); }
[class*="st-key-card_"] button > div, [class*="st-key-card_"] button [data-testid="stMarkdownContainer"] { width: 100%%;
  text-align: left; justify-content: flex-start; }
[class*="st-key-card_"] button p { font-size: .95rem; line-height: 1.45; color: var(--ink); text-align: left; }
/* Streamlit cuts a button's label to one line ("Apple's revenue and net margin si..."): a card shows all of it */
[class*="st-key-card_"] button p, [class*="st-key-card_"] button div, [class*="st-key-card_"] button span {
  white-space: normal !important; overflow: visible !important; text-overflow: clip !important; max-width: 100%% !important; }
[class*="st-key-card_"] button code { display: block; font-family: var(--mono); font-size: .66rem; letter-spacing: .08em;
  text-transform: uppercase; color: var(--muted); background: none; padding: 0; margin-bottom: .55rem; }
[class*="st-key-card_"] button::after { content: "\\2197"; position: absolute; right: 1rem; bottom: .8rem;
  color: var(--muted); font-size: 1rem; }
[class*="st-key-card_"] button:hover::after { color: var(--ink); }
.st-key-cards [data-testid="stHorizontalBlock"] { gap: .8rem; margin-bottom: .8rem; }
.foot { margin-top: 2.4rem; padding-top: 1rem; border-top: 1px solid var(--line); display: flex; justify-content: space-between;
  flex-wrap: wrap; gap: .4rem; }

/* ---- an answered question: a report section, not a chat bubble ---- */
[class*="st-key-sec_"] { padding-top: 2rem; }
[class*="st-key-sec_"] + [class*="st-key-sec_"], [data-testid="stLayoutWrapper"]:has(> [class*="st-key-sec_"]) +
  [data-testid="stLayoutWrapper"]:has(> [class*="st-key-sec_"]) { border-top: 1px solid var(--line); margin-top: 1.4rem; }
.q { font-size: 1.45rem; font-weight: 600; letter-spacing: -.025em; line-height: 1.25; color: var(--ink);
  margin: .35rem 0 1rem; }
[class*="st-key-sec_"] [data-testid="stMarkdownContainer"] > p { font-size: 1rem; line-height: 1.68; color: var(--ink); }
.part { font-weight: 600; font-size: .95rem; letter-spacing: -.01em; margin: 1.2rem 0 .2rem; }
[data-testid="stPlotlyChart"], [data-testid="stDataFrame"] { border: 1px solid var(--line); border-radius: 10px;
  overflow: hidden; }
[data-testid="stDataFrame"] { padding: .2rem; }
.stTabs [data-baseweb="tab-list"] { gap: 1.2rem; border-bottom: 1px solid var(--line); }
.stTabs [data-baseweb="tab"] { padding: .35rem 0; }
.stTabs [data-baseweb="tab"] p { font-size: .84rem; }
.stTabs [data-baseweb="tab-border"] { display: none; }
.note { color: var(--muted); font-size: .8rem; line-height: 1.5; margin: .2rem 0; }
[data-testid="stExpander"] details { border: 0; border-top: 1px solid var(--line); border-radius: 0; }
[data-testid="stExpander"] summary { padding-left: 0; }
[data-testid="stExpander"] summary p,
[data-testid="stExpander"] summary span:not([data-testid="stIconMaterial"]) { font-family: var(--mono) !important;
  font-size: .7rem !important; letter-spacing: .08em; text-transform: uppercase; color: var(--muted) !important; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 0; margin: 1rem 0 .8rem;
  border-top: 1px solid var(--line); border-bottom: 1px solid var(--line); }
.tile { padding: .75rem .9rem .8rem 0; border-right: 1px solid var(--line); }
.tile:last-child { border-right: 0; }
.tile + .tile { padding-left: .9rem; }
.tile .v { font-size: 1.35rem; font-weight: 600; letter-spacing: -.02em; color: var(--ink); line-height: 1.25;
  margin-top: .2rem; font-variant-numeric: tabular-nums; }
.tile .c { font-size: .78rem; color: var(--ink2); margin-top: .15rem; font-variant-numeric: tabular-nums; }
.meta { margin: .7rem 0 .2rem; }
.next { margin: 1.1rem 0 .4rem; }
[data-testid="stButtonGroup"] button { border-radius: 999px !important; border-color: var(--line) !important;
  background: transparent !important; }
[data-testid="stButtonGroup"] button[data-variant="pills"] p { font-size: .84rem !important; color: var(--ink2); }
[data-testid="stButtonGroup"] button[data-variant="pills"] { padding: .3rem .85rem !important; min-height: 0 !important; }
[data-testid="stButtonGroup"] button[data-variant="pills"][aria-checked="true"] { border-color: var(--ink) !important; }
[data-testid="stButtonGroup"] button:hover { border-color: var(--ink) !important; }
[data-testid="stBottom"] > div { background: var(--bg); }
[data-testid="stBottom"] [data-testid="stChatInput"] { border-radius: 16px !important; border: 1px solid var(--line) !important; }
[data-testid="stChatInput"] textarea { font-size: .97rem; }

/* ---- Browse and Method: reading pages ---- */
.page { margin: 3.5rem 0 1.6rem; }
.page h2 { font-size: 2rem; font-weight: 600; letter-spacing: -.035em; line-height: 1.1; margin: 0 0 .6rem; color: var(--ink); }
.page p { color: var(--ink2); line-height: 1.6; max-width: 640px; margin: 0; }
.group { margin: 1.8rem 0 .6rem; padding-top: .9rem; border-top: 1px solid var(--line); display: flex;
  justify-content: space-between; align-items: baseline; }
.group b { font-size: 1rem; font-weight: 600; letter-spacing: -.01em; color: var(--ink); }
.method h3 { font-size: 1rem; font-weight: 600; margin: 1.6rem 0 .35rem; color: var(--ink); letter-spacing: -.01em; }
.method p { color: var(--ink2); line-height: 1.65; margin: 0 0 .4rem; max-width: 680px; font-size: .95rem; }
.cover { width: 100%%; border-collapse: collapse; margin: .6rem 0 0; font-size: .88rem; }
.cover th { font-family: var(--mono); font-size: .66rem; letter-spacing: .08em; text-transform: uppercase; color: var(--muted);
  text-align: left; font-weight: 500; padding: .5rem .6rem .5rem 0; border-bottom: 1px solid var(--line); }
.cover td { padding: .55rem .6rem .55rem 0; border-bottom: 1px solid var(--line); color: var(--ink2); vertical-align: top; }
.cover td.n { text-align: right; font-variant-numeric: tabular-nums; color: var(--ink); }

/* ---- phones ---- */
@media (max-width: 640px) {
  .block-container { padding-left: 1rem; padding-right: 1rem; }
  .hero { margin-top: 3.5vh; } .hero .title { font-size: 2rem; }
  .stats { grid-template-columns: repeat(2, 1fr); }
  .stat:nth-child(2) { border-right: 0; }
  .stat:nth-child(n+3) { border-top: 1px solid var(--line); }
  .stat:nth-child(3) { padding-left: 0; }
  [class*="st-key-card_"] button { min-height: 0; }
  .st-key-cards [data-testid="stHorizontalBlock"] { flex-direction: column; gap: .6rem; margin-bottom: .6rem; }
  .q { font-size: 1.2rem; }
  .tile { border-right: 0; border-bottom: 1px solid var(--line); padding-left: 0 !important; }
  .tile:last-child { border-bottom: 0; }
  .page { margin-top: 2rem; } .page h2 { font-size: 1.6rem; }
  .hero { margin-top: 2vh; }
  /* the chart's toolbar covered its title on a phone; pinch and tap still work */
  .modebar-container { display: none !important; }
  /* chips wrap their words instead of ending in "..." */
  [data-testid="stButtonGroup"] button[data-variant="pills"] p, [data-testid="stButtonGroup"] button[data-variant="pills"] div,
  [data-testid="stButtonGroup"] button[data-variant="pills"] span { white-space: normal !important; overflow: visible !important;
    text-overflow: clip !important; text-align: left; }
  /* one even gap between all six cards (the rows of three met with a wider one) */
  .st-key-cards { gap: .6rem !important; }
  .st-key-cards [data-testid="stHorizontalBlock"] { margin-bottom: 0; }
  /* the top bar in two rows: brand, currency and New; then the three views */
  .st-key-topbar [data-testid="stHorizontalBlock"] { flex-wrap: wrap; row-gap: 0; column-gap: .5rem; }
  .st-key-topbar [data-testid="stColumn"] { min-width: 0 !important; width: auto !important; flex: 0 0 auto !important; }
  .st-key-topbar [data-testid="stColumn"]:nth-child(1) { flex: 1 1 auto !important; order: 0; }
  .st-key-topbar [data-testid="stColumn"]:nth-child(3) { order: 1; flex: 0 0 5.6rem !important; }
  .st-key-topbar [data-testid="stColumn"]:nth-child(4) { order: 2; }
  .st-key-topbar [data-testid="stColumn"]:nth-child(2) { order: 3; flex: 1 0 100%% !important; }
  .st-key-currency, .st-key-newchat { padding-bottom: .2rem; }
}
</style>
"""


def serving_file():
    """The serving database: from the private Hugging Face dataset when the app has its secrets (the hosted app,
    D54/D106; downloaded again only when it changed there), else the local file (as on the laptop)."""
    from agent.data import SERVING
    try:
        token, repo = st.secrets["HF_TOKEN"], st.secrets["HF_DATASET"]
    except Exception:                                    # noqa: BLE001 - no secrets here: the local file
        return SERVING
    from huggingface_hub import hf_hub_download
    from pathlib import Path
    return Path(hf_hub_download(repo, "serving.duckdb", repo_type="dataset", token=token, local_dir="data/hf"))


@st.cache_resource(show_spinner="Loading the data...", ttl=6 * 3600)    # a new update's data within 6 hours
def load_agent():
    from agent.agent import Agent
    from agent.data import connect
    return Agent(connect(serving_file()))


def agent():
    return st.session_state.get("_agent") or load_agent()     # tests put a scripted agent here


@st.cache_data(show_spinner=False, ttl=3600)
def coverage() -> dict:
    con = agent().con
    n, k, y, y0 = con.execute("""SELECT count(*), count(DISTINCT country), max(last_year), min(first_year) FROM companies
                                 WHERE company_id = canonical_id""").fetchone()
    filed = con.execute("SELECT max(filed) FROM filings").fetchone()[0]
    # by source, for the Method page: the ID's prefix says where a company's figures come from
    by = con.execute("""SELECT split_part(company_id, ':', 1) AS s, count(*), min(first_year) FROM companies
                        WHERE company_id = canonical_id GROUP BY 1 ORDER BY 2 DESC""").fetchall()
    return {"companies": n, "countries": k, "year": y, "first_year": y0, "filed": filed, "by_source": by}


@st.cache_data(show_spinner=False, max_entries=200)
def chart_json(template: str, params_json: str, mode: str) -> str | None:
    """The answer's chart in the viewer's theme: the template runs again locally (no model call)."""
    from agent.templates import run
    ag = agent()
    a = run(ag.con, ag.vals, template, json.loads(params_json), mode=mode)
    return a.chart.to_json() if a.chart is not None else None


def chips(options: list[str], key: str, questions: list[str] | None = None):
    """Suggestion chips: clicking one asks its question (on the next run); the chip resets so it can be clicked again."""
    def pick():
        v = st.session_state.get(key)
        if v:
            st.session_state.pending = (questions or options)[options.index(v)]
            st.session_state[key] = None
    st.pills("Suggestions", options, selection_mode="single", key=key, on_change=pick, label_visibility="collapsed")


def typed(text: str):
    """The newest answer appears word by word, as an assistant writes."""
    for w in re.split(r"(\s+)", text):
        yield w
        time.sleep(0.012)


def view() -> str:
    """The view the reader is on: Ask (home and answers), Browse or Method (D112)."""
    return st.session_state.get("view") or "Ask"


def go(to: str, question: str | None = None):
    """Change view (and optionally ask a question there) from a callback, before the widgets are drawn."""
    st.session_state.view = to
    if question:
        st.session_state.pending = question


def new_chat():
    st.session_state.messages = []
    st.session_state.view = "Ask"


def top_bar():
    """Brand, the three views as quiet tabs, the display currency and New. On a phone: brand, currency and New on
    one row, the views below (D112: the old bar wrapped into a cramped second row)."""
    with st.container(key="topbar"):
        left, nav, cur, new = st.columns([2.6, 4.2, 1.15, 0.95], vertical_alignment="center")
        left.markdown(f'<div class="brand">{MARK}<b>{BRAND}</b></div>', unsafe_allow_html=True)
        with nav.container(key="nav"):
            st.segmented_control("View", VIEWS, key="view", default="Ask", format_func=lambda v: t(f"nav_{v}"),
                                 label_visibility="collapsed", on_change=lambda: st.session_state.view or go("Ask"))
        with cur.container(key="curwrap"):
            st.selectbox("Currency", CURRENCIES, key="currency", label_visibility="collapsed", help=t("currency_help"))
        from agent import agent as _ag
        if _ag.GREEK:                                    # the EN | ΕΛ switch only when Greek is on
            with left.container(key="uilang"):
                st.segmented_control("Language", ["EN", "ΕΛ"], key="ui_lang", default="EN", label_visibility="collapsed")
        with new.container(key="newchat"):
            st.button(t("new_chat"), key="newchat_btn", type="primary", width="stretch", icon=":material/add:",
                      on_click=new_chat)


def stats_strip():
    c = coverage()
    first = c.get("first_year") or 2009
    cells = [(t("stat_companies"), thousands(c["companies"])), (t("stat_countries"), str(c["countries"])),
             (t("stat_years"), f"{first}–{c['year']}"), (t("stat_filed"), f"{c['filed']:%d %b %Y}")]
    st.markdown('<div class="stats">' + "".join(f'<div class="stat"><div class="mono">{caps(k)}</div>'
                                                f'<div class="v">{v}</div></div>' for k, v in cells) + "</div>",
                unsafe_allow_html=True)


def home():
    """The home page (D112): the headline, the question box at once, what the data covers, where to start."""
    head, tail = t("tagline").split(", ", 1)
    st.markdown(f'<div class="hero"><div class="title">{head},<br><span>{tail}</span></div><p>{t("intro")}</p></div>',
                unsafe_allow_html=True)
    with st.container(key="askbox"):                    # inside a container the question box sits here, not pinned
        typed_q = st.chat_input(t("ask", b=ASSISTANT), key="ask_home")
    stats_strip()
    with st.container(key="cards"):
        st.markdown(f'<div class="section-label"><span class="mono">{caps(t("examples"))}</span></div>',
                    unsafe_allow_html=True)
        cards = CARDS_EL if lang_ui() == "el" else CARDS
        for row in range(0, len(cards), 3):
            cols = st.columns(3)
            for col, (i, (title, q)) in zip(cols, list(enumerate(cards))[row:row + 3]):
                with col:
                    st.button(f"`{title}` {q}", key=f"card_{i}", width="stretch", on_click=go, args=("Ask", q))
    st.markdown(f'<div class="foot"><span class="mono">{caps(t("foot"))}</span>'
                f'<span class="mono">{caps(t("sources_line"))}</span></div>', unsafe_allow_html=True)
    with st.container(key="totop"):     # the answers keep the newest in sight; the home page opens at its top
        import streamlit.components.v1 as components
        components.html("<script>const c = window.parent.document.querySelector("
                        "'[data-testid=stAppScrollToBottomContainer]'); if (c) { [50, 300, 900].forEach("
                        "ms => setTimeout(() => c.scrollTo(0, 0), ms)); }</script>", height=0)
    return typed_q


@st.cache_data(show_spinner=False, ttl=3600)
def browse_lists() -> dict:
    """Countries and sectors with their company counts, and the economic indicators, for the Browse page."""
    ag = agent()
    con = ag.con
    countries = con.execute("""SELECT k.name, count(*) AS n FROM companies c JOIN countries k USING (country)
                               WHERE c.company_id = c.canonical_id GROUP BY 1 HAVING count(*) >= 5
                               ORDER BY n DESC, 1""").fetchall()
    sectors = con.execute("""SELECT sector, count(*) FROM companies WHERE company_id = canonical_id
                             AND sector IS NOT NULL GROUP BY 1 ORDER BY 2 DESC""").fetchall()
    indicators = sorted((name for name, _ in ag.vals.indicators.values()))
    return {"countries": countries, "sectors": sectors, "indicators": indicators}


RANK_BY = {"Market value": "market value", "Revenue": "revenue", "Net income": "net income"}


def browse_page():
    """Browse (D112): a country, a sector or an indicator opens a ready question on the Ask view."""
    st.markdown(f'<div class="page"><h2>{t("browse_title")}</h2><p>{t("browse_intro")}</p></div>', unsafe_allow_html=True)
    lists = browse_lists()
    st.markdown(f'<div class="mono" style="margin-bottom:.4rem">{caps(t("rank_by"))}</div>', unsafe_allow_html=True)
    by = st.segmented_control(t("rank_by"), list(RANK_BY), key="rank_by", default="Market value",
                              label_visibility="collapsed") or "Market value"
    what = RANK_BY[by]

    def pick(key: str, make):
        v = st.session_state.get(key)
        if v:
            go("Ask", make(v))
            st.session_state[key] = None

    st.markdown(f'<div class="group"><b>{t("by_country")}</b><span class="mono">'
                f'{caps(t("companies_n", n=thousands(sum(n for _, n in lists["countries"]))))}</span></div>',
                unsafe_allow_html=True)
    names = {f"{c} · {n}": c for c, n in lists["countries"]}
    st.pills("Countries", list(names), key="b_country", label_visibility="collapsed",
             on_change=pick, args=("b_country", lambda v: f"Top 10 companies in {_the(names[v])} by {what}"))
    st.markdown(f'<div class="group"><b>{t("by_sector")}</b><span class="mono">'
                f'{caps(t("companies_n", n=thousands(sum(n for _, n in lists["sectors"]))))}</span></div>',
                unsafe_allow_html=True)
    secs = {f"{s} · {n}": s for s, n in lists["sectors"]}
    st.pills("Sectors", list(secs), key="b_sector", label_visibility="collapsed",
             on_change=pick, args=("b_sector", lambda v: f"Top 10 {secs[v].lower()} companies by {what}"))
    st.markdown(f'<div class="group"><b>{t("economies")}</b><span class="mono">'
                f'{caps(t("indicators_n", n=len(lists["indicators"])))}</span></div>', unsafe_allow_html=True)
    st.pills("Indicators", lists["indicators"], key="b_ind", label_visibility="collapsed",
             on_change=pick, args=("b_ind", lambda v: f"{v} in Greece, the euro area and the United States since 2015"))


def _the(country: str) -> str:
    """'United States' -> 'the United States' in a sentence."""
    return f"the {country}" if country.startswith(("United", "Netherlands", "Czech", "Philippines", "Cayman",
                                                     "Bahamas", "Marshall", "British")) else country


def show_reply(reply, i: int, last: bool, animate: bool):
    if reply.kind == "busy":
        st.info(reply.text, icon=":material/hourglass_top:")
        return
    from agent import i18n
    from agent.agent import language as _lang_of
    # a Greek answer's numbers in Greek form (10,3%), whoever wrote the sentence (2026-11-29)
    text = i18n.digits(reply.text, _lang_of(getattr(reply, "question", "") or reply.text))
    # a dollar sign is text, never the start of a formula: "GDP (current US$), ... (current US$)" was set as maths
    # between the two (2026-12-04)
    text = text.replace("$", r"\$")
    if animate and not st.session_state.get("_no_typing"):
        st.write_stream(typed(text))
    else:
        st.markdown(text)
    if reply.kind == "ask_back" and reply.options:
        if last:
            if len(reply.options) == 1:
                chips([t("yes", x=reply.options[0]), t("no_other")], f"ask{i}", [reply.options[0], NO])
            else:
                chips(reply.options, f"ask{i}")
        return
    if reply.kind != "answer":
        return
    for j, a in enumerate(reply.answers):
        if len(reply.answers) > 1:
            st.markdown(f'<div class="part">{a.title}</div>', unsafe_allow_html=True)
        show_answer(a, f"{i}_{j}", reply)
    n_src = sum(len(a.sources) for a in reply.answers)
    from agent.agent import language as _lang
    if _lang(getattr(reply, "question", "") or reply.text) == "el":
        src = f" · {n_src} {'πηγή' if n_src == 1 else 'πηγές'}" if n_src else ""
        meta = f"Απάντηση σε {reply.seconds:.1f} δευτ.".replace(".", ",", 1) + src
    else:
        src = f" · {n_src} source{'s' if n_src != 1 else ''}" if n_src else ""
        meta = f"Answered in {reply.seconds:.1f} s{src}"
    st.markdown(f'<div class="mono meta">{caps(meta)}</div>', unsafe_allow_html=True)
    if last:
        from agent.suggest import follow_ups
        ag = agent()
        from agent.agent import language
        from agent.i18n import ui
        lang = language(getattr(reply, "question", "") or reply.text)
        nxt = follow_ups(reply, ag.names, ag.vals, lang)
        if reply.answers:                               # an answer can be interpreted on request (no new query)
            nxt = [ui("What does this mean?", lang)] + nxt
        if nxt:
            st.markdown(f'<div class="mono next">{caps(t("next"))}</div>', unsafe_allow_html=True)
            chips(nxt, f"next{i}")


def show_tiles(tiles):
    """The answer's key numbers (agent/compose.py): label in small capitals, the number, its change; only the arrow
    says up or down, the number keeps the ink colour."""
    if not tiles:
        return
    arrow = {1: "▲ ", -1: "▼ ", 0: ""}
    cells = "".join(f'<div class="tile"><div class="mono">{html.escape(caps(t.label))}</div><div class="v">{html.escape(t.value)}</div>'
                    + (f'<div class="c">{arrow[t.direction]}{html.escape(t.change)}</div>' if t.change else "") + "</div>"
                    for t in tiles)
    st.markdown(f'<div class="tiles">{cells}</div>', unsafe_allow_html=True)


def show_answer(a, key: str, reply):
    """One answer, composed for its question (agent/compose.py): the key numbers as tiles, then chart, table and
    sources as tabs in the order the composer chose; the notes underneath, quietly."""
    from agent.agent import language
    from agent.compose import layout
    from agent.i18n import ui
    ag = agent()
    lang = language(getattr(reply, "question", "") or reply.text)
    lay = layout(a, ag.vals, ag.names, lang)
    if getattr(reply, "lead", "") == "table" and not a.table.empty:
        lay.lead = "table"                              # the reader asked for the table first
    show_tiles(lay.tiles)
    order = {"chart": ["Chart", "Table"], "table": ["Table", "Chart"], "tiles": ["Table", "Chart"]}[lay.lead]
    have = {"Chart": a.chart is not None and lay.show_chart, "Table": not a.table.empty}
    names = [n for n in order if have[n]] + (["Sources"] if not a.sources.empty else [])
    from agent import i18n
    if not names:
        for n in a.notes:
            st.markdown(f'<div class="note">{i18n.note(n, lang)}</div>', unsafe_allow_html=True)
        return
    tabs = dict(zip(names, st.tabs([ui(n, lang) for n in names])))
    if "Chart" in tabs:
        import plotly.io as pio
        with tabs["Chart"]:
            # drawn light; chart_css() in the page's styles gives the dark colours when the theme is dark
            from agent.level2 import TEMPLATE as CUSTOM
            # a custom query (level 2) carries its own chart: it is never run again for a theme
            fig = a.chart if a.template == CUSTOM else pio.from_json(chart_json(a.template, json.dumps(a.params, default=str), "light"))
            fig = i18n.figure(fig, lang)                # Greek titles, axes and marks; decimal comma
            fig.update_layout(paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                              margin={"t": 56, "b": 16, "l": 16, "r": 24})
            # the margin grows to fit tick labels and axis titles (2026-11-30: a y-axis title was cut at the left)
            fig.update_xaxes(automargin=True)
            fig.update_yaxes(automargin=True)
            st.plotly_chart(fig, width="stretch", theme=None, key=f"chart{key}", config={"displaylogo": False})
    if "Table" in tabs:
        with tabs["Table"]:
            from agent.templates import TREND
            cfg = {"Link": st.column_config.LinkColumn("Link", display_text="open")} if "Link" in a.table else {}
            if TREND in a.table:                        # D95: a sparkline per row
                cfg[TREND] = st.column_config.LineChartColumn("Τάση 5ετίας" if lang == "el" else TREND, width="small")
            cfg = cfg or None
            shown = a.table
            if lang == "el":                            # Greek headers, and amounts and rates in Greek number form
                shown = a.table.copy()
                for c in shown.columns:
                    # text columns: 'object' in older pandas, a string dtype in pandas 3 (the check missed them all)
                    if not pd.api.types.is_numeric_dtype(shown[c]) and c not in ("Link", TREND):
                        shown[c] = shown[c].map(lambda v: (lambda w: i18n.greek_number(w) if isinstance(w, str) and
                                                any(ch.isdigit() for ch in w) and not w.isdigit() else w)
                                                (i18n.cell(v, lang)))
                shown = shown.rename(columns={c: i18n.header(c, lang) for c in shown.columns if c != TREND})
            st.dataframe(shown, hide_index=True, width="stretch", column_config=cfg)
    if "Sources" in tabs:
        with tabs["Sources"]:
            el = lang == "el"
            st.dataframe(a.sources, hide_index=True, width="stretch",
                         column_config={"url": st.column_config.LinkColumn(
                                            "Σύνδεσμος" if el else "Link",
                                            display_text="άνοιγμα της έκθεσης" if el else "open the report"),
                                        "company": "Εταιρεία" if el else "Company", "report": "Έκθεση" if el else "Report",
                                        "period_end": "Λήξη περιόδου" if el else "Period end",
                                        "filed": "Κατάθεση" if el else "Filed"})
    if a.notes:                                     # folded: the answer reads first, the method is one click away
        with st.expander(f"{t('notes')} · {len(a.notes)}"):
            for n in a.notes:
                st.markdown(f'<div class="note">{i18n.note(n, lang)}</div>', unsafe_allow_html=True)


SOURCE_NAMES = {   # a company ID's prefix: where its figures come from
    "CIK": ("SEC", "US annual reports (10-K) and foreign filers (20-F, 40-F)"),
    "LEI": ("ESEF / UKSEF", "European annual reports, through filings.xbrl.org and the national registers"),
    "EDINET": ("EDINET", "Japan: Nikkei 225 and TOPIX 100"),
    "DART": ("OpenDART", "Korea: KOSPI 200"),
}


def method_page():
    """Method (D112): how the numbers are made, as a page to read (it was a small pop-up)."""
    c = coverage()
    st.markdown(f'<div class="page"><h2>{t("method_title")}</h2><p>{t("method_intro")}</p></div>',
                unsafe_allow_html=True)
    if lang_ui() == "el":
        st.markdown(
            '<div class="method">'
            f"<h3>Από πού έρχονται τα στοιχεία</h3><p>Από τις ετήσιες οικονομικές καταστάσεις που υποβάλλουν οι "
            f"εταιρείες: στην αμερικανική SEC, στην ευρωπαϊκή μορφή ESEF και στις εποπτικές αρχές της Κορέας και της "
            f"Ιαπωνίας. Σήμερα καλύπτονται {thousands(c['companies'])} εταιρείες από {c['countries']} χώρες· η πιο "
            f"πρόσφατη κατάθεση είναι της {c['filed']:%d/%m/%Y}. Οι τιμές των μετοχών είναι από το Yahoo Finance.</p>"
            "<h3>Ποιος γράφει τι</h3><p>Τα νούμερα είναι πάντα αυτά που δημοσίευσε η ίδια η εταιρεία. Ένα γλωσσικό "
            "μοντέλο απλώς διαλέγει πώς θα απαντηθεί η ερώτηση και γράφει το σχόλιο, χωρίς να μπορεί να βάλει αριθμό "
            "που δεν υπάρχει στα στοιχεία.</p>"
            "<h3>Νομίσματα</h3><p>Χρησιμοποιούνται οι ισοτιμίες αναφοράς της ΕΚΤ και, για όσα νομίσματα δεν "
            "δημοσιεύει, του ΔΝΤ (για το δολάριο Ταϊβάν, της Fed). Τα αποτελέσματα και οι ταμειακές ροές μετατρέπονται "
            "με τη μέση ισοτιμία της χρήσης, ο ισολογισμός με την ισοτιμία στο κλείσιμό της και οι τιμές με την "
            "ισοτιμία της ημέρας. Δίπλα φαίνεται πάντα και το ποσό στο αρχικό νόμισμα.</p>"
            "<h3>Τι δεν κάνει</h3><p>Δεν κάνει προβλέψεις και δεν δίνει επενδυτικές συμβουλές. Γερμανικές, ελβετικές "
            "και ιρλανδικές εταιρείες υπάρχουν μόνο όσες υποβάλλουν στοιχεία στην SEC.</p></div>",
            unsafe_allow_html=True)
    else:
        rows = "".join(f'<tr><td>{SOURCE_NAMES.get(s, (s, ""))[0]}</td><td>{SOURCE_NAMES.get(s, (s, ""))[1]}</td>'
                       f'<td class="n">{n:,}</td><td class="n">FY{y0}</td></tr>' for s, n, y0 in c["by_source"])
        st.markdown(
            '<div class="method">'
            "<h3>Where the figures come from</h3>"
            f"<p>Annual reports as the companies filed them: {c['companies']:,} companies in {c['countries']} "
            f"countries, the latest filed on {c['filed']:%d %B %Y}. Share prices from Yahoo Finance; economic "
            "indicators from the World Bank and the IMF.</p>"
            '<table class="cover"><tr><th>Source</th><th>What it holds</th><th style="text-align:right">Companies</th>'
            f'<th style="text-align:right">From</th></tr>{rows}</table>'
            "<h3>How each figure is checked</h3>"
            "<p>Every balance sheet must add up; signs, scales and currencies are checked; cash flows are compared with "
            "the balance sheets and each report with Yahoo's figures. A company with an error or an unexplained "
            "warning is held back whole and keeps its last good figures; every fix is reviewed and recorded. A random "
            "sample of 400 published figures, read in the printed reports, found one wrong.</p>"
            "<h3>Who writes what</h3>"
            "<p>Every number is the company's own reported figure, computed by our code. A language model only chooses "
            "how to answer and writes the commentary, which may quote only numbers present in the data; when it "
            "cannot, you read our own plain sentence.</p>"
            "<h3>Currencies</h3>"
            "<p>ECB reference rates; for currencies the ECB does not publish, the IMF's (and the Federal Reserve's "
            "for the Taiwan dollar). Income and cash flows at the fiscal year's average rate, balance sheets at the "
            "year-end rate, prices at the day's rate. The reported amount is always shown beside.</p>"
            "<h3>Updates</h3>"
            "<p>Every weeknight the new filings and prices are read, only the companies with new figures are rebuilt, "
            "and every change is compared with the day before; nothing is published that does not pass.</p>"
            "<h3>Limits</h3>"
            "<p>No forecasts and no investment advice. German and Swiss companies, most Irish ones, and companies "
            "from mainland China and Hong Kong appear only where they file with the SEC.</p></div>",
            unsafe_allow_html=True)
    st.markdown(f'<div class="foot"><span class="note">{t("name", b=BRAND)}</span></div>', unsafe_allow_html=True)


def question_head(n: int, text: str):
    """A question as the heading of its report section (D112: not a chat bubble)."""
    st.markdown(f'<div class="mono">{caps("Question")} {n:02d}</div><div class="q">{html.escape(text)}</div>',
                unsafe_allow_html=True)


def thread(msgs: list, animate):
    """The questions asked so far, each a report section: its heading, then the answer under it."""
    n = 0
    for i, m in enumerate(msgs):
        if m["role"] != "user":
            continue
        n += 1
        with st.container(key=f"sec_{i}"):
            question_head(n, m["text"])
            if i + 1 < len(msgs) and msgs[i + 1]["role"] == "assistant":
                a = msgs[i + 1]
                if a.get("reply") is None:
                    st.markdown(a["text"])
                else:
                    show_reply(a["reply"], i + 1, last=i + 1 == len(msgs) - 1, animate=i + 1 == animate)
    if animate is not None and animate >= 1:
        # a new answer: bring its section to the top of the view (below the pinned bar), so it is read from its
        # start; only on the run that drew it, scrolling afterwards is never touched
        with st.container(key="tonew"):
            import streamlit.components.v1 as components
            components.html(
                "<script>const d = window.parent.document, k = 'st-key-sec_%d';"
                "const go = () => { const c = d.querySelector('[data-testid=stAppScrollToBottomContainer]'),"
                " m = d.querySelector('.' + k); if (!c || !m) return;"
                " const bar = d.querySelector('.st-key-topbar'), off = bar ? bar.getBoundingClientRect().height + 16 : 80;"
                " c.scrollTo({top: m.getBoundingClientRect().top - c.getBoundingClientRect().top + c.scrollTop - off}); };"
                "[60, 400, 1200, 2500].forEach(ms => setTimeout(go, ms));</script>" % (animate - 1), height=0)


def main():
    # each colour is light-dark(light, dark): the browser picks by the theme Streamlit is showing (the device's, or
    # Light / Dark chosen in Streamlit's menu), at once and without a rerun
    from agent.charts import chart_css
    st.markdown(CSS % {k: f"light-dark({PALETTE['light'][k]}, {PALETTE['dark'][k]})" for k in PALETTE["light"]}
                + f"<style>{chart_css()}</style>", unsafe_allow_html=True)
    st.session_state.setdefault("messages", [])
    st.session_state.setdefault("asked", 0)
    top_bar()
    if view() == "Browse":
        browse_page()
        return
    if view() == "Method":
        method_page()
        return
    msgs = st.session_state.messages
    animate = st.session_state.pop("animate", None)
    if not msgs:
        typed_q = home()                                # the question box on the home page itself
    else:
        thread(msgs, animate)
        typed_q = st.chat_input(t("ask", b=ASSISTANT), key="ask_bottom")     # pinned below the answers
    question = typed_q or st.session_state.pop("pending", None)
    if not question:
        return
    if st.session_state.asked >= MAX_QUESTIONS:
        st.warning(t("limit"))
        return
    if question == NO:
        st.session_state.messages.append({"role": "user", "text": t("no_other")})
        st.session_state.messages.append({"role": "assistant", "reply": None, "text": t("no_reply")})
        st.rerun()
    last = next((m["reply"] for m in reversed(st.session_state.messages) if m.get("reply") is not None), None)
    st.session_state.messages.append({"role": "user", "text": question})
    with st.container(key=f"sec_{len(st.session_state.messages) - 1}"):
        question_head(sum(m["role"] == "user" for m in st.session_state.messages), question)
        with st.spinner(t("thinking")):
            reply = agent().follow(question, last, currency=st.session_state.get("currency", "EUR"))
    st.session_state.asked += 1
    st.session_state.messages.append({"role": "assistant", "reply": reply, "text": reply.text})
    st.session_state.animate = len(st.session_state.messages) - 1
    st.rerun()                                   # draw the answers again, the new one last, with its chips


main()
