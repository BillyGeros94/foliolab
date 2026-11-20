"""Score an agent on the evaluation set (agent step 3). Any agent is a function
    answer(question: str, history: list[str]) -> dict with
        kind:     'answer', 'ask_back' or 'decline'
        template: the template it used (None for model-written SQL)
        params:   its parameters
        rows:     [(key, value), ...] in the gold query's key format (empty unless kind is 'answer')
Scores: the right kind; for answers, the right template and parameters, and the right numbers (every gold
key present with a value within 2% - the owner's bar, "correct at the shown scale"; ordered questions in
the gold order). The gold answer is computed from the current serving database each run.

Run from the repo root:  python -m evaluation.score [--agent stub]
"""

import argparse
import sys
from pathlib import Path

import duckdb

from evaluation.questions import QUESTIONS

SERVING = Path("data/serving.duckdb")
TOLERANCE = 0.02
TEMPLATES = {"company_snapshot", "metric_trend", "compare_companies", "ranking", "ratio_trend", "growth_compare",
             "peer_scatter", "price_history", "valuation", "filing_source", "company_vs_macro", "macro_trend"}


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


def params_match(got: dict, want: dict) -> bool:
    """Every expected parameter as expected; lists compare as sets; None in the expectation means 'the default'."""
    for k, v in want.items():
        if v is None:
            continue
        x = got.get(k)
        if isinstance(v, list):
            if not isinstance(x, list) or set(x) != set(v):
                return False
        elif x != v:
            return False
    return True


def score(agent, con: duckdb.DuckDBPyConnection, questions: list[dict] = QUESTIONS) -> list[dict]:
    out = []
    for qn in questions:
        a = agent(qn["question"], qn["history"])
        r = {"id": qn["id"], "level": qn["level"], "kind_ok": a.get("kind") == qn["kind"],
             "template_ok": None, "params_ok": None, "answer_ok": None}
        if qn["kind"] == "answer":
            gold = gold_rows(con, qn["gold_sql"])
            # only an answer can have the right template: a refusal has none, which would "match" level-2 questions
            r["template_ok"] = r["kind_ok"] and a.get("template") == qn["template"]
            r["params_ok"] = r["template_ok"] and params_match(a.get("params") or {}, qn["params"])
            r["answer_ok"] = r["kind_ok"] and rows_match(a.get("rows") or [], gold, qn["ordered"])
        r["ok"] = r["kind_ok"] and r["answer_ok"] is not False
        out.append(r)
    return out


def report(results: list[dict]) -> str:
    lines = [f"{'level':10} {'questions':>9} {'right kind':>10} {'template':>9} {'numbers':>8} {'overall':>8}"]
    levels = list(dict.fromkeys(r["level"] for r in results)) + ["all"]
    for lv in levels:
        rs = [r for r in results if lv == "all" or r["level"] == lv]
        ans = [r for r in rs if r["answer_ok"] is not None]
        pct = lambda n, d: f"{100 * n / d:.0f}%" if d else "-"
        lines.append(f"{lv:10} {len(rs):>9} {pct(sum(r['kind_ok'] for r in rs), len(rs)):>10} "
                     f"{pct(sum(bool(r['template_ok']) for r in ans), len(ans)):>9} "
                     f"{pct(sum(bool(r['answer_ok']) for r in ans), len(ans)):>8} {pct(sum(r['ok'] for r in rs), len(rs)):>8}")
    return "\n".join(lines)


def stub_agent(question: str, history: list[str]) -> dict:
    """Declines everything: the floor every real agent must beat, and a test of the scorer."""
    return {"kind": "decline", "template": None, "params": {}, "rows": []}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score an agent on the evaluation set")
    ap.add_argument("--agent", default="stub", choices=["stub"], help="which agent (more come with the agent steps)")
    args = ap.parse_args(argv)
    con = duckdb.connect(str(SERVING), read_only=True)
    agent = {"stub": stub_agent}[args.agent]
    print(report(score(agent, con)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
