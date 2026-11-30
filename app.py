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
CARDS = [   # (title, question)
    ("Trends", "Apple's revenue and net margin since 2020"),
    ("Rankings", "Top 10 European companies by market value"),
    ("Comparisons", "Compare the revenue of Shell, BP and TotalEnergies in 2024"),
    ("Against peers", "How does Eurobank's return on equity compare with the other Greek banks?"),
    ("Screens", "European companies with a P/E below 12 and a dividend yield above 5% in 2024"),
    ("Sectors", "Total net income of Greek banks from 2021 to 2024"),
]
CARDS_EL = [   # the same examples in Greek (D84, 2026-11-28): the agent answers them in Greek
    # written as a Greek would ask, not translated (owner, 2026-11-29: the first version read unnaturally)
    ("Διαχρονικά", "Πώς κινήθηκαν τα έσοδα και το καθαρό περιθώριο της Apple από το 2020;"),
    ("Κατατάξεις", "Ποιες είναι οι 10 μεγαλύτερες εταιρείες της Ευρώπης σε κεφαλαιοποίηση;"),
    ("Συγκρίσεις", "Σύγκρινε τα έσοδα της Shell, της BP και της TotalEnergies το 2024"),
    ("Ανταγωνιστές", "Πού βρίσκεται η Eurobank σε απόδοση ιδίων κεφαλαίων σε σχέση με τις άλλες ελληνικές τράπεζες;"),
    ("Κριτήρια", "Ευρωπαϊκές εταιρείες με P/E κάτω από 12 και μερισματική απόδοση πάνω από 5% το 2024"),
    ("Κλάδοι", "Πόσα κέρδισαν συνολικά οι ελληνικές τράπεζες από το 2021 έως το 2024;"),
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
    "examples": ("Examples", "Δοκιμάστε"),
    "foot": ("For information only · not investment advice", "Μόνο για ενημέρωση · δεν αποτελεί επενδυτική συμβουλή"),
    "method": ("Method", "Μεθοδολογία"),
    "currency_help": ("Show amounts in this currency. Each figure is converted at the exchange rate of its own period.",
                      "Σε ποιο νόμισμα βλέπετε τα ποσά. Κάθε ποσό μετατρέπεται με την ισοτιμία της περιόδου στην οποία "
                      "αναφέρεται."),
    "new_chat": ("New chat", "Νέα συζήτηση"),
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
  --mono: 'JetBrains Mono', ui-monospace, monospace; }
.stApp, .stApp p, .stApp li, .stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp textarea, .stApp button p,
.hero, .hero .title, .brand, .note, .part { font-family: 'Inter', system-ui, sans-serif; }
.block-container { max-width: 840px; padding-top: .6rem; padding-bottom: 2.5rem; }
/* Streamlit's header is invisible but lies over the page: let clicks through, except on its own buttons */
header[data-testid="stHeader"] { background: transparent; pointer-events: none; }
header[data-testid="stHeader"] * { pointer-events: none; }
header[data-testid="stHeader"] button, header[data-testid="stHeader"] a { pointer-events: auto; }
.mono { font-family: var(--mono); font-size: .72rem; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
/* the top bar */
.mark rect { fill: var(--ink); } .mark polyline { stroke: var(--bg); } .mark circle { fill: var(--bg); }
.brand { display: flex; align-items: center; gap: .55rem; height: 2.4rem; }
.brand b { font-size: 1.05rem; font-weight: 600; letter-spacing: -.02em; color: var(--ink); }
[data-testid="stLayoutWrapper"]:has(> .st-key-topbar) { position: sticky; top: 0; z-index: 1000; background: var(--bg); }
.st-key-topbar { border-bottom: 1px solid var(--line); padding: .6rem 0; }
.st-key-newchat button p { color: var(--bg) !important; }
.st-key-totop, .st-key-tonew { display: none; }
.st-key-method button { border: 0 !important; background: transparent !important; min-height: 2.15rem; padding: 0 .4rem; }
.st-key-method button p { font-size: .85rem; color: var(--muted); white-space: nowrap; }
/* EN | ΕΛ: one small pill pair side by side, never stacked */
.st-key-uilang [data-testid="stButtonGroup"], .st-key-uilang [data-testid="stButtonGroup"] > div { flex-wrap: nowrap !important; }
.st-key-uilang [data-testid="stButtonGroup"] button { padding: .1rem .55rem !important; min-height: 2.15rem; }
.st-key-method button:hover p { color: var(--ink); }
.st-key-method button [data-testid="stIconMaterial"] { display: none; }
/* the Method panel is drawn outside the app, where the page's theme cannot be read (light-dark() would always pick
   the light colour): its colours come from the panel's own text colour, which Streamlit sets for the theme */
[data-testid="stPopoverBody"] { max-width: 440px; border: 1px solid color-mix(in srgb, currentColor 12%%, transparent);
  border-radius: 12px; }
[data-testid="stPopoverBody"] p { font-size: .86rem; line-height: 1.55; color: color-mix(in srgb, currentColor 82%%, transparent);
  font-family: 'Inter', system-ui, sans-serif; }
[data-testid="stPopoverBody"] .note { color: color-mix(in srgb, currentColor 60%%, transparent); }
.st-key-currency [data-baseweb="select"] > div { background: transparent; border: 1px solid var(--line);
  border-radius: 999px; min-height: 2.15rem; font-size: .85rem; }
.st-key-newchat button { border-radius: 999px; min-height: 2.15rem; font-size: .85rem; }
/* messages: the analyst on the page, the reader in a soft bubble on the right; no avatars */
[data-testid^="stChatMessageAvatar"], [data-testid="stChatMessage"] > [data-testid="stIconMaterial"] { display: none; }
[data-testid="stChatMessage"] { background: transparent; padding: .5rem 0; gap: 0; }
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) { justify-content: flex-end; margin-top: 1rem; }
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stChatMessageContent"] {
  background: var(--soft); border-radius: 16px; padding: .55rem 1rem;
  width: fit-content; max-width: 78%%; flex: 0 1 auto; margin-left: auto !important; margin-right: 0 !important; }
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stMarkdown"],
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stMarkdownContainer"] {
  margin: 0 !important; }
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stMarkdownContainer"] p {
  margin: 0; line-height: 1.5; }
[data-testid="stChatMessage"]:not(:has([data-testid="stChatMessageAvatarUser"])) [data-testid="stMarkdown"] > [data-testid="stMarkdownContainer"] > p {
  font-size: 1rem; line-height: 1.68; color: var(--ink); }
/* the answer's parts */
[data-testid="stPlotlyChart"], [data-testid="stDataFrame"] { border: 1px solid var(--line); border-radius: 10px;
  overflow: hidden; }
[data-testid="stDataFrame"] { padding: .2rem; }
.stTabs [data-baseweb="tab-list"] { gap: .1rem; border-bottom: 1px solid var(--line); }
.stTabs [data-baseweb="tab"] { padding: .3rem .7rem; }
.stTabs [data-baseweb="tab"] p { font-size: .84rem; }
.stTabs [data-baseweb="tab-border"] { display: none; }
.note { color: var(--muted); font-size: .8rem; line-height: 1.45; margin: .15rem 0; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 0; margin: .9rem 0 .6rem;
  border-top: 1px solid var(--line); border-bottom: 1px solid var(--line); }
.tile { padding: .7rem .9rem .75rem 0; border-right: 1px solid var(--line); }
.tile:last-child { border-right: 0; }
.tile + .tile { padding-left: .9rem; }
.tile .v { font-family: 'Inter', system-ui, sans-serif; font-size: 1.35rem; font-weight: 600; letter-spacing: -.02em;
  color: var(--ink); line-height: 1.25; margin-top: .2rem; font-variant-numeric: tabular-nums; }
.tile .c { font-size: .78rem; color: var(--ink2); margin-top: .15rem; font-variant-numeric: tabular-nums; }
@media (max-width: 640px) { .tile { border-right: 0; border-bottom: 1px solid var(--line); padding-left: 0 !important; }
  .tile:last-child { border-bottom: 0; } }
.meta { margin: .55rem 0 .15rem; }
.part { font-weight: 600; font-size: .95rem; letter-spacing: -.01em; margin: 1rem 0 .2rem; }
[data-testid="stButtonGroup"] button { border-radius: 999px !important; border-color: var(--line) !important;
  background: transparent !important; }
[data-testid="stButtonGroup"] button p { font-size: .82rem; color: var(--ink2); }
[data-testid="stButtonGroup"] button:hover { border-color: var(--ink) !important; }
[data-testid="stChatInput"] { border-radius: 18px !important; border: 1px solid var(--line) !important; }
[data-testid="stChatInput"] textarea { font-size: .97rem; }
/* the landing page */
.hero { margin: 4.5vh 0 2rem; }
.hero .mono { margin-bottom: 1.1rem; }
.hero .title { font-size: 3rem; font-weight: 600; letter-spacing: -.045em; line-height: 1.04; margin: 0 0 1.1rem;
  color: var(--ink); }
.hero .title span { color: var(--muted); }
.hero p { color: var(--ink2); font-size: 1rem; line-height: 1.6; margin: 0; max-width: 560px; }
.st-key-cards { gap: 0; }
.st-key-cards .mono { padding-bottom: .7rem; }
[class*="st-key-card_"] button { width: 100%%; justify-content: flex-start; text-align: left; min-height: auto;
  border: 0; border-top: 1px solid var(--line); border-radius: 0; padding: .68rem 2rem .68rem .1rem;
  background: transparent; position: relative; }
.st-key-card_5 button { border-bottom: 1px solid var(--line); }
[class*="st-key-card_"] button:hover { background: var(--soft); color: var(--ink); }
[class*="st-key-card_"] button > div, [class*="st-key-card_"] button span,
[class*="st-key-card_"] button [data-testid="stMarkdownContainer"] { width: 100%%; justify-content: flex-start;
  text-align: left; }
[class*="st-key-card_"] button::after { content: "\\2197"; position: absolute; right: .6rem; color: var(--muted);
  font-size: .95rem; }
[class*="st-key-card_"] button:hover::after { color: var(--ink); }
[class*="st-key-card_"] button p { font-size: .95rem; line-height: 1.4; color: var(--ink); }
[class*="st-key-card_"] button code { font-family: var(--mono); font-size: .72rem; color: var(--muted);
  background: none; padding: 0; margin-right: 1.1rem; }
[class*="st-key-card_"] button strong { font-weight: 400; color: var(--muted); }
/* number, label, question in three columns: a long label (Greek "Έναντι ομοειδών") or a long question never runs
   under the other column */
[class*="st-key-card_"] button p { display: grid; grid-template-columns: 2.2rem 9.6rem 1fr; align-items: baseline; }
[class*="st-key-card_"] button code { margin-right: 0; }
.foot { margin-top: 1.4rem; }
@media (max-width: 640px) {
  .hero { margin-top: 3vh; } .hero .title { font-size: 2.2rem; }
  /* the number and label on one line, the question below */
  [class*="st-key-card_"] button p { display: block; }
  [class*="st-key-card_"] button code { margin-right: .8rem; }
  [class*="st-key-card_"] button strong::after { content: ""; display: block; }
  /* the top bar in two rows: brand and New chat; then language, Method and currency */
  .st-key-topbar [data-testid="stHorizontalBlock"] { flex-wrap: wrap; gap: .5rem; row-gap: .45rem; }
  .st-key-topbar [data-testid="stColumn"] { min-width: 0 !important; width: auto !important; flex: 0 0 auto !important; order: 2; }
  .st-key-topbar [data-testid="stColumn"]:first-child { flex: 1 1 calc(100%% - 9rem) !important; order: 0; }
  .st-key-topbar [data-testid="stColumn"]:last-child { flex: 0 0 8rem !important; order: 1; }
  .st-key-topbar [data-testid="stColumn"]:nth-child(4) { flex: 0 0 5.6rem !important; }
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
    n, k, y = con.execute("""SELECT count(*), count(DISTINCT country), max(last_year) FROM companies
                             WHERE company_id = canonical_id""").fetchone()
    filed = con.execute("SELECT max(filed) FROM filings").fetchone()[0]
    return {"companies": n, "countries": k, "year": y, "filed": filed}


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


def top_bar():
    with st.container(key="topbar"):
        left, lang, method, mid, right = st.columns([3.9, 1.0, 0.95, 1.2, 1.45], vertical_alignment="center")
        left.markdown(f'<div class="brand">{MARK}<b>{BRAND}</b></div>', unsafe_allow_html=True)
        from agent import agent as _ag
        if _ag.GREEK:                                    # the EN | ΕΛ switch only when Greek is on
            with lang.container(key="uilang"):
                st.segmented_control("Language", ["EN", "ΕΛ"], key="ui_lang", default="EN", label_visibility="collapsed")
        with method.container(key="method"):
            with st.popover(t("method"), width="stretch"):
                methodology()
        mid.selectbox("Currency", CURRENCIES, key="currency", label_visibility="collapsed", help=t("currency_help"))
        if right.button(t("new_chat"), key="newchat", type="primary", width="stretch"):
            st.session_state.messages = []
            st.rerun()


def landing():
    c = coverage()
    head, tail = t("tagline").split(", ", 1)
    st.markdown(f'<div class="hero"><div class="mono">{caps(t("coverage", n=thousands(c["companies"]), k=c["countries"], y=c["year"]))}'
                f'</div><div class="title">{head},<br><span>{tail}</span></div><p>{t("intro")}</p></div>',
                unsafe_allow_html=True)
    with st.container(key="cards"):
        st.markdown(f'<div class="mono">{caps(t("examples"))}</div>', unsafe_allow_html=True)
        for i, (title, q) in enumerate(CARDS_EL if lang_ui() == "el" else CARDS):
            if st.button(f"`{i + 1:02d}` **{title}** {q}", key=f"card_{i}", width="stretch"):
                st.session_state.pending = q
                st.rerun()
    st.markdown(f'<div class="mono foot">{caps(t("foot"))}</div>', unsafe_allow_html=True)
    with st.container(key="totop"):     # the chat view keeps the bottom in sight; the landing opens at its top
        import streamlit.components.v1 as components
        components.html("<script>const c = window.parent.document.querySelector("
                        "'[data-testid=stAppScrollToBottomContainer]'); if (c) { [50, 300, 900].forEach("
                        "ms => setTimeout(() => c.scrollTo(0, 0), ms)); }</script>", height=0)


def show_reply(reply, i: int, last: bool, animate: bool):
    if reply.kind == "busy":
        st.info(reply.text, icon=":material/hourglass_top:")
        return
    from agent import i18n
    from agent.agent import language as _lang_of
    # a Greek answer's numbers in Greek form (10,3%), whoever wrote the sentence (2026-11-29)
    text = i18n.digits(reply.text, _lang_of(getattr(reply, "question", "") or reply.text))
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
    for n in a.notes:
        st.markdown(f'<div class="note">{i18n.note(n, lang)}</div>', unsafe_allow_html=True)


def methodology():
    """Where the numbers come from: one click away from the top bar, on every screen."""
    c = coverage()
    st.markdown(f'<div class="mono" style="margin-bottom:.6rem">{caps(t("method"))}</div>', unsafe_allow_html=True)
    if lang_ui() == "el":
        st.markdown(
            f"**Από πού έρχονται τα στοιχεία.** Από τις ετήσιες οικονομικές καταστάσεις που υποβάλλουν οι εταιρείες: "
            f"στην αμερικανική SEC, στην ευρωπαϊκή μορφή ESEF και στις εποπτικές αρχές της Κορέας και της Ιαπωνίας. "
            f"Σήμερα καλύπτονται {thousands(c['companies'])} εταιρείες από {c['countries']} χώρες· η πιο πρόσφατη "
            f"κατάθεση είναι της {c['filed']:%d/%m/%Y}. Οι τιμές των μετοχών είναι από το Yahoo Finance.\n\n"
            "**Ποιος γράφει τι.** Τα νούμερα είναι πάντα αυτά που δημοσίευσε η ίδια η εταιρεία. Ένα γλωσσικό μοντέλο "
            "απλώς διαλέγει πώς θα απαντηθεί η ερώτηση και γράφει το σχόλιο, χωρίς να μπορεί να βάλει αριθμό που δεν "
            "υπάρχει στα στοιχεία.\n\n"
            "**Νομίσματα.** Χρησιμοποιούνται οι ισοτιμίες αναφοράς της ΕΚΤ και, για όσα νομίσματα δεν δημοσιεύει, του "
            "ΔΝΤ (για το δολάριο Ταϊβάν, της Fed). Τα αποτελέσματα και οι ταμειακές ροές μετατρέπονται με τη μέση "
            "ισοτιμία της χρήσης, ο ισολογισμός με την ισοτιμία στο κλείσιμό της και οι τιμές με την ισοτιμία της ημέρας. "
            "Δίπλα φαίνεται πάντα και το ποσό στο αρχικό νόμισμα.\n\n"
            "**Τι δεν κάνει.** Δεν κάνει προβλέψεις και δεν δίνει επενδυτικές συμβουλές. Γερμανικές, ελβετικές και "
            "ιρλανδικές εταιρείες υπάρχουν μόνο όσες υποβάλλουν στοιχεία στην SEC.")
    else:
        st.markdown(
            f"**Data.** Annual reports filed with the SEC (US and foreign filers), in the European ESEF format and with "
            f"Korea's and Japan's regulators: {c['companies']:,} companies in {c['countries']} countries, latest filing "
            f"{c['filed']:%d %b %Y}. Share prices from Yahoo Finance; economic indicators from the World Bank and the "
            f"IMF.\n\n"
            "**Numbers.** Every figure is the company's own reported figure; a language model only chooses how to "
            "answer and writes the commentary, which may quote only numbers present in the data.\n\n"
            "**Currencies.** ECB reference rates; for currencies the ECB does not publish, the IMF's rates (and the "
            "Federal Reserve's for the Taiwan dollar). Income and cash flows at the fiscal-year average, balance sheets "
            "at the year-end rate, prices at the day's rate. Reported values are always shown beside.\n\n"
            "**Limits.** No forecasts and no investment advice. German and Swiss companies, most Irish ones, and "
            "companies from mainland China and Hong Kong appear only where they file with the SEC.")
    st.markdown(f'<div class="note" style="margin-top:.4rem">{t("name", b=BRAND)}</div>', unsafe_allow_html=True)


def main():
    # each colour is light-dark(light, dark): the browser picks by the theme Streamlit is showing (the device's, or
    # Light / Dark chosen in Streamlit's menu), at once and without a rerun
    from agent.charts import chart_css
    st.markdown(CSS % {k: f"light-dark({PALETTE['light'][k]}, {PALETTE['dark'][k]})" for k in PALETTE["light"]}
                + f"<style>{chart_css()}</style>", unsafe_allow_html=True)
    st.session_state.setdefault("messages", [])
    st.session_state.setdefault("asked", 0)
    top_bar()
    msgs = st.session_state.messages
    if not msgs:
        landing()
    animate = st.session_state.pop("animate", None)
    for i, m in enumerate(msgs):
        avatar = ":material/bar_chart:" if m["role"] == "assistant" else None
        with st.chat_message(m["role"], avatar=avatar):
            if m["role"] == "user" or m.get("reply") is None:
                st.markdown(m["text"])
            else:
                show_reply(m["reply"], i, last=i == len(msgs) - 1, animate=i == animate)
    if animate is not None and animate >= 1:
        # a new answer: bring its question to the top of the view (below the pinned bar), so the answer is read from
        # its start; the page otherwise stays where it was and the answer appears out of sight below (2026-11-22).
        # Only on the run that drew the new answer: scrolling afterwards is never touched.
        with st.container(key="tonew"):
            import streamlit.components.v1 as components
            components.html(
                "<script>const d = window.parent.document, i = %d;"
                "const go = () => { const c = d.querySelector('[data-testid=stAppScrollToBottomContainer]'),"
                " m = d.querySelectorAll('[data-testid=stChatMessage]')[i]; if (!c || !m) return;"
                " const bar = d.querySelector('.st-key-topbar'), off = bar ? bar.getBoundingClientRect().height + 16 : 80;"
                " c.scrollTo({top: m.getBoundingClientRect().top - c.getBoundingClientRect().top + c.scrollTop - off}); };"
                "[60, 400].forEach(ms => setTimeout(go, ms));</script>" % (animate - 1), height=0)
    question = st.chat_input(t("ask", b=ASSISTANT)) or st.session_state.pop("pending", None)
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
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant", avatar=":material/bar_chart:"):
        with st.spinner(t("thinking")):
            reply = agent().follow(question, last, currency=st.session_state.get("currency", "EUR"))
    st.session_state.asked += 1
    st.session_state.messages.append({"role": "assistant", "reply": reply, "text": reply.text})
    st.session_state.animate = len(st.session_state.messages) - 1
    st.rerun()                                   # draw the conversation again, the new answer last, with its chips


main()
