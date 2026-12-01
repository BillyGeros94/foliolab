"""Stress test the templates (agent step 5): random valid calls on the real serving database plus edge cases, each
answer checked against invariants that must always hold. Nothing is written.

    python tools/stress_templates.py [--calls 600] [--seed 7]

Invariants: no crash (only ParamError for invalid input); an answer has rows, a table and finite numbers; its
chart serialises; rankings are sorted and canonical; screens meet their conditions; group totals keep the same
companies every year; benchmark ranks lie within the peers; indexed prices start at 100; metric figures equal an
independent query; every call answers within MAX_SECONDS.
"""

import argparse
import math
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.catalog import TEMPLATES, ParamError, Values  # noqa: E402
from agent.data import connect  # noqa: E402
from agent.templates import run  # noqa: E402
from pipeline.measures import MARKET, RATIOS  # noqa: E402

MAX_SECONDS = 3.0


def pools(con, vals):
    one = lambda sql: [r[0] for r in con.execute(sql).fetchall()]
    return {
        "companies": one("SELECT company_id FROM companies WHERE company_id = canonical_id"),
        "big": one("""SELECT company_id FROM companies WHERE company_id = canonical_id AND market_value IS NOT NULL
                      ORDER BY market_value DESC LIMIT 300"""),
        "banks": one("SELECT company_id FROM companies WHERE company_id = canonical_id AND is_bank"),
        "no_prices": one("""SELECT company_id FROM companies c WHERE company_id = canonical_id
                            AND NOT EXISTS (SELECT 1 FROM prices_monthly p WHERE p.company_id = c.company_id) LIMIT 50"""),
        "metrics": [m for m in vals.metrics if m != "temporary_equity"],
        "currency_metrics": [m for m, v in vals.metrics.items() if v[2] == "currency" and m != "temporary_equity"],
        "measures": [m for m, v in vals.metrics.items() if v[2] == "currency" and m != "temporary_equity"]
                    + list(RATIOS) + list(MARKET),
        "countries": one("SELECT DISTINCT country FROM companies"),
        "sectors": sorted(vals.sectors),
        "regions": sorted(vals.regions),
        "currencies": ["EUR", "USD", "GBP", "SEK", "JPY", "CHF", "PLN"],
        "macro_areas": sorted(vals.areas),
    }


def rand_params(t, P, rnd, vals):
    pick = rnd.choice
    years = list(range(2015, vals.years[1] + 1))
    y1 = pick(years)
    y2 = min(vals.years[1], y1 + rnd.randint(0, 6))
    group = {}
    for k, pool in (("country", P["countries"]), ("region", P["regions"]), ("sector", P["sectors"])):
        if rnd.random() < 0.35:
            group[k] = pick(pool)
    if rnd.random() < 0.15:
        group["banks"] = True
    some = lambda k: rnd.sample(P["big"], k)
    co = pick(P["big"] if rnd.random() < 0.7 else P["companies"])
    if t == "company_snapshot":
        return {"company": co, **({"from_year": y1, "to_year": y2} if rnd.random() < 0.3 else
                                  {"year": pick(years)} if rnd.random() < 0.5 else {}),
                **({"currency": pick(P["currencies"])} if rnd.random() < 0.3 else {})}
    if t == "metric_trend":
        return {"company": co, "metric": pick(P["metrics"]), "from_year": y1, "to_year": y2,
                **({"currency": pick(P["currencies"])} if rnd.random() < 0.3 else {}),
                **({"overlay_ratio": pick(list(RATIOS))} if rnd.random() < 0.2 else {})}
    if t == "compare_companies":
        return {"companies": some(rnd.randint(2, 6)), "metric": pick(P["metrics"]), "from_year": y1, "to_year": y2,
                **({"currency": pick(P["currencies"])} if rnd.random() < 0.3 else {})}
    if t == "ranking":
        m = pick(P["measures"])
        return {"metric": m, "n": rnd.randint(1, 50), "order": pick(["desc", "asc"]),
                **({"year": pick(years)} if rnd.random() < 0.5 else {}), **group,
                **({"show_share": True} if m in P["currency_metrics"] + ["market_value"] and rnd.random() < 0.4 else {})}
    if t == "screen":
        conds = []
        for _ in range(rnd.randint(1, 3)):
            m = pick(P["measures"])
            u = vals.unit(m)
            if u == "percent":
                conds.append({"measure": m, "op": pick([">", "<", ">=", "<="]), "value": rnd.choice([0, 5, 10, 20, 50]), "unit": "%"})
            elif u == "multiple":
                conds.append({"measure": m, "op": pick([">", "<"]), "value": rnd.choice([1, 5, 10, 20]), "unit": "x"})
            else:
                conds.append({"measure": m, "op": pick([">", "<"]), "value": rnd.choice([1, 10, 100]), "unit": pick(["m", "bn"])})
        return {"conditions": conds, **({"year": pick(years)} if rnd.random() < 0.5 else {}), **group,
                **({"n": rnd.randint(1, 50)} if rnd.random() < 0.5 else {})}
    if t == "group_trend":
        m = pick(P["measures"])
        stat = pick(["total", "median", "average"]) if vals.unit(m) == "currency" else pick(["median", "average"])
        return {"metric": m, "stat": stat, "from_year": y1, "to_year": y2, **group}
    if t == "peer_benchmark":
        return {"company": co, "metric": pick(P["measures"]), **({"year": pick(years)} if rnd.random() < 0.4 else {}),
                **(group if rnd.random() < 0.3 else {})}
    if t == "ratio_trend":
        return {"companies": some(rnd.randint(1, 6)), "ratio": pick(list(RATIOS)), "from_year": y1, "to_year": y2}
    if t == "growth_compare":
        if rnd.random() < 0.5:
            return {"companies": some(rnd.randint(1, 6)), "metric": pick(P["metrics"]), "from_year": y1,
                    "to_year": max(y1 + 1, y2) if y1 < vals.years[1] else y1}
        g = {k: v for k, v in group.items() if k != "banks"} or {"country": pick(P["countries"])}
        return {"metric": pick(P["metrics"]), "from_year": y1, **g, "n": rnd.randint(1, 50)}
    if t == "peer_scatter":
        return {"x": pick(P["measures"]), "y": pick(P["measures"]), **({"year": pick(years)} if rnd.random() < 0.5 else {}), **group}
    if t == "price_history":
        start = f"{pick(range(2005, 2027))}-{rnd.randint(1, 12):02d}-01"
        return {"companies": some(rnd.randint(1, 4)) if rnd.random() < 0.9 else [pick(P["no_prices"] or P["big"])],
                "from_date": start, **({"frequency": pick(["daily", "monthly"])} if rnd.random() < 0.5 else {}),
                **({"currency": pick(P["currencies"])} if rnd.random() < 0.3 else {})}
    if t == "valuation":
        return {"companies": some(rnd.randint(1, 6)), "from_year": y1, "to_year": y2}
    if t == "filing_source":
        return {"company": co, **({"year": pick(years)} if rnd.random() < 0.5 else {}),
                **({"metric": pick(P["metrics"])} if rnd.random() < 0.5 else {})}
    if t == "coverage":
        return {**group, **({"by": pick(["list", "country", "sector"])} if rnd.random() < 0.4 else {})}
    if t in ("macro_trend", "company_vs_macro"):                     # phase 6: the macro templates (D97, D101)
        ind = pick(sorted(vals.indicators))
        my = list(range(vals.macro_years[0], vals.macro_years[1] + 1))
        if t == "macro_trend":
            areas = rnd.sample(P["macro_areas"], rnd.randint(1, 4))
            m1 = pick(my)
            return {"indicator": ind, "areas": areas, **({"from_year": m1, "to_year": min(my[-1], m1 + rnd.randint(0, 10))}
                                                        if rnd.random() < 0.6 else {})}
        return {"company": co, "measure": pick(P["currency_metrics"] + list(RATIOS)), "indicator": ind,
                **({"area": pick(P["macro_areas"])} if rnd.random() < 0.3 else {}),
                **({"from_year": y1, "to_year": y2} if rnd.random() < 0.6 else {})}
    raise KeyError(t)


EDGE = [   # (template, params, what must happen): 'answer', 'no_data', 'param_error' or 'either'
    ("ranking", {"metric": "revenue", "banks": True, "year": 2024}, "either"),      # banks report no revenue
    ("ranking", {"metric": "roe", "region": "Asia"}, "answer"),                     # Korea and Japan since 2026-11-23/24
    ("ranking", {"metric": "eps_basic"}, "param_error"),                           # per-share across companies
    ("screen", {"conditions": [{"measure": "net_margin", "op": ">", "value": 0.2}]}, "param_error"),   # no unit
    ("screen", {"conditions": [{"measure": "revenue", "op": ">", "value": 10, "unit": "%"}]}, "param_error"),
    ("screen", {"conditions": [{"measure": "net_margin", "op": ">", "value": 500, "unit": "%"}], "year": 2024}, "either"),
    ("group_trend", {"metric": "roe", "stat": "total"}, "param_error"),            # a total of a ratio
    ("group_trend", {"metric": "revenue", "country": "IS", "from_year": 2010, "to_year": 2024}, "no_data"),
    ("metric_trend", {"company": "CIK:320193", "metric": "revenue", "from_year": 2030}, "param_error"),
    ("compare_companies", {"companies": ["CIK:320193"], "metric": "revenue"}, "param_error"),
    ("price_history", {"companies": ["CIK:320193"], "from_date": "2024-02-30"}, "param_error"),
    ("price_history", {"companies": ["CIK:320193", "CIK:789019"], "from_date": "2026-11-01", "frequency": "daily"}, "answer"),
    ("valuation", {"companies": ["CIK:1038683"]}, "answer"),    # Ryanair: an ADR, valued per share by its reviewed ratio (D103)
    ("peer_benchmark", {"company": "LEI:5299009N55YRQC69CN08", "metric": "customer_deposits"}, "no_data"),
    ("coverage", {"country": "GR"}, "answer"),
    ("coverage", {}, "answer"),
    ("ranking", {"metric": "market_value", "n": 50, "show_share": True}, "answer"),
    ("ranking", {"metric": "total_assets", "country": "GR", "banks": True, "n": 4, "show_share": True, "year": 2024}, "answer"),
    ("company_snapshot", {"company": "CIK:320193", "year": 2024, "from_year": 2020}, "param_error"),
    ("macro_trend", {"indicator": "government_debt_pct_gdp", "areas": ["EU"]}, "no_data"),       # no EU series: never summed
    ("macro_trend", {"indicator": "gdp_growth", "areas": ["GR"], "to_year": 2031}, "param_error"),  # a forecast year
    ("macro_trend", {"indicator": "gdp_growth", "areas": ["ZZ"]}, "param_error"),
    ("macro_trend", {"indicator": "gdp_growth", "areas": ["GR", "XC", "1W"]}, "answer"),
    ("company_vs_macro", {"company": "LEI:JEUVK5RWVJEN8W0C9M24", "measure": "net_income", "indicator": "gdp_growth"}, "answer"),
    ("company_vs_macro", {"company": "CIK:320193", "measure": "pe", "indicator": "inflation"}, "param_error"),
]


def finite(v):
    return v is None or (isinstance(v, (int, float)) and math.isfinite(v)) or isinstance(v, str)


def check(con, vals, t, p, a) -> list[str]:
    errs = []
    if a.kind == "no_data":
        return [] if a.text else ["no_data without a reason"]
    if not a.rows:
        errs.append("an answer without rows")
    if a.table is None or a.table.empty:
        errs.append("an answer without a table")
    bad = [r for r in a.rows if not finite(r[1])]
    if bad:
        errs.append(f"non-finite numbers {bad[:3]}")
    if a.chart is not None:
        try:
            a.chart.to_json()
        except Exception as e:                          # noqa: BLE001
            errs.append(f"chart does not serialise: {e}")
    canon = {c for c, in con.execute("SELECT company_id FROM companies WHERE company_id = canonical_id").fetchall()}
    if t in ("ranking", "screen", "growth_compare", "peer_scatter") and not p.get("companies"):
        keys = [k for k, _ in a.rows if k not in ("median", "rank")]
        if not set(keys) <= canon:
            errs.append("a non-canonical company in a group answer")
    if t == "ranking":
        vs = [v for _, v in a.rows if v is not None]
        order = a.params["order"]
        if p["metric"] in vals.metrics:
            vs = [v for v in con.execute(f"""SELECT value_eur FROM figures WHERE metric = '{p['metric']}'
                    AND fiscal_year = {a.params['year']} AND company_id IN ({", ".join(repr(k) for k, _ in a.rows)})""").fetchall()]
            vs = sorted([v[0] for v in vs], reverse=order == "desc") if vs else []
        elif vs != sorted(vs, reverse=order == "desc"):
            errs.append("ranking not sorted")
        if len(a.rows) > a.params["n"]:
            errs.append("more rows than n")
    if t == "screen":
        cy = {m for m in [c["measure"] for c in a.params["conditions"]]}
        cols = {m: m if (m in RATIOS or m in MARKET) else f"{m}_eur" for m in cy}
        for cid, _ in a.rows:
            row = con.execute(f"SELECT {', '.join(cols.values())} FROM company_years WHERE company_id = ? AND fiscal_year = ?",
                              [cid, a.params["year"]]).fetchone()
            got = dict(zip(cols, row))
            for c in a.params["conditions"]:
                v, th = got[c["measure"]], c["threshold"]
                if v is None or not eval(f"{v!r} {c['op']} {th!r}"):          # noqa: S307 - our own numbers
                    errs.append(f"{cid} fails {c}")
    if t == "group_trend":
        counts = set(a.table["Companies"])
        if len(counts) != 1:
            errs.append(f"group membership changes: {counts}")
    if t == "peer_benchmark":
        rank = dict(a.rows)["rank"]
        n = int(str(a.table.iloc[2, 1]).split(" of ")[1])
        if not 1 <= rank <= n:
            errs.append(f"rank {rank} of {n}")
    if t == "price_history" and len(a.params["companies"]) > 1:
        firsts = {}
        for k, v in a.rows:
            firsts.setdefault(k.split("|")[0], v)
        if any(abs(v - 100) > 1e-6 for v in firsts.values()):
            errs.append(f"index does not start at 100: {firsts}")
    if t == "metric_trend" and (a.params["currency"] in (None, "EUR")) and vals.metrics[p["metric"]][2] == "currency":
        ref = dict(con.execute("""SELECT CAST(fiscal_year AS VARCHAR), value_eur FROM figures WHERE company_id = ?
                                   AND metric = ? AND fiscal_year BETWEEN ? AND ?""",
                               [p["company"], p["metric"], a.params["from_year"], a.params["to_year"]]).fetchall())
        if dict(a.rows) != ref:
            errs.append("figures differ from an independent query")
    if t == "valuation":
        if any(v is not None and v < 1 for _, v in a.rows):
            errs.append("a P/E below 1")
    if t == "macro_trend":                                    # the source's own figures, nothing computed
        ref = {f"{a_}|{y}": v for a_, y, v in con.execute(
            f"""SELECT area, year, value FROM macro WHERE indicator = ? AND area IN ({", ".join(repr(x) for x in a.params['areas'])})
                AND year BETWEEN ? AND ?""", [a.params["indicator"], a.params["from_year"], a.params["to_year"]]).fetchall()}
        if dict(a.rows) != ref:
            errs.append("macro figures differ from an independent query")
    if t == "company_vs_macro":
        if a.chart is not None and "yaxis2" not in a.chart.layout:
            errs.append("company against its economy not in two panels")
        area = a.params["area"]
        for k, v in a.rows:
            key, y = k.rsplit("|", 1)
            if key == area:
                ref = con.execute("SELECT value FROM macro WHERE indicator = ? AND area = ? AND year = ?",
                                  [a.params["indicator"], area, int(y)]).fetchone()
                if not ref or ref[0] != v:
                    errs.append(f"{k}: macro figure differs from the table")
                    break
    return errs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--calls", type=int, default=600)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)
    con = connect()
    vals = Values.load(con)
    P = pools(con, vals)
    rnd = random.Random(args.seed)
    stats = {t: {"calls": 0, "answer": 0, "no_data": 0, "param_error": 0, "slow": 0, "max_s": 0.0} for t in TEMPLATES}
    failures = []
    cases = [(t, p, "random") for t, p in ((rnd.choice(list(TEMPLATES)), None) for _ in range(args.calls))]
    cases = [(t, rand_params(t, P, rnd, vals), "random") for t, _, _ in cases] + EDGE
    for t, p, expect in cases:
        s = stats[t]
        s["calls"] += 1
        t0 = time.perf_counter()
        try:
            a = run(con, vals, t, p)
            outcome = a.kind
        except ParamError as e:
            outcome, a = "param_error", None
            if expect == "random":
                failures.append((t, p, f"a random valid call refused: {e.problems}"))
        except Exception as e:                          # noqa: BLE001
            failures.append((t, p, f"CRASH {type(e).__name__}: {e}"))
            continue
        dt = time.perf_counter() - t0
        s[outcome] += 1
        s["max_s"] = max(s["max_s"], dt)
        if dt > MAX_SECONDS:
            s["slow"] += 1
            failures.append((t, p, f"slow: {dt:.1f}s"))
        if expect not in ("random", "either") and outcome != expect:
            failures.append((t, p, f"expected {expect}, got {outcome}"))
        if a is not None:
            for e in check(con, vals, t, p, a):
                failures.append((t, p, e))
    print(f"{'template':18} {'calls':>6} {'answer':>7} {'no data':>8} {'refused':>8} {'max s':>6}")
    for t, s in stats.items():
        print(f"{t:18} {s['calls']:>6} {s['answer']:>7} {s['no_data']:>8} {s['param_error']:>8} {s['max_s']:>6.2f}")
    print(f"\n{len(cases)} calls ({len(EDGE)} edge cases); failures: {len(failures)}")
    for t, p, e in failures[:40]:
        print(f"  {t} {p}\n      -> {e}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
