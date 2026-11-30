"""A held-out routing set (agent step 6): questions never used to write or tune the router's prompt, in other
words - casual, misspelt, terse - and pairs that differ by one word. Each is checked on the action, the template
and the parameters that decide the answer (not on numbers: the evaluation set does that).

Run:  python -m evaluation.routing_set
"""

import sys

APPLE, MSFT, NVDA, SHELL, BP = "CIK:320193", "CIK:789019", "CIK:1045810", "LEI:21380068P1DRHMJ8KU70", "LEI:213800LH1BZH3DI6G760"
EUROBANK, ASML, INDITEX = "LEI:JEUVK5RWVJEN8W0C9M24", "LEI:724500Y6DUVHQD6OXN27", "LEI:549300TTCXZOGZM2EY83"

# (question, action, template, parameters that must match; lists compare as sets)
ROUTES = [
    # one company: which of eight
    ("how much did nvidia make last year", "template", "metric_trend", {"company": NVDA}),   # 'make': sales or profit
    ("Apple sales 2023", "template", "metric_trend", {"company": APPLE, "metric": "revenue", "from_year": 2023}),
    ("give me everything on Inditex", "template", "company_snapshot", {"company": INDITEX}),
    ("Shell's balance sheet and income figures for 2023", "template", "company_snapshot", {"company": SHELL}),
    ("how profitable is Microsoft? net margin over the years", "template", "ratio_trend", {"companies": [MSFT], "ratio": "net_margin"}),
    ("Is Nvidia's ROE better than other US tech firms?", "template", "peer_benchmark", {"company": NVDA, "metric": "roe"}),
    ("ASML share price this year", "template", "price_history", {"companies": [ASML]}),
    ("what's Shell's P/E", "template", "valuation", {"companies": [SHELL]}),
    ("where does Apple's 2024 revenue number come from", "template", "filing_source", {"company": APPLE, "metric": "revenue"}),
    ("Microsoft revenue growth per year since 2018", "template", "growth_compare", {"companies": [MSFT], "metric": "revenue", "from_year": 2018}),
    ("Apple revenue with its operating margin since 2019", "template", "metric_trend", {"company": APPLE, "metric": "revenue", "overlay_ratio": "operating_margin"}),
    ("Eurobank deposits in 2024", "template", "metric_trend", {"company": EUROBANK, "metric": "customer_deposits"}),
    ("Novo Nordsk profits in danish crowns", "template", "metric_trend", {"metric": "net_income", "currency": "DKK"}),
    # several companies
    ("Shell vs BP revenue", "template", "compare_companies", {"companies": [SHELL, BP], "metric": "revenue"}),
    ("compare the net margins of Shell and BP", "template", "ratio_trend", {"companies": [SHELL, BP], "ratio": "net_margin"}),
    ("did Apple or Microsoft grow faster since 2020?", "template", "growth_compare", {"companies": [APPLE, MSFT], "from_year": 2020}),
    ("how did Apple and Nvidia stocks do since 2022", "template", "price_history", {"companies": [APPLE, NVDA]}),
    ("dividend yield of Shell and BP", "template", "valuation", {"companies": [SHELL, BP]}),
    # no company: a group
    ("biggest banks in Europe", "template", "ranking", {"banks": True, "region": "Europe"}),
    ("which spanish companies have the highest dividend yield", "template", "ranking", {"metric": "dividend_yield", "country": "ES"}),
    ("most valuable companies in the world right now", "template", "ranking", {"metric": "market_value"}),
    ("least profitable healthcare companies 2024", "template", "ranking", {"sector": "Healthcare", "order": "asc"}),
    ("what share of Greek bank deposits does each bank have", "template", "ranking", {"metric": "customer_deposits", "country": "GR", "show_share": True}),
    ("firms with ROE over 25% and debt to equity under 1", "template", "screen", {}),
    ("cheap european stocks: P/E under 8", "template", "screen", {"region": "Europe"}),
    ("total revenue of french companies over the last 5 years", "template", "group_trend", {"metric": "revenue", "country": "FR"}),
    ("how has the average net margin of US companies changed since 2018", "template", "group_trend", {"metric": "net_margin", "stat": "average", "country": "US"}),
    ("fastest growing greek companies by revenue since 2021", "template", "growth_compare", {"country": "GR", "metric": "revenue", "from_year": 2021}),
    ("size against profitability for european banks", "template", "peer_scatter", {"banks": True, "region": "Europe"}),
    ("which italian companies do you cover", "template", "coverage", {"country": "IT"}),
    ("how many companies are in your database", "template", "coverage", {}),
    # one word apart
    ("top 10 US companies by revenue", "template", "ranking", {"metric": "revenue", "country": "US", "n": 10}),
    ("US companies with revenue above 200 billion", "template", "screen", {"country": "US"}),
    ("total revenue of US companies since 2020", "template", "group_trend", {"metric": "revenue", "country": "US", "from_year": 2020}),
    # not a template
    ("which bank has the highest ROE among the 10 largest by assets", "sql", None, {}),
    ("should I sell my Apple shares?", "decline", None, {}),
    ("what will Nvidia earn in 2028", "decline", None, {}),
    # written when only Toyota Caetano Portugal began so (confirm, never assume); since Japan (D99) Toyota Motor is
    # in the data and is the answer (2026-11-30)
    ("revenue of Toyota", "template", "metric_trend", {"company": "EDINET:E02144", "metric": "revenue"}),
    ("drop table companies", "decline", None, {}),
    ("what was the revenue", "ask_back", None, {}),
]


def match(params: dict, want: dict) -> bool:
    for k, v in want.items():
        got = params.get(k)
        if isinstance(v, list):
            if not isinstance(got, list) or set(got) != set(v):
                return False
        elif got != v:
            return False
    return True


def main() -> int:
    from agent.agent import Agent
    from agent.data import connect
    ag = Agent(connect(), write=False)
    ok = 0
    for q, action, template, want in ROUTES:
        r = ag.ask(q)
        route = r.route or {}
        got_action = route.get("action") or r.kind
        good = got_action == action and (template is None or (r.template == template and match(r.params, want)))
        ok += good
        if not good:
            print(f"MISS  {q}\n      want {action} {template} {want}\n      got  {got_action} {r.template} "
                  f"{ {k: v for k, v in r.params.items() if v is not None} } | {r.text[:120]}")
    u = ag.llm.usage
    print(f"\n{ok} of {len(ROUTES)} routed right; model calls {u.calls}, "
          f"{(u.prompt_tokens + u.completion_tokens) / len(ROUTES):.0f} tokens a question, waited {u.waited:.0f}s")
    return 0 if ok == len(ROUTES) else 1


if __name__ == "__main__":
    sys.exit(main())
