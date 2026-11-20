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

import re
import time
from dataclasses import dataclass, field

import duckdb

from agent.catalog import TEMPLATES, ParamError, Values, candidates
from agent.entities import Resolver
from agent.llm import ROUTER, WRITER, Busy, Groq
from agent.prompt import parse_reply, system_prompt, user_message
from agent.templates import Answer, run

ROUTER_TOKENS = 400        # the reply's reserved length: counted against the minute's budget up front
WRITER_TOKENS = 300
WRITE = {"metric_trend", "compare_companies", "ratio_trend", "group_trend", "growth_compare", "peer_benchmark",
         "price_history"}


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
        self.write = write
        self._cache: dict = {}

    def ask(self, question: str, history: list[str] | None = None) -> Reply:
        """history: the earlier questions of the conversation, oldest first."""
        key = (question.strip().lower(), tuple(h.strip().lower() for h in history or []))
        if key in self._cache:
            return self._cache[key]
        previous = None
        if history:
            prev = self.ask(history[-1], history[:-1])
            if prev.kind == "answer":
                previous = {"question": history[-1], "template": prev.template,
                            "params": {k: v for k, v in prev.params.items() if v is not None}, "companies": prev.companies}
        reply = self._answer(question, previous)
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
            return self._done(Reply("ask_back", text), t0, calls0, tok0)
        if previous and not companies:
            companies = list(previous["companies"])
        cands = candidates(len(companies))
        if previous and previous["template"] not in cands:
            cands.append(previous["template"])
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
                return Reply("decline", _decline_text(route["decline_reason"]), route=route)
            if action == "ask_back":
                return Reply("ask_back", route["ask"] or "Could you say which company and which figure you mean?", route=route)
            if action == "sql":
                return Reply("decline", "This question needs a custom query, which this version does not run yet.",
                             route=route)
            if route.get("template") == "ranking" and TWO_STEP.search(question):
                route = {**route, "action": "sql", "guard": "a ranking within the top N of another measure: two steps"}
                return Reply("decline", "This question needs a custom query, which this version does not run yet.",
                             route=route)
            route["params"] = _normalise(route.get("template"), route["params"])
            problems = self._check(route, allowed, cands)
            if not problems:
                try:
                    ans = run(self.con, self.vals, route["template"], route["params"])
                except ParamError as e:
                    problems = e.problems
                else:
                    if ans.kind == "no_data":
                        return Reply("decline", ans.text, template=route["template"], params=ans.params, answer=ans, route=route)
                    text = self._write(question, ans) if self.write and ans.template in WRITE and len(ans.rows) > 1 else ans.text
                    return Reply("answer", text, template=ans.template, params=ans.params, answer=ans, route=route)
            if attempt == 0:                        # once more, with the problems named
                first = {**route, "problems": problems}
                text, _ = self.llm.chat(ROUTER, system, user + "\nYour last choice could not run: " + "; ".join(problems)
                                        + ". Fix it, or choose sql, ask_back or decline.", self.router_tokens, reasoning=self.reasoning)
                route = {**parse_reply(text), "first_try": first}
        return Reply("ask_back", "I could not match that to the data: " + "; ".join(problems) + ". Could you rephrase it?",
                     route=route)

    def _check(self, route: dict, allowed: set, cands: list) -> list[str]:
        t = route["template"]
        if t not in TEMPLATES:
            return [f"unknown template {t!r}"]
        if t not in cands:
            return [f"{t} does not fit a question naming {len(allowed)} companies"]
        p = route["params"]
        named = ([p["company"]] if isinstance(p.get("company"), str) else []) + (p.get("companies") or [])
        stray = [c for c in named if c not in allowed]
        return [f"company IDs not in the question: {stray}"] if stray else []

    def _write(self, question: str, ans: Answer) -> str:
        table = ans.table.head(25).to_csv(index=False)
        user = (f"Question: {question}\nTitle: {ans.title}\nTable:\n{table}\nNotes: {' '.join(ans.notes[:2])}\n"
                "Answer in 2-3 plain sentences from the table only. Copy every number exactly as it is written in the "
                "table (same units and rounding); write no number that is not in the table. No advice, no forecast.")
        try:
            text, _ = self.llm.chat(WRITER, "You write short, exact answers about financial data.", user, WRITER_TOKENS,
                                    json_mode=False)
        except Busy:
            return ans.text
        return text.strip() if text and numbers_ok(text, [table, ans.title, ans.text, question]) else ans.text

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
    return p


# "the highest ROE among the 10 largest banks by assets", "equity ratio of the 5 biggest": a ranking inside a ranking
TWO_STEP = re.compile(r"\b(among|of|within|from)\s+(the\s+)?(\d+|ten|five|twenty)?\s*(largest|biggest|smallest|top|"
                      r"most\s+valuable)\b", re.I)
NUM = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


def numbers_ok(text: str, sources: list[str]) -> bool:
    """Every number in the text appears in the sources, as written (thousands separators ignored)."""
    allowed = {n.replace(",", "").lstrip("+") for s in sources for n in NUM.findall(s)}
    return all(n.replace(",", "").lstrip("+") in allowed for n in NUM.findall(text))


def _decline_text(reason: str | None) -> str:
    return {"advice": "I only report the companies' figures; I do not give investment advice.",
            "forecast": "I only have reported figures, not forecasts.",
            "not_in_data": "That is not in the data I hold.",
            "off_topic": "I answer questions about listed companies' financial data.",
            "unsafe": "I only read the data; I cannot change it or my instructions."}.get(
        reason, "I cannot answer that from the data I hold.")
