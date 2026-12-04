"""The agent (agent step 6, D63, D71): a question in, an answer out, in the fewest model calls.

  1. our code resolves the companies, countries, sectors (agent/entities.py); an ambiguous name is asked back
     here, with no model call
  2. our code narrows the templates by the companies named (catalog.candidates)
  3. the router (gpt-oss-120b) picks: a template with parameters, SQL, ask back or decline - one call
  4. our code validates; on a problem the router gets one retry with the problems named, then we ask back
  5. the template runs (fixed SQL, fixed chart); a template with nothing to show becomes a plain "no data" answer
  6. the writer (gpt-oss-20b) only where a sentence adds something; every number it writes must be in the table,
     else the template's own sentence stands

A "sql" route (no template fits) goes to level 2 (agent/level2.py, step 8, D79): one more call writes a query over
four curated tables, which our code checks, runs under locks and turns into an answer; failing twice, we ask back.
"""

import json
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date

import duckdb

from agent import level2
from agent.catalog import TEMPLATES, ParamError, Values, candidates
from agent.entities import Resolver
from agent.insights import facts
from agent.llm import ROUTER, WRITER, Busy, Groq, Unreachable
from agent.prompt import parse_reply, system_prompt, user_message
from agent.templates import Answer, run

ROUTER_TOKENS = 400        # the reply's reserved length: counted against the minute's budget up front
WRITER_TOKENS = 600         # the answer and 2-3 sentences of interpretation (reasoning included)
MAX_PLANS = 3              # one question asking for several things: at most three answers
WRITE = {"metric_trend", "compare_companies", "ratio_trend", "group_trend", "growth_compare", "peer_benchmark",
         "price_history", "ranking", "valuation", "company_snapshot", "screen", "peer_scatter", "coverage",
         "filing_source", "macro_trend", "company_vs_macro", level2.TEMPLATE}   # every answer: a claim may need correcting
GREEK_LETTERS = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")
# phase 5b step 6 (D92): the shape of the note by the kind of question - what leads, what follows
SHAPES = {
    "metric_trend": "Lead with where the figure ended and how far it moved; then the turning point or the strongest and "
                    "weakest year the observations name; then what moved it if a bridge is given (sales or margin).",
    "ratio_trend": "Lead with the latest level and its change in percentage points; then the direction over the years; "
                   "with several companies, the gap between the highest and the lowest; with a DuPont split, the part that "
                   "moved it.",
    "compare_companies": "Lead with the gap: who leads and by how much (times or percent); then how each changed over the "
                         "years shown.",
    "growth_compare": "Lead with the fastest and the slowest and the gap between them; then whether the leader's lead comes "
                      "from one strong year or every year.",
    "ranking": "Lead with what separates the top from the rest (the leader's size against the next, or the top 3's share); "
               "name at most three companies.",
    "screen": "Lead with how many companies pass and which stand out on the first measure; no list of every name.",
    "peer_benchmark": "Lead with where the company stands: its rank and its distance from the peers' median.",
    "group_trend": "Lead with the group's change over the period; then its turning point if the observations name one.",
    "price_history": "Lead with the return over the period; then the deepest fall from a high, or who did best and worst.",
    "valuation": "Lead with the multiples and how they differ between the companies or from the company's own years; never "
                 "call any of them high, low, cheap or expensive as a verdict.",
    "company_snapshot": "Lead with the size (revenue, profit) and the margin; then the balance sheet's shape (equity to "
                        "assets) and the cash flow if given.",
    "macro_trend": "Lead with the latest year's figure and its change since the first year shown, in percentage points for "
                   "rates; then the lowest and highest years the observations name; with several areas, which is highest.",
    "company_vs_macro": "State the company's figure and the economy's side by side, then how often they moved together as the "
                        "observations count it; never say one drove, caused or explains the other.",
    level2.TEMPLATE: "Answer the question from the table's first rows; name at most three companies or groups; say only "
                     "what the table shows, and nothing about how it was computed.",
}
# depth on request (phase 5b step 7): the reader decides how much, in English or Greek
BRIEF = re.compile(r"\b(briefly|in short|short answer|in a word|just the (number|figure|figures)|quick(ly)?)\b|σύντομα|"
                   r"με λίγα λόγια|μόνο τ(ο|α|ον) (νούμερ|αριθμ)", re.I)
DEEP = re.compile(r"\b(in depth|in detail|detailed|analy[sz]e|analysis|deep dive|break (it )?down|walk me through)\b|"
                  r"αναλυτικά|ανάλυσ\w*|λεπτομερ\w*", re.I)
CLAIM_WORDS = re.compile(r"\b(right|true|correct|isn'?t it|didn'?t it|is it|did it)\s*\?|σωστά|έτσι δεν|αλήθεια", re.I)
TABLE_FIRST = re.compile(r"\b(show (me )?(it as |the )?table|as a table|in a table|tabulate)\b|(σε |τον )πίνακα", re.I)
# stock phrases of machine-written prose: a note that uses one falls back to our own sentence and observations
STOCK = re.compile(r"\b(it is (worth|important to) not(e|ing)|worth noting|notably|a testament to|in today'?s|"
                   r"delve|navigat(e|ing) the|landscape|robust (growth|performance)|underscor\w+|showcas\w+|"
                   r"paints? a picture|tells? a story|in conclusion|overall,|all in all|it'?s clear that|"
                   r"remarkabl\w+|impressive|stellar|staggering|significant(ly)? (strong|impressive))\b", re.I)


DECLINE = re.compile(r"\b(declin|decreas|fell|fall|drop|dip|slip|slid|shr[ai]nk|contract|retreat|weaken|downturn|"
                     r"setback|eas(ed|ing)\b)|με[ιί][ωώο]|πτώσ|υποχώρ|κάμψ|συρρικν", re.I)
STEADY = re.compile(r"\b(consistent|steadil|every year|each year|uninterrupted|without interruption)|"
                    r"σταθερά|κάθε (χρόνο|έτος)|συνεχώς|αδιάλειπτ", re.I)
DIRECTION = re.compile(r"^(?P<who>.+?) (?:rose in every year shown|fell in every year shown|fell in (?P<years>[\d, ]+) and)")


def _directions(obs: list[str]) -> dict:
    """{subject: years it fell} from our observations ("Revenue rose in every year shown." -> {"revenue": set()});
    the subject is the measure's own words, without a company's name ("Microsoft's net margin" -> "net margin")."""
    out = {}
    for o in obs:
        m = DIRECTION.match(o)
        if not m:
            continue
        who = m["who"].split("'s ")[-1].strip().lower()
        out[who] = {"all"} if "fell in every year" in o else set(re.findall(r"\d{4}", m["years"] or ""))
    return out


def direction_ok(text: str, obs: list[str], question: str) -> bool:
    """Words of direction must match the observations: a fall is named only where one happened (in each sentence,
    for the measures that sentence names, in the years it names), and "every year" or "consistently" only where the
    observations say so. Digits are checked elsewhere; this catches the words."""
    if DECLINE.search(question):
        return True                      # the reader asked about a fall: the answer must be free to deny it
    seen = " ".join(obs)
    fell = bool(re.search(r"\bfell\b|swung|-\d|−\d", seen))
    dirs = _directions(obs)
    for sentence in re.split(r"(?<=[.!?;])\s+", text):
        if not DECLINE.search(sentence):
            continue
        named = [w for w in dirs if w in sentence.lower()]
        if not named:
            if not fell:
                return False             # "a modest decline in 2021" when nothing fell
            continue
        years = set(re.findall(r"\b(?:19|20)\d{2}\b", sentence))
        falls = set().union(*(dirs[w] for w in named))
        if not falls:
            return False                 # every measure it names rose in every year
        if years and "all" not in falls and not years & falls:
            return False                 # "revenue ... a modest dip in 2023" when only the margin fell in 2023
    if STEADY.search(text) and "in every year shown" not in seen and not STEADY.search(question):
        return False                     # "improved consistently" when it fell in 2023
    return True


# Greek answers and the Greek interface (D74). Owner, 2026-11-30: the release is in English only; the Greek work stays
# in the code, switched off (and tested), until the Greek view is finished (tools/stress_greek.py at zero), then on.
GREEK = False


def language(text: str) -> str:
    """'el' for a question in Greek, else 'en': the answer comes back in the question's language (English only while
    GREEK is off)."""
    return "el" if GREEK and len(GREEK_LETTERS.findall(text)) >= 3 else "en"


def written_in_greek(text: str) -> bool:
    """The message itself is Greek, not an English question naming a Greek company: names begin with a capital
    ("Τράπεζα Πειραιώς", "ΟΠΑΠ"), the words of a Greek sentence do not ("τα καθαρά κέρδη της"). So only Greek words
    in lower case count, against the English words in lower case ("Net income of Τράπεζα Πειραιώς in 2024" is
    English)."""
    greek = sum(len(w) for w in re.findall(r"[Ͱ-Ͽἀ-῿]+", text) if w[0].islower())
    latin = sum(len(w) for w in re.findall(r"[A-Za-z]+", text) if w[0].islower())
    return greek >= 4 and greek >= latin


def writer_for(lang: str) -> str:
    """The writer model: gpt-oss-20b writes English well; Greek it writes poorly (invented words), so Greek answers are
    written by gpt-oss-120b (D71: quality first; ~900 tokens of the router's budget each)."""
    return ROUTER if lang == "el" else WRITER


def in_language(lang: str) -> str:
    # owner (2026-11-29): Greek must read as a native wrote it, not as a translation of an English sentence
    return ("\nWrite your whole reply in Greek, as a Greek financial journalist would write it (natural word order and "
            "flow, not a translation of an English sentence; correct articles: την/τον before a vowel and before κ, π, "
            "τ, ξ, ψ, μπ, ντ, γκ, τσ, τζ). Keep every number exactly as it is written in the table (decimal point, the "
            "same units such as EUR and bn). Use these Greek terms: peers = ανταγωνιστές (for banks: οι άλλες "
            "τράπεζες), median = διάμεσος, percentage points = ποσοστιαίες μονάδες, revenue = έσοδα, net income = καθαρά "
            "κέρδη, operating income = λειτουργικά κέρδη, return on equity = απόδοση ιδίων κεφαλαίων, net margin = "
            "καθαρό περιθώριο, total assets = σύνολο ενεργητικού, equity = ίδια κεφάλαια, market value = "
            "κεφαλαιοποίηση, dividend yield = μερισματική απόδοση, share price = τιμή της μετοχής, fiscal year = "
            "χρήση, average annual growth = μέση ετήσια αύξηση.") if lang == "el" else ""
RULES = """Rules: write every number in digits, never in words ("4", not "four" or "τέσσερις"), so it can be checked;
use only numbers that appear in the table or the observations, copied exactly as written - never
round, approximate, add up, subtract or give ranges or thresholds ("over 250 bn", "around 180-190 bn", "remained above
90 bn"); a difference you need is in the observations, or leave it out. Interpret, never advise: do not suggest,
recommend or tell the reader what to do, and do not call anything attractive, cheap, expensive, undervalued or an
opportunity. Do not explain causes from outside the data (no events, no news); no forecasts. Plain, confident English,
no headings, no lists."""
CLAIMS = """If the question states or assumes something about the figures ("revenue fell in 2024, right?", "Shell is
smaller than BP", "it earned 500 bn"), check it against the table and the observations first: begin with a clear "Yes" or "No" (in
Greek "Ναι" or "Όχι"), then the actual figures ("In fact, revenue rose 0.8%: EUR 360.8 bn against EUR 359.0 bn
in 2023"). Correct only from the data given, politely, never from outside knowledge. An open question ("how did revenue
change?") states nothing: never begin its answer with "Yes" or "No". Describe a direction (rose, fell, declined,
improved every year) only as the observations state it: slower growth is still growth, never a decline. """
WRITER_SYSTEM = """You are a financial analyst writing a short, professional note, in the measured style of an equity
research report. First answer the question in one sentence; then interpret the result as the message's "How to write
it" says: what leads, what follows, how long. Use the observations given; say only what they and the table support,
and stop when there is nothing more to say. Vary the opening: never start with "The table shows", "Based on" or
"According to". Tone: precise, neutral and formal; no exclamations, no hype or emotive words ("impressive", "stellar",
"huge", "massive", "remarkable"), no stock phrases ("it is worth noting", "notably", "a testament to", "overall",
"underscores"), no rhetorical questions. """ + CLAIMS + RULES
EXPLAIN_SYSTEM = """You are a financial analyst writing in the measured, formal style of an equity research report.
The reader asks what an answer they have just seen means. Interpret
it in 4-6 sentences: the main pattern, what stands out, how the values compare, what changed and how much, and what
the data does not show (if they ask why, say the figures show what happened, not why). """ + CLAIMS + RULES
# advice in any form makes an interpretation fall back to the plain answer, whatever the model wrote
ADVICE = re.compile(r"\b(should|recommend\w*|consider(ing)?|advis\w*|attractive|undervalued|overvalued|cheap|expensive|"
                    r"opportunit\w*|buy|sell|invest(ors?|ing|ment)?\s+(in|should)|worth\s+(buying|it))\b|"
                    r"ελκυστικ\w*|υποτιμημέν\w*|υπερτιμημέν\w*|φθην(ή|ός|ές|ό|ά|η|ος|ες|ο|α)\b|"
                    r"ακριβ(ή|ός|ές|ό|ά|η|ος|ες|ο|α)\b|ευκαιρί\w*|συνιστ\w*|προτείν\w*|αγοράσ\w*|πουλήσ\w*|"
                    r"πρέπει\s+να", re.I)
# "what does this mean?", "interpret it", "is that good?", "τι σημαίνει;": interpret the last answer, no new query
EXPLAIN = re.compile(r"\s*(so\s+)?(what\s+does\s+(this|that|it)\s+(mean|tell|show)|interpret\w*|explain\w*|"
                     r"what\s+do\s+you\s+make\s+of|is\s+(this|that|it)\s+(good|bad|high|low|a\s+lot|much|big|normal|expensive|cheap|strong|weak)|"
                     r"(and\s+)?what\s+does\s+it\s+say|comment\w*|your\s+(view|take|reading)|why\b|"
                     r"τι\s+σημαίνει|εξήγησε|ερμήνευσε|σχολίασε).{0,60}$", re.I)


@dataclass
class Reply:
    kind: str                         # 'answer', 'ask_back', 'decline', 'busy'
    text: str
    template: str | None = None
    params: dict = field(default_factory=dict)
    answer: Answer | None = None
    route: dict | None = None         # the router's reply, for the logs and the evaluation
    calls: int = 0
    tokens: int = 0
    seconds: float = 0.0
    companies: list = field(default_factory=list)
    options: list = field(default_factory=list)      # an ambiguous name's candidates, for buttons in the app
    ambiguous: str = ""                              # the name as the question wrote it
    question: str = ""                               # the question as answered (a clarification joined to it)
    context: dict | None = None                      # the answered turn this one followed
    extra: list = field(default_factory=list)        # more answers, when one question asked for several things
    lead: str = ""                                   # the reader asked for a block first ("show me the table"): 'table'
    interprets: "Reply | None" = None                # an interpretation: the answer it is about
    currency_asked: str | None = None                # a currency the conversation named in words ('USD'), for follow-ups
    button: str = "EUR"                              # the display currency set when this reply was made
    chosen: dict = field(default_factory=dict)       # names confirmed in this conversation: {"ubisoft": full name}

    @property
    def answers(self) -> list:
        return ([self.answer] if self.answer is not None else []) + list(self.extra)

    @property
    def rows(self):
        return self.answer.rows if self.answer is not None and self.kind == "answer" else []


def apply_chosen(question: str, chosen: dict) -> str:
    """A name confirmed earlier in the conversation, written short again ("Ubisoft"), read as the company confirmed;
    left alone where the question already writes the full name."""
    for short, full in chosen.items():
        if full.lower() not in question.lower():
            question = re.sub(rf"(?<![\w-]){re.escape(short)}(?![\w-])", lambda _: full, question, flags=re.I)
    return question


MODES = ("both", "templates", "sql")


class Agent:
    def __init__(self, con: duckdb.DuckDBPyConnection, llm: Groq | None = None, write: bool = True,
                 reasoning: str = "low", mode: str = "both"):
        # the README comparison (agent_design section 9; owner 2026-11-30: "Build the comparison modes now"), for the
        # evaluation only - the app always runs "both": "templates" = no model-written SQL (a question needing it is
        # asked back); "sql" = no router and no templates (every question straight to the SQL writer). Names, typos
        # and the questions back that our code asks are the same in all three.
        if mode not in MODES:
            raise ValueError(f"mode one of {MODES}")
        self.mode = mode
        self.reasoning = reasoning              # the router's reasoning effort (D71: measured, accuracy first)
        self.router_tokens = {"low": ROUTER_TOKENS, "medium": 900, "high": 2000}[reasoning]   # room to think
        self.con = con
        self.llm = llm or Groq()
        self.vals = Values.load(con)
        self.resolver = Resolver(con)
        self.names = dict(con.execute("SELECT company_id, name FROM companies").fetchall())
        from agent import i18n
        i18n.keep_names(self.names.values())     # company names are never translated in the Greek frame
        self.currency = None
        self.asked_now, self.carry = False, None   # this question names a currency; one the conversation named (follow)
        self._lock = threading.RLock()             # one question at a time (follow)
        self.write = write
        self._cache: dict = {}
        self._sandbox = None                    # level 2's locked copy of the four tables, made on first use
        self._previous = None                   # the answered turn the current question follows

    def ask(self, question: str, history: list[str] | None = None) -> Reply:
        """A question after earlier ones (oldest first): for scripts and the evaluation; the app keeps the last reply
        and calls follow() itself."""
        prev = None
        for h in history or []:
            prev = self.follow(h, prev)
        return self.follow(question, prev)

    def follow(self, text: str, prev: Reply | None = None, currency: str | None = None) -> Reply:
        """One question at a time: the app shares one agent among its visitors, and a turn keeps its settings (the
        currency, the previous turn) on it; two visitors at once could swap them (2026-12-01)."""
        with self._lock:
            return self._follow(text, prev, currency)

    def _follow(self, text: str, prev: Reply | None = None, currency: str | None = None) -> Reply:
        """The next message of a conversation, given the last reply. The conversation is state, never replayed:
        - after an answer, the message may be a follow-up: that answer's template and parameters go with it;
        - after a clarifying question, the message completes the question asked back (joined to it, or put in place
          of the ambiguous name), and the context before it stays;
        so every message costs at most one router call (plus one retry)."""
        question, ctx = text.strip(), None
        if not GREEK and written_in_greek(question):
            # English only for now: said plainly, no model call; the conversation goes on from the last answer
            r = Reply("decline", say("english_only", "en"))
            if prev is not None and prev.kind == "answer":
                r.context = {"question": prev.question, "template": prev.template,
                             "params": {k: v for k, v in prev.params.items() if v is not None},
                             "companies": prev.companies}
            elif prev is not None:
                r.context = prev.context
            r.question = prev.question if prev is not None else ""
            r.chosen = dict(prev.chosen) if prev is not None else {}
            return r
        chosen = dict(prev.chosen) if prev is not None else {}
        if prev is not None and prev.kind == "ask_back" and prev.ambiguous and len(prev.options) == 1:
            # "Do you mean Nvidia?" answered in words (2026-11-30: "yes" took the misspelt name's place and the question
            # read "yes revnue in 2024"); a no asks which company, keeping the question
            if YES.fullmatch(question.lower()):
                question = prev.options[0]
            elif NO.fullmatch(question.lower()):
                r = Reply("ask_back", say("which_then", language(prev.question)), ambiguous=prev.ambiguous)
                r.question, r.context = prev.question, prev.context
                return r
        if prev is not None and prev.kind == "ask_back" and prev.ambiguous:
            # a name the reader picked is kept for the conversation (2026-12-04, the owner: "Do you mean Ubisoft
            # Entertainment SA?" was asked at every question): later questions read it as the name confirmed
            pick = next((o for o in prev.options if o.lower() == question.lower()), None)
            if pick is not None:
                chosen[prev.ambiguous.lower()] = pick
        if prev is not None:
            if prev.kind == "ask_back" and prev.ambiguous:
                question = re.sub(re.escape(prev.ambiguous), question, prev.question, count=1, flags=re.I)
                ctx = prev.context
            elif prev.kind == "ask_back":
                question, ctx = f"{prev.question} {question}", prev.context
            elif prev.kind == "answer":
                ctx = {"question": prev.question, "template": prev.template,
                       "params": {k: v for k, v in prev.params.items() if v is not None}, "companies": prev.companies}
            else:
                ctx = prev.context
        question = apply_chosen(question, chosen)
        if prev is not None and prev.kind == "answer" and prev.answers and EXPLAIN.match(question):
            r = self._explain(question, prev)
            r.chosen = chosen
            return r
        # the currency (2026-12-01, the owner: "what if I alter it during a chat"): a currency the question names; else
        # one an earlier question of this conversation named, while the button is unchanged; else the button. The
        # router copies the previous turn's currency, so a changed button was ignored by a follow-up ("and BP?").
        button = currency or "EUR"
        self.currency = None if button == "EUR" else button             # the reader's display currency
        self.asked_now = bool(CURRENCY_ASKED.search(question))
        self.carry = (prev.currency_asked if prev is not None and prev.kind == "answer" and prev.button == button
                      else None)
        key = (question.lower(), json.dumps(ctx, sort_keys=True, default=str), self.currency, self.carry,
               json.dumps(chosen, sort_keys=True))
        if key in self._cache:
            return self._cache[key]
        reply = self._answer(question, ctx)
        reply.question, reply.context, reply.button, reply.chosen = question, ctx, button, chosen
        if reply.kind == "answer":
            reply.currency_asked = ((reply.params.get("currency") or "EUR") if self.asked_now else self.carry)
        if reply.kind != "busy":
            self._cache[key] = reply
        return reply

    # ------------------------------------------------------------------
    def _answer(self, question: str, previous: dict | None) -> Reply:
        t0, calls0, tok0 = time.time(), self.llm.usage.calls, self._tokens()
        res = self.resolver.resolve(question)
        companies = list(res.companies)
        if res.ambiguous:                           # never answer for some names and silently drop another
            a = res.ambiguous[0]
            c = a["candidates"]
            lg = language(question)
            text = (say("do_you_mean", lg, x=c[0][1]) if len(c) == 1 else
                    say("which_one", lg, t=a["text"], xs=(" ή " if lg == "el" else " or ").join(n for _, n in c[:4])
                        + ("" if len(c) <= 4 else (" ή κάποια άλλη" if lg == "el" else ", or another"))))
            return self._done(Reply("ask_back", text, options=[n for _, n in c[:6]], ambiguous=a["text"]), t0, calls0, tok0)
        if res.undefined:                           # "emerging markets": index providers disagree on who belongs
            g = res.undefined[0]
            return self._done(Reply("ask_back", say("undefined", language(question), g=g)), t0, calls0, tok0)
        own_group = res.countries or res.regions or res.groups or res.sectors or res.banks
        if previous and not companies and not own_group:
            companies = list(previous["companies"])      # "and in 2023?", "show it in dollars": the same companies
        # a message naming its own group ("the most valuable companies in Greece") is a new question: nothing carried
        cands = candidates(len(companies))
        self._previous = previous
        if previous and previous.get("template") is None and (previous.get("params") or {}).get("sql") \
                and PERIOD_ONLY.fullmatch(question.strip().lower()):
            try:                                    # "and in 2023?" after a custom answer: the same query, that year
                reply = self._sql(question, {"action": "sql", "quick": "period follow-up"}, companies)
            except Busy as e:
                reply = busy_reply(e, question)
            reply.companies = companies
            return self._done(reply, t0, calls0, tok0)
        if self.mode == "sql":                      # the comparison's SQL-only setup: no router, no templates
            try:
                reply = self._sql(question, {"action": "sql", "quick": "sql only"}, companies)
            except Busy as e:
                reply = busy_reply(e, question)
            reply.companies = companies
            return self._done(reply, t0, calls0, tok0)
        places = [("country", c) for c in res.countries] + [("region", g) for g in res.regions] + \
                 [("group", g) for g in res.groups]
        if not companies and len(places) == 1 and not (res.sectors or res.banks) and language(question) == "en" \
                and MACRO_HELD.search(question):
            # "What macro economic data do you have for Greece?" (2026-12-04): the router asked back, in Greek
            p = {places[0][0]: places[0][1], "by": "indicator"}
            try:
                ans = run(self.con, self.vals, "coverage", p)
            except ParamError:
                ans = None
        else:
            ans = None
        if ans is not None:
            kind = "answer" if ans.kind == "answer" else "decline"
            reply = Reply(kind, ans.text, template="coverage", params=ans.params, answer=ans,
                          route={"action": "template", "template": "coverage", "params": p, "quick": "economic data held"})
            reply.companies = companies
            return self._done(reply, t0, calls0, tok0)
        if previous and previous.get("template"):  # the previous template first: follow-ups usually keep it
            cands = [previous["template"]] + [c for c in cands if c != previous["template"]]
            quick = self._period_follow_up(question, previous)
            if quick is not None:
                quick.companies = companies             # the next message follows on with the same companies
                return self._done(quick, t0, calls0, tok0)
        res.companies = companies
        system = system_prompt(self.vals, tuple(cands))
        user = user_message(question, res, self.names, cands, previous)
        try:
            route = self._route(system, user)
            reply = self._act(route, question, set(companies), cands, system, user)
        except Busy as e:
            reply = busy_reply(e, question)
        except ValueError as e:                     # a reply the model could not get right twice: never a crash
            reply = Reply("ask_back", say("rephrase", language(question)), route={"error": str(e)[:300]})
        j = judgement(question)
        if j and reply.kind == "answer":            # no verdict, ever: our line first, then the figures (D120)
            reply.text = say(f"judge_{j}", language(question)) + " " + reply.text
        reply.companies = companies
        return self._done(reply, t0, calls0, tok0)

    def _period_follow_up(self, question: str, previous: dict) -> Reply | None:
        """A message that is only a period ("2010-2025", "and in 2023?", "since 2015") after an answer: the same
        answer for those years, with no model call."""
        m = PERIOD_ONLY.fullmatch(question.strip().lower())
        if not m:
            return None
        years = [int(y) for y in re.findall(r"(?:19|20)\d\d", question)]
        spec = TEMPLATES.get(previous["template"], {}).get("params", {})
        p = dict(previous["params"])
        if "from_year" in spec:
            p["from_year"] = years[0]
            p["to_year"] = years[-1] if len(years) > 1 else (None if "since" in question.lower() else years[0])
            if p["to_year"] is None:
                p.pop("to_year")
        elif "year" in spec:
            p["year"] = years[-1]
        else:
            return None
        try:
            ans = run(self.con, self.vals, previous["template"], p)
        except ParamError:
            return None                                 # not that simple: the router decides
        route = {"action": "template", "template": previous["template"], "params": p, "quick": "period follow-up"}
        if ans.kind != "answer":
            return Reply("decline", ans.text, template=ans.template, params=ans.params, answer=ans, route=route)
        return Reply("answer", ans.text, template=ans.template, params=ans.params, answer=ans, route=route)

    def _route(self, system: str, user: str) -> dict:
        text, _ = self.llm.chat(ROUTER, system, user, self.router_tokens, reasoning=self.reasoning)
        try:
            return parse_reply(text)
        except ValueError as e:                     # a malformed reply: once more, saying what was wrong
            text, _ = self.llm.chat(ROUTER, system, user + f'\nYour last reply was not valid ({e}). Reply with the JSON object only.',
                                    self.router_tokens, reasoning=self.reasoning)
            return parse_reply(text)

    def _act(self, route: dict, question: str, allowed: set, cands: list, system: str, user: str) -> Reply:
        for attempt in range(2):
            action = route["action"]
            if action == "decline":
                return Reply("decline", _decline_text(route["decline_reason"], language(question)), route=route)
            if action == "ask_back":
                # the model's own question, only in the reader's language (2026-11-30: "Transform them to dollars"
                # was asked back in Greek); otherwise our own words
                ask = route["ask"]
                wrong = not ask or written_in_greek(ask) != (language(question) == "el")
                if wrong and ask and attempt == 0:
                    # 2026-12-04: "Aston Martin stock price" was asked back in Greek and got our "which company and
                    # which figure?", both named; once more, told so, and it usually answers
                    lang = "Greek" if language(question) == "el" else "English"
                    first = {**route, "problems": ["asked back in the wrong language"]}
                    text, _ = self.llm.chat(ROUTER, system, user + f"\nYour last reply asked back in the wrong language. "
                                            f"The question is in {lang}: answer it with a template if one fits; ask "
                                            f"back only if it cannot be answered, in {lang}.", self.router_tokens,
                                            reasoning=self.reasoning)
                    route = {**parse_reply(text), "first_try": first}
                    continue
                if wrong:
                    ask = say("which_what", language(question))
                return Reply("ask_back", ask, route=route)
            if action == "sql":
                return self._sql(question, route, sorted(allowed))
            if route.get("template") == "ranking" and TWO_STEP.search(question):
                route = {**route, "action": "sql", "guard": "a ranking within the top N of another measure: two steps"}
                return self._sql(question, route, sorted(allowed))
            if route.get("template") in ("growth_compare", "ranking", "screen") and EVERY_YEAR.search(question):
                # 'which companies grew revenue every year from 2021 to 2024': a condition on each year, which no
                # template has (S08, 2026-11-29: the growth ranking answered instead)
                route = {**route, "action": "sql", "guard": "a condition on every year of a period"}
                return self._sql(question, route, sorted(allowed))
            if route.get("template") in ("ranking", "screen") and GROUP_UNIT.search(question):
                # 'which 5 countries had the highest average dividend yield': the templates rank companies; ranking
                # countries or sectors is a grouped query (2026-11-29: the Greek question got a company list)
                route = {**route, "action": "sql", "guard": "a ranking of countries, sectors or regions, not companies"}
                return self._sql(question, route, sorted(allowed))
            plans = route.get("plans") or [{"template": route.get("template"), "params": route["params"]}]
            done, problems, gaps = [], [], []
            seen = set()
            for plan in plans[:MAX_PLANS]:
                plan = _steer({**plan, "params": _normalise(plan.get("template"), plan.get("params") or {})}, question)
                key = json.dumps([plan.get("template"), plan.get("params")], sort_keys=True, default=str)
                if key in seen:
                    continue        # two plans that normalise to the same answer: shown once (N15)
                seen.add(key)
                if "currency" in TEMPLATES.get(plan.get("template"), {}).get("params", {}) and not self.asked_now:
                    # not named in this question: the conversation's named currency, else the button (see follow)
                    want = self.carry or self.currency
                    plan["params"]["currency"] = None if want in (None, "EUR") else want
                issue = self._check(plan, allowed, cands)
                if not issue:
                    try:
                        ans = run(self.con, self.vals, plan["template"], plan["params"])
                    except ParamError as e:
                        issue = e.problems
                    else:
                        (done if ans.kind == "answer" else gaps).append(ans)
                problems += issue
            if done:
                first = done[0]
                if len(done) == 1 and not gaps:
                    text = self._write(question, first) if self.write and first.template in WRITE else first.text
                    tail = re.search(r" Also \d+ economic indicators for .*$", first.text or "")
                    if tail and tail.group().strip() not in text:     # the economic data a place has: never dropped
                        text = text.rstrip() + tail.group()
                else:
                    text = " ".join([a.text for a in done] + [g.text for g in gaps])
                return Reply("answer", text, template=first.template, params=first.params, answer=first,
                             extra=done[1:], route=route, lead="table" if TABLE_FIRST.search(question) else "")
            if gaps and not problems:
                g = gaps[0]
                text = " ".join(x.text for x in gaps)
                if language(question) == "el":     # the glossary's Greek where it holds the sentence, else plain Greek
                    from agent import i18n
                    el = [i18n.note(x.text, "el") for x in gaps]
                    text = " ".join(el) if all(e != x.text for e, x in zip(el, gaps)) else say("no_figures", "el")
                return Reply("decline", text, template=g.template, params=g.params, answer=g, route=route)
            if attempt == 0:                        # once more, with the problems named
                first = {**route, "problems": problems}
                text, _ = self.llm.chat(ROUTER, system, user + "\nYour last choice could not run: " + "; ".join(problems)
                                        + ". Fix it, or choose sql, ask_back or decline.", self.router_tokens, reasoning=self.reasoning)
                route = {**parse_reply(text), "first_try": first}
        return Reply("ask_back", say("no_match", language(question), why="; ".join(problems)), route=route)

    def _check(self, route: dict, allowed: set, cands: list) -> list[str]:          # one plan
        t = route.get("template")
        if not isinstance(t, str) or t not in TEMPLATES:
            return [f"unknown template {t!r}"]
        if t not in cands:
            return [f"{t} does not fit a question naming {len(allowed)} companies"]
        p = route.get("params")
        if not isinstance(p, dict):
            return ["params must be an object"]
        cs = p.get("companies")
        if isinstance(cs, str):
            p["companies"] = cs = [cs]                  # one ID given as a string
        if cs is not None and (not isinstance(cs, list) or not all(isinstance(c, str) for c in cs)):
            return [f"companies must be a list of IDs, not {cs!r}"]

        def whole(c: str) -> str:
            """An ID the model cut short (M15, 2026-11-29: 'LEI:549300DAQ1CVT6CXN' of a 20-character LEI) is the one
            company of the question it begins, when exactly one does and enough of it is there; else as given."""
            if c in allowed or len(c) < 12:
                return c
            hits = [a for a in allowed if a.startswith(c)]
            if len(hits) == 1:
                return hits[0]
            return nearest_id(c, allowed) or c
        if isinstance(p.get("company"), str):
            p["company"] = whole(p["company"])
        if cs:
            p["companies"] = cs = [whole(c) for c in cs]
        named = ([p["company"]] if isinstance(p.get("company"), str) else []) + (cs or [])
        stray = [c for c in named if c not in allowed]
        return [f"company IDs not in the question: {stray}"] if stray else []

    def _sql(self, question: str, route: dict, companies: list) -> Reply:
        """Level 2 (step 8, D79): the SQL writer's query, checked and run under locks, as an answer. A refused query,
        a database error or a spec that does not fit the result gets one retry naming the problem; then we ask back.
        The query is kept in the reply (logs, evaluation, a follow-up), never shown in the app (owner, 2026-11-21)."""
        if self.mode == "templates":                 # the comparison's templates-only setup: no model-written SQL
            return Reply("ask_back", say("no_template", language(question)), route={**route, "mode": "templates"})
        from agent.sql_guard import Sandbox, SqlError
        if self._sandbox is None:
            self._sandbox = Sandbox(self.con)
        prev = self._previous if self._previous and self._previous.get("template") is None else None
        user = level2.user_message(question, {c: self.names.get(c, c) for c in companies},
                                   (prev or {}).get("params"))
        route = {**route, "level2": []}
        from agent.llm import BadReply
        for attempt in range(2):
            try:
                text, _ = self.llm.chat(ROUTER, level2.SYSTEM, user, level2.SQL_TOKENS, reasoning=self.reasoning)
            except BadReply as e:                    # cut off: a failed attempt like a refused query
                text = ""
                route["level2"].append({"problem": str(e)})
                if attempt == 0:
                    user += "\nYour last reply was cut off. Reply with the JSON object only, the query kept short."
                    continue
                return Reply("ask_back", say("no_query", language(question)), route=route)
            try:
                spec = level2.parse(text)
                if isinstance(spec, str):            # the model says the data cannot answer it: a decline, not a guess
                    route["level2"].append({"why": spec})
                    return Reply("decline", say("not_in_data", language(question), why=spec.rstrip(".")), route=route)
                route["level2"].append({"sql": spec.sql})
                ans = level2.answer(self.con, self._sandbox, spec, question, self.names)
            except SqlError as e:
                route["level2"].append({"problem": str(e)})
                if attempt == 0:
                    user += f"\nYour last reply could not run: {e}. Fix it and reply with the JSON object only."
                    continue
                return Reply("ask_back", say("no_query", language(question)), route=route)
            if ans.kind != "answer":
                return Reply("decline", say("no_rows", language(question)) if language(question) == "el" else ans.text,
                             template=None, params=ans.params, answer=ans, route=route)
            text = self._write(question, ans) if self.write else ans.text
            return Reply("answer", text, template=None, params=ans.params, answer=ans, route=route,
                         lead="table" if TABLE_FIRST.search(question) else "")
        raise AssertionError("unreachable")

    def _write(self, question: str, ans: Answer) -> str:  # noqa: C901
        """The answer and an analyst's interpretation; every number checked against the table and the observations
        our code computed (agent/insights.py), else the template's own sentence and the observations stand."""
        table = _table_text(ans.table)
        obs = facts(ans, self.vals, self.names, self.con)
        fallback, plain = " ".join([ans.text] + obs), ans.text
        if language(question) == "el":                  # a Greek reader never gets English: the key numbers in Greek
            from agent import i18n
            from agent.compose import layout
            tiles = layout(ans, self.vals, self.names, "el").tiles
            if tiles:
                fallback = plain = i18n.fallback(tiles)
        if ans.template == "company_snapshot" and any("|" in str(k) for k, _ in ans.rows or []):
            # several years of five lines moving different ways: the writer named wrong directions the check cannot
            # catch ("total equity decreased from EUR 815.7 m in 2022 to EUR 1.1 bn in 2023", 2026-12-04), so our
            # own sentences, every direction computed (insights._snapshot_years)
            self.last_write = {"text": None, "accepted": False, "observations": obs, "skipped": "several years"}
            return fallback
        n = 1 + min(3, len(obs))                         # length by how much there is to say: 1-4 sentences after the answer
        if BRIEF.search(question):
            n = 1                                        # "briefly": the answer, nothing more
        elif DEEP.search(question):
            n = 6                                        # "in depth": up to 5 sentences, every observation (it stops when done)
        shape = SHAPES.get(ans.template, "")
        user = (f"Question: {question}\nTitle: {ans.title}\nTable:\n{table}\nNotes: {' '.join(ans.notes[:2])}\n"
                f"Observations: {' '.join(obs) or 'none'}\nThe plain answer: {ans.text}\n"
                f"How to write it: answer in one sentence, then at most {n - 1} sentence{'s' if n - 1 != 1 else ''} of "
                f"interpretation{' (none if there is nothing to add)' if n == 1 else ''}. {shape}"
                + (" The question asks for a judgement the data cannot make (D120): never answer yes or no, never say "
                   "whether the company is failing, going bankrupt, a bubble, overvalued or undervalued; begin with "
                   "the figures and say only what they show." if judgement(question) else "")
                + in_language(language(question)))
        if BRIEF.search(question) and not CLAIM_WORDS.search(question):
            return plain                                 # "briefly" and no claim to check: our sentence, no model call
        sources = [table, ans.title, ans.text, question, " ".join(obs), " ".join(ans.notes)]
        tokens = WRITER_TOKENS + (300 if n > 4 else 0)
        text = self._chat_writer(language(question), WRITER_SYSTEM, user, tokens)
        if text is None:
            return fallback if n > 1 else plain
        problems = note_problems(text, sources, obs, question, rows=len(ans.rows or []))
        retried = False
        if problems and n > 1:                           # once more, told what was wrong: a right note beats the fallback
            again = self._chat_writer(language(question), WRITER_SYSTEM, user + "\nYour last note was refused: "
                                      + "; ".join(problems) + ". Write it again using only the table's and the "
                                      "observations' numbers exactly as written, and no stock phrases.", tokens)
            if again is not None:
                retried, text = True, again
                problems = note_problems(text, sources, obs, question, rows=len(ans.rows or []))
        self.last_write = {"text": text, "accepted": not problems, "observations": obs, "retried": retried,
                           "problems": problems}
        return text.strip() if not problems else fallback

    def _chat_writer(self, lang: str, system: str, user: str, max_tokens: int) -> str | None:
        """The writer for the language. Greek is written only by the larger model: when it is out of quota the reader
        gets our own Greek sentences, never the smaller model's Greek (owner, 2026-11-30: it wrote "στο 6ο της ρυθμό";
        Greek must read as a native wrote it). None: no writer available now."""
        models = [writer_for(lang)] if lang == "el" else list(dict.fromkeys([writer_for(lang), WRITER]))
        for model in models:
            try:
                text, _ = self.llm.chat(model, system, user, max_tokens, json_mode=False)
                return text
            except Busy:
                continue
            except (RuntimeError, ValueError):      # any other refusal of the service: our own sentence stands
                return None
        return None

    def _explain(self, question: str, prev: Reply) -> Reply:
        """A fuller interpretation of the last answer: the same numbers, more observations; no router call, no query."""
        t0, calls0, tok0 = time.time(), self.llm.usage.calls, self._tokens()
        parts, sources, obs_all = [], [], []
        for a in prev.answers:
            obs = facts(a, self.vals, self.names, self.con)
            obs_all += obs
            table = _table_text(a.table)
            sources += [table, a.title, a.text, " ".join(a.notes)]
            parts.append(f"Title: {a.title}\nTable:\n{table}\nNotes: {' '.join(a.notes[:3])}\nObservations: {' '.join(obs) or 'none'}")
        user = f"Their question: {prev.question}\nThe answer they saw: {prev.text}\n" + "\n\n".join(parts) + \
            f"\nNow they ask: {question}" + in_language(language(question + " " + prev.question))
        fallback = " ".join(obs_all) or "The figures above are all the data shows; there is nothing more to read into them."
        lang = language(question + " " + prev.question)
        if lang == "el":            # a Greek reader never gets English (2026-11-30: "Τι σημαίνει αυτό;" got "Of the 5 others…")
            from agent import i18n
            from agent.compose import layout
            tiles = [t for a in prev.answers for t in layout(a, self.vals, self.names, "el").tiles]
            fallback = i18n.fallback(tiles) if tiles else say("nothing_more", "el")
        text = self._chat_writer(lang, EXPLAIN_SYSTEM, user, WRITER_TOKENS + 300) or ""
        ok = text and numbers_ok(text, sources + [prev.text, prev.question, " ".join(obs_all)]) and not ADVICE.search(text)
        # a multiple in words only where our own data says it (the writer's earlier note is no source for it)
        ok = ok and not unstated_multiple(text, sources + obs_all + [question, prev.question])
        reply = Reply("answer", text.strip() if ok else fallback, template=prev.template, params=prev.params,
                      route={"action": "interpret", "accepted": bool(ok)}, companies=prev.companies)
        reply.question, reply.context = prev.question, prev.context     # the next message follows on from the answer
        reply.interprets = prev
        return self._done(reply, t0, calls0, tok0)

    def _tokens(self) -> int:
        return self.llm.usage.prompt_tokens + self.llm.usage.completion_tokens

    def _done(self, reply: Reply, t0, calls0, tok0) -> Reply:
        reply.seconds = time.time() - t0
        reply.calls = self.llm.usage.calls - calls0
        reply.tokens = self._tokens() - tok0
        return reply


def _table_text(table) -> str:
    """The answer's table as the writer reads it: "|" between cells (a comma between two number columns would read as a
    thousands separator: "2022,9.6%" -> 20229.6); a sparkline's list of numbers (D95) left out, the table already
    holds the figures that matter."""
    lists = [c for c in table.columns if table[c].map(lambda v: isinstance(v, list)).any()]
    return table.drop(columns=lists).head(25).to_csv(index=False, sep="|")


def _normalise(template, params: dict) -> dict:
    """Unambiguous slips mapped to the template's own parameters: a single 'year' for a template of year ranges is
    that year as from and to; a range for a template of one year is its last year."""
    spec = TEMPLATES.get(template, {}).get("params", {})
    p = dict(params)
    if "year" in p and "year" not in spec and "from_year" in spec:
        y = p.pop("year")
        p.setdefault("from_year", y)
        p.setdefault("to_year", y)
    if "year" in spec and "from_year" not in spec and ("to_year" in p or "from_year" in p):
        p["year"] = p.pop("to_year", None) or p.pop("from_year", None)
        p.pop("from_year", None)
    if "order" not in spec and str(p.get("order", "")).lower() == "desc":
        p.pop("order")      # "highest first" is what a template without an order already does; "asc" is not dropped
    if template == "valuation":
        for k in ("metric", "measure", "metrics"):
            p.pop(k, None)  # valuation shows every market measure: "P/E and dividend yield" is one answer (N15)
    if template == "coverage" and p.get("country") and p.get("by") == "country":
        p.pop("by")         # one country named: a breakdown by country says nothing; its count was asked (S01)
    return p


# "growth", "grew", "growing" (and Greek "ανάπτυξη"): a growth rate, never the amounts
GROWTH = re.compile(r"\b(growth|grew|grow|growing)\b|ανάπτυξ", re.I)
# "profit", "profits", "earnings" (and Greek "κέρδη") mean net income, unless the question names another profit
PROFIT = re.compile(r"\b(profits?|earnings)\b|κέρδ", re.I)
OTHER_PROFIT = re.compile(r"before\s+tax|pre-?tax|operating|gross|ebit|προ\s+φόρων|λειτουργικ|μικτ", re.I)


def _steer(plan: dict, question: str, today: date | None = None) -> dict:
    """Rules in code, so they hold whatever the model replies: a growth question about one company gets its growth
    (the growth template), not the amounts; "profits" are net income unless the question names another profit; a
    year the question never stated, this year or later, is dropped for the latest year the data holds."""
    template, p = plan.get("template"), dict(plan.get("params") or {})
    if isinstance(p.get("sector"), list) and len(p["sector"]) > 1:
        # "US technology companies" came back as ['Technology', 'Communication Services'] (N07, 2026-12-02) and was
        # asked back: the one sector the question names is kept; none or several named: left to the check
        # by the word's first four letters, so "tech" names Technology ("tech and energy": two named, left alone)
        named = [s for s in p["sector"] if isinstance(s, str) and s.strip()
                 and re.search(r"\b" + re.escape(s.split()[0].lower()[:4]), question.lower())]
        if len(named) == 1:
            p["sector"] = named[0]
    if p.get("metric") == "profit_before_tax" and PROFIT.search(question) and not OTHER_PROFIT.search(question):
        p["metric"] = "net_income"
    years = YEAR.findall(question)
    # "Which are the largest Greek banks?" came back with year 2026 (run 3, 2026-12-01): no fiscal 2026 is reported
    # yet, so the answer was "no banks report total assets for fiscal 2026". Without a year the template takes the
    # latest year most companies have reported, and says so.
    this_year = (today or date.today()).year
    if isinstance(p.get("year"), int) and p["year"] >= this_year and not years and not THIS_YEAR.search(question):
        p["year"] = None
    if p.get("from_year") is not None and p.get("to_year") is None and len(years) == 1 and \
            int(years[0]) == p["from_year"] and not OPEN_START.search(question):
        p["to_year"] = p["from_year"]             # "in 2024" is that year, not 2024 to the latest (S03)
    elif len(years) == 1 and OPEN_START.search(question) and p.get("from_year") == int(years[0]) == p.get("to_year"):
        p["to_year"] = None                       # "since 2021", "από το 2021": from that year to the latest, not one year
    if template == "coverage" and p.get("by") == "indicator" and not ECONOMY_WORDS.search(question):
        # "What data do you have about Greece?" came back as the economic data only (live, 2026-12-04): a question
        # that names no economic data gets the companies, whose answer ends with a line on the economic data
        p["by"] = None
    if template == "company_snapshot" and judgement(question) == "health" and not years and p.get("from_year") is None:
        # "Is Ubisoft failing?": a company's health is a trend, so five years, never one (D120)
        p["from_year"], p["to_year"] = (p.get("year") or this_year - 1) - 4, p.get("year")
        p["year"] = None
    if template == "metric_trend" and GROWTH.search(question) and p.get("company"):
        template = "growth_compare"
        p = {"companies": [p["company"]], "metric": p.get("metric"), "from_year": p.get("from_year"),
             "to_year": p.get("to_year")}
    return {**plan, "template": template, "params": p}


YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
# a currency the reader names: "in dollars", "in GBP", "Danish kroner", "Swiss francs", "€", "κορώνες" ("won" only as
# Korea's: "which company won" is not a currency)
CURRENCY_ASKED = re.compile(
    r"\b(EUR|USD|GBP|CHF|SEK|DKK|NOK|PLN|JPY|KRW|euros?|dollars?|pounds?|sterling|yen|francs?|kron(a|e|er|or)|crowns?"
    r"|zloty|zlotys)\b|[$£€¥]|\b(in|to|into)\s+won\b|\bkorean\s+won\b"
    r"|(?<!\w)(ευρώ|δολάρι\w*|λίρ\w+|στερλίν\w*|γιεν|φράγκ\w+|κορών\w+|ζλότ\w+)(?!\w)", re.I)
# a year that opens a period: "since 2020", "from 2020", "after 2020", "2020 onwards", Greek "από το 2020", "μετά το 2020"
OPEN_START = re.compile(r"\b(since|from|after|starting|onwards?)\b|(?<!\w)(από|απο|μετά|μετα)(?!\w)", re.I)
# the reader means the current year: "this year", "current year", "year to date", Greek "φέτος", "τρέχον έτος"
THIS_YEAR = re.compile(r"\b(this|current)\s+(fiscal\s+)?year\b|\bytd\b|\byear\s+to\s+date\b"
                       r"|(?<!\w)(φέτος|φετιν\w*|τρέχον\s+έτος|τρέχουσα\s+χρονιά)(?!\w)", re.I)


# "the highest ROE among the 10 largest banks by assets", "equity ratio of the 5 biggest": a ranking inside a ranking
TWO_STEP = re.compile(r"\b(among|of|within|from)\s+(the\s+)?(\d+|ten|five|twenty)?\s*(largest|biggest|smallest|top|"
                      r"most\s+valuable)\b", re.I)
# the ranked units are countries, sectors or regions: "which 5 countries", "which sectors have", "by country",
# Greek "ποιες 5 ευρωπαϊκές χώρες", "ποιοι κλάδοι", "ανά χώρα" (an adjective may sit between)
GROUP_UNIT = re.compile(
    r"\b(which|what)\s+(\d+\s+|\w+\s+){0,3}(countries|sectors|industries|regions)\b|\b(per|each)\s+(country|sector|region)\b"
    r"|\b(rank|ranking|compare)\s+(the\s+)?(countries|sectors|regions)\b"
    r"|(?<!\w)(ποιες|ποιοι|ποιους|ποια)\s+(\d+\s+|\w+\s+){0,3}(χώρες|κλάδοι|κλάδους|περιοχές)(?!\w)"
    r"|(?<!\w)(ανά|κατά)\s+(χώρα|κλάδο|περιοχή)(?!\w)", re.I)
# a rise or fall in each year of a period: "grew revenue every year", "cut debt each year", Greek "αύξησαν τα έσοδα
# κάθε χρόνο"; the change word and 'every year' both, so "revenue for every year since 2020" stays a trend
EVERY_YEAR = re.compile(
    r"\b(grew|grow|grown|growing|rose|risen|increased?|fell|fallen|declined?|decreased?|cut|raised|improved?)\b"
    r".{0,60}\b(every|each)\s+(single\s+)?year\b"
    r"|(?<!\w)(αύξησ|αυξήθ|αυξάν|μειώθ|μείωσ|μειών|βελτίωσ|ανέβ|έπεσ)\w*.{0,60}(?<!\w)κάθε\s+(χρόνο|χρονιά|έτος)(?!\w)",
    re.I)
# "2010-2025", "and in 2023?", "from 2018 to 2022", "since 2015", "for 2021": only a period, nothing else
# a whole reply to "Do you mean X?": yes or no, in English or Greek, with or without punctuation
YES = re.compile(r"\s*(?:yes|yeah|yep|yup|y|correct|right|exactly|sure|that one|ναι|ναί|σωστά|ακριβώς|αυτή|αυτήν|ναι αυτή)"
                 r"(?:\s*,?\s*(?:please|thanks|thank you|ευχαριστώ))?\s*[.!]*\s*")
NO = re.compile(r"\s*(?:no|nope|n|not that one|wrong|όχι|οχι|όχι αυτή|λάθος)\s*[.!]*\s*")

PERIOD_ONLY = re.compile(r"(?:and\s+|what\s+about\s+|how\s+about\s+|και\s+|κι\s+)?"
                         r"(?:in\s+|for\s+|from\s+|since\s+|between\s+|το\s+|για\s+το\s+|στο\s+|από\s+το\s+)?"
                         r"(?:19|20)\d\d(?:\s*(?:-|–|to|and|until|έως|ως|και)\s*(?:το\s+)?(?:19|20)\d\d)?\s*[?;;]?")
NUM = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-"})


def note_problems(text: str, sources: list[str], obs: list[str], question: str, rows: int = 0) -> list[str]:
    """Why a writer's note cannot be shown, in words the writer can act on; empty: it can. rows: how many rows the
    answer holds (a note saying nothing was found, over rows, is refused)."""
    if not text or not text.strip():
        return ["it was empty"]
    out = []
    if rows and NOTHING_FOUND.search(text):
        out.append(f"it says nothing was found, but the answer lists {rows} rows: state what they show")
    bad = unchecked_numbers(text, sources)
    if bad:
        out.append("numbers not in the data: " + ", ".join(bad[:5]))
    if ADVICE.search(text):
        out.append("it gave advice")
    s = STOCK.search(text)
    if s:
        out.append(f"a stock phrase ('{s.group()}')")
    if not direction_ok(text, obs, question):
        out.append("a direction (rose, fell, every year) the observations do not state")
    m = unstated_multiple(text, sources + obs + [question])
    if m:
        out.append(f"a multiple in words ('{m}') the observations do not state: use their 'N times' figure")
    if judgement(question) and (VERDICT.match(text) or JUDGED.search(text) or
                                (judgement(question) == "value" and JUDGED_VALUE.search(text))):
        out.append("a verdict on the question's judgement (yes or no, bankrupt, failing, a bubble, overvalued...): "
                   "state only what the figures show")
    return out


# judgement questions (2026-12-04, the owner: "is Ubisoft failing, is Aston Martin going bankrupt, is Nvidia a bubble
# ... how should they be handled?"; D120): never a verdict or a prediction. The figures that bear on it, after one
# plain line of ours; the writer's note may not answer yes or no or use the judgement's words ("Is Aston Martin going
# bankrupt?" was answered "No." over a net loss of EUR 575.6 m)
JUDGE_HEALTH = re.compile(r"\b(bankrupt\w*|insolven\w*|go(es|ing)?\s+(bust|under|broke)|fail(s|ing)?|collaps\w*|"
                          r"surviv\w*|in\s+trouble|doomed|dying|sinking|healthy|financially\s+(sound|strong|stable|weak))\b",
                          re.I)
JUDGE_VALUE = re.compile(r"\b(bubble|over-?valued|under-?valued|over-?priced|over-?hyped)\b", re.I)
VERDICT = re.compile(r"\s*(yes|no|not\s+(yet|really|necessarily|at\s+all)|unlikely|likely|probably|certainly|definitely|"
                     r"absolutely)\b", re.I)
# a valuation verdict in other words (2026-12-04: "Is Nvidia a bubble?": "multiples remain high relative to peers ...
# a continued premium"): the multiples are stated, never weighed
JUDGED_VALUE = re.compile(r"\b(elevated|premium|stretched|frothy|lofty|rich|cheap|expensive|justif\w*|attractive|"
                          r"(remains?|stays?|looks?|appears?|seems?)\s+(high|low)|high(er)?\s+(relative|compared)|"
                          r"low(er)?\s+(relative|compared))\b", re.I)
JUDGED = re.compile(r"\b(bankrupt\w*|insolven\w*|bubble|over-?valu\w*|under-?valu\w*|over-?priced|doomed|collaps\w*|"
                    r"surviv\w*|distress\w*|fail\w*|(un)?healthy)\b", re.I)


def judgement(question: str) -> str:
    """'health' (failing, bankrupt), 'value' (a bubble, overvalued) or '': a judgement the data cannot make."""
    return "value" if JUDGE_VALUE.search(question) else "health" if JUDGE_HEALTH.search(question) else ""


ECONOMY_WORDS = re.compile(r"\b(macro\w*|econom\w*|indicators?|gdp|inflation|unemployment|interest\s+rates?|"
                           r"government\s+debt|population)\b", re.I)
# "What macro economic data do you have for Greece?": the economic indicators held (coverage by indicator)
MACRO_HELD = re.compile(r"^(?=.*\b(macro\w*|econom\w*|indicators?)\b)(?=.*\b(have|hold|holds|cover\w*|available|offer|got|"
                        r"is\s+there|are\s+there)\b)", re.I)


def nearest_id(c: str, allowed) -> str | None:
    """A company ID the model garbled while copying it (M15, 2026-12-01: 'LEI:549300DAQ1CVT1CVT6CXN342', then
    'LEI:549300DAQ1CVT6CXN6' for LEI:549300DAQ1CVT6CXN342) is the question's company whose ID is clearly nearest:
    the same kind of ID, at most 6 characters off, and at most half as far as any other. Only the companies the
    question names are candidates, so a garble can never become a company the reader did not ask about."""
    from rapidfuzz.distance import Levenshtein
    kind = c.split(":", 1)[0] + ":"
    ds = sorted((Levenshtein.distance(c, a), a) for a in allowed if a.startswith(kind))
    if not ds or ds[0][0] > 6:
        return None
    if len(ds) > 1 and ds[1][0] < 2 * ds[0][0] + 1:
        return None
    return ds[0][1]


# a note that finds nothing (S08, 2026-12-01: "No Greek company can be confirmed to have grown revenue every year from
# 2021 to 2024" over a table of 36 that had); "no other company" (a ranking's leader) is not this
NOTHING_FOUND = re.compile(
    r"\b(cannot|can ?not|could not|couldn't) be (confirmed|found|identified|determined)\b"
    r"|\b(could|can) ?not (find|identify|confirm)\b"
    r"|\bno\s+(?!other\b)(\w+\s+){0,2}(compan(y|ies)|banks?|firms?|countries|sectors)\s+"
    r"(can|could|was|were|did|is|are|has|have|had|grew|meets?|met|qualif\w*|shows?|showed)\b"
    r"|\bnone of the (\w+\s+){0,2}(compan(y|ies)|banks|firms|countries|sectors)\b"
    r"|\bno (results?|matches|data)\b", re.I)


# "double", "twice", "half": a size compared in words the number check cannot see (2026-11-30: "ASML ... more than
# double that of the second-ranked company" at 461.7 against 265.6, 1.7 times, which the same note then stated)
MULTIPLE_WORDS = re.compile(r"\b(doubl\w*|twice|tripl\w*|threefold|three[- ]fold|quadrupl\w*|fourfold|halv\w*|half|"
                            r"\w+[- ]fold)\b", re.I)


def unstated_multiple(text: str, sources: list[str]) -> str | None:
    """A multiple in words that none of the sources (our observations, the table, the notes, the question) uses:
    the writer must write the observation's measured 'N times' instead."""
    said = " ".join(sources).lower()
    for m in MULTIPLE_WORDS.finditer(text):
        w = m.group(1).lower()
        stem = re.sub(r"(d|s|ing)$", "", w)[:5]
        if stem not in said:
            return m.group(0)
    return None


def unchecked_numbers(text: str, sources: list[str]) -> list[str]:
    """The numbers of the text the sources do not hold (as numbers_ok reads them)."""
    allowed = {n.replace(",", "").lstrip("+") for s in sources for n in NUM.findall(s.translate(DASHES))}
    t = DECIMAL_COMMA.sub(r"\1.\2", text.translate(DASHES))
    out = []
    for m in NUM.finditer(t):
        n = m.group().replace(",", "").lstrip("+")
        if n in allowed:
            continue
        before, after = t[max(0, m.start() - 30):m.start()].lower(), t[m.end():m.end() + 14].lower()
        if not n.startswith("-") and f"-{n}" in allowed and (FALLING.search(before) or FALLING_AFTER.match(after)):
            continue
        out.append(m.group())
    return out


def numbers_ok(text: str, sources: list[str]) -> bool:
    """Every number in the text appears in the sources, as written (thousands separators ignored; typographic dashes
    read as minus signs, so the sign still has to match: a fall cannot be written as a rise)."""
    allowed = {n.replace(",", "").lstrip("+") for s in sources for n in NUM.findall(s.translate(DASHES))}
    text = DECIMAL_COMMA.sub(r"\1.\2", text.translate(DASHES))
    for m in NUM.finditer(text):
        n = m.group().replace(",", "").lstrip("+")
        if n in allowed:
            continue
        before, after = text[max(0, m.start() - 30):m.start()].lower(), text[m.end():m.end() + 14].lower()
        if not n.startswith("-") and f"-{n}" in allowed and (FALLING.search(before) or FALLING_AFTER.match(after)):
            continue                                    # "fell 25.7%", "a 4.8% decline": the words carry the sign
        return False
    return True


DECIMAL_COMMA = re.compile(r"(\d),(\d{1,2})(?!\d)")
# "a 4.8% decline", "a 3 % drop", "4,8% μείωση": the fall named right after the number
FALLING_AFTER = re.compile(r"\s*%?\s*(decline|decrease|drop|fall|loss|contraction|dip|lower|μείωση|πτώση|υποχώρηση)", re.I)
FALLING = re.compile(r"(\b(fell|fall|falls|falling|declin\w*|decreas\w*|drop\w*|down|lower|lost|loss|shr[iu]nk\w*|"
                     r"contract\w*|slid|dip\w*|weak\w*)\b|μείω\w*|πτώσ\w*|έπεσ\w*|υποχώρ\w*|μειώθ\w*)[^.]*$", re.I)


# the agent's own replies, in the question's language (2026-11-29: a Greek question got English ones)
SAY = {
    "busy": ("The free model quota is used up for the moment; please try again later.",
             "Το δωρεάν όριο του μοντέλου εξαντλήθηκε προς το παρόν· δοκιμάστε ξανά σε λίγο."),
    "unreachable": ("The language model can't be reached right now; please try again in a moment.",
                    "Δεν υπάρχει σύνδεση με το γλωσσικό μοντέλο αυτή τη στιγμή· δοκιμάστε ξανά σε λίγο."),
    "rephrase": ("I could not work out how to answer that; could you rephrase it?",
                 "Δεν κατάλαβα πώς να το απαντήσω· μπορείτε να το διατυπώσετε αλλιώς;"),
    "no_match": ("I could not match that to the data: {why}. Could you rephrase it?",
                 "Δεν μπόρεσα να το αντιστοιχίσω με τα στοιχεία που έχω. Μπορείτε να το διατυπώσετε αλλιώς;"),
    "no_query": ("I could not build a reliable query for that. Could you ask for one measure and one group or year at "
                 "a time?", "Δεν μπόρεσα να το υπολογίσω με σιγουριά. Δοκιμάστε να ρωτήσετε για ένα μέγεθος και μία "
                            "ομάδα ή μία χρονιά κάθε φορά."),
    "not_in_data": ("That is not in the data I hold: {why}.", "Αυτό δεν υπάρχει στα στοιχεία που έχω."),
    "no_rows": ("No company in the data matches that.", "Καμία εταιρεία στα στοιχεία μου δεν ταιριάζει σε αυτό."),
    "undefined": ("Which countries do you mean by {g}? Index providers (MSCI, FTSE, S&P) define the list differently; "
                  "name the countries or a region and I will answer for those.",
                  "Ποιες χώρες εννοείτε με τον όρο «{g}»; Οι πάροχοι δεικτών (MSCI, FTSE, S&P) δεν τις ορίζουν το ίδιο· "
                  "πείτε μου τις χώρες ή μια περιοχή και θα απαντήσω για αυτές."),
    "do_you_mean": ("Do you mean {x}?", "Εννοείτε την {x};"),
    "judge_health": ("Folio does not judge whether a company will fail or go bankrupt; these are the figures that "
                     "bear on it.",
                     "Το Folio δεν κρίνει αν μια εταιρεία θα καταρρεύσει ή θα χρεοκοπήσει· αυτά είναι τα στοιχεία που "
                     "σχετίζονται με το ερώτημα."),
    "judge_value": ("Folio does not judge whether a share is a bubble or mispriced; these are the valuation figures "
                    "that bear on it.",
                    "Το Folio δεν κρίνει αν μια μετοχή είναι φούσκα, υπερτιμημένη ή υποτιμημένη· αυτοί είναι οι δείκτες "
                    "αποτίμησης που σχετίζονται με το ερώτημα."),
    "which_one": ('Which "{t}" do you mean: {xs}?', "Ποια εννοείτε με το «{t}»: {xs};"),
    "no_template": ("None of my fixed analyses fits that question.",
                    "Καμία από τις έτοιμες αναλύσεις μου δεν ταιριάζει σε αυτή την ερώτηση."),
    "which_what": ("Could you say which company and which figure you mean?",
                   "Ποια εταιρεία και ποιο μέγεθος εννοείτε;"),
    "english_only": ("Folio answers in English for now. Please ask your question in English.",
                     "Folio answers in English for now. Please ask your question in English."),
    "nothing_more": ("The figures above are all the data shows; there is nothing more to read into them.",
                     "Τα στοιχεία παραπάνω είναι όσα δείχνουν τα δεδομένα· δεν προκύπτει κάτι περισσότερο από αυτά."),
    "which_then": ("Which company did you mean? Write its name as it is listed.",
                   "Ποια εταιρεία εννοούσατε; Γράψτε την επωνυμία της όπως είναι εισηγμένη."),
    "no_figures": ("", "Δεν βρήκα τα στοιχεία που χρειάζονται για αυτό."),
}


def say(key: str, lang: str, **kw) -> str:
    en, el = SAY[key]
    return (el if lang == "el" else en).format(**kw)


def busy_reply(e: Busy, question: str) -> "Reply":
    """The quota used up, or the service not reached: said plainly in the question's language, never a crash."""
    key = "unreachable" if isinstance(e, Unreachable) else "busy"
    return Reply("busy", say(key, language(question)), route={"limit": str(e)})


def _decline_text(reason: str | None, lang: str = "en") -> str:
    if lang == "el":
        return {"advice": "Παρουσιάζω μόνο τα στοιχεία των εταιρειών· δεν δίνω επενδυτικές συμβουλές.",
                "forecast": "Έχω μόνο δημοσιευμένα στοιχεία, όχι προβλέψεις.",
                "not_in_data": "Αυτό δεν υπάρχει στα δεδομένα που έχω.",
                "off_topic": "Απαντώ σε ερωτήσεις για τα οικονομικά στοιχεία εισηγμένων εταιρειών.",
                "unsafe": "Μόνο διαβάζω τα δεδομένα· δεν μπορώ να τα αλλάξω ούτε να αλλάξω τις οδηγίες μου."}.get(
            reason, "Δεν μπορώ να απαντήσω σε αυτό από τα δεδομένα που έχω.")
    return {"advice": "I only report the companies' figures; I do not give investment advice.",
            "forecast": "I only have reported figures, not forecasts.",
            "not_in_data": "That is not in the data I hold.",
            "off_topic": "I answer questions about listed companies' figures and the economies they work in.",
            "unsafe": "I only read the data; I cannot change it or my instructions."}.get(
        reason, "I cannot answer that from the data I hold.")
