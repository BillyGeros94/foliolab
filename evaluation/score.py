"""Score an agent on the evaluation set (agent step 3). Any agent is a function
    answer(question: str, history: list[str]) -> dict with
        kind:     'answer', 'ask_back' or 'decline'
        template: the template it used (None for model-written SQL)
        params:   its parameters
        rows:     [(key, value), ...] in the gold query's key format (empty unless kind is 'answer')
Scores: the right kind; for answers, the right template and parameters, and the right numbers (every gold
key present with a value within 2% - the owner's bar, "correct at the shown scale"; ordered questions in
the gold order). The gold answer is computed from the current serving database each run.

Agents: 'stub' declines everything (the floor); 'templates' is the oracle of step 5 - it is handed each question's
expected template and parameters and runs our templates, so it scores the templates' numbers alone (its kinds
for ask-back and decline questions are given, not earned).

Run from the repo root:  python -m evaluation.score [--agent stub|templates]
"""

import argparse
import json
import sys
import time
from pathlib import Path

import duckdb

from evaluation.questions import QUESTIONS

SERVING = Path("data/serving.duckdb")
BUSY_STOP = 3                                   # refused for the quota this many times in a row: the day is spent
RUNS = Path("data/checks/eval_runs")          # private: every run of the real agent
TOLERANCE = 0.02
from agent.catalog import TEMPLATES as _CATALOG  # noqa: E402

TEMPLATES = set(_CATALOG) | {"company_vs_macro", "macro_trend"}     # the catalog's, and the two that come with macro data


def gold_rows(con: duckdb.DuckDBPyConnection, sql: str) -> list[tuple]:
    return [(str(k), None if v is None else float(v)) for k, v in con.execute(sql).fetchall()]


def close(a: float | None, b: float | None, tol: float = TOLERANCE) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if b == 0:
        return abs(a) < 1e-9
    return abs(a / b - 1) <= tol


def rows_match(got: list[tuple], gold: list[tuple], ordered: bool) -> bool:
    if ordered:
        return [k for k, _ in got] == [k for k, _ in gold] and all(close(a, b) for (_, a), (_, b) in zip(got, gold))
    g = dict(got)
    return set(g) == {k for k, _ in gold} and all(close(g[k], v) for k, v in gold)


def values_match(got: list[tuple], gold: list[tuple]) -> bool:
    """The same numbers whatever the keys (the README comparison, 2026-11-30): the SQL writer may key the right
    figures by a name or a year where a template keys them by the company's ID; each gold value matched once."""
    want = sorted(v for _, v in gold if v is not None)
    have = sorted(v for _, v in got if v is not None)
    if len(want) != len(have) or not want:
        return len(want) == len(have) == 0 and len(gold) == len(got)
    return all(close(a, b) for a, b in zip(have, want))


def params_match(got: dict, want: dict) -> bool:
    """Every expected parameter as expected; lists compare as sets; None in the expectation means 'the default'."""
    for k, v in want.items():
        if v is None:
            continue
        x = got.get(k)
        if isinstance(v, list) and v and isinstance(v[0], dict):     # conditions: the expected fields, any order
            keys = sorted(set().union(*v))
            norm = lambda ds: sorted(tuple((k, d.get(k)) for k in keys) for d in ds)
            if not isinstance(x, list) or norm(x) != norm(v):
                return False
        elif isinstance(v, list):
            if not isinstance(x, list) or set(x) != set(v):
                return False
        elif x != v:
            return False
    return True


def score(agent, con: duckdb.DuckDBPyConnection, questions: list[dict] = QUESTIONS, after=None) -> list[dict]:
    """after(results): called after each question (the groq run saves its log there, so a crash loses nothing). An
    exception in one question is recorded as its answer ('error') and the run goes on (2026-11-29: one Groq error
    ended a run and lost every answer before it)."""
    out, busy_in_a_row = [], 0
    for qn in questions:
        if busy_in_a_row >= BUSY_STOP:
            # the day's quota is spent: the rest are not asked (each would be one more refused call)
            out.append({"id": qn["id"], "level": qn["level"], "not_run": True})
            continue
        try:
            a = agent(qn["question"], qn["history"])
        except Exception as e:                       # noqa: BLE001 - scored as wrong, named, never the end of the run
            a = {"kind": "error", "error": f"{type(e).__name__}: {str(e)[:200]}"}
        if a.get("kind") == "busy":
            # not answered for the quota (2026-12-01: 41 of 57 counted wrong, the score 28%): not run, never wrong
            busy_in_a_row += 1
            out.append({"id": qn["id"], "level": qn["level"], "not_run": True})
            if after:
                after(out)
            continue
        busy_in_a_row = 0
        r = {"id": qn["id"], "level": qn["level"], "kind_ok": a.get("kind") == qn["kind"],
             "template_ok": None, "params_ok": None, "answer_ok": None}
        if qn["kind"] == "answer":
            gold = gold_rows(con, qn["gold_sql"])
            # only an answer can have the right template: a refusal has none, which would "match" level-2 questions
            r["template_ok"] = r["kind_ok"] and a.get("template") == qn["template"]
            r["params_ok"] = r["template_ok"] and params_match(a.get("params") or {}, qn["params"])
            r["answer_ok"] = r["kind_ok"] and rows_match(a.get("rows") or [], gold, qn["ordered"])
            r["values_ok"] = r["kind_ok"] and (r["answer_ok"] or values_match(a.get("rows") or [], gold))
        r["ok"] = r["kind_ok"] and r["answer_ok"] is not False
        r["ok_values"] = r["kind_ok"] and r.get("values_ok", True) is not False
        if a.get("error"):
            r["error"] = a["error"]
        out.append(r)
        if after:
            after(out)
    return out


def not_run(results: list[dict]) -> list[str]:
    """The questions the quota left unasked: run them later with --only, never scored."""
    return [r["id"] for r in results if r.get("not_run")]


def report(results: list[dict]) -> str:
    skipped = not_run(results)
    results = [r for r in results if not r.get("not_run")]
    lines = [f"{'level':10} {'questions':>9} {'right kind':>10} {'template':>9} {'numbers':>8} {'overall':>8}"]
    levels = list(dict.fromkeys(r["level"] for r in results)) + ["all"]
    for lv in levels:
        rs = [r for r in results if lv == "all" or r["level"] == lv]
        ans = [r for r in rs if r["answer_ok"] is not None]
        pct = lambda n, d: f"{100 * n / d:.0f}%" if d else "-"
        lines.append(f"{lv:10} {len(rs):>9} {pct(sum(r['kind_ok'] for r in rs), len(rs)):>10} "
                     f"{pct(sum(bool(r['template_ok']) for r in ans), len(ans)):>9} "
                     f"{pct(sum(bool(r['answer_ok']) for r in ans), len(ans)):>8} {pct(sum(r['ok'] for r in rs), len(rs)):>8}")
    rs = results
    if rs and "ok_values" in rs[0]:
        lines.append(f"overall with numbers matched by value only (any keys): "
                     f"{100 * sum(r['ok_values'] for r in rs) / len(rs):.0f}% - the comparison's fair measure for SQL")
    if skipped:
        lines.append(f"not run (the quota): {len(skipped)} - scored on the {len(results)} asked; the rest later with "
                     f"--only {' '.join(skipped)}")
    return "\n".join(lines)


def stub_agent(question: str, history: list[str]) -> dict:
    """Declines everything: the floor every real agent must beat, and a test of the scorer."""
    return {"kind": "decline", "template": None, "params": {}, "rows": []}


def template_oracle(con: duckdb.DuckDBPyConnection):
    """The templates on the expected template and parameters (agent step 5)."""
    from agent.catalog import Values
    from agent.templates import run
    vals = Values.load(con)
    # by text and history: two follow-ups can share a text ("and in 2023?") after different questions
    by_question = {(qn["question"], tuple(qn["history"] or [])): qn for qn in QUESTIONS}

    def agent(question: str, history: list[str]) -> dict:
        qn = by_question[(question, tuple(history or []))]
        if qn["kind"] != "answer" or not qn["template"]:
            return {"kind": qn["kind"] if qn["kind"] != "answer" else "decline", "template": None, "params": {}, "rows": []}
        a = run(con, vals, qn["template"], qn["params"])
        return {"kind": "answer" if a.kind == "answer" else "decline", "template": a.template, "params": a.params,
                "rows": a.rows}
    return agent


def failures(results: list[dict]) -> str:
    bad = [r for r in results if not r.get("not_run") and (not r["ok"] or r["template_ok"] is False
                                                           or r["params_ok"] is False)]
    return "\n".join(f"  {r['id']}: kind {r['kind_ok']}, template {r['template_ok']}, params {r['params_ok']}, "
                     f"numbers {r['answer_ok']}" for r in bad)


def chart_kind(fig) -> str | None:
    """What kind of chart an answer drew, for evaluation.variety: 'line' (a plotly scatter drawn with lines),
    'scatter', 'bar', ... or 'two panels'; None without a chart."""
    if fig is None:
        return None
    if "yaxis2" in fig.layout:
        return "two panels"
    kinds = {("line" if "lines" in (t.mode or "") else "scatter") if t.type == "scatter" else t.type for t in fig.data}
    return "+".join(sorted(kinds))


def groq_agent(con: duckdb.DuckDBPyConnection, log: list, write: bool = False, mode: str = "both"):
    """The real agent (step 6): router and templates; the writer off by default (the numbers are scored, not the prose);
    write=True also records each note and the writer's verdict, for evaluation.variety (phase 5b step 9). mode: the
    README comparison (agent.agent.MODES): both (the app), templates only, SQL only."""
    from agent.agent import Agent
    from agent.llm import Groq
    ag = Agent(con, Groq(max_wait=120), write=write, mode=mode)     # an evaluation waits out a minute's reset

    def agent(question: str, history: list[str]) -> dict:
        ag.last_write = None
        r = ag.ask(question, history)
        chart = chart_kind(r.answer.chart) if r.answer is not None else None
        log.append({"question": question, "kind": r.kind, "template": r.template, "params": r.params, "route": r.route,
                    "text": r.text, "calls": r.calls, "tokens": r.tokens, "seconds": round(r.seconds, 2),
                    "chart": chart, "write": getattr(ag, "last_write", None) if write else None})
        return {"kind": r.kind, "template": r.template, "params": r.params, "rows": r.rows}
    return agent, ag


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score an agent on the evaluation set")
    ap.add_argument("--agent", default="stub", choices=["stub", "templates", "groq"], help="which agent")
    ap.add_argument("--only", nargs="*", help="question IDs to run (default: all)")
    ap.add_argument("--write", action="store_true", help="groq: the writer on, notes saved for evaluation.variety")
    ap.add_argument("--mode", default="both", choices=["both", "templates", "sql"],
                    help="groq: the README comparison - templates only, SQL only, or both (the app)")
    args = ap.parse_args(argv)
    questions = [q for q in QUESTIONS if not args.only or q["id"] in args.only]
    log: list = []
    if args.agent in ("templates", "groq"):
        from agent.data import connect
        con = connect(SERVING)
        if args.agent == "templates":
            agent = template_oracle(con)
        else:
            agent, ag = groq_agent(con, log, write=args.write, mode=args.mode)
    else:
        con = duckdb.connect(str(SERVING), read_only=True)
        agent = stub_agent
    t0 = time.time()
    out = RUNS / time.strftime("%Y-%m-%d_%H%M%S" + ("" if args.mode == "both" else f"_{args.mode}") + ".json")
    by_q = {q["question"]: q["id"] for q in QUESTIONS}

    def save(results):
        """The run so far, after every question (groq): a stopped run keeps what it has."""
        out.parent.mkdir(parents=True, exist_ok=True)
        for e in log:
            e["id"] = by_q.get(e["question"])
        out.write_text(json.dumps({"results": results, "log": log}, indent=1, default=str), encoding="utf-8")

    results = score(agent, con, questions, after=save if args.agent == "groq" else None)
    print(report(results))
    if failures(results):
        print("not right:\n" + failures(results))
    errors = [r for r in results if r.get("error")]
    if errors:
        print("errors:\n" + "\n".join(f"  {r['id']}: {r['error']}" for r in errors))
    if args.agent == "groq":
        u = ag.llm.usage
        print(f"\nmodel calls {u.calls}, tokens {u.prompt_tokens} in + {u.completion_tokens} out "
              f"({(u.prompt_tokens + u.completion_tokens) / max(1, len(questions)):.0f} a question), "
              f"waited for the rate limit {u.waited:.0f}s, total {time.time() - t0:.0f}s")
        save(results)
        print(f"run saved: {out}")
        if args.write:
            from evaluation.variety import measure, report as variety_report
            print("\n" + variety_report(measure(log)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
