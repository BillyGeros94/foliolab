"""The agent (agent step 6, D63, D71): a question in, an answer out, in the fewest model calls.

  1. our code resolves the companies, countries, sectors (agent/entities.py); an ambiguous name is asked back
     here, with no model call
  2. our code narrows the templates by the companies named (catalog.candidates)
  3. the router (gpt-oss-120b) picks: a template with parameters, SQL, ask back or decline - one call
  4. our code validates; on a problem the router gets one retry with the problems named, then we ask back
  5. the template runs (fixed SQL, fixed chart); a template with nothing to show becomes a plain "no data" answer
  6. the writer (gpt-oss-20b) only where a sentence adds something; every number it writes must be in the table,
     else the template's own sentence stands

Model-written SQL (level 2) comes in step 8: until then a "sql" route says the question needs a custom query.
"""

import json
import re
import time
from dataclasses import dataclass, field

import duckdb

from agent.catalog import TEMPLATES, ParamError, Values, candidates
from agent.entities import Resolver
from agent.insights import facts
from agent.llm import ROUTER, WRITER, Busy, Groq
from agent.prompt import parse_reply, system_prompt, user_message
from agent.templates import Answer, run

ROUTER_TOKENS = 400        # the reply's reserved length: counted against the minute's budget up front
WRITER_TOKENS = 600         # the answer and 2-3 sentences of interpretation (reasoning included)
MAX_PLANS = 3              # one question asking for several things: at most three answers
WRITE = {"metric_trend", "compare_companies", "ratio_trend", "group_trend", "growth_compare", "peer_benchmark",
         "price_history", "ranking", "valuation", "company_snapshot", "screen", "peer_scatter", "coverage",
         "filing_source"}            # every answer: a claim in any question may need correcting, any language answered
GREEK_LETTERS = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")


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


def language(text: str) -> str:
    """'el' for a question in Greek, else 'en': the answer comes back in the question's language."""
    return "el" if len(GREEK_LETTERS.findall(text)) >= 3 else "en"


def writer_for(lang: str) -> str:
    """The writer model: gpt-oss-20b writes English well; Greek it writes poorly (invented words), so Greek answers are
    written by gpt-oss-120b (D71: quality first; ~900 tokens of the router's budget each)."""
    return ROUTER if lang == "el" else WRITER


def in_language(lang: str) -> str:
    return ("\nWrite your whole reply in Greek. Keep every number exactly as it is written in the table (decimal point, "
            "the same units such as EUR and bn). Use these Greek terms: peers = ομοειδείς εταιρείες (for banks: οι άλλες "
            "τράπεζες), median = διάμεσος, percentage points = ποσοστιαίες μονάδες, revenue = έσοδα, net income = καθαρά "
            "κέρδη, operating income = λειτουργικά κέρδη, return on equity = απόδοση ιδίων κεφαλαίων, net margin = "
            "καθαρό περιθώριο κέρδους, total assets = σύνολο ενεργητικού, equity = ίδια κεφάλαια, market value = "
            "χρηματιστηριακή αξία, dividend yield = μερισματική απόδοση, share price = τιμή μετοχής, fiscal year = "
            "οικονομική χρήση, average annual growth = μέση ετήσια αύξηση.") if lang == "el" else ""
RULES = """Rules: write every number in digits, never in words ("4", not "four" or "τέσσερις"), so it can be checked;
use only numbers that appear in the table or the observations, copied exactly as written - never
round, approximate, add up or give ranges ("over 250 bn", "around 180-190 bn"). Interpret, never advise: do not suggest,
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
research report. First answer the question in one sentence; then interpret the result in 2-3 sentences: the trend,
what stands out, how the companies compare, using the observations given. Tone: precise, neutral and formal; no
exclamations, no hype or emotive words ("impressive", "stellar", "huge", "massive"), no rhetorical questions. """ + CLAIMS + RULES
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
    interprets: "Reply | None" = None                # an interpretation: the answer it is about

    @property
    def answers(self) -> list:
        return ([self.answer] if self.answer is not None else []) + list(self.extra)

    @property
    def rows(self):
        return self.answer.rows if self.answer is not None and self.kind == "answer" else []


class Agent:
    def __init__(self, con: duckdb.DuckDBPyConnection, llm: Groq | None = None, write: bool = True,
                 reasoning: str = "low"):
        self.reasoning = reasoning              # the router's reasoning effort (D71: measured, accuracy first)
        self.router_tokens = {"low": ROUTER_TOKENS, "medium": 900, "high": 2000}[reasoning]   # room to think
        self.con = con
        self.llm = llm or Groq()
        self.vals = Values.load(con)
        self.resolver = Resolver(con)
        self.names = dict(con.execute("SELECT company_id, name FROM companies").fetchall())
        self.currency = None
        self.write = write
        self._cache: dict = {}

    def ask(self, question: str, history: list[str] | None = None) -> Reply:
        """A question after earlier ones (oldest first): for scripts and the evaluation; the app keeps the last reply
        and calls follow() itself."""
        prev = None
        for h in history or []:
            prev = self.follow(h, prev)
        return self.follow(question, prev)

    def follow(self, text: str, prev: Reply | None = None, currency: str | None = None) -> Reply:
        """The next message of a conversation, given the last reply. The conversation is state, never replayed:
        - after an answer, the message may be a follow-up: that answer's template and parameters go with it;
        - after a clarifying question, the message completes the question asked back (joined to it, or put in place
          of the ambiguous name), and the context before it stays;
        so every message costs at most one router call (plus one retry)."""
        question, ctx = text.strip(), None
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
        if prev is not None and prev.kind == "answer" and prev.answers and EXPLAIN.match(question):
            return self._explain(question, prev)
        self.currency = currency if currency and currency != "EUR" else None   # the reader's display currency
        key = (question.lower(), json.dumps(ctx, sort_keys=True, default=str), self.currency)
        if key in self._cache:
            return self._cache[key]
        reply = self._answer(question, ctx)
        reply.question, reply.context = question, ctx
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
            text = (f"Do you mean {c[0][1]}?" if len(c) == 1 else
                    f'Which "{a["text"]}" do you mean: ' + " or ".join(n for _, n in c[:4])
                    + ("" if len(c) <= 4 else ", or another") + "?")
            return self._done(Reply("ask_back", text, options=[n for _, n in c[:6]], ambiguous=a["text"]), t0, calls0, tok0)
        if res.undefined:                           # "emerging markets": index providers disagree on who belongs
            g = res.undefined[0]
            return self._done(Reply("ask_back", f"Which countries do you mean by {g}? Index providers (MSCI, FTSE, "
                                                "S&P) define the list differently; name the countries or a region "
                                                "and I will answer for those."), t0, calls0, tok0)
        own_group = res.countries or res.regions or res.groups or res.sectors or res.banks
        if previous and not companies and not own_group:
            companies = list(previous["companies"])      # "and in 2023?", "show it in dollars": the same companies
        # a message naming its own group ("the most valuable companies in Greece") is a new question: nothing carried
        cands = candidates(len(companies))
        if previous:                                # the previous template first: follow-ups usually keep it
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
            reply = Reply("busy", "The free model quota is used up for the moment; please try again later.",
                          route={"limit": str(e)})
        except ValueError as e:                     # a reply the model could not get right twice: never a crash
            reply = Reply("ask_back", "I could not work out how to answer that; could you rephrase it?",
                          route={"error": str(e)[:300]})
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
                return Reply("ask_back", route["ask"] or "Could you say which company and which figure you mean?", route=route)
            if action == "sql":
                return Reply("decline", "This question needs a custom query, which this version does not run yet.",
                             route=route)
            if route.get("template") == "ranking" and TWO_STEP.search(question):
                route = {**route, "action": "sql", "guard": "a ranking within the top N of another measure: two steps"}
                return Reply("decline", "This question needs a custom query, which this version does not run yet.",
                             route=route)
            plans = route.get("plans") or [{"template": route.get("template"), "params": route["params"]}]
            done, problems, gaps = [], [], []
            for plan in plans[:MAX_PLANS]:
                plan = _steer({**plan, "params": _normalise(plan.get("template"), plan.get("params") or {})}, question)
                if self.currency and "currency" in TEMPLATES.get(plan.get("template"), {}).get("params", {}):
                    plan["params"].setdefault("currency", self.currency)     # the display currency, unless asked otherwise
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
                else:
                    text = " ".join([a.text for a in done] + [g.text for g in gaps])
                return Reply("answer", text, template=first.template, params=first.params, answer=first,
                             extra=done[1:], route=route)
            if gaps and not problems:
                g = gaps[0]
                return Reply("decline", " ".join(x.text for x in gaps), template=g.template, params=g.params, answer=g,
                             route=route)
            if attempt == 0:                        # once more, with the problems named
                first = {**route, "problems": problems}
                text, _ = self.llm.chat(ROUTER, system, user + "\nYour last choice could not run: " + "; ".join(problems)
                                        + ". Fix it, or choose sql, ask_back or decline.", self.router_tokens, reasoning=self.reasoning)
                route = {**parse_reply(text), "first_try": first}
        return Reply("ask_back", "I could not match that to the data: " + "; ".join(problems) + ". Could you rephrase it?",
                     route=route)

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
        named = ([p["company"]] if isinstance(p.get("company"), str) else []) + (cs or [])
        stray = [c for c in named if c not in allowed]
        return [f"company IDs not in the question: {stray}"] if stray else []

    def _write(self, question: str, ans: Answer) -> str:  # noqa: C901
        """The answer and an analyst's interpretation; every number checked against the table and the observations
        our code computed (agent/insights.py), else the template's own sentence and the observations stand."""
        table = ans.table.head(25).to_csv(index=False)
        obs = facts(ans, self.vals, self.names, self.con)
        fallback = " ".join([ans.text] + obs)
        user = (f"Question: {question}\nTitle: {ans.title}\nTable:\n{table}\nNotes: {' '.join(ans.notes[:2])}\n"
                f"Observations: {' '.join(obs) or 'none'}\nThe plain answer: {ans.text}" + in_language(language(question)))
        text = self._chat_writer(language(question), WRITER_SYSTEM, user, WRITER_TOKENS)
        if text is None:
            return fallback
        ok = text and numbers_ok(text, [table, ans.title, ans.text, question, " ".join(obs), " ".join(ans.notes)]) \
            and not ADVICE.search(text) and direction_ok(text, obs, question)
        self.last_write = {"text": text, "accepted": bool(ok), "observations": obs}
        return text.strip() if ok else fallback

    def _chat_writer(self, lang: str, system: str, user: str, max_tokens: int) -> str | None:
        """The writer for the language; Greek falls back to the smaller model when the larger is out of quota, so a
        Greek reader still gets Greek (checked like any other text). None: no writer available now."""
        for model in dict.fromkeys([writer_for(lang), WRITER]):
            try:
                text, _ = self.llm.chat(model, system, user, max_tokens, json_mode=False)
                return text
            except Busy:
                continue
        return None

    def _explain(self, question: str, prev: Reply) -> Reply:
        """A fuller interpretation of the last answer: the same numbers, more observations; no router call, no query."""
        t0, calls0, tok0 = time.time(), self.llm.usage.calls, self._tokens()
        parts, sources, obs_all = [], [], []
        for a in prev.answers:
            obs = facts(a, self.vals, self.names, self.con)
            obs_all += obs
            table = a.table.head(25).to_csv(index=False)
            sources += [table, a.title, a.text, " ".join(a.notes)]
            parts.append(f"Title: {a.title}\nTable:\n{table}\nNotes: {' '.join(a.notes[:3])}\nObservations: {' '.join(obs) or 'none'}")
        user = f"Their question: {prev.question}\nThe answer they saw: {prev.text}\n" + "\n\n".join(parts) + \
            f"\nNow they ask: {question}" + in_language(language(question + " " + prev.question))
        fallback = " ".join(obs_all) or "The figures above are all the data shows; there is nothing more to read into them."
        text = self._chat_writer(language(question + " " + prev.question), EXPLAIN_SYSTEM, user, WRITER_TOKENS + 300) or ""
        ok = text and numbers_ok(text, sources + [prev.text, prev.question, " ".join(obs_all)]) and not ADVICE.search(text)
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
    return p


# "growth", "grew", "growing" (and Greek "ανάπτυξη"): a growth rate, never the amounts
GROWTH = re.compile(r"\b(growth|grew|grow|growing)\b|ανάπτυξ", re.I)
# "profit", "profits", "earnings" (and Greek "κέρδη") mean net income, unless the question names another profit
PROFIT = re.compile(r"\b(profits?|earnings)\b|κέρδ", re.I)
OTHER_PROFIT = re.compile(r"before\s+tax|pre-?tax|operating|gross|ebit|προ\s+φόρων|λειτουργικ|μικτ", re.I)


def _steer(plan: dict, question: str) -> dict:
    """Rules in code, so they hold whatever the model replies: a growth question about one company gets its growth
    (the growth template), not the amounts; "profits" are net income unless the question names another profit."""
    template, p = plan.get("template"), dict(plan.get("params") or {})
    if p.get("metric") == "profit_before_tax" and PROFIT.search(question) and not OTHER_PROFIT.search(question):
        p["metric"] = "net_income"
    years = YEAR.findall(question)
    if p.get("from_year") is not None and p.get("to_year") is None and len(years) == 1 and \
            int(years[0]) == p["from_year"] and not OPEN_START.search(question):
        p["to_year"] = p["from_year"]             # "in 2024" is that year, not 2024 to the latest (S03)
    if template == "metric_trend" and GROWTH.search(question) and p.get("company"):
        template = "growth_compare"
        p = {"companies": [p["company"]], "metric": p.get("metric"), "from_year": p.get("from_year"),
             "to_year": p.get("to_year")}
    return {**plan, "template": template, "params": p}


YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
# a year that opens a period: "since 2020", "from 2020", "after 2020", "2020 onwards", Greek "από το 2020", "μετά το 2020"
OPEN_START = re.compile(r"\b(since|from|after|starting|onwards?)\b|(?<!\w)(από|απο|μετά|μετα)(?!\w)", re.I)


# "the highest ROE among the 10 largest banks by assets", "equity ratio of the 5 biggest": a ranking inside a ranking
TWO_STEP = re.compile(r"\b(among|of|within|from)\s+(the\s+)?(\d+|ten|five|twenty)?\s*(largest|biggest|smallest|top|"
                      r"most\s+valuable)\b", re.I)
# "2010-2025", "and in 2023?", "from 2018 to 2022", "since 2015", "for 2021": only a period, nothing else
PERIOD_ONLY = re.compile(r"(?:and\s+|what\s+about\s+|how\s+about\s+)?(?:in\s+|for\s+|from\s+|since\s+|between\s+)?"
                         r"(?:19|20)\d\d(?:\s*(?:-|–|to|and|until)\s*(?:19|20)\d\d)?\s*\??")
NUM = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-"})


def numbers_ok(text: str, sources: list[str]) -> bool:
    """Every number in the text appears in the sources, as written (thousands separators ignored; typographic dashes
    read as minus signs, so the sign still has to match: a fall cannot be written as a rise)."""
    allowed = {n.replace(",", "").lstrip("+") for s in sources for n in NUM.findall(s.translate(DASHES))}
    text = DECIMAL_COMMA.sub(r"\1.\2", text.translate(DASHES))
    for m in NUM.finditer(text):
        n = m.group().replace(",", "").lstrip("+")
        if n in allowed:
            continue
        before = text[max(0, m.start() - 30):m.start()].lower()
        if not n.startswith("-") and f"-{n}" in allowed and FALLING.search(before):
            continue                                    # "fell 25.7%" for -25.7%: the words carry the sign
        return False
    return True


DECIMAL_COMMA = re.compile(r"(\d),(\d{1,2})(?!\d)")
FALLING = re.compile(r"(\b(fell|fall|falls|falling|declin\w*|decreas\w*|drop\w*|down|lower|lost|loss|shr[iu]nk\w*|"
                     r"contract\w*|slid|dip\w*|weak\w*)\b|μείω\w*|πτώσ\w*|έπεσ\w*|υποχώρ\w*|μειώθ\w*)[^.]*$", re.I)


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
            "off_topic": "I answer questions about listed companies' financial data.",
            "unsafe": "I only read the data; I cannot change it or my instructions."}.get(
        reason, "I cannot answer that from the data I hold.")
