"""Mimir: ask about listed companies' financials and get the answer with its chart, table and sources (agent
step 7).

    streamlit run app.py

The data come from the serving database (data/serving.duckdb); the model only routes the question and writes the
commentary under a number check (agent/agent.py). Every number is computed by our code.

The look: monochrome and type-led (ink on off-white, the inverse in dark), hairlines instead of boxes, small mono
labels; colour only inside charts, where it tells series apart.
"""

import json
import re
import time

import streamlit as st

BRAND = "Mimir"             # the only place the name is written (page title, top bar, input, method)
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
MARK = """<svg class="mark" width="26" height="26" viewBox="0 0 26 26" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
<rect width="26" height="26" rx="7"/><polyline points="6,17.5 10.5,12.5 14,15 20,8" fill="none" stroke-width="2.2"
stroke-linecap="round" stroke-linejoin="round"/><circle cx="20" cy="8" r="1.7"/></svg>"""
PALETTE = {   # the same tokens as .streamlit/config.toml
    "light": {"bg": "#fbfbfa", "ink": "#0b0b0b", "ink2": "#4f4e4a", "muted": "#74736e", "line": "rgba(11,11,11,.10)",
              "soft": "#f1f1ef"},
    "dark": {"bg": "#0d0d0d", "ink": "#ededea", "ink2": "#bdbcb6", "muted": "#8f8e88", "line": "rgba(237,237,234,.12)",
             "soft": "#1a1a19"},
}

# The light / dark button. Streamlit has no call to set the theme, and a reload would lose the conversation. Its
# frontend follows the system theme live: on the window's 'afterprint' event it reads matchMedia again. So the page's
# matchMedia answers with the reader's choice and the event is fired: Streamlit switches its own theme, widgets and all.
# If a Streamlit release changes this, the button still switches our palette and charts; the app keeps working.
THEME_JS = """<script>
const P = window.parent, want = "%s";
if (!P.__readerMatch) P.__readerMatch = P.matchMedia.bind(P);
P.__readerMode = want;
P.matchMedia = q => {
  const real = P.__readerMatch(q);
  if (!/prefers-color-scheme/.test(q)) return real;
  const dark = P.__readerMode === "dark";
  return {matches: /dark/.test(q) ? dark : !dark, media: q, onchange: null,
          addEventListener: (...a) => real.addEventListener(...a), removeEventListener: (...a) => real.removeEventListener(...a),
          addListener: (...a) => real.addListener(...a), removeListener: (...a) => real.removeListener(...a),
          dispatchEvent: e => real.dispatchEvent(e)};
};
P.dispatchEvent(new Event("afterprint"));
</script>"""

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
.st-key-totop, .st-key-themejs { display: none; }
.st-key-mode_btn button { border: 0 !important; background: transparent !important; min-height: 2.15rem; padding: 0 .3rem; }
.st-key-mode_btn button [data-testid="stIconMaterial"] { color: var(--muted); }
.st-key-mode_btn button:hover [data-testid="stIconMaterial"] { color: var(--ink); }
.st-key-method button { border: 0 !important; background: transparent !important; min-height: 2.15rem; padding: 0 .4rem; }
.st-key-method button p { font-size: .85rem; color: var(--muted); }
.st-key-method button:hover p { color: var(--ink); }
.st-key-method button [data-testid="stIconMaterial"] { display: none; }
[data-testid="stPopoverBody"] { max-width: 440px; border: 1px solid var(--line); border-radius: 12px; }
[data-testid="stPopoverBody"] p { font-size: .86rem; line-height: 1.55; color: var(--ink2);
  font-family: 'Inter', system-ui, sans-serif; }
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
[class*="st-key-card_"] button strong { display: inline-block; min-width: 8.2rem; font-weight: 400; color: var(--muted); }
.foot { margin-top: 1.4rem; }
@media (max-width: 640px) {
  .hero { margin-top: 3vh; } .hero .title { font-size: 2.2rem; }
  [class*="st-key-card_"] button strong { display: block; min-width: 0; }
  .st-key-topbar [data-testid="stHorizontalBlock"] { flex-wrap: nowrap; gap: .5rem; }
  .st-key-topbar [data-testid="stColumn"] { min-width: 0 !important; width: auto !important; flex: 0 0 5.6rem !important; }
  .st-key-topbar [data-testid="stColumn"]:nth-child(2), .st-key-topbar [data-testid="stColumn"]:nth-child(4) {
    flex: 0 0 auto !important; }
  .st-key-topbar [data-testid="stColumn"]:first-child { flex: 1 1 auto !important; }
}
</style>
"""


@st.cache_resource(show_spinner="Loading the data...")
def load_agent():
    from agent.agent import Agent
    from agent.data import connect
    return Agent(connect())


def agent():
    return st.session_state.get("_agent") or load_agent()     # tests put a scripted agent here


def theme() -> str:
    """The reader's choice (the button, kept in the URL as ?theme=), else the browser's."""
    if st.session_state.get("mode") in ("light", "dark"):
        return st.session_state.mode
    try:
        return "dark" if st.context.theme.type == "dark" else "light"
    except Exception:                                          # noqa: BLE001 - older or headless: light
        return "light"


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
        left, method, mid, mode, right = st.columns([4.25, 0.9, 1.25, 0.45, 1.35], vertical_alignment="center")
        left.markdown(f'<div class="brand">{MARK}<b>{BRAND}</b></div>', unsafe_allow_html=True)
        with method.container(key="method"):
            with st.popover("Method", width="stretch"):
                methodology()
        mid.selectbox("Currency", CURRENCIES, key="currency", label_visibility="collapsed",
                      help="The currency answers are shown in; each figure is converted at the rate of its own period.")
        dark = theme() == "dark"
        mode.button("", icon=":material/light_mode:" if dark else ":material/dark_mode:", key="mode_btn",
                    help="Light mode" if dark else "Dark mode", on_click=flip_theme)
        if right.button("New chat", key="newchat", type="primary", width="stretch"):
            st.session_state.messages = []
            st.rerun()


def flip_theme():
    st.session_state.mode = "light" if theme() == "dark" else "dark"
    st.query_params["theme"] = st.session_state.mode           # a reload or a shared link keeps the choice


def landing():
    c = coverage()
    head, tail = TAGLINE.split(", ", 1)
    st.markdown(f'<div class="hero"><div class="mono">{c["companies"]:,} companies · {c["countries"]} countries · '
                f'filings to FY{c["year"]} · EN / ΕΛ</div><div class="title">{head},<br><span>{tail}</span></div>'
                '<p>Results, ratios, peers and valuations of listed companies in Europe and North America, in '
                'English or Greek. Every figure comes with its source.</p></div>',
                unsafe_allow_html=True)
    with st.container(key="cards"):
        st.markdown('<div class="mono">Examples</div>', unsafe_allow_html=True)
        for i, (title, q) in enumerate(CARDS):
            if st.button(f"`{i + 1:02d}` **{title}** {q}", key=f"card_{i}", width="stretch"):
                st.session_state.pending = q
                st.rerun()
    st.markdown('<div class="mono foot">For information only · not investment advice</div>', unsafe_allow_html=True)
    with st.container(key="totop"):     # the chat view keeps the bottom in sight; the landing opens at its top
        import streamlit.components.v1 as components
        components.html("<script>const c = window.parent.document.querySelector("
                        "'[data-testid=stAppScrollToBottomContainer]'); if (c) { [50, 300, 900].forEach("
                        "ms => setTimeout(() => c.scrollTo(0, 0), ms)); }</script>", height=0)


def show_reply(reply, i: int, last: bool, animate: bool):
    if reply.kind == "busy":
        st.info(reply.text, icon=":material/hourglass_top:")
        return
    if animate and not st.session_state.get("_no_typing"):
        st.write_stream(typed(reply.text))
    else:
        st.markdown(reply.text)
    if reply.kind == "ask_back" and reply.options:
        if last:
            if len(reply.options) == 1:
                chips([f"Yes, {reply.options[0]}", "No, another company"], f"ask{i}", [reply.options[0], NO])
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
    src = f" · {n_src} source{'s' if n_src != 1 else ''}" if n_src else ""
    st.markdown(f'<div class="mono meta">Answered in {reply.seconds:.1f} s{src}</div>', unsafe_allow_html=True)
    if last:
        from agent.suggest import follow_ups
        ag = agent()
        nxt = follow_ups(reply, ag.names, ag.vals)
        if reply.answers:                               # an answer can be interpreted on request (no new query)
            nxt = ["What does this mean?"] + nxt
        if nxt:
            chips(nxt, f"next{i}")


def show_answer(a, key: str, reply):
    """One answer: chart, table and sources, as tabs; the notes underneath, quietly."""
    names = (["Chart"] if a.chart is not None else []) + (["Table"] if not a.table.empty else []) + \
        (["Sources"] if not a.sources.empty else [])
    if not names:
        return
    tabs = dict(zip(names, st.tabs(names)))
    if "Chart" in tabs:
        import plotly.io as pio
        with tabs["Chart"]:
            fig = pio.from_json(chart_json(a.template, json.dumps(a.params, default=str), theme()))
            fig.update_layout(paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                              margin={"t": 56, "b": 16, "l": 16, "r": 24})
            st.plotly_chart(fig, width="stretch", theme=None, key=f"chart{key}", config={"displaylogo": False})
    if "Table" in tabs:
        with tabs["Table"]:
            cfg = {"Link": st.column_config.LinkColumn("Link", display_text="open")} if "Link" in a.table else None
            st.dataframe(a.table, hide_index=True, width="stretch", column_config=cfg)
    if "Sources" in tabs:
        with tabs["Sources"]:
            st.dataframe(a.sources, hide_index=True, width="stretch",
                         column_config={"url": st.column_config.LinkColumn("Link", display_text="open the report"),
                                        "company": "Company", "report": "Report", "period_end": "Period end",
                                        "filed": "Filed"})
    for n in a.notes:
        st.markdown(f'<div class="note">{n}</div>', unsafe_allow_html=True)


def methodology():
    """Where the numbers come from: one click away from the top bar, on every screen."""
    c = coverage()
    st.markdown('<div class="mono" style="margin-bottom:.6rem">Method</div>', unsafe_allow_html=True)
    st.markdown(
        f"**Data.** Annual reports filed with the SEC (US and foreign filers) and in the European ESEF format: "
        f"{c['companies']:,} companies in {c['countries']} countries, latest filing {c['filed']:%d %b %Y}. "
        "Share prices from Yahoo Finance.\n\n"
        "**Numbers.** Every figure is the company's own reported figure; a language model only chooses how to "
        "answer and writes the commentary, which may quote only numbers present in the data.\n\n"
        "**Currencies.** ECB reference rates: income and cash flows at the fiscal-year average, balance sheets "
        "at the year-end rate, prices at the day's rate. Reported values are always shown beside.\n\n"
        "**Limits.** No forecasts, no investment advice; German, Swiss and Irish companies only where they file "
        "with the SEC.")
    st.markdown(f'<div class="note" style="margin-top:.4rem">{BRAND}: in Norse myth, the keeper of the well of '
                'knowledge. Here the well is the companies\' own filings.</div>', unsafe_allow_html=True)


def main():
    if "mode" not in st.session_state:
        st.session_state.mode = st.query_params.get("theme") if st.query_params.get("theme") in ("light", "dark") else None
    st.markdown(CSS % PALETTE[theme()], unsafe_allow_html=True)
    if st.session_state.mode:
        with st.container(key="themejs"):
            import streamlit.components.v1 as components
            components.html(THEME_JS % st.session_state.mode, height=0)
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
    question = st.chat_input(f"Ask {BRAND} about a company, a country or a sector") or st.session_state.pop("pending", None)
    if not question:
        return
    if st.session_state.asked >= MAX_QUESTIONS:
        st.warning("This session has reached its question limit. Please start a new session later.")
        return
    if question == NO:
        st.session_state.messages.append({"role": "user", "text": "No, another company"})
        st.session_state.messages.append({"role": "assistant", "reply": None,
                                          "text": "Then that company is not in the data I hold. Ask which companies I cover "
                                                  "for a country or sector, or try its full name."})
        st.rerun()
    last = next((m["reply"] for m in reversed(st.session_state.messages) if m.get("reply") is not None), None)
    st.session_state.messages.append({"role": "user", "text": question})
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant", avatar=":material/bar_chart:"):
        with st.spinner("Analysing the filings..."):
            reply = agent().follow(question, last, currency=st.session_state.get("currency", "EUR"))
    st.session_state.asked += 1
    st.session_state.messages.append({"role": "assistant", "reply": reply, "text": reply.text})
    st.session_state.animate = len(st.session_state.messages) - 1
    st.rerun()                                   # draw the conversation again, the new answer last, with its chips


main()
